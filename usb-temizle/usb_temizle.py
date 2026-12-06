#!/usr/bin/env python3
"""USB Temizle — USB belleği / USB diski geri getirilemeyecek biçimde silip biçimlendirir.

Yalnızca USB üzerinden bağlı diskler listelenir (udisks: Drive.ConnectionBus == "usb"). Silme:
aygıtın her baytının üzerine yazılır (sıfır; istenirse önce rastgele veri), sonra geri okunup her
baytın sıfır olduğu doğrulanır. Bunu root olarak `temizle_motoru.py` yapar (pkexec, bir kez parola).
Ardından udisks ile yeni bölüm tablosu ve dosya sistemi kurulur (USB'de parola gerekmez).

`TemizlePaneli` başka bir pencereye (Araçlar) gömülebilir.
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time


def _sanitize_snap_env():
    """Snap ile kurulu VS Code terminalinden başlatılınca sızan GTK/GIO yollarını temizle."""
    keys = ("GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE", "GIO_MODULE_DIR",
            "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "GSETTINGS_SCHEMA_DIR", "LOCPATH")
    bad = [k for k in keys if "/snap/" in os.environ.get(k, "")]
    if not bad or os.environ.get("USB_TEMIZLE_SANITIZED"):
        return
    env = dict(os.environ)
    for k in bad:
        env.pop(k, None)
    for k in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        orig = env.pop(f"{k}_VSCODE_SNAP_ORIG", None)
        if orig is not None:
            env[k] = orig
    env["USB_TEMIZLE_SANITIZED"] = "1"
    os.execve(sys.executable, [sys.executable] + sys.argv, env)


if __name__ == "__main__":
    _sanitize_snap_env()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MOTOR = os.path.join(HERE, "temizle_motoru.py")
APP_ID = "io.github.bilalfedai.UsbTemizle"
UD = "org.freedesktop.UDisks2"
UD_PATH = "/org/freedesktop/UDisks2"
SAFE_MOUNT_ROOTS = ("/media/", "/run/media/", "/mnt/")
LONG = 30 * 60 * 1000  # biçimlendirme gibi uzun udisks çağrıları için zaman aşımı (ms)

# biçim: (görünen ad, udisks türü, MBR bölüm türü, GPT bölüm türü, etiket sınırı, açıklama)
FORMATS = [
    ("exFAT", "exfat", "0x07", "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7", 15,
     "Önerilen: Windows, Mac, Linux, telefon ve TV'lerde açılır; büyük dosyalar olur."),
    ("FAT32", "vfat", "0x0c", "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7", 11,
     "Eski cihazlar (araba teybi, yazıcı, eski TV) için. 4 GB'tan büyük dosya konamaz."),
    ("NTFS", "ntfs", "0x07", "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7", 32,
     "Windows için. Mac yalnızca okur."),
    ("ext4", "ext4", "0x83", "0fc63daf-8483-4772-8e79-3d69d8477de4", 16,
     "Yalnızca Linux. Windows ve Mac açamaz."),
]


def fmt_bytes(n):
    """USB'lerin üzerinde yazan birimlerle (1 GB = 1000³ bayt), Türkçe ondalık virgül."""
    for unit, k in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= k:
            return ("%.1f %s" % (n / k, unit)).replace(".", ",")
    return "%d bayt" % n


