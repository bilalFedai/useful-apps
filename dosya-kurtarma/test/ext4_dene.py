#!/usr/bin/env python3
"""ext4'te silinen dosyaların hızlı taramayla (dosya sistemi) bulunmasını dener.
Kullanım: ext4_dene.py <motor.py> <mk_ext4_sil.sh görüntüsü> [deftersiz]
Görüntünün yanındaki <görüntü>.asil/ klasöründeki her dosya bulunmalı (aynı ad, birebir içerik).
"deftersiz": görüntünün kopyasında kayıt defteri (journal) sıfırlanır; yalnızca diskte kalan yaprak
bloklardan ve klasör boşluklarından bulunabilenler görülür (küçük dosyalar bulunamaz)."""
import shutil
import hashlib
import os
import sys
import threading
import time

ns = {"__name__": "motor"}
exec(open(sys.argv[1]).read(), ns)
img = sys.argv[2]
keep = img + ".asil"
src = ns["Source"](img)
vol = ns["Volume"](src, 0, src.size)
fs = ns["ExtFS"](vol)
if sys.argv[3:] == ["deftersiz"]:
    cp = img + ".deftersiz"
    shutil.copyfile(img, cp)
    with open(cp, "r+b") as fp:
        for lb, pb, ln, _ in fs.block_map(fs.inode(fs.jinum)):
            fp.seek(pb * fs.bs)
            fp.write(bytes(ln * fs.bs))
    src = ns["Source"](cp)
    vol = ns["Volume"](src, 0, src.size)
    fs = ns["ExtFS"](vol)
t = time.time()
items = fs.deleted_files(lambda p: None, threading.Event())
t = time.time() - t


def data(it):
    f = ns["make_found"](origin="fs", **it)
    return ns["read_range"](f, src, 0, it["size"])


byhash = {}
for it in items:
    if it["size"] <= 64 * 1024 * 1024:
        byhash.setdefault(hashlib.sha256(data(it)).hexdigest(), []).append(it)
nojournal = sys.argv[3:] == ["deftersiz"]
err = 0
for fn in sorted(os.listdir(keep)):
    want = hashlib.sha256(open(os.path.join(keep, fn), "rb").read()).hexdigest()
    hits = byhash.get(want, [])
    it = next((x for x in hits if x["name"] == fn), hits[0] if hits else None)
    # deftersiz: yalnızca parçalı büyük dosya (yaprak blok) bulunabilir, adı olmadan
    expect = not nojournal or fn in ("buyuk.bin", "uzun_video.mp4")
    ok = bool(it) == expect and (it is None or nojournal or it["name"] == fn)
    err += not ok
    print("%-6s %-16s %s" % ("TAMAM" if ok else "YANLIŞ", fn, "bulunamadı" if it is None else "%s/%s %d · %s · %s" % (
        it["dir"], it["name"], it["size"], it["status"], it["note"])))
named = sum(1 for it in items if it["dir"] != "/" + ns["UNNAMED_DIR"])
print("toplam %d silinen dosya (%d adıyla), %.2f sn · hata: %d" % (len(items), named, t, err))
