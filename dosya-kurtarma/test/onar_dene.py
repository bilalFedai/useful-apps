#!/usr/bin/env python3
"""Örnek videoyla onarımı dener: videonun dizini (moov) silinir (kayıt yarıda kesilmiş gibi), aynı ayarla
çekilmiş başka bir videoyla onarılır; onarılan videonun kareleri orijinalinkilerle karşılaştırılır
(ffmpeg framemd5). Kullanım: onar_dene.py <motor.py> <çıktı klasörü> <video>:<örnek video> …"""
import os
import struct
import subprocess
import sys
import threading

ns = {"__name__": "motor"}
exec(open(sys.argv[1]).read(), ns)
out = sys.argv[2]
os.makedirs(out, exist_ok=True)


def frames(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:v", "-f", "framemd5", "-"],
                       capture_output=True, text=True).stdout
    return [ln.split(",")[-1].strip() for ln in r.splitlines() if ln and not ln.startswith("#")]


for pair in sys.argv[3:]:
    vid, ref = pair.split(":")
    b = open(vid, "rb").read()
    p = 0
    while True:
        sz, t = struct.unpack_from(">I4s", b, p)
        if t == b"moov":
            break
        p += sz
    f = ns["make_found"](name=os.path.basename(vid), size=p, ext="mp4", origin="carve", data=b[:p], extents=[])
    try:
        res = ns["repair_with_reference"](f, None, ref, out, None, None, threading.Event())
    except ValueError as e:
        print("%s + %s: onarılamadı: %s" % (os.path.basename(vid), os.path.basename(ref), e))
        continue
    a, c = frames(vid), frames(res["path"])
    sa = set(a)
    same = sum(1 for y in c if y in sa)
    print("%s + %s: %d NAL, atlanan %d bayt (ses), %s fps · kare: orijinal %d, onarılan %d, orijinalde aynısı olan %d" % (
        os.path.basename(vid), os.path.basename(ref), res["nals"], res["skipped"], res["fps"], len(a), len(c), same)
        + (" · not: " + res["note"] if res.get("note") else ""))
    os.unlink(res["path"])
