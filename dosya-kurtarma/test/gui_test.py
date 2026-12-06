#!/usr/bin/env python3
"""Arayüzü ekranda pencere açmadan (OffscreenWindow) dener ve ekran görüntüleri alır.
Kullanım: gui_test.py <uygulama klasörü> <görüntü> <çıktı klasörü>"""
import os
import sys
import time

APP, IMG, OUT = sys.argv[1:4]
sys.path.insert(0, APP)
import dosya_kurtarma as dk  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

os.makedirs(OUT, exist_ok=True)
win = Gtk.OffscreenWindow()
win.set_default_size(1180, 740)
dk.CONFIG_PATH = os.path.join(os.path.abspath(OUT), "ayar.json")
dk.session_dirs = lambda cfg: [os.path.abspath(OUT)]
if os.path.exists(dk.CONFIG_PATH):
    os.unlink(dk.CONFIG_PATH)
panel = dk.KurtarmaPaneli()
win.add(panel)
win.show_all()
panel.btn_stop.hide()
panel.lbl_warn.hide()
log = []
recovered = []
panel._recover_done = lambda e: (recovered.append(e), setattr(panel, "recovering", False))
panel._error = lambda t: log.append("HATA: " + t)
# oturum kaydı ve ayarlar test klasörüne (kullanıcının USB'sine / ~/.config'e yazılmasın)
asked = []
panel._ask_save_path = lambda *a, **k: asked.append(a[2])
# tarama öncesi penceresi: ekranda açılmasın, "hepsi" seçilmiş gibi
opts_asked = []
panel._ask_scan_options = lambda it: (opts_asked.append(it.kind),
                                      dict(types=None, min_image_px=0, quick=True, deep=True))[1]


def shot(name):
    while Gtk.events_pending():
        Gtk.main_iteration()
    pb = win.get_pixbuf()
    pb.savev(os.path.join(OUT, name), "png", [], [])
    log.append("görüntü: " + name)


def wait(cond, timeout=60):
    t = time.time()
    while not cond() and time.time() - t < timeout:
        Gtk.main_iteration_do(False)
        time.sleep(0.01)
    return cond()