def fmt_secs(s):
    s = int(s)
    if s < 60:
        return "%d sn" % s
    if s < 3600:
        return "%d dk" % (s // 60)
    return "%d sa %d dk" % (s // 3600, s % 3600 // 60)


def _bytestr(v):
    return bytes(v).rstrip(b"\x00").decode("utf-8", "replace") if v else ""


# ───────────────────────────── udisks ─────────────────────────────


def usb_drives(bus):
    """Takılı USB diskler: [dict(drive, block, dev, size, name, serial, parts, blocked)]."""
    res = bus.call_sync(UD, UD_PATH, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None,
                        GLib.VariantType("(a{oa{sa{sv}}})"), Gio.DBusCallFlags.NONE, 10000, None)
    objs = res.unpack()[0]
    drives = {p: o["org.freedesktop.UDisks2.Drive"] for p, o in objs.items()
              if "org.freedesktop.UDisks2.Drive" in o}
    blocks = {p: o for p, o in objs.items() if "org.freedesktop.UDisks2.Block" in o}
    out = []
    for dp, d in drives.items():
        if d.get("ConnectionBus") != "usb":
            continue
        whole = next((p for p, o in blocks.items() if o["org.freedesktop.UDisks2.Block"].get("Drive") == dp
                      and "org.freedesktop.UDisks2.Partition" not in o
                      and "org.freedesktop.UDisks2.Loop" not in o), None)
        if whole is None:
            continue
        wb = blocks[whole]["org.freedesktop.UDisks2.Block"]
        dev = _bytestr(wb.get("Device"))
        parts, mounts = [], []
        members = [whole] + [p for p, o in blocks.items()
                             if o.get("org.freedesktop.UDisks2.Partition", {}).get("Table") == whole]
        for bp in members:
            o = blocks[bp]
            b = o["org.freedesktop.UDisks2.Block"]
            mps = [_bytestr(m) for m in o.get("org.freedesktop.UDisks2.Filesystem", {}).get("MountPoints", [])]
            clear = o.get("org.freedesktop.UDisks2.Encrypted", {}).get("CleartextDevice", "/")
            cmps = []
            if clear and clear != "/" and clear in blocks:
                cmps = [_bytestr(m) for m in
                        blocks[clear].get("org.freedesktop.UDisks2.Filesystem", {}).get("MountPoints", [])]
            mounts += mps + cmps
            if bp != whole or mps or b.get("IdType"):
                parts.append(dict(block=bp, dev=_bytestr(b.get("Device")), label=b.get("IdLabel") or "",
                                  fstype=b.get("IdType") or "", size=b.get("Size", 0), mounts=mps,
                                  fs="org.freedesktop.UDisks2.Filesystem" in o,
                                  cleartext=clear if clear and clear != "/" else None, cmounts=cmps))
        name = " ".join(x for x in (d.get("Vendor", "").strip(), d.get("Model", "").strip()) if x) or "USB disk"
        size = wb.get("Size", 0)
        blocked = None
        bad = [m for m in mounts if not m.startswith(SAFE_MOUNT_ROOTS)]
        if bad:
            blocked = "Sistem tarafından kullanılıyor (%s); silinemez." % ", ".join(bad)
        elif not size:
            blocked = "Ortam yok (kart takılı değil)."
        out.append(dict(drive=dp, block=whole, dev=dev, size=size, name=name, serial=d.get("Serial", ""),
                        parts=sorted(parts, key=lambda x: x["dev"]), mounts=mounts, blocked=blocked,
                        removable=bool(d.get("Removable") or d.get("MediaRemovable"))))
    return sorted(out, key=lambda x: x["dev"])


def ud_call(bus, path, iface, method, args, sig, timeout=60000):
    return bus.call_sync(UD, path, "org.freedesktop.UDisks2." + iface, method, GLib.Variant(sig, args),
                         None, Gio.DBusCallFlags.NONE, timeout, None)


def release_drive(bus, d):
    """Bağlı bölümlerin bağlantısını kes, açılmış şifreli birimleri kilitle (udisks; USB'de parolasız)."""
    for p in d["parts"]:
        if p["cleartext"]:
            if p["cmounts"]:
                ud_call(bus, p["cleartext"], "Filesystem", "Unmount", ({},), "(a{sv})")
            ud_call(bus, p["block"], "Encrypted", "Lock", ({},), "(a{sv})")
        if p["fs"] and p["mounts"]:
            ud_call(bus, p["block"], "Filesystem", "Unmount", ({},), "(a{sv})")


def format_drive(bus, d, fmt, label):
    """Boş bölüm tablosu + diskin tamamını kaplayan tek bölüm + dosya sistemi (udisks)."""
    _, ftype, mbr, gpt, _, _ = fmt
    use_gpt = d["size"] > 2 * 1024 ** 4  # MBR 2 TiB'tan büyüğünü gösteremez
    ud_call(bus, d["block"], "Block", "Format", ("gpt" if use_gpt else "dos", {}), "(sa{sv})", LONG)
    opts = {"label": GLib.Variant("s", label)}
    if ftype == "ext4":
        opts["take-ownership"] = GLib.Variant("b", True)  # kullanıcı yazabilsin
    end = time.monotonic() + 15
    while True:  # bölüm tablosu arayüzü udev'den sonra gelir
        try:
            ud_call(bus, d["block"], "PartitionTable", "CreatePartitionAndFormat",
                    (0, 0, gpt if use_gpt else mbr, "", {}, ftype, opts),
                    "(ttssa{sv}sa{sv})", LONG)
            return
        except GLib.Error as e:
            if "No such interface" not in e.message or time.monotonic() > end:
                raise
            time.sleep(0.5)


# ───────────────────────────── silme motoru ─────────────────────────────


class Engine:
    """temizle_motoru.py süreci; olaylar kuyruğa düşer."""

    def __init__(self, cmd):
        self.events = queue.Queue()
        self.err_tail = []
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                self.events.put(json.loads(line))
            except ValueError:
                pass
        self.events.put({"ev": "exit", "code": self.proc.wait()})

    def _read_err(self):
        for line in self.proc.stderr:
            self.err_tail = (self.err_tail + [line.rstrip()])[-20:]

    def send(self, **kw):
        try:
            self.proc.stdin.write(json.dumps(kw, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def close(self):
        # root süreç sinyalle durdurulamaz: stdin kapanınca kendisi durur
        try:
            self.send(cmd="cancel")
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass


# ───────────────────────────── arayüz ─────────────────────────────


def label(text="", dim=False, bold=False, wrap=True, markup=False, xalign=0):
    lb = Gtk.Label(xalign=xalign)
    lb.set_line_wrap(wrap)
    lb.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if markup:
        lb.set_markup(text)
    elif bold:
        lb.set_markup("<b>%s</b>" % GLib.markup_escape_text(text))
    else:
        lb.set_text(text)
    if dim:
        lb.get_style_context().add_class("dim-label")
    return lb


class ConfirmDialog(Gtk.Dialog):
    """Son onay: aygıt, içindeki bölümler; "anladım" işaretlenmeden Sil düğmesi açılmaz."""

    def __init__(self, parent, d, fmt, label_text, passes, verify):
        super().__init__(title="USB silinsin mi?", transient_for=parent, modal=True)
        self.set_default_size(520, -1)
        self.add_button("Vazgeç", Gtk.ResponseType.CANCEL)
        self.ok = self.add_button("Sil ve biçimlendir", Gtk.ResponseType.OK)
        self.ok.get_style_context().add_class("destructive-action")
        self.ok.set_sensitive(False)
        box = self.get_content_area()
        box.set_border_width(16)
        box.set_spacing(10)
        box.add(label('<span size="large"><b>%s · %s</b></span>\n%s' % (
            GLib.markup_escape_text(d["name"]), fmt_bytes(d["size"]), GLib.markup_escape_text(d["dev"])),
            markup=True))
        if d["parts"]:
            lines = []
            for p in d["parts"]:
                lines.append("• %s%s%s" % (p["label"] or "(adsız)", " · " + p["fstype"] if p["fstype"] else "",
                                            " · " + fmt_bytes(p["size"]) if p["size"] else ""))
            box.add(label("İçindekiler:\n" + "\n".join(lines)))
        box.add(label("<b>Bu USB'deki her şey kalıcı olarak silinecek.</b> Geri alınamaz; Dosya Kurtarma "
                      "dahil hiçbir program silinenleri geri getiremez.", markup=True))
        box.add(label("Yapılacak: %s%s, sonra %s olarak biçimlendirme (adı: %s)." % (
            "rastgele veri + sıfır (2 geçiş)" if len(passes) > 1 else "sıfırla üzerine yazma (1 geçiş)",
            ", her baytı geri okuyarak doğrulama" if verify else "", fmt[0], label_text), dim=True))
        chk = Gtk.CheckButton(label="%s (%s) üzerindeki her şeyin silineceğini anladım" % (
            d["name"], fmt_bytes(d["size"])))
        chk.connect("toggled", lambda c: self.ok.set_sensitive(c.get_active()))
        box.add(chk)
        self.show_all()


class TemizlePaneli(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.drives, self.selected, self.engine, self.job = [], None, None, None
        # test için değiştirilebilir: aygıt listesi, motor komutu, bağlantı kesme, biçimlendirme
        self.lister = lambda: usb_drives(self.bus)
        self.motor_cmd = ["pkexec", "/usr/bin/python3", "-I", MOTOR]
        self.releaser = lambda d: release_drive(self.bus, d)
        self.formatter = lambda d, fmt, lab: format_drive(self.bus, d, fmt, lab)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.pack_start(self.stack, True, True, 0)
        self.stack.add_named(self._build_list(), "liste")
        self.stack.add_named(self._build_job(), "is")
        self._sub = []
        for sig in ("InterfacesAdded", "InterfacesRemoved"):
            self._sub.append(self.bus.signal_subscribe(UD, "org.freedesktop.DBus.ObjectManager", sig, UD_PATH,
                                                       None, Gio.DBusSignalFlags.NONE, self._changed))
        self._sub.append(self.bus.signal_subscribe(UD, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                                   None, None, Gio.DBusSignalFlags.NONE, self._changed))
        self._pending = None
        GLib.idle_add(self.refresh)

    # ── liste sayfası ──
    def _build_list(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, border_width=18)
        box.pack_start(label('<span size="x-large"><b>USB Temizle</b></span>', markup=True), False, False, 0)
        box.pack_start(label("USB belleği ya da USB diski, içindekiler bir daha hiçbir programla "
                             "görülemeyecek biçimde siler: her baytın üzerine yazılır, sonra geri okunup "
                             "silindiği doğrulanır. Ardından seçtiğiniz biçimde kullanıma hazırlanır. "
                             "Yalnızca USB ile takılı aygıtlar listelenir; bilgisayarın kendi diskleri "
                             "görünmez.", dim=True), False, False, 0)
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-selected", self._on_select)
        ph = label("Takılı USB aygıtı yok. USB belleği takınca burada görünür.", dim=True, xalign=0.5)
        ph.set_margin_top(24)
        ph.set_margin_bottom(24)
        ph.show()
        self.listbox.set_placeholder(ph)
        fr = Gtk.Frame()
        fr.add(self.listbox)
        box.pack_start(fr, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin_top=6)
        grid.attach(label("Silme:", bold=True, wrap=False), 0, 0, 1, 1)
        self.r_zero = Gtk.RadioButton(label="Sıfırla — 1 geçiş (önerilen; günümüz aygıtları için yeterli)")
        self.r_rand = Gtk.RadioButton(group=self.r_zero, label="Rastgele veri + sıfır — 2 geçiş (iki kat sürer)")
        grid.attach(self.r_zero, 1, 0, 1, 1)
        grid.attach(self.r_rand, 1, 1, 1, 1)
        self.c_verify = Gtk.CheckButton(label="Silindikten sonra doğrula: her bayt geri okunur (süre artar)")
        self.c_verify.set_active(True)
        for w in (self.r_zero, self.r_rand, self.c_verify):
            w.connect("toggled", lambda *_: self._update_btn())
        grid.attach(self.c_verify, 1, 2, 1, 1)
        grid.attach(label("Biçim:", bold=True, wrap=False), 0, 3, 1, 1)
        self.cb_fmt = Gtk.ComboBoxText()
        for f in FORMATS:
            self.cb_fmt.append_text(f[0])
        self.cb_fmt.set_active(0)
        self.cb_fmt.connect("changed", self._on_fmt)
        grid.attach(self.cb_fmt, 1, 3, 1, 1)
        self.lbl_fmt = label("", dim=True)
        grid.attach(self.lbl_fmt, 1, 4, 1, 1)
        grid.attach(label("Adı:", bold=True, wrap=False), 0, 5, 1, 1)
        self.e_label = Gtk.Entry(text="USB")
        self.e_label.connect("changed", lambda *_: self._update_btn())
        grid.attach(self.e_label, 1, 5, 1, 1)
        box.pack_start(grid, False, False, 0)

        self.lbl_info = label("", dim=True)
        box.pack_start(self.lbl_info, False, False, 0)
        bb = Gtk.Box(spacing=8)
        self.btn_go = Gtk.Button(label="Sil ve biçimlendir…")
        self.btn_go.get_style_context().add_class("destructive-action")
        self.btn_go.connect("clicked", lambda *_: self.start())
        self.btn_go.set_sensitive(False)
        bb.pack_end(self.btn_go, False, False, 0)
        box.pack_start(bb, False, False, 0)
        box.pack_end(label("Not: USB bellekler (flash) yıpranan hücreleri yedek hücrelerle değiştirir; "
                           "yedeğe alınmış eski hücrelere yazılamaz. Bunlara normal yolla (hiçbir programla) "
                           "erişilemez, yalnızca bellek yongası sökülüp özel cihazla okunabilir. Çok gizli "
                           "veri taşımış bir USB için tek kesin yol fiziksel olarak yok etmektir.", dim=True),
                     False, False, 0)
        self._on_fmt()
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.add(box)
        return sw

    def _changed(self, *args):
        if self._pending is None:
            self._pending = GLib.timeout_add(400, self._changed_now)

    def _changed_now(self):
        self._pending = None
        self.refresh()
        return False

    def refresh(self):
        if self.job is not None:
            return False
        try:
            drives = self.lister()
        except GLib.Error as e:
            drives = []
            self.lbl_info.set_text("Aygıtlar okunamadı (udisks): %s" % e.message)
        key = [(d["dev"], d["size"], d["serial"], tuple(d["mounts"]), d["blocked"],
                tuple((p["label"], p["fstype"]) for p in d["parts"])) for d in drives]
        if key == getattr(self, "_key", None):
            return False
        self._key = key
        sel = self.selected["dev"] if self.selected else None
        self.drives = drives
        for r in self.listbox.get_children():
            self.listbox.remove(r)
        self.selected = None
        for d in drives:
            row = Gtk.ListBoxRow()
            row.d = d
            hb = Gtk.Box(spacing=12, border_width=10)
            img = Gtk.Image.new_from_icon_name("drive-removable-media" if d["removable"] else "drive-harddisk",
                                               Gtk.IconSize.DND)
            hb.pack_start(img, False, False, 0)
            vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            vb.pack_start(label("%s · %s" % (d["name"], fmt_bytes(d["size"])), bold=True), False, False, 0)
            parts = ", ".join("%s%s%s" % (p["label"] or "adsız", " (%s)" % p["fstype"] if p["fstype"] else "",
                                          " · bağlı" if p["mounts"] or p["cmounts"] else "")
                              for p in d["parts"]) or "bölüm yok"
            vb.pack_start(label("%s · %s" % (d["dev"], parts), dim=True), False, False, 0)
            if d["blocked"]:
                vb.pack_start(label(d["blocked"]), False, False, 0)
                row.set_sensitive(False)
            hb.pack_start(vb, True, True, 0)
            row.add(hb)
            row.show_all()
            self.listbox.add(row)
            if d["dev"] == sel and not d["blocked"]:
                self.listbox.select_row(row)
        if self.selected is None and len([d for d in drives if not d["blocked"]]) == 1:
            for r in self.listbox.get_children():
                if r.get_sensitive():
                    self.listbox.select_row(r)
        self._update_btn()
        return False

    def _on_select(self, lb, row):
        self.selected = row.d if row is not None and not row.d["blocked"] else None
        self._update_btn()

    def _fmt(self):
        return FORMATS[max(0, self.cb_fmt.get_active())]

    def _on_fmt(self, *_):
        f = self._fmt()
        self.lbl_fmt.set_text(f[5])
        self.e_label.set_max_length(f[4])
        if f[1] == "vfat":
            self.e_label.set_text(self.e_label.get_text().upper())
        self._update_btn()

    def _label_problem(self):
        t, f = self.e_label.get_text().strip(), self._fmt()
        if not t:
            return "Bir ad yazın."
        if len(t.encode("utf-8")) > f[4]:
            return "%s için ad en çok %d karakter olabilir." % (f[0], f[4])
        if f[1] == "vfat" and (not t.isascii() or any(c in t for c in '"*/:<>?\\|+,.;=[]')):
            return "FAT32 adında Türkçe harf ve özel işaret olamaz."
        return None

    def _update_btn(self):
        prob = self._label_problem()
        self.btn_go.set_sensitive(self.selected is not None and prob is None)
        if prob and self.selected:
            self.lbl_info.set_text(prob)
        elif self.selected:
            n = 2 if self.r_rand.get_active() else 1
            self.lbl_info.set_text("Süre USB'nin hızına bağlı: yavaş bir bellekte GB başına 1–3 dakika, "
                                   "hızlıda birkaç saniye (%s, %d geçiş%s). Başlarken yönetici parolası "
                                   "sorulur." % (fmt_bytes(self.selected["size"]), n,
                                                 " + doğrulama" if self.c_verify.get_active() else ""))
        else:
            self.lbl_info.set_text("")

    # ── iş sayfası ──
    def _build_job(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, border_width=24)
        self.j_title = label("", markup=True)
        box.pack_start(self.j_title, False, False, 0)
        self.j_phase = label("")
        box.pack_start(self.j_phase, False, False, 0)
        self.j_bar = Gtk.ProgressBar(show_text=True)
        box.pack_start(self.j_bar, False, False, 0)
        self.j_detail = label("", dim=True)
        box.pack_start(self.j_detail, False, False, 0)
        self.j_result = label("", markup=True)
        box.pack_start(self.j_result, False, False, 6)
        bb = Gtk.Box(spacing=8)
        self.j_stop = Gtk.Button(label="Durdur")
        self.j_stop.connect("clicked", lambda *_: self.stop())
        bb.pack_end(self.j_stop, False, False, 0)
        self.j_back = Gtk.Button(label="Listeye dön")
        self.j_back.connect("clicked", lambda *_: self.back())
        bb.pack_end(self.j_back, False, False, 0)
        box.pack_start(bb, False, False, 0)
        return box

    def start(self):
        d = self.selected
        if d is None or self.job is not None:
            return
        fmt, lab = self._fmt(), self.e_label.get_text().strip()
        passes = ["random", "zero"] if self.r_rand.get_active() else ["zero"]
        verify = self.c_verify.get_active()
        dlg = ConfirmDialog(self.get_toplevel(), d, fmt, lab, passes, verify)
        resp = dlg.run()
        dlg.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        self.job = dict(d=d, fmt=fmt, label=lab, passes=passes, verify=verify, t0=time.monotonic(),
                        state="release", stopped=False)
        self.j_title.set_markup('<span size="x-large"><b>%s · %s siliniyor</b></span>' % (
            GLib.markup_escape_text(d["name"]), fmt_bytes(d["size"])))
        self.j_result.set_text("")
        self.j_bar.set_fraction(0)
        self.j_bar.set_text("")
        self.j_detail.set_text("")
        self.j_stop.show()
        self.j_stop.set_sensitive(True)
        self.j_back.hide()
        self.stack.set_visible_child_name("is")
        self._phase("Bölümlerin bağlantısı kesiliyor…")
        self._bg(lambda: self.releaser(d), self._released)

    def _bg(self, fn, done):
        """fn'i iş parçacığında çalıştır, sonucu (hata ya da None) arayüzde done'a ver."""
        def run():
            try:
                fn()
                err = None
            except GLib.Error as e:
                err = e.message
            except Exception as e:  # noqa: BLE001 — arayüz takılı kalmasın
                err = str(e)
            GLib.idle_add(done, err, priority=GLib.PRIORITY_DEFAULT)
        threading.Thread(target=run, daemon=True).start()

    def _phase(self, text):
        self.j_phase.set_markup("<b>%s</b>" % GLib.markup_escape_text(text))

    def _released(self, err):
        if self.job is None:
            return False
        if err:
            return self._fail("Bağlantı kesilemedi: %s\nUSB'yi kullanan bir program (dosya yöneticisi, "
                              "kopyalama) varsa kapatıp tekrar deneyin." % err)
        if self.job["stopped"]:
            return self._fail("Durduruldu. USB'ye hiçbir şey yazılmadı.", stopped=True)
        self._phase("Yönetici parolası bekleniyor…")
        self.job["state"] = "auth"
        self.engine = Engine(self.motor_cmd)
        GLib.timeout_add(100, self._poll)
        return False

    def _poll(self):
        eng, job = self.engine, self.job
        if eng is None or job is None:
            return False
        while True:
            try:
                e = eng.events.get_nowait()
            except queue.Empty:
                return True
            ev = e.get("ev")
            d = job["d"]
            if ev == "ready":
                job["state"] = "wipe"
                eng.send(cmd="wipe", dev=d["dev"], size=d["size"], serial=d["serial"], passes=job["passes"],
                         verify=job["verify"])
            elif ev == "phase":
                job["phase"] = e
                if e["name"] == "write":
                    what = "Rastgele veri yazılıyor" if e["kind"] == "random" else "Sıfırla üzerine yazılıyor"
                    self._phase("%s%s" % ("%d/%d · " % (e["n"], e["passes"]) if e["passes"] > 1 else "", what))
                else:
                    self._phase("Doğrulanıyor: her bayt geri okunuyor…")
            elif ev == "progress":
                frac = e["done"] / max(e["total"], 1)
                self.j_bar.set_fraction(frac)
                self.j_bar.set_text("%d%%" % (frac * 100))
                left = (e["total"] - e["done"]) / e["speed"] if e["speed"] else 0
                self.j_detail.set_text("%s / %s · %s/sn%s" % (
                    fmt_bytes(e["done"]), fmt_bytes(e["total"]), fmt_bytes(e["speed"]),
                    " · bu adımın kalanı ~%s" % fmt_secs(left) if e["done"] < e["total"] else ""))
            elif ev == "error":
                job["state"] = "error"
                self._fail(e["message"] + ("\nUSB'ye bir şey yazılmadı." if "phase" not in job else
                                           "\nUSB yarı silinmiş olabilir: yeniden deneyin."))
            elif ev == "done":
                job["state"] = "done"
                job["wipe"] = e
                if e.get("cancelled"):
                    self._fail("Durduruldu. USB yarı silinmiş durumda; kullanmak için yeniden silin ya da "
                               "biçimlendirin.", stopped=True)
                elif e.get("verified") and e.get("nonzero"):
                    self._fail("Doğrulama başarısız: %s silinmemiş görünüyor (ilk %d. MB'ta). USB arızalı "
                               "ya da sahte kapasiteli olabilir. Biçimlendirilmedi." % (
                                   fmt_bytes(e["nonzero"]), (e.get("first_bad") or 0) >> 20))
                else:
                    self._format()
            elif ev == "exit":
                self.engine = None
                if job["state"] == "auth":
                    self._fail("Yönetici parolası girilmedi; USB'ye hiçbir şey yazılmadı.", stopped=True)
                elif job["state"] == "wipe":
                    tail = "\n".join(eng.err_tail[-3:])
                    self._fail("Silme süreci beklenmedik biçimde kapandı.%s" % ("\n" + tail if tail else ""))
                return False

    def _format(self):
        job = self.job
        job["state"] = "format"
        self.j_stop.set_sensitive(False)
        self._phase("%s olarak biçimlendiriliyor…" % job["fmt"][0])
        self.j_bar.set_fraction(1)
        self.j_bar.set_text("")
        self.j_detail.set_text("")
        self._bg(lambda: self.formatter(job["d"], job["fmt"], job["label"]), self._formatted)

    def _formatted(self, err):
        job = self.job
        if job is None:
            return False
        w = job.get("wipe", {})
        what = "%s'ın her baytının üzerine yazıldı%s" % (
            fmt_bytes(job["d"]["size"]), " ve geri okunarak doğrulandı (sıfır olmayan bayt: 0)"
            if w.get("verified") else "")
        if err:
            self._fail("Silme tamam: %s. Ama biçimlendirilemedi: %s\nUSB'yi çıkarıp takın ve tekrar deneyin "
                       "ya da Diskler uygulamasıyla biçimlendirin." % (what, err))
            return False
        self.j_result.set_markup(
            '<span foreground="#1f7a3a" size="large"><b>✔ Bitti.</b></span>\n%s.\n%s olarak biçimlendirildi, '
            "adı: <b>%s</b>. Süre: %s.\nUSB'yi çıkarabilir ya da hemen kullanabilirsiniz." % (
                GLib.markup_escape_text(what), job["fmt"][0], GLib.markup_escape_text(job["label"]),
                fmt_secs(time.monotonic() - job["t0"])))
        self._phase("Tamamlandı")
        self.j_title.set_markup('<span size="x-large"><b>%s · %s silindi</b></span>' % (
            GLib.markup_escape_text(job["d"]["name"]), fmt_bytes(job["d"]["size"])))
        self._end()
        return False

    def _fail(self, msg, stopped=False):
        self.j_result.set_markup('<span foreground="%s"><b>%s</b></span>' % (
            "#b26b00" if stopped else "#d33c3c", GLib.markup_escape_text(msg)))
        self._phase("Durduruldu" if stopped else "Hata")
        self._end()
        return False

    def _end(self):
        self.job = None
        if self.engine:
            self.engine.close()
            self.engine = None
        self.j_stop.hide()
        self.j_back.show()

    def stop(self):
        job = self.job
        if job is None:
            return
        if job["state"] in ("wipe",):
            dlg = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True,
                                    message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.NONE,
                                    text="Silme durdurulsun mu?")
            dlg.format_secondary_text("USB yarı silinmiş kalır ve biçimlendirilmez; kullanmak için yeniden "
                                      "silmeniz ya da biçimlendirmeniz gerekir.")
            dlg.add_button("Devam et", Gtk.ResponseType.CANCEL)
            dlg.add_button("Durdur", Gtk.ResponseType.OK)
            resp = dlg.run()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK or self.job is not job:
                return
        job["stopped"] = True
        self.j_stop.set_sensitive(False)
        if self.engine:
            self.engine.send(cmd="cancel")

    def back(self):
        self.stack.set_visible_child_name("liste")
        self._key = None
        self.refresh()

    def busy(self):
        return self.job is not None

    def confirm_close(self):
        """Pencere kapanırken: silme sürüyorsa sor."""
        if not self.busy():
            return True
        dlg = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True, message_type=Gtk.MessageType.WARNING,
                                buttons=Gtk.ButtonsType.NONE, text="USB silme sürüyor")
        dlg.format_secondary_text("Kapatırsanız silme durur ve USB yarı silinmiş kalır.")
        dlg.add_button("Açık kalsın", Gtk.ResponseType.CANCEL)
        dlg.add_button("Durdur ve kapat", Gtk.ResponseType.OK)
        resp = dlg.run()
        dlg.destroy()
        return resp == Gtk.ResponseType.OK

    def shutdown(self):
        for s in self._sub:
            self.bus.signal_unsubscribe(s)
        self._sub = []
        if self.engine:
            self.engine.close()
            self.engine = None


def set_app_icon(win):
    if Gtk.IconTheme.get_default().has_icon(APP_ID):
        win.set_icon_name(APP_ID)
    else:
        try:
            win.set_icon_from_file(os.path.join(HERE, "simge.svg"))
        except GLib.Error:
            pass


class TemizlePenceresi(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="USB Temizle")
        self.set_default_size(720, 680)
        set_app_icon(self)
        self.panel = TemizlePaneli()
        self.add(self.panel)
        self.connect("delete-event", self._on_close)

    def _on_close(self, *_):
        if not self.panel.confirm_close():
            return True
        self.panel.shutdown()
        return False


def main():
    GLib.set_prgname(APP_ID)
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def activate(a):
        win = a.get_active_window() or TemizlePenceresi(a)
        win.show_all()
        win.present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
