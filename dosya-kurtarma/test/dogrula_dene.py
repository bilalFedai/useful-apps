#!/usr/bin/env python3
"""Yapı denetimini (verify_reader) sahte dosyalarla dener: sağlam hâli "sağlam", bozulmuş kopyaları
(kesik, ortasına 4 KB rastgele veri, ortası 8 KB sıfır) "bozuk" çıkmalı.
Kullanım: dogrula_dene.py <motor.py> <test verisi klasörü>"""
import os
import random
import sys

ns = {"__name__": "motor"}
exec(open(sys.argv[1]).read(), ns)
verify = ns["verify_reader"]
OK, BAD = ns["ST_VERIFIED"], ns["ST_CORRUPT"]
rnd = random.Random(7)


def check(ext, data):
    return verify(ext, lambda o, n: data[o:o + n], len(data))


def damaged(data):
    n = len(data)
    mid = n // 2 & ~4095 or n // 2
    r = bytearray(data)
    r[mid:mid + 4096] = rnd.randbytes(min(4096, n - mid))
    z = bytearray(data)
    z[mid:mid + 8192] = bytes(min(8192, n - mid))
    return {"kesik": data[:int(n * 0.6)], "rastgele": bytes(r), "sıfır": bytes(z)}


# yapı denetiminin bilinen sınırı: ses / kare içeriğinin ortasına giren rastgele veri, içerik
# çözülmeden anlaşılamaz (yapı bozulmuyor)
EXPECTED_MISS = {("m4a", "rastgele"), ("mov", "rastgele"), ("mp4", "rastgele")}
fails = 0
for fn in sorted(os.listdir(sys.argv[2])):
    ext = fn.split(".", 1)[1].lower() if "." in fn else ""
    if ext not in ns["VERIFIERS"]:
        continue
    data = open(os.path.join(sys.argv[2], fn), "rb").read()
    st, why = check(ext, data)
    res = ["sağlam" if st == OK else "YANLIŞ(%s)" % why]
    fails += st != OK
    for kind, d in damaged(data).items():
        st, why = check(ext, d)
        miss = (ext, kind) in EXPECTED_MISS
        res.append("%s:%s" % (kind, "yakalandı" if st == BAD else "kaçtı (beklenen)" if miss else "KAÇTI"))
        fails += st != BAD and not miss
    print("%-16s %8d  %s" % (fn, len(data), "  ".join(res)))
print("hata:", fails)
