#!/usr/bin/env python3
"""Test için sahte bir iPhone medya bölümü üretir (gerçek telefon kullanılmaz).
Kullanım: sahte_iphone.py <klasör> [--eski] [--yigin N]
  --eski: iOS 13 ve öncesinin veritabanı düzeni (ZGENERICASSET, Z_26ASSETS / Z_34ASSETS)
İçerik: gerçek HEIC (EXIF tarihli), JPG, canlı fotoğraf (+MOV), video, düzenlenmiş fotoğraf (Mutations),
iCloud'da kalmış (dosyası yok), silinmiş, gizli; klasör içinde albüm, adında '/' olan albüm, aynı fotoğraf
iki albümde, aynı adlı iki dosya, paylaşılan albüm, -wal'da kalmış son değişiklik."""
import os
import random
import shutil
import sqlite3
import subprocess
import sys

KOK = sys.argv[1]
ESKI = "--eski" in sys.argv
YIGIN = int(sys.argv[sys.argv.index("--yigin") + 1]) if "--yigin" in sys.argv else 30
APPLE = 978307200
if os.path.exists(KOK):
    shutil.rmtree(KOK)
os.makedirs(KOK)
TMP = os.path.join(KOK, ".uretim")
os.makedirs(TMP)


def run(*cmd):
    subprocess.run(cmd, check=True, capture_output=True)


