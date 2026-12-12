#!/usr/bin/env python3
"""foto_motoru.py testi: sahte iPhone klasörleriyle (gerçek telefon kullanılmaz).
Yeni ve eski (iOS ≤13) veritabanı, -wal'daki albüm, veritabanı yoksa DCIM taraması, HEIC → JPG (EXIF
korunur), bağlantı kopması, durdurma + sürdürme, sabit bağlantılar. Kullanım: motor_test.py"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MOTOR = os.path.join(os.path.dirname(HERE), "foto_motoru.py")
TMP = tempfile.mkdtemp(prefix="iphone-motor-test-")
err = 0


def check(name, ok, info=""):
    global err
    err += not ok
    print("%-6s %s %s" % ("TAMAM" if ok else "YANLIŞ", name, info))


def sahte(ad, *args):
    p = os.path.join(TMP, ad)
    subprocess.run([sys.executable, os.path.join(HERE, "sahte_iphone.py"), p] + list(args), check=True)
    return p


def motor(*args, env=None):
    r = subprocess.run([sys.executable, "-I", MOTOR] + list(args), capture_output=True, text=True,
                       env=dict(os.environ, **(env or {})), timeout=120)
    return [json.loads(x) for x in r.stdout.splitlines()]


def son(evs, tur):
    return next((e for e in reversed(evs) if e["ev"] == tur), None)


TEL = sahte("telefon", "--yigin", "12")
k = son(motor("kutuphane", "--kaynak", TEL), "kutuphane")
al = {a["yol"]: a for a in k["albumler"]}
check("albümler (klasör içi, '/' adı, -wal'daki)", sorted(al) == ["Aile/Çocuklar_Okul", "Boş albüm", "Mart",
                                                                 "Sonradan eklenen", "Tatil 2024"], str(sorted(al)))
check("silinmiş, gizli, iCloud'daki", al["Tatil 2024"]["sayi"] == 5 and al["Tatil 2024"]["eksik"] == 1
      and al["Aile/Çocuklar_Okul"]["sayi"] == 3 and k["gizli"] == 1 and k["paylasilan"] == 1)
check("albüm sırası", al["Tatil 2024"]["ids"][:4] == [1, 2, 3, 9], str(al["Tatil 2024"]["ids"]))
E = sahte("eski", "--eski", "--yigin", "2")
k2 = son(motor("kutuphane", "--kaynak", E), "kutuphane")
check("eski iOS veritabanı", k2["albumlu"] and len(k2["albumler"]) == 5)
os.rename(os.path.join(E, "PhotoData", "Photos.sqlite"), os.path.join(E, "PhotoData", "x"))
k3 = son(motor("kutuphane", "--kaynak", E), "kutuphane")
check("veritabanı yoksa DCIM (canlı MOV ayrı sayılmaz)", not k3["albumlu"] and k3["tumu"]["sayi"] == 10,
      str(k3["tumu"]))

H = os.path.join(TMP, "hedef")
evs = motor("aktar", "--kaynak", TEL, "--hedef", H, "--album", "10", "11", "17", "--albumsuz", "--duzenlenmis",
            "--canli", "--jpg", env={"IPHONE_FOTO_KOPMA": "4"})
b = son(evs, "bitti")
check("kopma + sürme", b and b["kopma"] == 1 and "bekliyor" in [e["ev"] for e in evs] and b["hata"] == 0, str(b))
t = os.path.join(H, "Albümler", "Tatil 2024")
check("JPG'ye çevirme + ad çakışması", sorted(os.listdir(t)) == ["IMG_0001 (2).JPG", "IMG_0001.jpg",
                                                                  "IMG_0002.JPG", "IMG_0003.jpg", "IMG_0003.mov"],
      str(sorted(os.listdir(t))))
x = subprocess.run(["exiftool", "-s3", "-DateTimeOriginal", os.path.join(t, "IMG_0001.jpg")], capture_output=True,
                   text=True).stdout.strip()
check("çekim tarihi (EXIF) korunur", x == "2024:07:14 10:00:00", x)
check("dosya tarihi = çekim tarihi", time.gmtime(os.path.getmtime(os.path.join(t, "IMG_0002.JPG")))[:3] ==
      (2024, 7, 15))
check("iki albümdeki fotoğraf tek kopya", os.stat(os.path.join(t, "IMG_0002.JPG")).st_nlink == 2)
check("bayt bayt aynı", open(os.path.join(TEL, "DCIM/101APPLE/IMG_0001.JPG"), "rb").read() ==
      open(os.path.join(t, "IMG_0001 (2).JPG"), "rb").read())
b2 = son(motor("aktar", "--kaynak", TEL, "--hedef", H, "--album", "10", "11", "17", "--albumsuz", "--duzenlenmis",
               "--canli", "--jpg"), "bitti")
check("yeniden: hepsi atlanır", b2["kopyalanan"] == 0 and b2["vardi"] == b["kopyalanan"] + b["baglanan"], str(b2))

H2 = os.path.join(TMP, "hedef2")
p = subprocess.Popen([sys.executable, "-I", MOTOR, "aktar", "--kaynak", TEL, "--hedef", H2, "--tumu"],
                     stdout=subprocess.PIPE, text=True, env=dict(os.environ, IPHONE_FOTO_YAVAS="0.1"))
time.sleep(1.2)
p.send_signal(signal.SIGTERM)
out = [json.loads(x) for x in p.communicate(timeout=30)[0].splitlines()]
kalan = [f for r, _, fs in os.walk(H2) for f in fs if ".part" in f]
check("durdurma: yarım dosya yok", son(out, "durdu") is not None and not kalan, str(kalan))
b3 = son(motor("aktar", "--kaynak", TEL, "--hedef", H2, "--tumu"), "bitti")
check("durdurduktan sonra sürer", b3["vardi"] > 0 and b3["kopyalanan"] > 0, str(b3))
b4 = son(motor("aktar", "--kaynak", TEL, "--hedef", H2, "--album", "10"), "bitti")
check("sonraki aktarım öncekine bağlanır (telefondan okunmaz)", b4["kopyalanan"] == 0 and b4["baglanan"] == 4,
      str(b4))
r = son(motor("aktar", "--kaynak", os.path.join(TMP, "yok"), "--hedef", H2, "--tumu"), "hata")
check("kaynak yoksa hata", r is not None and "DCIM" in r["mesaj"], str(r))
print("hata: %d" % err)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if err else 0)