def step():
    shot("1-kaynak.png")
    it = dk.SourceItem("image", "Test görüntüsü", IMG, IMG, "media-optical")
    row = panel._src_row(it)
    panel.src_list.add(row)
    row.show_all()
    panel.src_list.select_row(row)
    panel.start_scan()
    ok = wait(lambda: not panel.scanning and panel.files, 120)
    wait(lambda: panel.results_saved, 30)
    S = panel.session_path
    h = dk.motor.read_scan_header(S) if S and os.path.exists(S) else {}
    log.append("soru: %s · oturum kaydı: %s · %s, %s dosya" % (asked, os.path.relpath(S, OUT) if S else None,
                                                    dk.session_state(h) if h else "-", h.get("count")))
    log.append("tarama bitti: %s, %d dosya, durum: %s" % (bool(ok), len(panel.files), panel.lbl_status.get_text()))
    shot("2-sonuc.png")
    # klasöre git: DCIM/Kamera
    key = next((k for k in panel.side_iters if k.endswith("/DCIM/Kamera")), None)
    log.append("klasör düğümü: %s" % key)
    if key:
        panel._select_side(key)
    wait(lambda: False, 0.3)
    log.append("görünen satır: %d" % len(panel.store))
    # jpg satırını seç → otomatik önizleme
    for i, r in enumerate(panel.store):
        if r[dk.C_EXT] == "jpg":
            panel.view.get_selection().select_path(Gtk.TreePath(i))
            break
    ok = wait(lambda: panel.preview_paths, 20)
    wait(lambda: False, 0.5)
    log.append("önizleme: %s %s" % (ok, list(panel.preview_paths.values())))
    shot("3-onizleme.png")
    # mp4 → videonun tamamı kopyalanmadan kareler (sağ panelde şerit)
    vid = None
    for i, r in enumerate(panel.store):
        if r[dk.C_EXT] == "mp4":
            vid = r[dk.C_ID]
            panel.view.get_selection().select_path(Gtk.TreePath(i))
            break
    ok = wait(lambda: vid in panel.video_frames or vid in panel.thumb_failed, 60)
    wait(lambda: False, 0.5)
    vf = panel.video_frames.get(vid)
    log.append("video kareleri: %s · süre %s · %s kare · panelde %d küçük kare · geçici klasörde kalan %d" % (
        ok, vf and vf[0], vf and len(vf[1]), len(panel.pv_frames.get_children()),
        len([n for n in os.listdir(panel.tmpdir) if n.startswith("kare-")])))
    shot("4-video.png")
    # doğrulama: sağ panelde açılan dosya kendiliğinden denetlenir; "Görünenleri doğrula" hepsini
    ok = wait(lambda: panel.files[vid].get("chk"), 20)
    log.append("açılan video denetlendi: %s · %s · %s" % (bool(ok), panel.files[vid]["status"],
                                                         panel.files[vid].get("chk")))
    panel._select_side("all")
    wait(lambda: False, 0.3)
    panel.verify_visible()
    ok = wait(lambda: not panel.verifying, 60)
    sts = {}
    for f in panel.files.values():
        sts[f["status"]] = sts.get(f["status"], 0) + 1
    log.append("görünenleri doğrula: %s · %s · durumlar %s" % (bool(ok), panel.lbl_status.get_text(), sts))
    shot("4b-dogrulama.png")
    # tür süzgeci + iki dosya seç
    panel._select_side("cat:Video")
    wait(lambda: False, 0.3)
    panel.select_visible(True)
    log.append("seçili: %d, alt satır: %s" % (len(panel.selected), panel.lbl_sel.get_text()))
    shot("5-secim.png")
    dest = os.path.join(OUT, "kurtarilan")
    os.makedirs(dest, exist_ok=True)
    panel.recovering = True
    panel.engine.send(cmd="recover", ids=sorted(panel.selected), dest=dest, uid=os.getuid(), gid=os.getgid(),
                      flat=False, source=panel.source)
    ok = wait(lambda: recovered, 60)
    log.append("kurtarma: %s" % recovered)
    # kaydetme yeri penceresi (ekranda gösterilmeden)
    dk.DestDialog.show_all = lambda self: None
    d = dk.DestDialog(None, 10 * 1024 * 1024, 3, panel.source)
    log.append("hedef seçenekleri: %s" % [(rb.get_label(), p) for rb, p in d.choices])
    log.append("hedef: %s · Kurtar etkin: %s · uyarı: %r" % (d.target(), d.ok.get_sensitive(), d.warn.get_text()))
    d.destroy()

    # sıralama: Boyut sütun başlığı (büyükten küçüğe)
    panel._select_side("all")
    wait(lambda: False, 0.3)
    col = next(c for c, sid in panel.sort_columns if sid == dk.C_SIZE)
    col.clicked()
    sizes = [r[dk.C_SIZE] for r in panel.store]
    log.append("boyuta göre sıralı: %s (%d satır)" % (sizes == sorted(sizes, reverse=True), len(sizes)))

    # galeri: gerçek klasörler kutucuk, adsızlar düz; sonsuz kaydırma
    panel.rb_gal.set_active(True)
    wait(lambda: False, 0.5)
    g = panel.gal

    def thumbs_done():
        a, b = g.visible_range()
        ids = [it[1] if it[0] == "file" else it[4] for it in g.items[a:b] if it[0] in ("file", "dir")]
        ids = [f for f in ids if panel.rows[f][dk.C_EXT] in dk.IMAGE_EXTS]
        return all(f in panel.thumb_cache or f in panel.thumb_failed for f in ids)
    wait(thumbs_done, 30)
    wait(lambda: False, 0.4)
    log.append("galeri (tüm dosyalar): %s · klasörler %s · düz %d · küçük resim %d, açılamayan %d, geçici "
               "klasörde kalan %d" % (panel.gal_lbl.get_text(), [it[2] for it in g.items if it[0] == "dir"],
                                      sum(it[0] == "file" for it in g.items), len(panel.thumb_cache),
                                      len(panel.thumb_failed),
                                      len([n for n in os.listdir(panel.tmpdir) if n.startswith("kucuk-")])))
    shot("6-galeri.png")
    d = next((i for i, it in enumerate(g.items) if it[0] == "dir"), None)
    if d is not None:
        for _ in range(6):  # dosyası olan klasöre kadar in (DCIM › Kamera gibi)
            d = next((i for i, it in enumerate(g.items) if it[0] == "dir"), None)
            g.activate(d)
            wait(lambda: False, 0.4)
            wait(thumbs_done, 30)
            wait(lambda: False, 0.4)
            log.append("klasöre girildi: süzgeç %s · %s · öğeler %s" % (
                panel.filter_key, panel.gal_lbl.get_text(),
                [it[2] if it[0] != "file" else "dosya" for it in g.items][:6]))
            if any(it[0] == "file" for it in g.items):
                break
        fi = next(i for i, it in enumerate(g.items) if it[0] == "file")
        fid = g.items[fi][1]
        g.activate(fi)
        before = fid in panel.selected
        g.activate(fi, check=True)
        wait(lambda: False, 0.3)
        log.append("galeride tıklanan: %s → panel: %s · işaret %s→%s, listede: %s" % (
            panel.rows[fid][dk.C_NAME], panel.pv_name.get_text(), before, fid in panel.selected,
            panel.store[panel.iter_by_id[fid]][dk.C_CHECK]))
        shot("7-galeri-klasor.png")
        # videonun üzerinde fareyi gezdir: kareler değişir
        vi = next((i for i, it in enumerate(g.items) if it[0] == "file" and panel.rows[it[1]][dk.C_CAT] == "Video"),
                  None)
        if vi is None:
            g.activate(0)
            wait(lambda: False, 0.4)
            panel._select_side(next(k for k in panel.side_iters if k.endswith("/DCIM/Kamera")))
            wait(lambda: False, 0.4)
            vi = next((i for i, it in enumerate(g.items) if it[0] == "file"
                       and panel.rows[it[1]][dk.C_CAT] == "Video"), None)
        if vi is not None:
            vfid = g.items[vi][1]
            wait(lambda: vfid in panel.video_frames or vfid in panel.thumb_failed, 60)
            x, y = g.cell_rect(vi)
            tx = x + (g.cell_w - dk.THUMB_W) / 2
            seen = []
            for frac in (0.1, 0.5, 0.95):
                g._motion(None, type("E", (), {"x": tx + frac * dk.THUMB_W, "y": y + 50}))
                seen.append(g.hover)
            log.append("video kutucuğu üzerinde gezinme: %s" % seen)
            shot("7b-galeri-video.png")
            g._set_hover(None)
        g.activate(0)  # üst klasör
        wait(lambda: False, 0.4)
        log.append("üst klasöre çıkıldı: süzgeç %s" % panel.filter_key)
    panel.rb_list.set_active(True)

    # tarama kaydı: kaydet (dosya penceresi yerine doğrudan) ve kayıttan aç
    saved = []
    orig_saved = panel._saved
    panel._saved = lambda e: (saved.append(e), orig_saved(e))
    kayit = os.path.join(OUT, "test" + dk.SCAN_EXT)
    if os.path.exists(kayit):
        os.unlink(kayit)
    log.append("kaydetmeden önce kapatma sorulur mu: %s" % (not panel.results_saved))
    panel.saving = True
    panel.engine.send(cmd="save", path=kayit, source=panel.source, uid=os.getuid(), gid=os.getgid(),
                      meta={"title": "Test görüntüsü", "scan_took": 1.0, "warnings": []})
    wait(lambda: saved, 30)
    log.append("kaydedildi: %s · results_saved=%s" % (saved[-1] if saved else None, panel.results_saved))
    n_before = len(panel.files)
    it = dk.SourceItem("saved", "Kayıtlı tarama", "", None, "document-open")
    row = panel._src_row(it)
    panel.src_list.add(row)
    row.show_all()
    panel.src_list.select_row(row)
    h = dk.motor.read_scan_header(kayit)
    it.path, it.scan_source, it.header = kayit, h["source"], h
    panel.start_scan()
    wait(lambda: not panel.scanning and panel.files, 60)
    log.append("kayıttan açıldı: %d dosya (önce %d) · durum: %s" % (len(panel.files), n_before,
                                                                    panel.lbl_status.get_text()))
    shot("8-kayittan.png")
    log.append("kayıttan açılınca kapatma sorusuz: %s" % panel.confirm_close())
    log.append("tarama öncesi soruldu: %s" % opts_asked)

    # küçük görselleri gizle (kayıttan açılmış sonuçta da)
    panel._select_side("cat:Fotoğraf")
    wait(lambda: False, 0.3)
    panel.chk_hide_small.set_active(False)
    n_all = len(panel.store)
    panel.chk_hide_small.set_active(True)
    gizli = [panel.rows[f][dk.C_NAME] + " %sx%s" % (panel.files[f].get("w"), panel.files[f].get("h"))
             for f in panel.rows if panel.rows[f][dk.C_CAT] == "Fotoğraf" and f not in panel.iter_by_id]
    log.append("küçük görselleri gizle: %d → %d fotoğraf · gizlenen %s" % (n_all, len(panel.store), gizli))

    # tarama öncesi penceresi: klasör seçiliyken
    dk.ScanOptionsDialog.show_all = lambda self: None
    it = dk.SourceItem("folder", "Klasör", "", "/dev/sdz1", "folder")
    it.folder, it.folder_rel, it.fstype = "/media/ornek/DCIM", "/DCIM", "vfat"
    d = dk.ScanOptionsDialog(None, it, {})
    log.append("soru penceresi (klasör, varsayılan): %s" % d.result())
    for b in d.types.values():
        b.set_active(False)
    log.append("hiçbir tür seçilmeyince başlat etkin: %s · uyarı %r" % (d.ok.get_sensitive(), d.warn.get_text()))
    d.types["Fotoğraf"].set_active(True)
    d.types["Video"].set_active(True)
    d.cmb_small.set_active_id("512")
    log.append("fotoğraf+video, 512 px: %s" % d.result())
    area = d.get_content_area()
    area.get_parent().remove(area)
    ow = Gtk.OffscreenWindow()
    ow.add(area)
    ow.show_all()
    while Gtk.events_pending():
        Gtk.main_iteration()
    ow.get_pixbuf().savev(os.path.join(OUT, "9-soru-penceresi.png"), "png", [], [])
    d.destroy()
    panel.shutdown()
    print("\n".join(log))
    Gtk.main_quit()
    return False


GLib.idle_add(step)
Gtk.main()