def jpg(yol, tarih, renk="testsrc"):
    run("ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "%s=size=320x240" % renk, "-frames:v", "1", yol)
    run("exiftool", "-q", "-overwrite_original", "-DateTimeOriginal=" + tarih, "-Make=Apple", yol)


def heic(yol, tarih):
    j = os.path.join(TMP, os.path.basename(yol) + ".jpg")
    jpg(j, tarih)
    # bu makinede HEVC kodlayıcı yok: AV1 ile kodlanmış HEIF (heif-convert ikisini de açar; gerçek
    # iPhone HEIC'leri HEVC, çözücüsü libde265 kurulu)
    run("heif-enc", "-A", "-q", "60", j, "-o", yol)


def mov(yol):
    run("ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10", "-t", "1",
        "-pix_fmt", "yuv420p", yol)


D0, D1, D2 = "DCIM/100APPLE", "DCIM/101APPLE", "DCIM/102APPLE"
for d in (D0, D1, D2):
    os.makedirs(os.path.join(KOK, d))
# pk: (dizin, ad, tarih "YYYY:MM:DD HH:MM:SS", tür 0 foto / 1 video, alt 2 canlı, silinmiş, gizli, dosya üret)
V = {
    1: (D0, "IMG_0001.HEIC", "2024:07:14 10:00:00", 0, 0, 0, 0, "heic"),
    2: (D0, "IMG_0002.JPG", "2024:07:15 11:00:00", 0, 0, 0, 0, "jpg"),
    3: (D0, "IMG_0003.HEIC", "2024:07:16 12:00:00", 0, 2, 0, 0, "heic"),  # canlı
    4: (D0, "IMG_0004.MOV", "2024:08:01 09:00:00", 1, 0, 0, 0, "mov"),
    5: (D0, "IMG_0005.HEIC", "2024:08:02 09:00:00", 0, 0, 0, 0, "heic"),  # düzenlenmiş
    6: (D0, "IMG_0006.JPG", "2024:08:03 09:00:00", 0, 0, 0, 0, None),  # iCloud'da: dosya yok
    7: (D0, "IMG_0007.JPG", "2024:08:04 09:00:00", 0, 0, 1, 0, "jpg"),  # Son Silinenler
    8: (D0, "IMG_0008.JPG", "2024:08:05 09:00:00", 0, 0, 0, 1, "jpg"),  # gizli
    9: (D1, "IMG_0001.JPG", "2025:01:02 08:00:00", 0, 0, 0, 0, "jpg"),  # aynı ad, başka klasör
}
random.seed(1)
for i in range(YIGIN):
    V[100 + i] = (D2, "IMG_%04d.JPG" % (2000 + i), "2025:03:%02d 10:00:00" % (1 + i % 28), 0, 0, 0, 0, "buyuk")


def ts(t):
    import calendar
    import time
    return calendar.timegm(time.strptime(t, "%Y:%m:%d %H:%M:%S")) - APPLE


for pk, (d, ad, t, tur, alt, sil, gz, uret) in V.items():
    p = os.path.join(KOK, d, ad)
    if uret == "heic":
        heic(p, t)
    elif uret == "jpg":
        jpg(p, t, "mandelbrot")
    elif uret == "mov":
        mov(p)
    elif uret == "buyuk":
        with open(p, "wb") as f:
            f.write(b"\xff\xd8\xff\xe0" + random.randbytes(300_000 + pk * 1000) + b"\xff\xd9")
mov(os.path.join(KOK, D0, "IMG_0003.MOV"))  # canlı fotoğrafın videosu
adj = os.path.join(KOK, "PhotoData", "Mutations", D0, "IMG_0005", "Adjustments")
os.makedirs(adj)
jpg(os.path.join(adj, "FullSizeRender.jpg"), "2024:08:02 09:00:00", "rgbtestsrc")
with open(os.path.join(adj, "Adjustments.plist"), "wb") as f:
    f.write(b"bplist00")

# albümler: pk: (başlık, tür, silinmiş, üst klasör)
A = {1: ("", 3999, 0, None), 2: ("Aile", 4000, 0, 1), 10: ("Tatil 2024", 2, 0, 1), 11: ("Çocuklar/Okul", 2, 0, 2),
     12: ("Boş albüm", 2, 0, 1), 13: ("Paylaşılan albüm", 1505, 0, None), 14: ("Silinmiş albüm", 2, 1, 1),
     15: ("Favoriler", 1000, 0, None), 16: ("Mart", 2, 0, 1)}
U = {10: [1, 2, 3, 9, 6, 7], 11: [2, 5, 4, 8], 13: [1], 14: [2], 15: [1], 16: [100 + i for i in range(0, YIGIN, 2)]}

db = os.path.join(KOK, "PhotoData", "Photos.sqlite")
con = sqlite3.connect(db)
con.execute("pragma journal_mode=wal")
at, jt, ja, jv = ("ZGENERICASSET", "Z_26ASSETS", "Z_26ALBUMS", "Z_34ASSETS") if ESKI else \
    ("ZASSET", "Z_28ASSETS", "Z_28ALBUMS", "Z_3ASSETS")
con.execute("create table %s (Z_PK integer primary key, Z_ENT int, ZDIRECTORY varchar, ZFILENAME varchar, "
            "ZDATECREATED timestamp, ZKIND int, ZKINDSUBTYPE int, ZTRASHEDSTATE int, ZHIDDEN int, ZUUID varchar)" % at)
con.execute("create table ZGENERICALBUM (Z_PK integer primary key, ZTITLE varchar, ZKIND int, ZTRASHEDSTATE int, "
            "ZPARENTFOLDER int, ZCACHEDCOUNT int)")
fok = "" if ESKI else ", Z_FOK_3ASSETS int"
con.execute("create table %s (%s int, %s int%s)" % (jt, ja, jv, fok))
con.execute("create table Z_29ASSETS (Z_29KEYWORDS int, Z_3ASSETS int)")  # yanıltıcı: albüm tablosu değil
for pk, (d, ad, t, tur, alt, sil, gz, _) in V.items():
    con.execute("insert into %s values (?,?,?,?,?,?,?,?,?,?)" % at, (pk, 3, d, ad, ts(t), tur, alt, sil, gz,
                                                                     "uuid-%d" % pk))
for pk, (ad, tur, sil, ust) in A.items():
    con.execute("insert into ZGENERICALBUM values (?,?,?,?,?,?)", (pk, ad, tur, sil, ust, 0))
for alb, vs in U.items():
    for i, v in enumerate(reversed(vs)):  # rowid sırası albüm sırasından farklı olsun
        sira = len(vs) - i
        con.execute("insert into %s values (?,?%s)" % (jt, "" if ESKI else ",?"),
                    (alb, v) if ESKI else (alb, v, sira * 1024))
con.execute("insert into Z_29ASSETS values (1, 2)")
con.commit()
# son değişiklik yalnız -wal'da kalsın (telefon veritabanını henüz birleştirmemiş gibi)
con.execute("pragma wal_autocheckpoint=0")
con.execute("insert into ZGENERICALBUM values (17, 'Sonradan eklenen', 2, 0, 1, 0)")
con.execute("insert into %s values (?,?%s)" % (jt, "" if ESKI else ",?"), (17, 9) if ESKI else (17, 9, 1024))
con.commit()
shutil.rmtree(TMP)
sys.stdout.flush()
os._exit(0)  # bağlantıyı kapatmadan çık: -wal birleştirilmesin
