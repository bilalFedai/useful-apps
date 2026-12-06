#!/usr/bin/env python3
"""Arayüzde parçalı video birleştirme, örnek videoyla onarımı ve kare kurtarmayı dener (OffscreenWindow; pencereler ekranda
açılmaz, dosya seçiciler test içinde değiştirilir).
Kullanım: gui_onar_test.py <uygulama klasörü> <mk_parcali_video.py görüntüsü> <örnek video> <çıktı klasörü>"""
import os
import sys
import time

APP, IMG, REF, OUT = sys.argv[1:5]
sys.path.insert(0, APP)
import dosya_kurtarma as dk  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

os.makedirs(OUT, exist_ok=True)
dk.CONFIG_PATH = os.path.join(os.path.abspath(OUT), "ayar.json")
dk.session_dirs = lambda cfg: [os.path.abspath(OUT)]
win = Gtk.OffscreenWindow()
win.set_default_size(1180, 740)
panel = dk.KurtarmaPaneli()
win.add(panel)
win.show_all()
panel.btn_stop.hide()
panel.lbl_warn.hide()
log, done = [], []
panel._ask_save_path = lambda *a, **k: None
panel._ask_scan_options = lambda it: dict(types=None, min_image_px=0, quick=True, deep=True)
panel._error = lambda t: log.append("HATA: " + t)
orig_done = panel._repair_done


def fake_done(e):
    done.append(e)
    w = getattr(panel, "repair_dlg", None)
    if w:
        GLib.source_remove(w.timer)
        w.destroy()
        panel.repair_dlg = None


panel._repair_done = fake_done
sdone = []


def fake_sdone(e):
    sdone.append(e)
    w = getattr(panel, "salvage_dlg", None)
    if w:
        w.destroy()
        panel.salvage_dlg = None


panel._salvage_done = fake_sdone


class FakeChooser:
    def __init__(self, **kw):
        pass

    def add_buttons(self, *a):
        pass

    def add_filter(self, f):
        pass

    def run(self):
        return Gtk.ResponseType.OK

    def get_filename(self):
        return REF

    def destroy(self):
        pass


class FakeDest(FakeChooser):
    def __init__(self, *a):
        self.ok = Gtk.Button()

    def target(self):
        return os.path.join(os.path.abspath(OUT), "onarilan")


def wait(cond, t):
    end = time.time() + t
    while time.time() < end:
        while Gtk.events_pending():
            Gtk.main_iteration()
        if cond():
            return True
        time.sleep(0.05)
    return False


def shot(name):
    while Gtk.events_pending():
        Gtk.main_iteration()
    win.get_pixbuf().savev(os.path.join(OUT, name), "png", [], [])


def step():
    it = dk.SourceItem("image", "Test görüntüsü", IMG, IMG, "media-optical")
    row = panel._src_row(it)
    panel.src_list.add(row)
    row.show_all()
    panel.src_list.select_row(row)
    panel.start_scan()
    ok = wait(lambda: not panel.scanning and panel.files, 120)
    names = sorted((f["name"], f["status"]) for f in panel.files.values())
    log.append("tarama: %s · %s · uyarılar %s" % (bool(ok), names, panel.warnings))
    broken = next(fid for fid, f in panel.files.items() if f["status"] == dk.motor.ST_PARTIAL
                  and "birleştirildi" not in f["name"])
    for i, r in enumerate(panel.store):
        if r[dk.C_ID] == broken:
            panel.view.get_selection().select_path(Gtk.TreePath(i))
    wait(lambda: panel.files[broken].get("chk"), 20)
    log.append("bozuk video: %s · durum %s · %s · onar düğmesi görünür: %s · kare düğmesi görünür: %s" % (
        panel.files[broken]["name"], panel.files[broken]["status"], panel.files[broken].get("chk"),
        panel.btn_repair.get_visible(), panel.btn_salvage.get_visible()))
    shot("onar-1-bozuk.png")
    dk.Gtk.FileChooserDialog = FakeChooser
    dk.DestDialog = FakeDest
    panel.repair_current()
    ok = wait(lambda: done, 120)
    e = done[0] if done else {}
    log.append("onarım: %s · %s" % (bool(ok), {k: e.get(k) for k in ("path", "nals", "skipped", "status",
                                                                       "chk", "note", "error")}))
    panel.salvage_current()
    ok = wait(lambda: sdone, 120)
    e = sdone[0] if sdone else {}
    jpgs = sorted(os.listdir(e["path"])) if e.get("path") else []
    log.append("kare kurtarma: %s · %s · klasörde %d jpg" % (bool(ok), {k: e.get(k) for k in (
        "saved", "partial", "keys", "codec", "params", "error")}, len(jpgs)))
    good = next((fid for fid, f in panel.files.items() if "birleştirildi" in f["name"]), None)
    if good:
        for i, r in enumerate(panel.store):
            if r[dk.C_ID] == good:
                panel.view.get_selection().select_path(Gtk.TreePath(i))
        wait(lambda: good in panel.video_frames, 30)
        log.append("birleştirilen: %s · onar düğmesi görünür: %s" % (panel.files[good]["name"],
                                                                     panel.btn_repair.get_visible()))
        shot("onar-2-birlesen.png")
    panel.shutdown()
    print("\n".join(log))
    Gtk.main_quit()
    return False


GLib.idle_add(step)
Gtk.main()
