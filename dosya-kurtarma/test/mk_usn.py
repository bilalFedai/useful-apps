#!/usr/bin/env python3
"""NTFS görüntüsüne sahte USN günlüğü ($Extend/$UsnJrnl:$J) ekler: mkfs.ntfs ve Linux sürücüleri
günlük tutmaz. $Extend/$Reparse'a ntfscp ile "$J" akışı yazılır, sonra ad (aynı uzunlukta)
"$UsnJrnl" yapılır. Kayıtlar: <kayıt no>:<sıra>:<üst no>:<üst sıra>:<ad> (ilki V2, ikincisi V3 …)
Kullanım: mk_usn.py <görüntü> <kayıt>…"""
import os
import struct
import subprocess
import sys
import tempfile

img = sys.argv[1]
body = b"\0" * 4096 * 3  # günlüğün başı (Windows'ta düşen kısım seyrek olur; burada sıfır)
for i, spec in enumerate(sys.argv[2:]):
    no, sq, pno, psq, name = spec.split(":", 4)
    fr = int(no) | int(sq) << 48
    pr = int(pno) | int(psq) << 48
    nm = name.encode("utf-16-le")
    ts = 133500000000000000
    if i % 2 == 0:
        rl = (60 + len(nm) + 7) & ~7
        r = struct.pack("<IHHQQQQIIIIHH", rl, 2, 0, fr, pr, 1000 + i, ts, 0x200, 0, 0, 0x20, len(nm), 60) + nm
    else:
        rl = (76 + len(nm) + 7) & ~7
        r = struct.pack("<IHH16s16sQQIIIIHH", rl, 3, 0, fr.to_bytes(16, "little"), pr.to_bytes(16, "little"),
                        1000 + i, ts, 0x200, 0, 0, 0x20, len(nm), 76) + nm
    body += r.ljust(rl, b"\0")
body += b"\0" * (-len(body) % 4096)
with tempfile.NamedTemporaryFile(delete=False) as t:
    t.write(body)
subprocess.run(["ntfscp", "-q", "-f", "-N", "$J", img, t.name, "/$Extend/$Reparse"], check=True)
os.unlink(t.name)
old, new = "$Reparse".encode("utf-16-le"), "$UsnJrnl".encode("utf-16-le")
data = bytearray(open(img, "rb").read())
n = data.count(old)
data = data.replace(old, new)
open(img, "wb").write(data)
print("USN günlüğü eklendi (%d ad değişti)" % n)
