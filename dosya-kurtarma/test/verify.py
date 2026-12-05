#!/usr/bin/env python3
"""Kurtarılan dosyaları orijinal test verisiyle karşılaştırır.
Kullanım: verify.py <testdata> <kurtarılan klasör> [beklenen silinmiş dosya adları virgülle]"""
import hashlib
import os
import sys

DELETED = ("tatil_video.mp4 dogum_gunu.jpg film.webm eski.avi dizi.mkv klip.wmv sarki.mp3 kayit.wav "
           "muzik.flac ses.ogg sesli_not.m4a sozlesme.pdf notlar.docx notlar.odt butce.xlsx butce.xls "
           "eski_belge.doc veri.db yedek.zip ekran.png anim.gif resim.bmp foto.tiff foto.webp arsiv.7z "
           "proje.tar.gz").split()


def h(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


orig = {h(os.path.join(sys.argv[1], f)): f for f in os.listdir(sys.argv[1])}
got, extra = set(), []
for dp, _, fns in os.walk(sys.argv[2]):
    for fn in fns:
        p = os.path.join(dp, fn)
        x = h(p)
        if x in orig:
            got.add(orig[x])
        else:
            extra.append((os.path.relpath(p, sys.argv[2]), os.path.getsize(p)))
missing = [f for f in DELETED if f not in got]
print("birebir kurtarılan: %d / %d" % (len([f for f in DELETED if f in got]), len(DELETED)))
if missing:
    print("eksik / bozuk:", " ".join(missing))
bad = [f for f in got if f not in DELETED]
if bad:
    print("SİLİNMEMİŞ dosya listelendi:", bad)
for p, s in extra:
    print("eşleşmeyen çıktı: %s (%d)" % (p, s))
