#!/usr/bin/env python3
"""Parçalı video taklidi: yeni NTFS görüntüsünün boş alanı rastgele "eski veri" ile doldurulur, iki video
parçalanmış olarak (silinmiş dosya gibi) boş alana yazılır:
  A: verinin neredeyse tamamı bir yerde, son kümesi ve dizini (moov) başka yerde
  B: verinin ilk %45'i bir yerde, kalanı ve dizini başka yerde
Kopmalar küme (4 KB) sınırında; dizin parçanın içinde hizasız durur (gerçekteki gibi). Videolar moov'u
sonda olan MP4 olmalı (ffmpeg varsayılanı). Root gerekmez (mkfs.ntfs dosyaya yazar, bağlanmaz).
Kullanım: mk_parcali_video.py <motor.py> <A.mp4> <B.mp4> <görüntü> [B kopma oranı, 0.45]"""
import hashlib
import random
import struct
import subprocess
import sys

motor, A, B, img = sys.argv[1:5]
RATIO = float(sys.argv[5]) if len(sys.argv) > 5 else 0.45
MB = 1 << 20
with open(img, "wb") as fp:
    fp.truncate(128 * MB)
subprocess.run(["mkfs.ntfs", "-q", "-F", "-f", "-c", "4096", "-L", "PARCALI", img], check=True,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
ns = {"__name__": "motor"}
exec(open(motor).read(), ns)
src = ns["Source"](img)
fs = ns["NtfsFS"](ns["Volume"](src, 0, src.size))
runs = sorted(fs.free_runs(), key=lambda r: -r[1])
src.close()
start, length = runs[0]
rnd = random.Random(3)
with open(img, "r+b") as fp:  # boş alan: rastgele eski veri
    for s, ln in fs.free_runs():
        fp.seek(s)
        fp.write(rnd.randbytes(ln))


def moov_at(d):
    p = 0
    while p < len(d):
        sz, typ = struct.unpack_from(">I4s", d, p)
        if typ == b"moov":
            return p
        p += sz
    raise SystemExit("moov yok")


def place(at, data):
    assert start <= at and at + len(data) <= start + length, "boş alana sığmıyor"
    with open(img, "r+b") as fp:
        fp.seek(at)
        fp.write(data)


base = (start + MB) // 4096 * 4096
print("en büyük boş alan: %d MB" % (length // MB))
a = open(A, "rb").read()
K = moov_at(a) // 4096 * 4096
place(base, a[:K])
place(base + 30 * MB, a[K:])
b = open(B, "rb").read()
K = int(moov_at(b) * RATIO) // 4096 * 4096
place(base + 12 * MB, b[:K])
place(base + 36 * MB, b[K:])
for n, d in (("A", a), ("B", b)):
    print(n, len(d), hashlib.sha256(d).hexdigest()[:16])
