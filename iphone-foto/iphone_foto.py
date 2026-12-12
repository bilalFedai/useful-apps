#!/usr/bin/env python3
"""iPhone Fotoğrafları — iPhone'daki fotoğraf ve videoları albüm albüm bilgisayara alır.

- Kabloyla takılı iPhone'u bulur (libimobiledevice), "Bu Bilgisayara Güven" eşleştirmesini yapar.
- Albümleri telefonun Fotoğraflar veritabanından okur; seçilen albümler klasör olarak alınır
  (Albümler/<albüm>/…), albümde olmayanlar ve istenirse hepsi ay ay.
- Aynı fotoğraf birden çok albümdeyse diskte bir kez yer kaplar (sabit bağlantı).
- Bağlantı koparsa (kilit, kablo) bekler, telefon geri gelince kaldığı yerden sürer; yarıda kalan
  aktarım yeniden başlatılınca alınmış dosyaları atlar.
- Aktarım sürerken bilgisayarın ekranı kapanmaz, uyku moduna geçmez.

`FotoPaneli` başka bir pencereye (Araçlar) gömülebilir. Kopyalamayı `foto_motoru.py` ayrı süreçte yapar.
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
    if not bad or os.environ.get("IPHONE_FOTO_SANITIZED"):
        return
    env = dict(os.environ)
    for k in bad:
        env.pop(k, None)
    for k in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        orig = env.pop(f"{k}_VSCODE_SNAP_ORIG", None)
        if orig is not None:
            env[k] = orig
    env["IPHONE_FOTO_SANITIZED"] = "1"
    os.execve(sys.executable, [sys.executable] + sys.argv, env)


if __name__ == "__main__":
    _sanitize_snap_env()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MOTOR = os.path.join(HERE, "foto_motoru.py")
APP_ID = "io.github.bilalfedai.IphoneFoto"
CONFIG_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                           "useful-apps", "iphone-foto.json")


def eksik_araclar(jpg=False):
    """Gereken programlar (Ubuntu paketleri): ifuse, libimobiledevice-utils; JPG için libheif-examples."""
    import shutil
    gerek = {"ifuse": "ifuse", "idevice_id": "libimobiledevice-utils", "idevicepair": "libimobiledevice-utils"}
    if jpg:
        gerek["heif-convert"] = "libheif-examples"
    return sorted({paket for prog, paket in gerek.items() if not shutil.which(prog)})


def insan(n):
    for b in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.0f %s" % (n, b) if b == "B" else "%.1f %s" % (n, b)
        n /= 1024
    return "%.1f TB" % n


def sure(s):
    s = int(s)
    if s < 60:
        return "%d sn" % s
    if s < 3600:
        return "%d dk %d sn" % (s // 60, s % 60)
    return "%d sa %d dk" % (s // 3600, s % 3600 // 60)


def label(text="", dim=False, markup=False, wrap=True, xalign=0):
    lb = Gtk.Label(xalign=xalign)
    lb.set_line_wrap(wrap)
    lb.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    (lb.set_markup if markup else lb.set_text)(text)
    if dim:
        lb.get_style_context().add_class("dim-label")
    return lb


def esc(s):
    return GLib.markup_escape_text(s or "")


def varsayilan_hedef():
    try:
        d = subprocess.run(["xdg-user-dir", "PICTURES"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        d = ""
    return os.path.join(d if d and d != os.path.expanduser("~") else os.path.expanduser("~/Pictures"), "iPhone")


def ayar_oku():
    a = dict(hedef=varsayilan_hedef(), duzenlenmis=True, canli=False, jpg=False)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            a.update(json.load(f))
    except (OSError, ValueError):
        pass
    return a


def ayar_yaz(a):
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(a, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


class Motor:
    """foto_motoru.py süreci; olaylar kuyruğa düşer."""

    def __init__(self, cmd):
        self.events = queue.Queue()
        self.err_tail = []
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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

    def dur(self):
        if self.proc.poll() is None:
            self.proc.terminate()  # motor .part dosyasını siler, telefonu ayırır


C_SEC, C_AD, C_SAYI, C_VIDEO, C_BOYUT, C_EKSIK, C_ANAHTAR, C_KALIN = range(8)


class FotoPaneli(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10, border_width=14)
        self.motor_cmd = [sys.executable, "-I", MOTOR]
        self.kaynak_args = None  # test: ["--kaynak", klasör]; yoksa ["--udid", seçili cihaz]
        self.cihaz_lister = None  # test: lambda: [cihaz sözlüğü, …]
        self.inhibitor = None  # test: (başlat, bitir)
        self.ayar = ayar_oku()
        self.cihaz, self.kut, self.motor, self.mod = None, None, None, None
        self._inhibit_cookie, self._poll_busy, self._t0 = None, False, 0
        self._build()
        self.refresh()
        GLib.timeout_add(150, self._pump)

    # ── kurulum ──
    def _build(self):
        hb = Gtk.Box(spacing=10)
        self.img = Gtk.Image.new_from_icon_name("phone", Gtk.IconSize.DIALOG)
        hb.pack_start(self.img, False, False, 0)
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lbl_cihaz = label("", markup=True)
        self.lbl_cihaz_alt = label("", dim=True)
        vb.pack_start(self.lbl_cihaz, False, False, 0)
        vb.pack_start(self.lbl_cihaz_alt, False, False, 0)
        hb.pack_start(vb, True, True, 0)
        self.btn_esles = Gtk.Button(label="Eşleştir")
        self.btn_esles.connect("clicked", lambda *_: self.eslestir())
        hb.pack_start(self.btn_esles, False, False, 0)
        self.btn_oku = Gtk.Button(label="Albümleri oku")
        self.btn_oku.get_style_context().add_class("suggested-action")
        self.btn_oku.connect("clicked", lambda *_: self.oku())
        hb.pack_start(self.btn_oku, False, False, 0)
        self.pack_start(hb, False, False, 0)

        self.pack_start(label(
            "Telefonun kilitlenmesi ya da kablonun oynaması aktarımı bozmaz: bağlantı koparsa uygulama "
            "bekler, telefon yeniden görününce (gerekirse kilidi açın) kaldığı yerden sürer. Aktarım bitene "
            "kadar bu bilgisayarın ekranı kapanmaz ve uykuya geçmez. En sorunsuzu: telefon şarjda ve kilidi "
            "açık kalsın (Ayarlar → Ekran ve Parlaklık → Otomatik Kilit → Hiçbir Zaman; bitince geri alın).",
            dim=True), False, False, 0)

        self.model = Gtk.ListStore(bool, str, int, int, str, str, str, int)
        self.tv = Gtk.TreeView(model=self.model)
        r = Gtk.CellRendererToggle()
        r.connect("toggled", self._toggled)
        self.tv.append_column(Gtk.TreeViewColumn("", r, active=C_SEC))
        for title, col in (("Albüm", C_AD), ("Fotoğraf + video", C_SAYI), ("Video", C_VIDEO), ("Boyut", C_BOYUT),
                           ("Telefonda yok (iCloud)", C_EKSIK)):
            rt = Gtk.CellRendererText()
            if col == C_AD:
                rt.set_property("ellipsize", Pango.EllipsizeMode.END)
            c = Gtk.TreeViewColumn(title, rt, text=col, weight=C_KALIN)
            c.set_resizable(True)
            if col == C_AD:
                c.set_expand(True)
            self.tv.append_column(c)
        sw = Gtk.ScrolledWindow()
        sw.set_size_request(-1, 220)
        sw.add(self.tv)
        self.pack_start(sw, True, True, 0)
        hb = Gtk.Box(spacing=8)
        for t, v in (("Hepsini seç", True), ("Hiçbirini seçme", False)):
            b = Gtk.Button(label=t)
            b.connect("clicked", lambda _b, v=v: self._hepsi(v))
            hb.pack_start(b, False, False, 0)
        self.btns_secim = hb
        self.lbl_secim = label("", dim=True)
        hb.pack_start(self.lbl_secim, True, True, 0)
        self.pack_start(hb, False, False, 0)

        g = Gtk.Grid(column_spacing=10, row_spacing=6)
        g.attach(label("Nereye:", wrap=False), 0, 0, 1, 1)
        hb2 = Gtk.Box(spacing=6, hexpand=True)
        self.lbl_hedef = label("", wrap=False)
        self.lbl_hedef.set_ellipsize(Pango.EllipsizeMode.START)
        hb2.pack_start(self.lbl_hedef, True, True, 0)
        self.fc = Gtk.Button(label="Değiştir…")
        self.fc.connect("clicked", lambda *_: self._hedef_sec())
        hb2.pack_start(self.fc, False, False, 0)
        g.attach(hb2, 1, 0, 1, 1)
        self.chk = {}
        for i, (k, t) in enumerate((("duzenlenmis", "Düzenlenmiş fotoğrafların son halini de al (asıl hali de alınır)"),
                                    ("canli", "Canlı fotoğrafların kısa videosunu da al (.mov)"),
                                    ("jpg", "HEIC fotoğrafları JPG'ye çevir (her programda açılsın; çekim bilgisi korunur)"))):
            c = Gtk.CheckButton(label=t)
            c.set_active(self.ayar.get(k, False))
            c.connect("toggled", lambda *_: self._ayar_degisti())
            g.attach(c, 0, 1 + i, 2, 1)
            self.chk[k] = c
        self.pack_start(g, False, False, 0)

        self.bar = Gtk.ProgressBar(show_text=True)
        self.pack_start(self.bar, False, False, 0)
        self.lbl_durum = label("")
        self.lbl_durum.set_selectable(True)
        self.pack_start(self.lbl_durum, False, False, 0)
        hb = Gtk.Box(spacing=8)
        self.btn_ac = Gtk.Button(label="Klasörü aç")
        self.btn_ac.connect("clicked", lambda *_: self._klasoru_ac())
        hb.pack_start(self.btn_ac, False, False, 0)
        self.btn_dur = Gtk.Button(label="Durdur")
        self.btn_dur.get_style_context().add_class("destructive-action")
        self.btn_dur.connect("clicked", lambda *_: self.durdur())
        hb.pack_end(self.btn_dur, False, False, 0)
        self.btn_aktar = Gtk.Button(label="Aktar")
        self.btn_aktar.get_style_context().add_class("suggested-action")
        self.btn_aktar.connect("clicked", lambda *_: self.aktar())
        hb.pack_end(self.btn_aktar, False, False, 0)
        self.pack_start(hb, False, False, 0)
        for w in (self.btn_esles, self.btn_dur, self.btn_ac):
            w.set_no_show_all(True)
        self._guncelle()

    # ── ayarlar ──
    def hedef(self):
        return self.ayar["hedef"]

    def _hedef_sec(self):
        d = Gtk.FileChooserDialog(title="Fotoğraflar nereye alınsın?", transient_for=self.get_toplevel(),
                                  action=Gtk.FileChooserAction.SELECT_FOLDER)
        d.add_buttons("Vazgeç", Gtk.ResponseType.CANCEL, "Seç", Gtk.ResponseType.OK)
        h = self.hedef()
        d.set_current_folder(h if os.path.isdir(h) else os.path.dirname(h) if os.path.isdir(os.path.dirname(h))
                             else os.path.expanduser("~"))
        if d.run() == Gtk.ResponseType.OK and d.get_filename():
            self.ayar["hedef"] = d.get_filename()
            self._ayar_degisti()
        d.destroy()

    def _ayar_degisti(self):
        self.ayar.update({k: c.get_active() for k, c in self.chk.items()})
        ayar_yaz(self.ayar)
        self._guncelle()

    # ── cihaz ──
    def refresh(self):
        """Araçlar penceresi görünür sekmede birkaç saniyede bir çağırır; tek başına da 3 sn'de bir."""
        if self.motor or self._poll_busy:
            return
        self._poll_busy = True

        def run():
            if self.cihaz_lister:
                liste = self.cihaz_lister()
            else:
                try:
                    out = subprocess.run(self.motor_cmd + ["cihazlar"], capture_output=True, text=True,
                                         timeout=30).stdout
                    liste = json.loads(out.splitlines()[-1])["liste"] if out.strip() else []
                except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                    liste = []
            GLib.idle_add(self._cihazlar, liste)
        threading.Thread(target=run, daemon=True).start()

    def _cihazlar(self, liste):
        self._poll_busy = False
        eski = self.cihaz
        self.cihaz = liste[0] if liste else None
        if eski and (not self.cihaz or self.cihaz["udid"] != eski["udid"]) and not self.kaynak_args:
            self.kut = None  # başka telefon takıldı / çıkarıldı
            self.model.clear()
        self._guncelle()
        return False

    def eslestir(self):
        if not self.cihaz:
            return
        self.lbl_durum.set_text("Telefonda 'Bu Bilgisayara Güvenilsin mi?' sorusu çıkacak: 'Güven'e dokunup "
                                "parolanızı girin…")
        udid = self.cihaz["udid"]

        def run():
            try:
                out = subprocess.run(self.motor_cmd + ["eslestir", "--udid", udid], capture_output=True, text=True,
                                     timeout=90).stdout
                d = json.loads(out.splitlines()[-1])
            except (OSError, subprocess.SubprocessError, ValueError, IndexError):
                d = dict(ok=False, mesaj="Eşleştirme yapılamadı.")
            GLib.idle_add(self._eslesti, d)
        threading.Thread(target=run, daemon=True).start()

    def _eslesti(self, d):
        self.lbl_durum.set_text(d.get("mesaj", ""))
        self.refresh()
        return False

    # ── albümler ──
    def oku(self):
        if self.motor:
            return
        self.model.clear()
        self.kut = None
        self._baslat("kutuphane", [])

    def _doldur(self, kut):
        self.kut = kut
        self.model.clear()
        b = kut["boyutlar"]
        for a in kut["albumler"]:
            self.model.append([True, a["yol"].replace("/", " › "), a["sayi"], a["video"], insan(a["boyut"]),
                               str(a["eksik"]) if a["eksik"] else "", "a:%d" % a["id"], Pango.Weight.NORMAL])
        s = kut["albumsuz"]
        self.model.append([True, "Albümde olmayanlar (ay ay klasörlere)", s["sayi"], s["video"], insan(s["boyut"]),
                           str(s["eksik"]) if s["eksik"] else "", "albumsuz", Pango.Weight.BOLD])
        t = kut["tumu"]
        self.model.append([False, "Tüm fotoğraflar ve videolar (ay ay; albümlerdekiler yer kaplamaz)", t["sayi"],
                           t["video"], insan(t["boyut"]), str(t["eksik"]) if t["eksik"] else "", "tumu",
                           Pango.Weight.BOLD])
        self._b = {int(k): v for k, v in b.items()}
        notlar = []
        if not kut["albumlu"]:
            notlar.append("Albümler okunamadı (%s): fotoğraflar albümsüz, ay ay alınabilir." % kut["neden"])
        if kut["paylasilan"]:
            notlar.append("%d paylaşılan albüm alınmıyor (içerikleri iCloud'da)." % kut["paylasilan"])
        if kut["gizli"]:
            notlar.append("'Gizli' albümdeki %d öğe alınmıyor." % kut["gizli"])
        if t["eksik"]:
            notlar.append("%d öğe yalnız iCloud'da (telefonda küçük kopyası var). Almak için iPhone'da Ayarlar → "
                          "[adınız] → iCloud → Fotoğraflar → 'İndir ve Orijinalleri Sakla'." % t["eksik"])
        self.lbl_durum.set_text("%d albüm, %d fotoğraf ve video. %s" % (len(kut["albumler"]), t["sayi"],
                                                                        " ".join(notlar)))
        self._guncelle()

    def _toggled(self, r, path):
        it = self.model.get_iter(path)
        self.model[it][C_SEC] = not self.model[it][C_SEC]
        self._guncelle()

    def _hepsi(self, v):
        for row in self.model:
            if row[C_ANAHTAR] != "tumu":
                row[C_SEC] = v
        self._guncelle()

    def secim(self):
        albumler, albumsuz, tumu = [], False, False
        for row in self.model:
            if not row[C_SEC]:
                continue
            k = row[C_ANAHTAR]
            if k.startswith("a:"):
                albumler.append(int(k[2:]))
            elif k == "albumsuz":
                albumsuz = True
            elif k == "tumu":
                tumu = True
        return albumler, albumsuz, tumu

    def _secim_boyutu(self):
        """Seçimin gerçek boyutu: aynı fotoğraf birden çok albümde ise bir kez."""
        if not self.kut:
            return 0, 0
        albumler, albumsuz, tumu = self.secim()
        if tumu:
            ids = set(self._b)
        else:
            ids = {i for a in self.kut["albumler"] if a["id"] in albumler for i in a["ids"]}
            if albumsuz:
                ids |= set(self.kut["albumsuz"]["ids"])
        ids = {i for i in ids if self._b.get(i) is not None}
        return len(ids), sum(self._b[i] for i in ids)

    def _guncelle(self):
        calisiyor = self.motor is not None
        c = self.cihaz
        if self.kaynak_args:
            self.lbl_cihaz.set_markup("<b>Test kaynağı</b>")
            self.lbl_cihaz_alt.set_text(self.kaynak_args[-1])
        elif eksik_araclar():
            self.lbl_cihaz.set_markup("<b>Gereken programlar kurulu değil</b>")
            self.lbl_cihaz_alt.set_text("Terminalde: sudo apt install %s" % " ".join(eksik_araclar(True)))
        elif not c:
            self.lbl_cihaz.set_markup("<b>iPhone bağlı değil</b>")
            self.lbl_cihaz_alt.set_text("iPhone'u kabloyla takın ve kilidini açın. İlk kez takıyorsanız "
                                        "telefonda 'Bu Bilgisayara Güven'e dokunun.")
        elif not c["eslesmis"]:
            self.lbl_cihaz.set_markup("<b>iPhone bu bilgisayara güvenmiyor</b>")
            self.lbl_cihaz_alt.set_text(c.get("mesaj") or "Kilidi açıp 'Eşleştir'e basın.")
        else:
            self.lbl_cihaz.set_markup("<b>%s</b>" % esc(c["ad"]))
            self.lbl_cihaz_alt.set_text(" · ".join(x for x in ("iOS " + c["surum"] if c["surum"] else "",
                                                               c["model"]) if x) or "bağlı")
        hazir = bool(self.kaynak_args) or bool(c and c["eslesmis"] and not eksik_araclar())
        self.btn_esles.set_visible(bool(c and not c["eslesmis"] and not self.kaynak_args))
        self.btn_esles.set_sensitive(not calisiyor)
        self.btn_oku.set_sensitive(hazir and not calisiyor)
        self.btn_oku.set_label("Yeniden oku" if self.kut else "Albümleri oku")
        n, b = self._secim_boyutu()
        jpg_eksik = self.chk["jpg"].get_active() and bool(eksik_araclar(True))
        if jpg_eksik:
            self.lbl_secim.set_text("JPG'ye çevirmek için: sudo apt install libheif-examples")
        else:
            self.lbl_secim.set_text("Seçilen: %d fotoğraf ve video, %s" % (n, insan(b)) if self.kut else "")
        self.btn_aktar.set_sensitive(hazir and not calisiyor and n > 0 and bool(self.hedef()) and not jpg_eksik)
        self.btn_dur.set_sensitive(calisiyor)
        self.btn_dur.set_visible(calisiyor)
        self.tv.set_sensitive(not calisiyor)
        self.btns_secim.set_sensitive(not calisiyor)
        self.fc.set_sensitive(not calisiyor)
        for ch in self.chk.values():
            ch.set_sensitive(not calisiyor)
        self.btn_ac.set_visible(os.path.isdir(self.hedef() or ""))
        self.lbl_hedef.set_text(self.hedef())

    # ── aktarım ──
    def aktar(self):
        albumler, albumsuz, tumu = self.secim()
        args = ["--hedef", self.hedef()]
        if albumler:
            args += ["--album"] + [str(a) for a in albumler]
        args += ["--" + k for k, on in (("albumsuz", albumsuz), ("tumu", tumu)) if on]
        args += ["--" + k for k, c in self.chk.items() if c.get_active()]
        self._baslat("aktar", args)

    def _baslat(self, komut, args):
        kaynak = self.kaynak_args or ["--udid", self.cihaz["udid"]]
        self.mod = komut
        self.motor = Motor(self.motor_cmd + [komut] + kaynak + args)
        self._t0, self._hiz = time.time(), []
        self.bar.set_fraction(0)
        self.bar.set_text("")
        self.lbl_durum.set_text("Telefona bağlanılıyor…")
        if komut == "aktar":
            self._uyku_engelle(True)
        self._guncelle()

    def durdur(self):
        if self.motor:
            self.lbl_durum.set_text("Durduruluyor…")
            self.motor.dur()

    def _uyku_engelle(self, ac):
        """Aktarım sürerken ekran kapanmasın, bilgisayar uykuya geçmesin (GNOME oturum yöneticisi)."""
        if self.inhibitor:
            self.inhibitor[0 if ac else 1]()
            return
        win = self.get_toplevel()
        app = win.get_application() if isinstance(win, Gtk.ApplicationWindow) else None
        if not app:
            return
        if ac and not self._inhibit_cookie:
            self._inhibit_cookie = app.inhibit(win, Gtk.ApplicationInhibitFlags.SUSPEND |
                                               Gtk.ApplicationInhibitFlags.IDLE,
                                               "iPhone'dan fotoğraf aktarılıyor") or None
        elif not ac and self._inhibit_cookie:
            app.uninhibit(self._inhibit_cookie)
            self._inhibit_cookie = None

    def _pump(self):
        if self.motor:
            try:
                while True:
                    self._olay(self.motor.events.get_nowait())
                    if not self.motor:
                        break
            except queue.Empty:
                pass
        return True

    def _olay(self, e):
        t = e["ev"]
        if t == "bagli":
            self.lbl_durum.set_text("Telefona bağlandı, albümler okunuyor…")
        elif t == "okunuyor":
            self.bar.set_fraction(e["n"] / max(1, e["toplam"]))
            self.bar.set_text("Fotoğraflar listeleniyor: %d / %d" % (e["n"], e["toplam"]))
        elif t == "kutuphane":
            self.bar.set_fraction(0)
            self.bar.set_text("")
            self._doldur(e)
        elif t == "plan":
            self._plan = e
            self.lbl_durum.set_text("%d dosya, %s aktarılacak." % (e["dosya"], insan(e["bayt"])))
        elif t == "ilerleme":
            fr = e["bayt"] / e["toplam_bayt"] if e["toplam_bayt"] else e["n"] / max(1, e["toplam"])
            self.bar.set_fraction(min(1, fr))
            now = time.time()
            self._hiz = [(x, y) for x, y in self._hiz if now - x < 20] + [(now, e["bayt"])]
            kalan = ""
            if len(self._hiz) > 2 and self._hiz[-1][1] > self._hiz[0][1]:
                hiz = (self._hiz[-1][1] - self._hiz[0][1]) / (self._hiz[-1][0] - self._hiz[0][0])
                kalan = " · %s/sn · kalan ~%s" % (insan(hiz), sure((e["toplam_bayt"] - e["bayt"]) / hiz))
            self.bar.set_text("%d / %d dosya · %s / %s%s" % (e["n"], e["toplam"], insan(e["bayt"]),
                                                             insan(e["toplam_bayt"]), kalan))
            self.lbl_durum.set_text(e["dosya"])
        elif t == "bekliyor":
            self.lbl_durum.set_markup('<span foreground="#b26b00"><b>Telefonla bağlantı koptu</b></span> — '
                                      'kabloyu kontrol edin, telefonun kilidini açın; bağlanınca kendiliğinden '
                                      'sürecek.\n<small>%s</small>' % esc(e.get("neden", "")))
        elif t == "baglandi":
            self.lbl_durum.set_text("Yeniden bağlandı, sürüyor…")
        elif t == "bitti":
            self.bar.set_fraction(1)
            self.bar.set_text("Bitti · %s" % sure(time.time() - self._t0))
            p = ["%d dosya alındı" % e["kopyalanan"]]
            if e["vardi"]:
                p.append("%d dosya önceden alınmıştı" % e["vardi"])
            if e["baglanan"]:
                p.append("%d fotoğraf başka bir albümde de olduğu için ek yer kaplamadı" % e["baglanan"])
            if e["kopma"]:
                p.append("bağlantı %d kez koptu ve sürdü" % e["kopma"])
            if e["eksik"]:
                p.append("%d öğe yalnız iCloud'da olduğu için alınamadı" % e["eksik"])
            msg = "Bitti: " + ", ".join(p) + "."
            if e["hata"]:
                msg += "\nOkunamayan %d dosya: %s" % (e["hata"], "; ".join(e["hatalar"][:5]))
            self.lbl_durum.set_text(msg)
        elif t == "durdu":
            self.lbl_durum.set_text("Durduruldu. Yeniden 'Aktar'a basınca alınmış dosyalar atlanır, kaldığı yerden "
                                    "sürer.")
        elif t == "hata":
            self.lbl_durum.set_markup('<span foreground="#d33c3c"><b>Hata:</b></span> %s' % esc(e["mesaj"]))
        elif t == "exit":
            if e["code"] not in (0, 1) and self.motor.err_tail:
                self.lbl_durum.set_text("Motor beklenmedik biçimde durdu: %s" % self.motor.err_tail[-1])
            if self.mod == "aktar":
                self._uyku_engelle(False)
            self.motor, self.mod = None, None
            self._guncelle()
            self.refresh()

    def _klasoru_ac(self):
        try:
            Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(self.hedef()).get_uri(), None)
        except GLib.Error as e:
            self.lbl_durum.set_text("Açılamadı: %s" % e.message)

    # ── kapanış ──
    def busy(self):
        return self.motor is not None

    def confirm_close(self):
        if not self.busy():
            return True
        d = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True, message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.YES_NO, text="Aktarım sürüyor. Durdurulsun mu?")
        d.format_secondary_text("Alınan dosyalar kalır; yeniden başlatınca kaldığı yerden sürer.")
        ok = d.run() == Gtk.ResponseType.YES
        d.destroy()
        return ok

    def shutdown(self):
        if self.motor:
            self.motor.dur()
            try:
                self.motor.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.motor.proc.kill()
        self._uyku_engelle(False)


def set_app_icon(win):
    if Gtk.IconTheme.get_default().has_icon(APP_ID):
        win.set_icon_name(APP_ID)
    else:
        try:
            win.set_icon_from_file(os.path.join(HERE, "simge.svg"))
        except GLib.Error:
            pass


class FotoPenceresi(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="iPhone Fotoğrafları")
        self.set_default_size(820, 760)
        set_app_icon(self)
        self.panel = FotoPaneli()
        self.add(self.panel)
        GLib.timeout_add_seconds(3, lambda: (self.panel.refresh(), True)[1])
        self.connect("delete-event", self._kapat)

    def _kapat(self, *_):
        if not self.panel.confirm_close():
            return True
        self.panel.shutdown()
        return False


def main():
    GLib.set_prgname(APP_ID)
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def activate(a):
        win = a.get_active_window() or FotoPenceresi(a)
        win.show_all()
        win.present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
