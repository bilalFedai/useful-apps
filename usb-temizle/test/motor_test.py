#!/usr/bin/env python3
"""Silme motorunun güvenlik denetimleri ve hata yolları (yalnızca sahte dosyalarla; aygıtlara yazmaz).
Kullanım: motor_test.py <çalışma klasörü>"""
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MOTOR = os.path.join(HERE, "..", "temizle_motoru.py")
W = sys.argv[1]
os.makedirs(W, exist_ok=True)
sys.argv = [MOTOR, "--test"]
ns = {"__name__": "motor"}
exec(open(MOTOR).read(), ns)
err = 0


def check(name, ok, info=""):
    global err
    err += not ok
    print("%-6s %s %s" % ("TAMAM" if ok else "YANLIŞ", name, info))


# 1) USB olmayan aygıt adları reddedilir (yalnızca stat; hiçbir aygıt açılmaz)
for dev in ("/dev/nvme0n1", "/dev/loop0", "/dev/null", "/dev/mmcblk0", "/etc/passwd"):
    try:
        ns["check_target"](dev, os.path.getsize(dev) if os.path.isfile(dev) else 1, "")
        check("ret: %s" % dev, False, "kabul edildi!")
    except ns["Refused"] as e:
        check("ret: %s" % dev, True, "→ %s" % e)
# test kipinde bile sıradan dosyanın boyutu tutmalı
f = os.path.join(W, "kucuk.img")
with open(f, "wb") as fp:
    fp.write(os.urandom(3 << 20))
try:
    ns["check_target"](f, 999, "")
    check("boyut farkı", False)
except ns["Refused"] as e:
    check("boyut farkı", True, "→ %s" % e)


def run(req, cancel_after=None, patch=None):
    ev = []
    cancel = threading.Event()
    w = ns["Wiper"](req, cancel)
    if patch:
        patch(w)
    real = ns["emit"]
    ns["emit"] = lambda e, **kw: ev.append(dict(kw, ev=e))
    if cancel_after is not None:
        threading.Timer(cancel_after, cancel.set).start()
    try:
        w.run()
    except ns["Refused"] as e:
        ev.append(dict(ev="error", message=str(e)))
    finally:
        ns["emit"] = real
    return ev


# gerçek kipte (--test olmadan) dosya hiç kabul edilmez
ns["TEST"] = False
try:
    ns["check_target"](f, 3 << 20, "")
    check("gerçek kipte dosya", False, "kabul edildi!")
except ns["Refused"] as e:
    check("gerçek kipte dosya", True, "→ %s" % e)
ns["TEST"] = True


# 2) doğrulama silinmemiş baytı yakalar (yazma atlanırsa)
ev = run(dict(dev=f, size=3 << 20, passes=["zero"], verify=True),
         patch=lambda w: setattr(w, "write_pass", lambda fd, kind, direct: True))
d = ev[-1]
check("doğrulama yakalar", d.get("nonzero", 0) > 0 and d.get("first_bad") == 0, str(d))
# 3) normal silme: her bayt sıfır
ev = run(dict(dev=f, size=3 << 20, passes=["random", "zero"], verify=True))
b = open(f, "rb").read()
check("iki geçiş + doğrulama", ev[-1].get("nonzero") == 0 and b.count(0) == len(b), str(ev[-1]))
# 4) son geçiş her zaman sıfır (yalnız "random" istense de)
with open(f, "wb") as fp:
    fp.write(os.urandom(3 << 20))
ev = run(dict(dev=f, size=3 << 20, passes=["random"], verify=True))
check("son geçiş sıfır", [e.get("kind") for e in ev if e["ev"] == "phase"][:2] == ["random", "zero"]
      and ev[-1].get("nonzero") == 0)
# 5) durdurma
big = os.path.join(W, "buyuk.img")
with open(big, "wb") as fp:
    fp.truncate(2 << 30)
t = time.time()
ev = run(dict(dev=big, size=2 << 30, passes=["random", "zero"], verify=True), cancel_after=0.3)
check("durdurma", ev[-1].get("cancelled") is True and time.time() - t < 5, "%.1f sn" % (time.time() - t))
os.unlink(big)
# 6) süreç olarak: stdin kapanınca çıkar
p = subprocess.Popen([sys.executable, "-I", MOTOR, "--test"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     text=True)
first = json.loads(p.stdout.readline())
p.stdin.close()
check("stdin kapanınca çıkar", first["ev"] == "ready" and p.wait(timeout=5) == 0)
print("hata: %d" % err)
