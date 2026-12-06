#!/usr/bin/env python3
"""NTFS görüntüsünde Windows tarzı silme taklidi: kayıt "kullanımda değil" yapılır, kümeleri
$Bitmap'te boşaltılır, $FILE_NAME kalır. Kullanım: win_delete.py <motor.py> <görüntü> [silinecek ad…]
(ad verilmezse mk_image.sh'in sildiği dosyalar)"""
import sys
import threading

ns = {"__name__": "motor"}
exec(open(sys.argv[1]).read(), ns)
img = sys.argv[2]
DEL = set(("tatil_video.mp4 dogum_gunu.jpg film.webm eski.avi dizi.mkv klip.wmv sarki.mp3 kayit.wav "
           "muzik.flac ses.ogg sesli_not.m4a sozlesme.pdf notlar.docx notlar.odt butce.xlsx butce.xls "
           "eski_belge.doc veri.db yedek.zip ekran.png anim.gif resim.bmp foto.tiff foto.webp arsiv.7z "
           "proje.tar.gz Eski Klasor").split(" ")) | {"Eski Klasor"}
if len(sys.argv) > 3:
    DEL = set(sys.argv[3:])
src = ns["Source"](img)
vol = ns["Volume"](src, 0, src.size)
fs = ns["NtfsFS"](vol)
u16, u64 = ns["u16"], ns["u64"]
bm_runs = fs.data_attr(fs.record(6))[1]
bitmap = bytearray(fs.bitmap)
patches = []
for idx, raw in fs.iter_records(threading.Event()):
    rec = fs.fixup(raw)
    if rec is None or idx < 24:
        continue
    name = None
    for t, a in fs.attrs(rec):
        if t == 0x30:
            c = a[u16(a, 0x14):]
            name = c[0x42:0x42 + 2 * c[0x40]].decode("utf-16-le")
    if name not in DEL:
        continue
    flags = u16(raw, 0x16)
    # kayıt ofseti: MFT tek parça (testte doğru)
    lcn0 = fs.mft_runs[0][0]
    off = lcn0 * fs.cs + idx * fs.rs
    patches.append((off + 0x16, (flags & ~1).to_bytes(2, "little")))
    d = fs.data_attr(rec)
    if d and d[0] == "runs":
        for lcn, n in d[1]:
            if lcn is None:
                continue
            for c in range(lcn, lcn + n):
                bitmap[c >> 3] &= ~(1 << (c & 7)) & 0xFF
    print("silindi:", idx, name)
with open(img, "r+b") as f:
    for off, b in patches:
        f.seek(off)
        f.write(b)
    # $Bitmap'i geri yaz
    pos = 0
    for lcn, n in bm_runs:
        chunk = bitmap[pos:pos + n * fs.cs]
        f.seek(lcn * fs.cs)
        f.write(chunk[:max(0, min(len(chunk), len(bitmap) - pos))])
        pos += n * fs.cs
