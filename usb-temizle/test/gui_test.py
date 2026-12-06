#!/usr/bin/env python3
"""Arayüz testi (OffscreenWindow; ekran görüntüsü yalnızca uygulamanın kendi penceresinden).
1) Aygıt süzgeci: sahte udisks verisiyle (USB olmayan disk listelenmemeli, sistemce kullanılan
   USB ve ortamsız kart okuyucu seçilememeli).
2) Uçtan uca: sahte bir USB görüntüsü (.img) silinir, doğrulanır, biçimlendirilir; sonra Dosya
   Kurtarma'nın derin taraması görüntüde hiçbir dosya bulmamalı.
Gerçek aygıt listesi okunmaz, gerçek aygıta yazılmaz: aygıt listesi, bağlantı kesme ve
biçimlendirme sahteyle değiştirilir (biçimlendirme görüntü dosyasına mkfs ile).
Kullanım: gui_test.py <sahte USB görüntüsü (.img)> <çıktı klasörü> [dosya-kurtarma motoru]"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import usb_temizle as ut  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

IMG, OUT = sys.argv[1:3]
RECOVER = sys.argv[3] if len(sys.argv) > 3 else None
os.makedirs(OUT, exist_ok=True)
log, err = [], [0]


def check(name, ok, info=""):
    err[0] += not ok
    log.append("%-6s %s %s" % ("TAMAM" if ok else "YANLIŞ", name, info))


# ── 1) süzgeç ──
def V(sig, v):
    return GLib.Variant(sig, v)


def ay(s):
    return V("ay", list(s.encode()) + [0])


def drive(bus, vendor, model, serial, removable=True):
    return {"org.freedesktop.UDisks2.Drive": {"ConnectionBus": V("s", bus), "Vendor": V("s", vendor),
                                               "Model": V("s", model), "Serial": V("s", serial),
                                               "Removable": V("b", removable)}}


def block(dev, drv, size, label="", fstype="", table=None, mounts=None):
    o = {"org.freedesktop.UDisks2.Block": {"Device": ay(dev), "Drive": V("o", drv), "Size": V("t", size),
                                            "IdLabel": V("s", label), "IdType": V("s", fstype)}}
    if table:
        o["org.freedesktop.UDisks2.Partition"] = {"Table": V("o", table)}
    if mounts is not None:
        o["org.freedesktop.UDisks2.Filesystem"] = {"MountPoints": V("aay", [list(m.encode()) + [0] for m in mounts])}
    return o


D, B = "/org/freedesktop/UDisks2/drives/", "/org/freedesktop/UDisks2/block_devices/"
objs = {
    D + "usb1": drive("usb", "SanDisk", "Cruzer Blade", "4C5300011"),
    B + "sdc": block("/dev/sdc", D + "usb1", 32_000_000_000),
    B + "sdc1": block("/dev/sdc1", D + "usb1", 31_999_000_000, "KINGSTON", "vfat", B + "sdc",
                      ["/media/kullanici/KINGSTON"]),
    D + "ic": drive("", "Samsung", "SSD 980", "S1", removable=False),
    B + "nvme0n1": block("/dev/nvme0n1", D + "ic", 1_000_000_000_000),
    D + "usbsys": drive("usb", "WD", "Elements", "WX1"),
    B + "sdd": block("/dev/sdd", D + "usbsys", 2_000_000_000_000),
    B + "sdd1": block("/dev/sdd1", D + "usbsys", 1_999_000_000_000, "", "ext4", B + "sdd", ["/home"]),
    D + "kart": drive("usb", "Generic", "SD Reader", "K1"),
    B + "sde": block("/dev/sde", D + "kart", 0),
}


class FakeBus:
    def call_sync(self, *a, **k):
        return GLib.Variant("(a{oa{sa{sv}}})", (objs,))


got = {d["dev"]: d for d in ut.usb_drives(FakeBus())}
check("USB olmayan disk listelenmez", "/dev/nvme0n1" not in got, str(sorted(got)))
check("USB bellek seçilebilir", "/dev/sdc" in got and got["/dev/sdc"]["blocked"] is None
      and got["/dev/sdc"]["name"] == "SanDisk Cruzer Blade" and got["/dev/sdc"]["parts"][0]["label"] == "KINGSTON")
check("sistemce kullanılan USB seçilemez", bool(got.get("/dev/sdd", {}).get("blocked")),
      got.get("/dev/sdd", {}).get("blocked") or "")
check("ortamsız kart okuyucu seçilemez", bool(got.get("/dev/sde", {}).get("blocked")),
      got.get("/dev/sde", {}).get("blocked") or "")

# ── 2) uçtan uca ──
size = os.path.getsize(IMG)
fake = dict(drive="", block="", dev=os.path.abspath(IMG), size=size, name="Sahte USB", serial="",
            parts=[dict(block="", dev=IMG + "1", label="TEST", fstype="vfat", size=size, mounts=[], fs=True,
                        cleartext=None, cmounts=[])], mounts=[], blocked=None, removable=True)
blocked = dict(fake, dev="/dev/sdz", name="Sistem USB'si", blocked="Sistem tarafından kullanılıyor (/home); silinemez.")
formatted = []


def fake_format(d, fmt, label):
    cmd = {"exfat": ["mkfs.exfat", "-L", label], "vfat": ["mkfs.vfat", "-n", label],
           "ext4": ["mkfs.ext4", "-q", "-F", "-L", label], "ntfs": ["mkfs.ntfs", "-q", "-F", "-f", "-L", label]}
    subprocess.run(cmd[fmt[1]] + [d["dev"]], check=True, capture_output=True)
    formatted.append((fmt[0], label))


class AutoOK:
    def __init__(self, parent, d, fmt, lab, passes, verify):
        log.append("onay penceresi: %s · %s · %s · %s · doğrula %s" % (d["name"], fmt[0], lab, passes, verify))

    def run(self):
        return Gtk.ResponseType.OK

    def destroy(self):
        pass


win = Gtk.OffscreenWindow()
win.set_size_request(720, 760)
panel = ut.TemizlePaneli()
panel.lister = lambda: [fake, blocked]
panel.motor_cmd = [sys.executable, "-I", ut.MOTOR, "--test"]
panel.releaser = lambda d: None
panel.formatter = fake_format
win.add(panel)
win.show_all()


def pump(t=0.3):
    end = time.time() + t
    while time.time() < end:
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.02)


def shot(name):
    pump(0.6)
    win.get_pixbuf().savev(os.path.join(OUT, name), "png", [], [])


def step():
    panel._key = None
    panel.refresh()
    rows = panel.listbox.get_children()
    check("liste", len(rows) == 2 and rows[0].get_sensitive() and not rows[1].get_sensitive(),
          "%d satır" % len(rows))
    check("tek seçilebilir aygıt kendiliğinden seçili", panel.selected is fake and panel.btn_go.get_sensitive())
    panel.cb_fmt.set_active(1)  # FAT32: Türkçe harf olmamalı
    panel.e_label.set_text("ÇANTA")
    check("FAT32 adında Türkçe harf engellenir", not panel.btn_go.get_sensitive(), panel.lbl_info.get_text())
    panel.cb_fmt.set_active(0)
    panel.e_label.set_text("TEMİZ")
    panel.r_rand.set_active(True)
    check("exFAT adı kabul", panel.btn_go.get_sensitive())
    shot("1-liste.png")
    ut.ConfirmDialog = AutoOK
    t = time.time()
    panel.start()
    end = time.time() + 120
    while panel.busy() and time.time() < end:
        pump(0.1)
    res = panel.j_result.get_text()
    check("silme + doğrulama + biçim", "Bitti" in res and formatted == [("exFAT", "TEMİZ")],
          "%.1f sn · %s" % (time.time() - t, res.replace("\n", " ")))
    shot("2-bitti.png")
    blk = [subprocess.run(["blkid", "-p", "-s", k, "-o", "value", IMG], capture_output=True, text=True).stdout.strip()
           for k in ("TYPE", "LABEL")]
    check("görüntü exFAT", blk == ["exfat", "TEMİZ"], str(blk))
    if RECOVER:
        r = subprocess.run([sys.executable, "-I", RECOVER, "--test", "--deep-only", IMG, os.path.join(OUT, "kurtar")],
                           capture_output=True, text=True)
        done = [ln for ln in r.stderr.splitlines() if ln.startswith("done")]
        check("Dosya Kurtarma hiçbir şey bulamaz", bool(done) and "'count': 0" in done[-1],
              done[-1] if done else r.stderr[-300:])
    panel.back()
    panel.shutdown()
    print("\n".join(log))
    print("hata: %d" % err[0])
    Gtk.main_quit()
    return False


GLib.idle_add(step)
Gtk.main()
