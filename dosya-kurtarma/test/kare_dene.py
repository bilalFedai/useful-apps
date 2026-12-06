#!/usr/bin/env python3
"""Oynatılamayan videodan anahtar kare kurtarmayı dener (sahte videolarla).
Kullanım: kare_dene.py <motor.py> <çıktı klasörü> <video> <örnek video> <yanlış örnek video>

Durumlar: dizini (moov) silinmiş video örneksiz / örnekle / aynı taramada bulunan başka videoyla,
dizini sağlam ama ortası üzerine yazılmış video, rastgele veri, yanlış örnek video. Kurtarılan her
kare, orijinal videonun anahtar kareleriyle (küçültülmüş gri görüntüde ortalama fark) eşleştirilir."""
import os
import random
import shutil
import struct
import subprocess
import sys
import threading

import numpy as np

ns = {"__name__": "motor"}
exec(open(sys.argv[1]).read(), ns)
out, vid, ref, wrong = sys.argv[2:6]
os.makedirs(out, exist_ok=True)
W, H = 160, 90


def gray(path, keys_only=False):
    cmd = ["ffmpeg", "-v", "error"] + (["-skip_frame", "nokey"] if keys_only else []) + [
        "-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-vf", "scale=%d:%d" % (W, H), "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    b = subprocess.run(cmd, capture_output=True).stdout
    return np.frombuffer(b, np.uint8).reshape(-1, H, W).astype(np.int16)


ORIG = gray(vid, True)
data = open(vid, "rb").read()
p = 0
while True:
    sz, t = struct.unpack_from(">I4s", data, p)
    if t == b"moov":
        moov_at = p
        break
    p += sz


def found(name, b, _n=[0]):
    _n[0] += 1
    return ns["make_found"](id=_n[0], name=name, size=len(b), ext="mp4", origin="carve", data=b, extents=[],
                            status=ns["ST_OK"])


def check(label, f, ref_path=None, expect_err=False, min_ok=1):
    ns["FOUND"][f.id] = f
    try:
        res = ns["salvage_frames"](f, None, out, None, None, threading.Event(), ref_path)
    except ValueError as e:
        ok = expect_err
        print("%-34s %s  hata: %s" % (label, "TAMAM" if ok else "YANLIŞ", e))
        return ok
    finally:
        ns["FOUND"].pop(f.id, None)
    jpgs = sorted(x for x in os.listdir(res["path"]) if x.endswith(".jpg"))
    match = 0
    for j in jpgs:
        g = gray(os.path.join(res["path"], j))
        if len(g) and np.abs(ORIG - g[0]).mean(axis=(1, 2)).min() < 4:
            match += 1
    ok = not expect_err and match >= min_ok and match == len(jpgs) - res["partial"]
    print("%-34s %s  %s · %d anahtar kare, %d kaydedildi (%d kısmen bozuk), orijinalle eşleşen %d / %d · "
          "ayar: %s" % (label, "TAMAM" if ok else "YANLIŞ", res["codec"], res["keys"], res["saved"],
                        res["partial"], match, len(ORIG), res["params"]))
    shutil.rmtree(res["path"])
    return ok


stripped = data[:moov_at]
rnd = random.Random(7)
mid = bytearray(data)
a, b = len(data) // 3, len(data) // 3 + len(data) // 4
mid[a:b] = rnd.randbytes(b - a)
refb = open(ref, "rb").read()
results = []
results.append(check("dizinsiz, örneksiz", found("a.mp4", stripped), expect_err=True))
results.append(check("dizinsiz + örnek video", found("b.mp4", stripped), ref, min_ok=len(ORIG) - 1))
ns["FOUND"][-5] = found("komsu.mp4", refb)
ns["FOUND"][-5].id = -5
ns["FOUND"][-5].status = ns["ST_VERIFIED"]
results.append(check("dizinsiz + taramadaki başka video", found("c.mp4", stripped), min_ok=len(ORIG) - 1))
ns["FOUND"].pop(-5)
results.append(check("dizin sağlam, ortası bozuk", found("d.mp4", bytes(mid)), min_ok=len(ORIG) // 2))
results.append(check("dizinsiz + yanlış örnek", found("e.mp4", stripped), wrong, expect_err=True))
results.append(check("rastgele veri", found("f.mp4", rnd.randbytes(3 * ns["MB"])), expect_err=True))
print("hata: %d" % results.count(False))
