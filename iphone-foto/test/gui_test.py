#!/usr/bin/env python3
"""Arayüz testi: sahte iPhone klasörü (sahte_iphone.py), geçici ayar ve hedef klasörü. Gerçek telefona
bağlanmaz; ekranda pencere açmaz (ana pencere OffscreenWindow, diyaloglar gösterilmez).
Kullanım: gui_test.py <çıktı klasörü>"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

OUT = os.path.abspath(sys.argv[1])
os.makedirs(OUT, exist_ok=True)
TMP = tempfile.mkdtemp(prefix="iphone-foto-test-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "config")
HERE = os.path.dirname(os.path.abspath(__file__))
TEL, HEDEF = os.path.join(TMP, "telefon"), os.path.join(TMP, "hedef")
subprocess.run([sys.executable, os.path.join(HERE, "sahte_iphone.py"), TEL, "--yigin", "30"], check=True)
os.makedirs(os.path.join(TMP, "config", "useful-apps"))
with open(os.path.join(TMP, "config", "useful-apps", "iphone-foto.json"), "w") as f:
    f.write('{"hedef": "%s", "duzenlenmis": true, "canli": true, "jpg": false}' % HEDEF)
sys.path.insert(0, os.path.dirname(HERE))
import iphone_foto as ip  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

mapped = []
Gtk.Dialog.show_all = lambda self: (self.connect("map", lambda w: mapped.append(w.get_title())),
                                    self.get_content_area().show_all())
log, err = [], [0]


def check(name, ok, info=""):
    err[0] += not ok
    log.append("%-6s %s %s" % ("TAMAM" if ok else "YANLIŞ", name, info))


win = Gtk.OffscreenWindow()
win.set_size_request(820, 760)
panel = ip.FotoPaneli()
cihazlar = [[]]
panel.cihaz_lister = lambda: cihazlar[0]
uyku = []
panel.inhibitor = (lambda: uyku.append("engel"), lambda: uyku.append("bitti"))
olaylar = []
_olay = panel._olay
panel._olay = lambda e: (olaylar.append(e["ev"]), _olay(e))
win.add(panel)
win.show_all()


def pump(t=0.3):
    end = time.time() + t
    while time.time() < end:
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.02)


def bekle(kosul, t=60):
    end = time.time() + t
    while not kosul() and time.time() < end:
        pump(0.1)
    return kosul()


def shot(name):
    pump(0.5)
    win.get_pixbuf().savev(os.path.join(OUT, name), "png", [], [])


def steps():
    # cihaz durumları (sahte liste; gerçek idevice_id çağrılmaz)
    panel.refresh()
    bekle(lambda: not panel._poll_busy)
    check("telefon yok", "bağlı değil" in panel.lbl_cihaz.get_text() and not panel.btn_oku.get_sensitive())
    cihazlar[0] = [dict(udid="0000-TEST", ad="iPhone", surum="", model="", eslesmis=False,
                        mesaj="iPhone bu bilgisayara güvenmiyor: …")]
    panel.refresh()
    bekle(lambda: not panel._poll_busy)
    check("eşleşmemiş telefon: Eşleştir görünür", panel.btn_esles.get_visible() and not panel.btn_oku.get_sensitive())
    cihazlar[0] = [dict(udid="0000-TEST", ad="Deneme iPhone'u", surum="18.1", model="iPhone15,2", eslesmis=True,
                        mesaj="")]
    panel.refresh()
    bekle(lambda: not panel._poll_busy)
    check("eşleşmiş telefon", panel.lbl_cihaz.get_text() == "Deneme iPhone'u" and panel.btn_oku.get_sensitive()
          and not panel.btn_esles.get_visible(), panel.lbl_cihaz_alt.get_text())
    check("hedef klasör açılışta oluşturulmaz", not os.path.exists(HEDEF))

    # sahte telefonla albümleri oku
    panel.kaynak_args = ["--kaynak", TEL]
    panel.oku()
    check("okurken uyku engellenmez", uyku == [])
    bekle(lambda: panel.kut is not None and not panel.busy())
    adlar = [r[ip.C_AD] for r in panel.model]
    check("albümler listelendi", len(adlar) == 7 and "Aile › Çocuklar_Okul" in adlar, str(adlar))
    check("iCloud notu", "yalnız iCloud'da" in panel.lbl_durum.get_text() and "Gizli" in panel.lbl_durum.get_text(),
          panel.lbl_durum.get_text()[:200])
    n, b = panel._secim_boyutu()
    check("seçim boyutu (tekrarlar bir kez)", n == 36 - 15 + 15 and panel.btn_aktar.get_sensitive(),
          panel.lbl_secim.get_text())
    for row in panel.model:  # Mart'ı çıkar
        if row[ip.C_AD] == "Mart":
            row[ip.C_SEC] = False
    panel._guncelle()
    n2, _ = panel._secim_boyutu()
    check("seçimden çıkarma", n2 == n - 15, panel.lbl_secim.get_text())
    shot("1-albumler.png")

    # aktarım: 5. dosyada bağlantı kopsun
    os.environ["IPHONE_FOTO_KOPMA"] = "5"
    panel.aktar()
    check("aktarımda uyku / ekran kapanması engellendi", uyku == ["engel"])
    check("aktarım sürerken liste kilitli", not panel.tv.get_sensitive() and panel.btn_dur.get_visible())
    bekle(lambda: "bekliyor" in olaylar, 30)
    shot("2-koptu.png")
    check("kopma gösterildi", "bağlantı koptu" in panel.lbl_durum.get_text(), panel.lbl_durum.get_text()[:80])
    bekle(lambda: not panel.busy(), 60)
    del os.environ["IPHONE_FOTO_KOPMA"]
    check("bitti, sürdü", "bitti" in olaylar and "baglandi" in olaylar and "bağlantı 1 kez koptu" in
          panel.lbl_durum.get_text(), panel.lbl_durum.get_text())
    check("uyku engeli kalktı", uyku == ["engel", "bitti"])
    shot("3-bitti.png")
    f = os.path.join(HEDEF, "Albümler", "Tatil 2024")
    dosyalar = sorted(os.listdir(f))
    check("albüm klasörü", dosyalar == ["IMG_0001.HEIC", "IMG_0001.JPG", "IMG_0002.JPG", "IMG_0003.HEIC",
                                        "IMG_0003.mov"], str(dosyalar))
    check("Mart alınmadı", not os.path.exists(os.path.join(HEDEF, "Albümler", "Mart")))
    check("düzenlenmiş", os.path.exists(os.path.join(HEDEF, "Albümler", "Aile", "Çocuklar_Okul",
                                                     "IMG_0005 (düzenlenmiş).jpg")))
    check("albümde olmayanlar ay ay", sorted(os.listdir(os.path.join(HEDEF, "Albümde olmayanlar"))) == ["2025-03"])
    check("yarım dosya kalmadı", not [x for r, _, fs in os.walk(HEDEF) for x in fs if ".part" in x])

    # durdur + kaldığı yerden
    for row in panel.model:
        row[ip.C_SEC] = row[ip.C_ANAHTAR] == "tumu"
    panel._guncelle()
    os.environ["IPHONE_FOTO_YAVAS"] = "0.1"
    panel.aktar()
    pump(1.5)
    panel.durdur()
    bekle(lambda: not panel.busy(), 30)
    del os.environ["IPHONE_FOTO_YAVAS"]
    check("durduruldu", "Durduruldu" in panel.lbl_durum.get_text() and uyku[-1] == "bitti",
          panel.lbl_durum.get_text()[:60])
    check("durdurunca yarım dosya kalmaz", not [x for r, _, fs in os.walk(HEDEF) for x in fs if ".part" in x])
    panel.aktar()
    bekle(lambda: not panel.busy(), 60)
    check("kaldığı yerden sürdü", "önceden alınmıştı" in panel.lbl_durum.get_text(), panel.lbl_durum.get_text())
    check("önceki aktarımda albümlerden alınanlar telefondan yeniden okunmadı",
          "ek yer kaplamadı" in panel.lbl_durum.get_text(), panel.lbl_durum.get_text())
    tum = sum(len(fs) for r, _, fs in os.walk(os.path.join(HEDEF, "Tüm fotoğraflar")))
    check("tüm fotoğraflar", tum == 36 + 1 + 1, str(tum))  # 36 öğe + canlı mov + düzenlenmiş
    st = os.stat(os.path.join(HEDEF, "Tüm fotoğraflar", "2024-07", "IMG_0002.JPG"))
    check("albümdekiyle aynı dosya (yer kaplamaz)", st.st_nlink >= 3, str(st.st_nlink))
    check("testte ekranda pencere açılmadı", not mapped, str(mapped))
    panel.shutdown()


def step():
    try:
        steps()
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        err[0] += 1
    print("\n".join(log))
    print("hata: %d" % err[0])
    shutil.rmtree(TMP, ignore_errors=True)
    Gtk.main_quit()
    return False


GLib.idle_add(step)
Gtk.main()
