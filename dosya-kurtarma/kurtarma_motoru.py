#!/usr/bin/env python3
"""Dosya Kurtarma — tarama ve kurtarma motoru.

Arayüzden (dosya_kurtarma.py) ayrı bir süreç olarak çalışır. Disk aygıtlarını okumak için arayüz
onu pkexec ile root olarak başlatır; disk görüntüsü ve çöp kutusu için root gerekmez.
Komutlar stdin'den, olaylar stdout'tan JSON satırları olarak gider.

Kaynak aygıt yalnızca okunur (O_RDONLY): kaynağa hiçbir şey yazılmaz. Tarama sonuçları yalnızca
bellekte tutulur, diske kaydedilmez.

İki yöntem:
  - Hızlı tarama: dosya sisteminin kayıtlarından silinen dosyalar, adı ve klasörüyle
    (NTFS, FAT12/16/32, exFAT).
  - Derin tarama: boş alanda dosya imzaları aranır, dosyanın sonu biçimine göre hesaplanır
    (adsız; her dosya sisteminde ve bölümlenmemiş alanda).

Yalnızca standart kitaplık kullanılır. `python3 -I` ile çalıştırılır (betiğin klasöründen modül
yüklenmez), bu yüzden her şey bu tek dosyada.
"""

import base64
import bisect
import bz2
import collections
import ctypes
import datetime
import gzip
import hashlib
import http.server
import json
import lzma
import os
import queue
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import zlib

# ───────────────────────────── türler ─────────────────────────────

CATEGORIES = {
    "Video": "mp4 m4v mov 3gp 3g2 mkv webm avi wmv flv mpg mpeg vob mts m2ts ogv",
    "Fotoğraf": "jpg jpeg jpe png gif bmp tif tiff heic avif webp cr2 cr3 nef arw dng orf rw2 psd pef",
    "Ses": "mp3 wav flac ogg opus m4a wma aac",
    "Belge": "pdf docx xlsx pptx vsdx doc xls ppt msg odt ods odp odg epub rtf txt",
    "Arşiv": "zip 7z rar gz tar tar.gz xz bz2 jar apk",
}
EXT_CAT = {e: c for c, exts in CATEGORIES.items() for e in exts.split()}


def category(ext):
    return EXT_CAT.get(ext.lower(), "Diğer")


def ext_of(name):
    n = name.lower()
    if n.endswith(".tar.gz"):
        return "tar.gz"
    i = n.rfind(".")
    return n[i + 1:] if 0 < i < len(n) - 1 and len(n) - i <= 8 else ""


# Durumlar: arayüz bunları Türkçe metne çevirir
ST_OK = "ok"                  # yapısı sağlam görünüyor
ST_PARTIAL = "partial"        # boyut tahmini / yapı eksik
ST_OVERWRITTEN = "overwritten"  # alanı başka dosyaya verilmiş ya da içerik uyuşmuyor
ST_ZEROED = "zeroed"          # içerik sıfırlanmış (SSD TRIM) — kurtarılamaz
ST_COMPRESSED = "compressed"  # NTFS sıkıştırılmış — ham veri kurtarılır
ST_ENCRYPTED = "encrypted"
ST_VERIFIED = "verified"      # yapısı baştan sona denetlendi, sağlam
ST_CORRUPT = "corrupt"        # denetimde bozuk çıktı (bir kısmı kurtarılabilir)

# ───────────────────────────── yardımcılar ─────────────────────────────


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def be16(b, o):
    return struct.unpack_from(">H", b, o)[0]


def be32(b, o):
    return struct.unpack_from(">I", b, o)[0]


def be64(b, o):
    return struct.unpack_from(">Q", b, o)[0]


def filetime(ft):
    """Windows FILETIME (1601'den beri 100 ns) → unix zamanı."""
    if not ft:
        return None
    t = (ft - 116444736000000000) / 1e7
    return t if 315532800 < t < 4102444800 else None  # 1980–2100


def dos_time(d, t):
    """FAT tarih/saat → unix zamanı (yerel saat)."""
    if not d:
        return None
    try:
        dt = datetime.datetime(1980 + (d >> 9), (d >> 5) & 15, d & 31,
                               t >> 11, (t >> 5) & 63, (t & 31) * 2)
        return dt.timestamp()
    except ValueError:
        return None


def parse_date_str(s):
    """'2023:11:05 19:45:10', '2025-07-14T10:20:30Z', 'D:20230105...' gibi tarihler."""
    m = re.match(r"(\d{4})[:\-]?(\d\d)[:\-]?(\d\d)[ T]?(\d\d)?:?(\d\d)?:?(\d\d)?(Z)?", s)
    if not m:
        return None
    try:
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
        h, mi, se = int(m[4] or 0), int(m[5] or 0), int(m[6] or 0)
        if not 1980 <= y <= 2100:
            return None
        if m[7]:
            return datetime.datetime(y, mo, d, h, mi, se, tzinfo=datetime.timezone.utc).timestamp()
        return datetime.datetime(y, mo, d, h, mi, se).timestamp()
    except ValueError:
        return None


def safe_name(name, fallback="dosya"):
    name = name.replace("/", "_").replace("\x00", "").strip()
    name = "".join(ch for ch in name if ch.isprintable())
    if name in ("", ".", ".."):
        name = fallback
    return name[:200]


# ───────────────────────────── okuma ─────────────────────────────


class Source:
    """Kaynak aygıt ya da görüntü dosyası; yalnızca okunur. Okunamayan sektörler sıfırla doldurulur."""

    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        st = os.fstat(self.fd)
        self.is_block = stat.S_ISBLK(st.st_mode)
        self.rdev = st.st_rdev if self.is_block else None
        self.size = os.lseek(self.fd, 0, os.SEEK_END) if self.is_block else st.st_size
        self.bad_reads = 0

    def drop(self, off, n):
        """Okunan bölgeyi sayfa önbelleğinden bırak: derin tarama diskin tamamını okur, önbellekte
        tutulursa diğer programların verisi atılır ve bilgisayar yavaşlar."""
        try:
            os.posix_fadvise(self.fd, off, n, os.POSIX_FADV_DONTNEED)
        except (OSError, AttributeError):
            pass

    def read(self, off, n):
        if off < 0 or off >= self.size or n <= 0:
            return b""
        n = min(n, self.size - off)
        try:
            data = os.pread(self.fd, n, off)
            if len(data) == n:
                return data
        except OSError:
            data = b""
        # Kısa okuma ya da G/Ç hatası: 4 KB'lık parçalarla dene, okunamayanı sıfırla
        out = bytearray()
        pos = off
        while pos < off + n:
            k = min(4096 - (pos % 4096), off + n - pos)
            try:
                part = os.pread(self.fd, k, pos)
            except OSError:
                part = b""
                self.bad_reads += 1
            if len(part) < k:
                part = part + bytes(k - len(part))
            out += part
            pos += k
        return bytes(out)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


class Volume:
    """Kaynağın bir bölümü (ya da tamamı). Ofsetler bölümün başına göredir."""

    def __init__(self, src, start, size, label=""):
        self.src, self.start, self.size, self.label = src, start, min(size, src.size - start), label

    def read(self, off, n):
        if off < 0 or off >= self.size:
            return b""
        return self.src.read(self.start + off, min(n, self.size - off))

    def drop(self, off, n):
        self.src.drop(self.start + off, n)


class Reader:
    """Bir aday dosyayı okuma: ofsetler dosyanın başına göre, 1 MB'lık pencere önbelleği."""
    WIN = 1 << 20

    def __init__(self, vol, start):
        self.vol, self.start = vol, start
        self.limit = vol.size - start
        self.coff, self.cache = -1, b""

    def get(self, off, n):
        """off'tan n bayt; sona yakınsa daha kısa döner."""
        if off < 0 or off >= self.limit or n <= 0:
            return b""
        n = min(n, self.limit - off)
        if self.coff <= off and off + n <= self.coff + len(self.cache):
            s = off - self.coff
            return self.cache[s:s + n]
        if n > self.WIN:
            return self.vol.read(self.start + off, n)
        self.coff = off
        self.cache = self.vol.read(self.start + off, self.WIN)
        return self.cache[:n]

    def search(self, rx, start, maxlen, overlap=16):
        """Derlenmiş düzenli ifadeyi start'tan itibaren ara; eşleşmenin ofsetini döndür (-1 yok)."""
        end = min(self.limit, start + maxlen)
        p = start
        while p < end:
            blk = self.get(p, min(4 << 20, end - p)) if end - p > self.WIN else self.get(p, end - p)
            if not blk:
                return -1
            m = rx.search(blk)
            if m:
                return p + m.start()
            if p + len(blk) >= end:
                return -1
            p += max(1, len(blk) - overlap)
        return -1


# ───────────────────────────── çıktı ─────────────────────────────


class Emitter:
    def __init__(self, out):
        self.out = out
        self.lock = threading.Lock()
        self.closed = False

    def __call__(self, ev, **kw):
        kw["ev"] = ev
        line = json.dumps(kw, ensure_ascii=False)
        with self.lock:
            if self.closed:
                return
            try:
                self.out.write(line + "\n")
                self.out.flush()
            except (OSError, ValueError):  # pencere kapandı: tarama sürsün, oturum kaydı yapılsın
                self.closed = True


class Found:
    __slots__ = ("id", "name", "root", "dir", "size", "ext", "mtime", "origin", "status",
                 "extents", "data", "path", "note", "offset", "vol_label", "w", "h", "chk")

    def to_event(self):
        return dict(id=self.id, name=self.name, root=self.root, dir=self.dir, size=self.size,
                    ext=self.ext, cat=category(self.ext), mtime=self.mtime, origin=self.origin,
                    status=self.status, note=self.note, offset=self.offset, w=self.w, h=self.h, chk=self.chk)


def image_dims(b):
    """Resmin (genişlik, yükseklik) değeri, dosyanın başından: JPEG, PNG, GIF, BMP, WebP. Yoksa None."""
    try:
        if b[:2] == b"\xff\xd8":
            return jpeg_size(b)
        if b[:8] == b"\x89PNG\r\n\x1a\n" and b[12:16] == b"IHDR":
            return be32(b, 16), be32(b, 20)
        if b[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack_from("<HH", b, 6)
        if b[:2] == b"BM" and len(b) >= 26:
            w, h = struct.unpack_from("<ii", b, 18)
            return abs(w), abs(h)
        if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
            kind = b[12:16]
            if kind == b"VP8 ":
                return struct.unpack_from("<H", b, 26)[0] & 0x3FFF, struct.unpack_from("<H", b, 28)[0] & 0x3FFF
            if kind == b"VP8L":
                return 1 + (((b[22] & 0x3F) << 8) | b[21]), 1 + (((b[24] & 0xF) << 10) | (b[23] << 2) | (b[22] >> 6))
            if kind == b"VP8X":
                return 1 + int.from_bytes(b[24:27], "little"), 1 + int.from_bytes(b[27:30], "little")
    except (struct.error, IndexError):
        return None
    return None


class ScanFilter:
    """Taramadan önce kullanıcının seçtikleri: hangi türler, yalnızca bir klasör, simgeler ve çok
    küçük görseller atlansın mı. Atlananlar listelenmez (ama derin taramada üzerlerinden geçilir,
    içlerinden parça çıkarılmaz)."""

    def __init__(self, req=None):
        req = req or {}
        t = req.get("types")
        self.types = set(t) if t else None
        self.min_px = int(req.get("min_image_px") or 0)
        rel = (req.get("folder_rel") or "").rstrip("/")
        self.folder = rel.casefold() or None  # FAT/NTFS büyük-küçük harf ayırmaz
        tf = (req.get("trash_folder") or "").rstrip("/")
        self.trash_folder = tf or None
        self.skipped = collections.Counter()

    def in_folder(self, d):
        if self.folder is None:
            return True
        d = (d or "").casefold()
        if d == self.folder or d.startswith(self.folder + "/"):
            return True
        self.skipped["klasör"] += 1
        return False

    def in_trash_folder(self, orig):
        tf = self.trash_folder
        if tf is None or orig == tf or orig.startswith(tf + "/"):
            return True
        self.skipped["klasör"] += 1
        return False

    def keep(self, ext, size, head=None):
        """(listelensin mi, (en, boy) ya da None). head(n): dosyanın ilk n baytı."""
        cat = category(ext or "")
        if self.types is not None and cat not in self.types:
            self.skipped["tür"] += 1
            return False, None
        if cat == "Fotoğraf" and head is not None and size <= 8 * MB:
            # ölçü her zaman okunur: arayüzde gösterilir ve "küçük görselleri gizle" bunu kullanır
            try:
                dims = image_dims(head(128 * 1024 if ext in ("jpg", "jpeg", "jpe") else 64 * 1024))
            except OSError:
                dims = None
            if self.min_px and dims and 0 < max(dims) < self.min_px:
                self.skipped["küçük"] += 1
                return False, dims
            return True, dims
        return True, None


FILTER = ScanFilter()


FOUND = {}
VOLUMES = []  # yayımlanan "volume" olayları (tarama kaydı için)
_next_id = [1]
_found_lock = threading.Lock()


def register(f):
    with _found_lock:
        f.id = _next_id[0]
        _next_id[0] += 1
        FOUND[f.id] = f
    return f


def make_found(**kw):
    f = Found()
    for k in Found.__slots__:
        setattr(f, k, kw.get(k))
    f.note = f.note or ""
    f.dir = f.dir or ""
    return f


# ───────────────────────────── içerik denetimi ─────────────────────────────

ISO_TYPES = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot")
SIG_CHECK = {
    "jpg": lambda h: h[:3] == b"\xff\xd8\xff",
    "png": lambda h: h[:8] == b"\x89PNG\r\n\x1a\n",
    "gif": lambda h: h[:4] == b"GIF8",
    "bmp": lambda h: h[:2] == b"BM",
    "tif": lambda h: h[:4] in (b"II*\x00", b"MM\x00*"),
    "pdf": lambda h: b"%PDF" in h[:1024],
    "zip": lambda h: h[:2] == b"PK",
    "mp4": lambda h: h[4:8] in ISO_TYPES,
    "avi": lambda h: h[:4] == b"RIFF",
    "mkv": lambda h: h[:4] == b"\x1a\x45\xdf\xa3",
    "mp3": lambda h: h[:3] == b"ID3" or (h[0] == 0xFF and h[1] & 0xE0 == 0xE0),
    "flac": lambda h: h[:4] == b"fLaC" or h[:3] == b"ID3",
    "ogg": lambda h: h[:4] == b"OggS",
    "ole": lambda h: h[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    "7z": lambda h: h[:6] == b"7z\xbc\xaf\x27\x1c",
    "rar": lambda h: h[:4] == b"Rar!",
    "gz": lambda h: h[:2] == b"\x1f\x8b",
    "asf": lambda h: h[:4] == b"\x30\x26\xb2\x75",
    "sqlite": lambda h: h[:15] == b"SQLite format 3",
    "psd": lambda h: h[:4] == b"8BPS",
    "xz": lambda h: h[:6] == b"\xfd7zXZ\x00",
    "bz2": lambda h: h[:3] == b"BZh",
}
SIG_ALIAS = {
    "jpeg": "jpg", "tiff": "tif", "cr2": "tif", "nef": "tif", "arw": "tif", "dng": "tif",
    "docx": "zip", "xlsx": "zip", "pptx": "zip", "vsdx": "zip", "odt": "zip", "ods": "zip",
    "odp": "zip", "odg": "zip", "epub": "zip", "jar": "zip", "apk": "zip",
    "m4v": "mp4", "mov": "mp4", "3gp": "mp4", "3g2": "mp4", "m4a": "mp4", "heic": "mp4",
    "avif": "mp4", "cr3": "mp4", "wav": "avi", "webp": "avi", "webm": "mkv", "opus": "ogg",
    "ogv": "ogg", "doc": "ole", "xls": "ole", "ppt": "ole", "msg": "ole", "tgz": "gz",
    "tar.gz": "gz", "wmv": "asf", "wma": "asf", "db": "sqlite", "sqlite3": "sqlite",
}


def content_status(ext, head):
    """Ad ve klasörüyle bulunan dosyanın ilk baytları uzantısıyla uyuşuyor mu?"""
    if head and not head.strip(b"\x00"):
        return ST_ZEROED
    key = SIG_ALIAS.get(ext, ext)
    chk = SIG_CHECK.get(key)
    if chk and len(head) >= 16 and not chk(head):
        return ST_OVERWRITTEN
    return ST_OK


# ───────────────────────────── derin tarama: biçimler ─────────────────────────────
# Her işleyici bir Reader alır, dosya değilse None, dosyaysa sözlük döndürür:
#   size: bayt (None = bilinmiyor: bir sonraki imzaya / boş alanın sonuna kadar alınır)
#   ext, mtime, name (ad önerisi), status, cap (size None iken üst sınır)

MB = 1 << 20
GB = 1 << 30


def r_result(size, ext, **kw):
    d = dict(size=size, ext=ext, status=kw.pop("status", ST_OK))
    d.update(kw)
    return d


def exif_info(seg):
    """APP1 'Exif' bölümünden (DateTimeOriginal, model)."""
    if not seg.startswith(b"Exif\x00\x00"):
        return None, None
    t = seg[6:]
    if t[:2] == b"II":
        bo = "<"
    elif t[:2] == b"MM":
        bo = ">"
    else:
        return None, None

    def ifd(off):
        out = {}
        if off + 2 > len(t):
            return out
        n = struct.unpack_from(bo + "H", t, off)[0]
        if n > 500:
            return out
        for i in range(n):
            e = off + 2 + 12 * i
            if e + 12 > len(t):
                break
            tag, typ, cnt = struct.unpack_from(bo + "HHI", t, e)
            if typ == 2:  # ASCII
                if cnt <= 4:
                    val = t[e + 8:e + 8 + cnt]
                else:
                    o = struct.unpack_from(bo + "I", t, e + 8)[0]
                    val = t[o:o + cnt]
                out[tag] = val.split(b"\x00")[0].decode("latin-1", "replace").strip()
            elif typ == 4:
                out[tag] = struct.unpack_from(bo + "I", t, e + 8)[0]
        return out

    try:
        i0 = ifd(struct.unpack_from(bo + "I", t, 4)[0])
        date = i0.get(0x0132)
        if isinstance(i0.get(0x8769), int):
            ex = ifd(i0[0x8769])
            date = ex.get(0x9003) or ex.get(0x9004) or date
        model = i0.get(0x0110)
        return (parse_date_str(date) if isinstance(date, str) else None), model
    except struct.error:
        return None, None


JPEG_MARK = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")


def h_jpeg(r):
    pos, sof, sos, mtime = 2, False, False, None
    cap = min(r.limit, 256 * MB)
    while pos < cap:
        h = r.get(pos, 4)
        if len(h) < 2 or h[0] != 0xFF:
            return None
        m = h[1]
        if m == 0xFF:
            pos += 1
            continue
        if m == 0xD9:
            return r_result(pos + 2, "jpg", mtime=mtime) if sos and sof else None
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            pos += 2
            continue
        if len(h) < 4:
            return None
        L = be16(h, 2)
        if L < 2:
            return None
        if m == 0xE1 and mtime is None and L < 70000:
            mtime, _ = exif_info(r.get(pos + 4, L - 2))
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            sof = True
        pos += 2 + L
        if m == 0xDA:
            sos = True
            nxt = r.search(JPEG_MARK, pos, cap - pos, overlap=1)
            if nxt < 0:
                return None
            pos = nxt
    return None


def h_png(r):
    pos, first = 8, True
    while pos < min(r.limit, 1 * GB):
        h = r.get(pos, 8)
        if len(h) < 8:
            return None
        L, t = be32(h, 0), h[4:8]
        if not t.isalpha() or L > 0x7FFFFFFF or (first and t != b"IHDR"):
            return None
        first = False
        pos += 12 + L
        if t == b"IEND":
            return r_result(pos, "png")
    return None


def h_gif(r):
    h = r.get(0, 13)
    if len(h) < 13 or h[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    pos = 13
    if h[10] & 0x80:
        pos += 3 * (2 << (h[10] & 7))
    cap = min(r.limit, 256 * MB)

    def skip_sub(p):
        while p < cap:
            n = r.get(p, 1)
            if not n:
                return -1
            p += 1 + n[0]
            if n[0] == 0:
                return p
        return -1

    while pos < cap:
        b = r.get(pos, 1)
        if not b:
            return None
        if b == b"\x3b":
            return r_result(pos + 1, "gif")
        if b == b"\x21":
            pos = skip_sub(pos + 2)
        elif b == b"\x2c":
            d = r.get(pos, 10)
            if len(d) < 10:
                return None
            pos += 10
            if d[9] & 0x80:
                pos += 3 * (2 << (d[9] & 7))
            pos = skip_sub(pos + 1)  # LZW en küçük kod boyu baytı
        else:
            return None
        if pos < 0:
            return None
    return None


def h_bmp(r):
    h = r.get(0, 30)
    if len(h) < 30:
        return None
    size, off, dib = u32(h, 2), u32(h, 10), u32(h, 14)
    if dib not in (12, 40, 52, 56, 108, 124) or not 26 <= off < size or size > 512 * MB:
        return None
    w, hh = struct.unpack_from("<ii", h, 18)
    if not (0 < w < 65536 and 0 < abs(hh) < 65536):
        return None
    return r_result(size, "bmp")


def h_tiff(r):
    h = r.get(0, 16)
    if len(h) < 8:
        return None
    bo = "<" if h[:2] == b"II" else ">"
    ext = "tif"
    if h[8:10] == b"CR":
        ext = "cr2"
    elif h[2:4] in (b"RO", b"RS"):
        ext = "orf"
    elif h[2:4] == b"U\x00":
        ext = "rw2"
    first = struct.unpack_from(bo + "I", h, 4)[0]
    cap = min(r.limit, 2 * GB)
    if not 8 <= first < cap:
        return None
    tsize = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8}
    end, todo, seen, make, n_ifd = 8, [first], set(), "", 0
    while todo and n_ifd < 64:
        off = todo.pop()
        if off in seen or not 8 <= off < cap:
            continue
        seen.add(off)
        n_ifd += 1
        cnt_b = r.get(off, 2)
        if len(cnt_b) < 2:
            return None
        n = struct.unpack_from(bo + "H", cnt_b)[0]
        if not 0 < n < 1000:
            if n_ifd == 1:
                return None
            continue
        ents = r.get(off + 2, 12 * n + 4)
        if len(ents) < 12 * n + 4:
            return None
        end = max(end, off + 2 + 12 * n + 4)
        arrays = {}
        for i in range(n):
            tag, typ, cnt = struct.unpack_from(bo + "HHI", ents, 12 * i)
            sz = tsize.get(typ, 1) * cnt
            if typ not in tsize:
                if n_ifd == 1 and i < 3:
                    return None
                continue
            if sz > 4:
                vo = struct.unpack_from(bo + "I", ents, 12 * i + 8)[0]
                if vo + sz <= cap:
                    end = max(end, vo + sz)
                raw = (vo, sz)
            else:
                raw = (None, ents[12 * i + 8:12 * i + 12])
            if tag in (273, 279, 324, 325, 513, 514, 330, 34665, 34853, 271, 50706) and typ in (2, 3, 4, 13):
                arrays[tag] = (typ, cnt, raw)
        nxt = struct.unpack_from(bo + "I", ents, 12 * n)[0]
        if nxt:
            todo.append(nxt)

        def values(tag):
            typ, cnt, (vo, data) = arrays[tag]
            if vo is not None:
                if cnt > 100000:
                    return []
                data = r.get(vo, tsize[typ] * cnt)
            fmt = bo + ("H" if typ == 3 else "I") * cnt
            try:
                return list(struct.unpack_from(fmt, data))
            except struct.error:
                return []

        for a, b in ((273, 279), (324, 325), (513, 514)):
            if a in arrays and b in arrays:
                offs, lens = values(a), values(b)
                for o, l in zip(offs, lens):
                    if o + l <= cap:
                        end = max(end, o + l)
        for t in (330, 34665, 34853):
            if t in arrays:
                todo.extend(values(t))
        if 271 in arrays and not make:
            typ, cnt, (vo, data) = arrays[271]
            data = r.get(vo, cnt) if vo is not None else data
            make = data.split(b"\x00")[0].decode("latin-1", "replace").upper()
        if 50706 in arrays:
            ext = "dng"
    if ext == "tif":
        for key, e in (("NIKON", "nef"), ("SONY", "arw"), ("CANON", "cr2"), ("PENTAX", "pef")):
            if key in make:
                ext = e
    return r_result(end, ext)


def h_riff(r):
    h = r.get(0, 16)
    if len(h) < 16:
        return None
    form = h[8:12]
    exts = {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp", b"RMID": "mid", b"ACON": "ani"}
    if form not in exts or not h[12:16].isascii():
        return None
    size = u32(h, 4) + 8
    if size < 20 or size > r.limit:
        return None
    if form == b"AVI ":  # 1 GB üstü AVI'lerde arkadan 'AVIX' parçaları gelir
        while True:
            nx = r.get(size, 12)
            if len(nx) < 12 or nx[:4] != b"RIFF" or nx[8:12] != b"AVIX":
                break
            size += u32(nx, 4) + 8
    return r_result(size, exts[form])


ISO_BRANDS = {
    b"qt  ": "mov", b"M4A ": "m4a", b"M4B ": "m4a", b"M4P ": "m4a", b"M4V ": "m4v",
    b"M4VH": "m4v", b"M4VP": "m4v", b"heic": "heic", b"heix": "heic", b"mif1": "heic",
    b"msf1": "heic", b"hevc": "heic", b"heim": "heic", b"heis": "heic", b"avif": "avif",
    b"crx ": "cr3",
}


def h_iso(r):
    """MP4 / MOV / 3GP / M4A / HEIC: üst düzey kutuları (box) sırayla izle."""
    pos, ext, boxes, mtime, dur = 0, None, [], None, None
    while pos < r.limit:
        h = r.get(pos, 16)
        if len(h) < 8:
            break
        size, typ = be32(h, 0), h[4:8]
        if not all(0x20 <= c < 0x7F or c == 0xA9 for c in typ):
            break
        if size == 1:
            if len(h) < 16:
                break
            size = be64(h, 8)
        elif size == 0:  # "dosyanın sonuna kadar": bilinmiyor
            if typ == b"mdat":
                return r_result(None, ext or "mp4", cap=4 * GB, status=ST_PARTIAL, mtime=mtime)
            break
        if size < 8 or pos + size > r.limit:
            break
        if pos == 0:
            if typ == b"ftyp":
                brand = r.get(8, 4)
                ext = ISO_BRANDS.get(brand)
                if ext is None and brand[:3] in (b"3gp", b"3g2"):
                    ext = "3gp"
                ext = ext or "mp4"
            elif typ not in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
                return None
            else:
                ext = "mov"
        elif typ == b"ftyp":  # sonraki dosyanın başı
            break
        boxes.append(typ)
        if typ == b"moov" and size < 64 * MB:
            mh = r.get(pos + 8, 64)
            if mh[4:8] == b"mvhd":
                v = mh[8]
                if v == 0:
                    ct, ts, du = be32(mh, 12), be32(mh, 20), be32(mh, 24)
                else:
                    ct, ts, du = be64(mh, 12), be32(mh, 28), be64(mh, 32)
                if ct > 2082844800:
                    mtime = ct - 2082844800 if 315532800 < ct - 2082844800 < 4102444800 else None
                if ts:
                    dur = du / ts
        pos += size
    if not boxes:
        return None
    media = (b"moov" in boxes or b"moof" in boxes) and (b"mdat" in boxes or ext in ("heic", "avif"))
    if ext in ("heic", "avif") and b"meta" in boxes:
        media = True
    if boxes == [b"moov"] and pos <= 64 * MB and r.get(12, 4) == b"mvhd":
        # tek başına dizin: parçalı bir videonun sonu olabilir (rebuild_bifragment eşleştirir)
        ORPHAN_MOOV.setdefault(r.vol.start + r.start, (pos, 512))
    if len(boxes) < 2:
        return None
    if not media and b"mdat" not in boxes:
        return None
    return r_result(pos, ext, mtime=mtime, duration=dur,
                    status=ST_OK if media else ST_PARTIAL)


def ebml_vint(b, o, keep_marker=False):
    if o >= len(b):
        return None, 0
    first = b[o]
    for n in range(1, 9):
        if first & (0x80 >> (n - 1)):
            break
    else:
        return None, 0
    if o + n > len(b):
        return None, 0
    v = first if keep_marker else first & ((0x80 >> (n - 1)) - 1)
    allones = v == (0x80 >> (n - 1)) - 1
    for i in range(1, n):
        v = (v << 8) | b[o + i]
        allones = allones and b[o + i] == 0xFF
    if allones and not keep_marker:
        v = -1  # bilinmeyen boyut
    return v, n


def h_ebml(r):
    h = r.get(0, 64)
    hsize, n = ebml_vint(h, 4)
    if hsize is None or hsize < 0 or hsize > 60:
        return None
    hdr = h[4 + n:4 + n + hsize]
    ext = "webm" if b"webm" in hdr else "mkv" if b"matroska" in hdr else None
    if not ext:
        return None
    pos = 4 + n + hsize
    s = r.get(pos, 12)
    if s[:4] != b"\x18\x53\x80\x67":
        return None
    seg, n2 = ebml_vint(s, 4)
    if seg is None:
        return None
    if seg < 0:
        return r_result(None, ext, cap=4 * GB, status=ST_PARTIAL)
    end = pos + 4 + n2 + seg
    if end > r.limit:
        return None
    return r_result(end, ext)


ASF_HEADER = b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c"
ASF_FILEPROPS = b"\xa1\xdc\xab\x8c\x47\xa9\xcf\x11\x8e\xe4\x00\xc0\x0c\x20\x53\x65"
ASF_VIDEO = b"\xc0\xef\x19\xbc\x4d\x5b\xcf\x11\xa8\xfd\x00\x80\x5f\x5c\x44\x2b"


def h_asf(r):
    h = r.get(0, 30)
    if len(h) < 30 or h[:16] != ASF_HEADER:
        return None
    hsize, nobj = u64(h, 16), u32(h, 24)
    if not 30 < hsize < 64 * MB or nobj > 1000:
        return None
    hdr = r.get(0, hsize)
    pos, fsize, mtime = 30, None, None
    for _ in range(nobj):
        if pos + 24 > len(hdr):
            break
        guid, osz = hdr[pos:pos + 16], u64(hdr, pos + 16)
        if guid == ASF_FILEPROPS and osz >= 104:
            fsize = u64(hdr, pos + 40)
            mtime = filetime(u64(hdr, pos + 48))
        if osz < 24:
            break
        pos += osz
    if not fsize or fsize > r.limit or fsize < hsize:
        return None
    return r_result(fsize, "wmv" if ASF_VIDEO in hdr else "wma", mtime=mtime)


def h_flv(r):
    h = r.get(0, 13)
    if len(h) < 13 or be32(h, 5) != 9:
        return None
    pos, tags = 13, 0
    while pos < r.limit:
        t = r.get(pos, 11)
        if len(t) < 11 or t[0] & 0x1F not in (8, 9, 18):
            break
        ds = int.from_bytes(t[1:4], "big")
        nxt = pos + 11 + ds
        prev = r.get(nxt, 4)
        if len(prev) < 4 or be32(prev, 0) != 11 + ds:
            break
        pos = nxt + 4
        tags += 1
    return r_result(pos, "flv") if tags >= 2 else None


MP3_BR = {
    (1, 1): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (1, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (1, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (2, 1): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (2, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
    (2, 3): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
MP3_SR = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def mp3_frame_len(h):
    if len(h) < 4 or h[0] != 0xFF or h[1] & 0xE0 != 0xE0:
        return 0
    ver, layer = (h[1] >> 3) & 3, (h[1] >> 1) & 3
    bri, sri, pad = h[2] >> 4, (h[2] >> 2) & 3, (h[2] >> 1) & 1
    if ver == 1 or layer == 0 or bri in (0, 15) or sri == 3:
        return 0
    v, L = (1 if ver == 3 else 2), {3: 1, 2: 2, 1: 3}[layer]
    br, sr = MP3_BR[(v, L)][bri] * 1000, MP3_SR[ver][sri]
    if L == 1:
        return (12 * br // sr + pad) * 4
    if L == 3 and v == 2:
        return 72 * br // sr + pad
    return 144 * br // sr + pad


def id3_text(tag, ver):
    """ID3v2.3/2.4 etiketinden başlık ve sanatçı."""
    out, pos = {}, 10
    while pos + 10 <= len(tag) and len(out) < 2:
        fid = tag[pos:pos + 4]
        if not fid.isalnum():
            break
        raw = tag[pos + 4:pos + 8]
        fs = (raw[0] << 21 | raw[1] << 14 | raw[2] << 7 | raw[3]) if ver == 4 else be32(raw, 0)
        if fs <= 0 or pos + 10 + fs > len(tag):
            break
        if fid in (b"TIT2", b"TPE1"):
            body = tag[pos + 10:pos + 10 + fs]
            enc = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(body[0], "latin-1")
            try:
                out[fid] = body[1:].decode(enc).strip("\x00 ").split("\x00")[0]
            except UnicodeDecodeError:
                pass
        pos += 10 + fs
    t, a = out.get(b"TIT2"), out.get(b"TPE1")
    return f"{a} - {t}" if t and a else t


def h_id3(r):
    h = r.get(0, 10)
    if len(h) < 10 or h[3] not in (2, 3, 4) or any(b & 0x80 for b in h[6:10]):
        return None
    tsize = h[6] << 21 | h[7] << 14 | h[8] << 7 | h[9]
    pos = 10 + tsize + (10 if h[5] & 0x10 else 0)
    name = id3_text(r.get(0, min(pos, 65536)), h[3]) if h[3] in (3, 4) else None
    # etiket sonrası dolgu
    pad = r.get(pos, 65536)
    k = len(pad) - len(pad.lstrip(b"\x00"))
    if 0 < k < len(pad):
        pos += k
    nx = r.get(pos, 4)
    if nx == b"fLaC":
        return r_result(None, "flac", cap=512 * MB, name=name, status=ST_PARTIAL)
    frames = 0
    cap = min(r.limit, 1 * GB)
    while pos < cap:
        fl = mp3_frame_len(r.get(pos, 4))
        if fl < 4:
            break
        pos += fl
        frames += 1
    if frames < 3:
        return None
    if r.get(pos, 3) == b"TAG":
        pos += 128
    return r_result(pos, "mp3", name=name)


def h_ogg(r):
    pos, pages, ext = 0, 0, "ogg"
    first = r.get(28, 8)
    if first.startswith(b"OpusHead"):
        ext = "opus"
    elif first.startswith(b"\x80theora"):
        ext = "ogv"
    while pos < min(r.limit, 4 * GB):
        h = r.get(pos, 27)
        if len(h) < 27 or h[:4] != b"OggS" or h[4] != 0:
            break
        nseg = h[26]
        seg = r.get(pos + 27, nseg)
        if len(seg) < nseg:
            break
        pos += 27 + nseg + sum(seg)
        pages += 1
    return r_result(pos, ext) if pages >= 2 else None


def h_flac(r):
    pos = 4
    for _ in range(64):
        h = r.get(pos, 4)
        if len(h) < 4:
            return None
        last, btype, L = h[0] & 0x80, h[0] & 0x7F, int.from_bytes(h[1:4], "big")
        if btype > 6 and btype != 127 or (pos == 4 and btype != 0):
            return None
        pos += 4 + L
        if last:
            fr = r.get(pos, 2)
            if len(fr) < 2 or fr[0] != 0xFF or fr[1] & 0xFE != 0xF8:
                return None
            return r_result(None, "flac", cap=512 * MB, status=ST_PARTIAL)
    return None


PDF_EOF = re.compile(rb"%%EOF")
PDF_MORE = re.compile(rb"[\r\n\s]*(\d+\s+\d+\s+obj|xref|%%EOF)")


def h_pdf(r):
    head = r.get(0, 64 * 1024)
    if not re.match(rb"%PDF-[12]\.\d", head):
        return None
    cap = min(r.limit, 2 * GB)
    p, end = 0, None
    while True:
        i = r.search(PDF_EOF, p, cap - p, overlap=5)
        if i < 0:
            break
        end = i + 5
        tail = r.get(end, 64)
        k = 0
        while k < min(2, len(tail)) and tail[k] in (0x0D, 0x0A):
            k += 1
        end += k
        if PDF_MORE.match(tail[k:]):  # arttırımlı güncelleme / doğrusallaştırılmış PDF devam ediyor
            p = end
            continue
        break
    mtime, name = None, None
    m = re.search(rb"/CreationDate\s*\(D:(\d{8,14})", head)
    if m:
        mtime = parse_date_str(m[1].decode())
    m = re.search(rb"/Title\s*\(([^()\\]{2,120})\)", head)
    if m and m[1].isascii():
        name = m[1].decode("ascii").strip()
    if end is None:
        return r_result(None, "pdf", cap=64 * MB, status=ST_PARTIAL, mtime=mtime, name=name)
    return r_result(end, "pdf", mtime=mtime, name=name)


ZIP_NEXT = re.compile(rb"PK(\x03\x04|\x01\x02|\x07\x08)")


def zip_xml_field(xml, tag):
    m = re.search(rb"<" + tag + rb"[^>]*>([^<]{1,200})</" + tag + rb">", xml)
    if not m:
        return None
    try:
        return m[1].decode("utf-8").strip()
    except UnicodeDecodeError:
        return None


def h_zip(r):
    pos, names, entries = 0, [], {}
    cap = min(r.limit, 8 * GB)
    end = None
    while pos < cap:
        h = r.get(pos, 46)
        sig = h[:4]
        if sig == b"PK\x03\x04" and len(h) >= 30:
            flags, method = u16(h, 6), u16(h, 8)
            csize, nl, xl = u32(h, 18), u16(h, 26), u16(h, 28)
            if nl == 0 or nl > 1024 or method not in (0, 1, 6, 8, 9, 12, 14, 93, 95, 98, 99):
                return None if not names else r_result(None, "zip", cap=pos, status=ST_PARTIAL)
            name = r.get(pos + 30, nl)
            extra = r.get(pos + 30 + nl, xl)
            if csize == 0xFFFFFFFF:  # ZIP64
                e = 0
                while e + 4 <= len(extra):
                    eid, el = u16(extra, e), u16(extra, e + 2)
                    if eid == 1 and el >= 16:
                        csize = u64(extra, e + 12)
                        break
                    e += 4 + el
            data = pos + 30 + nl + xl
            names.append(name)
            if flags & 8 and csize == 0:  # boyut veri tanımlayıcısında: sonraki imzayı ara
                q = r.search(ZIP_NEXT, data, cap - data, overlap=4)
                if q < 0:
                    return r_result(None, "zip", cap=64 * MB, status=ST_PARTIAL)
                entries[name] = (method, data, q - data)
                pos = q + 16 if r.get(q, 4) == b"PK\x07\x08" else q
                continue
            entries[name] = (method, data, csize)
            pos = data + csize
            if flags & 8:
                pos += 16 if r.get(pos, 4) == b"PK\x07\x08" else 12
        elif sig == b"PK\x01\x02" and len(h) >= 46:
            pos += 46 + u16(h, 28) + u16(h, 30) + u16(h, 32)
        elif sig == b"PK\x06\x06" and len(h) >= 12:
            pos += 12 + u64(h, 4)
        elif sig == b"PK\x06\x07":
            pos += 20
        elif sig == b"PK\x05\x05" and len(h) >= 6:
            pos += 6 + u16(h, 4)
        elif sig == b"PK\x05\x06" and len(h) >= 22:
            end = pos + 22 + u16(h, 20)
            break
        else:
            break
        if len(names) > 500000:
            break
    if not names:
        return None
    # tür
    nameset = set(names)
    ext = "zip"
    if b"[Content_Types].xml" in nameset:
        ext = "docx" if any(n.startswith(b"word/") for n in names) else \
            "xlsx" if any(n.startswith(b"xl/") for n in names) else \
            "pptx" if any(n.startswith(b"ppt/") for n in names) else \
            "vsdx" if any(n.startswith(b"visio/") for n in names) else "zip"
    elif names[0] == b"mimetype" and entries.get(b"mimetype", (1,))[0] == 0:
        _, d, c = entries[b"mimetype"]
        mt = r.get(d, min(c, 100))
        for key, e in ((b"opendocument.text", "odt"), (b"opendocument.spreadsheet", "ods"),
                       (b"opendocument.presentation", "odp"), (b"opendocument.graphics", "odg"),
                       (b"epub+zip", "epub")):
            if key in mt:
                ext = e
    elif b"AndroidManifest.xml" in nameset and b"classes.dex" in nameset:
        ext = "apk"
    elif b"META-INF/MANIFEST.MF" in nameset:
        ext = "jar"
    # başlık / tarih
    mtime, title = None, None
    meta = entries.get(b"docProps/core.xml") or entries.get(b"meta.xml")
    if meta and meta[2] < 1 * MB:
        method, d, c = meta
        raw = r.get(d, c)
        try:
            xml = zlib.decompressobj(-15).decompress(raw, 1 * MB) if method == 8 else raw
        except zlib.error:
            xml = b""
        title = zip_xml_field(xml, b"dc:title")
        dt = zip_xml_field(xml, b"dcterms:modified") or zip_xml_field(xml, b"dc:date")
        mtime = parse_date_str(dt) if dt else None
    if end is None:
        return r_result(None, ext, cap=max(pos, 1), status=ST_PARTIAL, mtime=mtime, name=title)
    return r_result(end, ext, mtime=mtime, name=title)


def h_ole(r):
    h = r.get(0, 512)
    if len(h) < 512 or u16(h, 0x1C) != 0xFFFE:
        return None
    shift = u16(h, 0x1E)
    if shift not in (9, 12):
        return None
    ss = 1 << shift
    nfat, dir1, difat1, ndifat = u32(h, 0x2C), u32(h, 0x30), u32(h, 0x44), u32(h, 0x48)
    if nfat == 0 or nfat > 100000:
        return None
    fat_secs = [u32(h, 0x4C + 4 * i) for i in range(109)]
    sec = difat1
    for _ in range(min(ndifat, 10000)):
        if sec >= 0xFFFFFFFA:
            break
        d = r.get(ss + sec * ss, ss)
        if len(d) < ss:
            return None
        fat_secs += list(struct.unpack_from("<%dI" % (ss // 4 - 1), d))
        sec = u32(d, ss - 4)
    fat_secs = [s for s in fat_secs if s < 0xFFFFFFFA][:nfat]
    fat, maxsec = [], -1
    for i, s in enumerate(fat_secs):
        d = r.get(ss + s * ss, ss)
        if len(d) < ss:
            return None
        ents = struct.unpack("<%dI" % (ss // 4), d)
        fat.extend(ents)
        for j in range(len(ents) - 1, -1, -1):
            if ents[j] != 0xFFFFFFFF:
                maxsec = max(maxsec, i * (ss // 4) + j)
                break
    if maxsec < 0:
        return None
    size = ss + (maxsec + 1) * ss
    if size > r.limit:
        return None
    # tür: kök dizindeki akış adları
    names, sec = b"", dir1
    for _ in range(16):
        if sec >= len(fat) or sec >= 0xFFFFFFFA:
            break
        names += r.get(ss + sec * ss, ss)
        sec = fat[sec]
    ext = "ole"
    for key, e in (("WordDocument", "doc"), ("Workbook", "xls"), ("Book", "xls"),
                   ("PowerPoint Document", "ppt"), ("__substg1.0_", "msg")):
        if key.encode("utf-16-le") in names:
            ext = e
            break
    if ext == "ole":
        return r_result(size, "ole", status=ST_PARTIAL)
    return r_result(size, ext)


def h_7z(r):
    h = r.get(0, 32)
    if len(h) < 32 or h[6] != 0 or zlib.crc32(h[12:32]) != u32(h, 8):
        return None
    size = 32 + u64(h, 12) + u64(h, 20)
    return r_result(size, "7z") if size <= r.limit else None


def rar5_vint(b, o):
    v, s = 0, 0
    for i in range(10):
        if o + i >= len(b):
            return None, 0
        c = b[o + i]
        v |= (c & 0x7F) << s
        s += 7
        if not c & 0x80:
            return v, i + 1
    return None, 0


def h_rar(r):
    h = r.get(0, 8)
    cap = min(r.limit, 16 * GB)
    if h[:8] == b"Rar!\x1a\x07\x01\x00":
        pos = 8
        while pos < cap:
            b = r.get(pos, 32)
            hs, n1 = rar5_vint(b, 4)
            if hs is None or hs == 0 or hs > 2 * MB:
                break
            hdr = r.get(pos + 4 + n1, hs)
            if zlib.crc32(r.get(pos + 4, n1 + hs)) != u32(b, 0):
                break
            htype, k = rar5_vint(hdr, 0)
            hflags, k2 = rar5_vint(hdr, k)
            o = k + k2
            if hflags & 1:
                _, k3 = rar5_vint(hdr, o)
                o += k3
            dsize = 0
            if hflags & 2:
                dsize, _ = rar5_vint(hdr, o)
            pos += 4 + n1 + hs + (dsize or 0)
            if htype == 5:
                return r_result(pos, "rar")
        return r_result(pos, "rar", status=ST_PARTIAL) if pos > 8 else None
    if h[:7] == b"Rar!\x1a\x07\x00":
        pos, blocks = 7, 0
        while pos < cap:
            b = r.get(pos, 32)
            if len(b) < 7:
                break
            typ, flags, hsize = b[2], u16(b, 3), u16(b, 5)
            if not 0x72 <= typ <= 0x7B or hsize < 7:
                break
            add = 0
            if flags & 0x8000 or typ == 0x74:
                add = u32(b, 7)
                if typ == 0x74 and flags & 0x100:
                    add += u32(r.get(pos + 32, 4), 0) << 32
            pos += hsize + add
            blocks += 1
            if typ == 0x7B:
                return r_result(pos, "rar")
        return r_result(pos, "rar", status=ST_PARTIAL) if blocks > 1 else None
    return None


def h_stream(r, kind):
    """gzip / xz / bzip2: sıkıştırılmış akışı sonuna kadar aç → tam boyut."""
    name = None
    if kind == "gz":
        h = r.get(0, 512)
        if len(h) < 10 or h[2] != 8 or h[3] & 0xE0:
            return None
        if h[3] & 8:  # FNAME
            p = 10 + (2 + u16(h, 10) if h[3] & 4 else 0)
            e = h.find(b"\x00", p)
            if e > p:
                name = h[p:e].decode("latin-1")
        d = zlib.decompressobj(31)
    elif kind == "xz":
        d = lzma.LZMADecompressor(lzma.FORMAT_XZ)
    else:
        d = bz2.BZ2Decompressor()
    cap = min(r.limit, 4 * GB)
    pos, head = 0, b""
    try:
        while pos < cap:
            blk = r.get(pos, 1 * MB)
            if not blk:
                break
            data = blk
            while True:
                out = d.decompress(data, 1 * MB)
                if len(head) < 1024:
                    head += out[:1024]
                if d.eof:
                    end = pos + len(blk) - len(d.unused_data)
                    ext = kind
                    if kind == "gz" and len(head) >= 262 and head[257:262] == b"ustar":
                        ext = "tar.gz"
                        if name and name.endswith(".tar"):
                            name = name[:-4]
                    return r_result(end, ext, name=name)
                if kind == "gz":
                    if not d.unconsumed_tail:
                        break
                    data = d.unconsumed_tail
                else:
                    if d.needs_input:
                        break
                    data = b""
            pos += len(blk)
    except (zlib.error, lzma.LZMAError, OSError, EOFError):
        return None
    return None


def tar_header_ok(h):
    if len(h) < 512 or h[257:262] != b"ustar":
        return False
    try:
        chk = int(h[148:156].split(b"\x00")[0].strip() or b"0", 8)
    except ValueError:
        return False
    return chk == sum(h[:148]) + 256 + sum(h[156:512])


def h_tar(r):
    pos, n = 0, 0
    cap = min(r.limit, 64 * GB)
    while pos < cap:
        h = r.get(pos, 512)
        if len(h) < 512:
            break
        if not h.strip(b"\x00"):
            return r_result(pos + 1024, "tar") if n else None
        if not tar_header_ok(h):
            break
        raw = h[124:136]
        if raw[0] & 0x80:
            size = int.from_bytes(raw[1:], "big")
        else:
            try:
                size = int(raw.split(b"\x00")[0].strip() or b"0", 8)
            except ValueError:
                break
        pos += 512 + (size + 511) // 512 * 512
        n += 1
    return r_result(pos, "tar", status=ST_PARTIAL) if n else None


def h_sqlite(r):
    h = r.get(0, 100)
    if len(h) < 100 or h[:16] != b"SQLite format 3\x00":
        return None
    ps = be16(h, 16)
    ps = 65536 if ps == 1 else ps
    if ps < 512 or ps & (ps - 1):
        return None
    pages = be32(h, 28)
    if pages and be32(h, 24) == be32(h, 92):
        return r_result(ps * pages, "sqlite")
    return r_result(None, "sqlite", cap=256 * MB, status=ST_PARTIAL)


def h_psd(r):
    h = r.get(0, 26)
    if len(h) < 26 or be16(h, 4) not in (1, 2) or h[6:12] != bytes(6):
        return None
    psb = be16(h, 4) == 2
    ch, hgt, wid, depth = be16(h, 12), be32(h, 14), be32(h, 18), be16(h, 22)
    if not (0 < ch <= 56 and 0 < hgt <= 300000 and 0 < wid <= 300000 and depth in (1, 8, 16, 32)):
        return None
    pos = 26
    for i in range(3):  # renk modu, kaynaklar, katmanlar
        szw = 8 if (psb and i == 2) else 4
        b = r.get(pos, szw)
        if len(b) < szw:
            return None
        pos += szw + (be64(b, 0) if szw == 8 else be32(b, 0))
    comp = r.get(pos, 2)
    if len(comp) < 2:
        return None
    pos += 2
    c = be16(comp, 0)
    if c == 0:
        pos += (wid * depth + 7) // 8 * hgt * ch
    elif c == 1:
        rows = hgt * ch
        cw = 4 if psb else 2
        tbl = r.get(pos, rows * cw)
        if len(tbl) < rows * cw:
            return None
        pos += rows * cw + sum(struct.unpack(">%d%s" % (rows, "I" if psb else "H"), tbl))
    else:
        return r_result(None, "psd", cap=512 * MB, status=ST_PARTIAL)
    return r_result(pos, "psd") if pos <= r.limit else None


MPEG_END = re.compile(rb"\x00\x00\x01\xb9")


def h_mpeg(r):
    h = r.get(0, 14)
    if len(h) < 14 or not (h[4] & 0xC4 == 0x44 or h[4] & 0xF0 == 0x20):
        return None
    e = r.search(MPEG_END, 0, min(r.limit, 4 * GB), overlap=4)
    if e < 0:
        return r_result(None, "mpg", cap=1 * GB, status=ST_PARTIAL)
    return r_result(e + 4, "mpg")


def W(b):
    return int.from_bytes(b, sys.byteorder)


# (kelime ofseti, 4 baytlık imza) → işleyici. Kelime ofseti: imzanın sektör içindeki yeri.
SIGNATURES = {0: {}, 4: {}, 256: {}}


def _sig(off, b, fn):
    SIGNATURES[off][W(b)] = fn


for _m in list(range(0xE0, 0xF0)) + [0xDB, 0xC0, 0xC2, 0xC4, 0xFE]:
    _sig(0, b"\xff\xd8\xff" + bytes([_m]), h_jpeg)
_sig(0, b"\x89PNG", h_png)
_sig(0, b"GIF8", h_gif)
for _b in (b"II*\x00", b"MM\x00*", b"IIRO", b"IIRS", b"IIU\x00"):
    _sig(0, _b, h_tiff)
_sig(0, b"RIFF", h_riff)
for _t in (b"ftyp", b"moov", b"mdat", b"wide"):
    _sig(4, _t, h_iso)
_sig(0, b"\x1a\x45\xdf\xa3", h_ebml)
_sig(0, ASF_HEADER[:4], h_asf)
_sig(0, b"FLV\x01", h_flv)
for _v in (2, 3, 4):
    _sig(0, b"ID3" + bytes([_v]), h_id3)
_sig(0, b"OggS", h_ogg)
_sig(0, b"fLaC", h_flac)
_sig(0, b"%PDF", h_pdf)
_sig(0, b"PK\x03\x04", h_zip)
_sig(0, b"\xd0\xcf\x11\xe0", h_ole)
_sig(0, b"7z\xbc\xaf", h_7z)
_sig(0, b"Rar!", h_rar)
for _f in range(0, 0x20):
    _sig(0, b"\x1f\x8b\x08" + bytes([_f]), lambda r: h_stream(r, "gz"))
_sig(0, b"\xfd7zX", lambda r: h_stream(r, "xz"))
for _l in b"123456789":
    _sig(0, b"BZh" + bytes([_l]), lambda r: h_stream(r, "bz2"))
_sig(256, b"\x00ust", h_tar)
_sig(0, b"SQLi", h_sqlite)
_sig(0, b"8BPS", h_psd)
_sig(0, b"\x00\x00\x01\xba", h_mpeg)

# 4 bayttan kısa imzalar: düzenli ifadeyle aranır
REGEX_SIGS = [
    (re.compile(rb"BM.{4}\x00\x00\x00\x00.{4}[\x0c\x28\x34\x38\x6c\x7c]\x00\x00\x00", re.S), h_bmp),
]

_SIG_KEYS = {off: frozenset(t) for off, t in SIGNATURES.items()}


def find_candidates(buf, base, align):
    """Hizalı ofsetlerdeki imza adayları: [(ofset, işleyici)], sıralı."""
    L = len(buf) - len(buf) % 4
    if L < 4:
        return []
    mv = memoryview(buf)[:L].cast("I")
    step = max(1, align // 4)
    out = []
    for woff, table in SIGNATURES.items():
        words = mv[woff // 4::step].tolist()
        hits = _SIG_KEYS[woff].intersection(words)
        if hits:
            for i, w in enumerate(words):
                if w in hits:
                    out.append((base + i * align, table[w]))
    for rx, fn in REGEX_SIGS:
        for m in rx.finditer(buf):
            if m.start() % align == 0:
                out.append((base + m.start(), fn))
    mv.release()
    out.sort(key=lambda x: x[0])
    return out


UNNAMED_DIR = "Adı bulunamayanlar"
RB_DIR = "Geri Dönüşüm Kutusu (Windows)"


class BytesVolume:
    """Bellekteki veriyi Volume gibi okumak için (NTFS kaydının içindeki küçük dosyalar)."""

    def __init__(self, data):
        self.data, self.start, self.size, self.label = data, 0, len(data), ""

    def read(self, off, n):
        return self.data[off:off + n] if 0 <= off < self.size else b""

    def drop(self, off, n):
        pass


def identify(vol, off):
    """off'ta başlayan verinin türünü imzasından tanı → işleyici sonucu ya da None."""
    head = vol.read(off, 512)
    if len(head) < 8:
        return None
    for woff, table in SIGNATURES.items():
        if len(head) >= woff + 4:
            fn = table.get(W(head[woff:woff + 4]))
            if fn:
                try:
                    res = fn(Reader(vol, off))
                except Exception:
                    res = None
                if res:
                    return res
    for rx, fn in REGEX_SIGS:
        if rx.match(head):
            res = fn(Reader(vol, off))
            if res:
                return res
    return None


def trim_zeros(vol, start, size):
    """Tahmini boyutlu dosyanın sonundaki tamamen sıfır blokları at."""
    end = start + size
    while end - start > 4096:
        blk = vol.read(end - 65536 if end - 65536 > start else start, min(65536, end - start))
        s = blk.rstrip(b"\x00")
        if len(s) == len(blk):
            break
        end -= len(blk) - len(s)
        if s:
            break
    return max(end - start, 1)


class Carver:
    def __init__(self, emit, stop, progress):
        self.emit, self.stop, self.progress = emit, stop, progress
        self.counter = {}

    def name_for(self, res, ext):
        base = res.get("name")
        if base:
            base = safe_name(base)
        else:
            n = self.counter.get(ext, 0) + 1
            self.counter[ext] = n
            mt = res.get("mtime")
            if mt:
                base = time.strftime("%Y-%m-%d %H.%M.%S", time.localtime(mt))
            else:
                base = f"{category(ext).lower().replace('ğ', 'g').replace('ş', 's').replace('ç', 'c').replace('ö', 'o')}_{n:05d}"
        if not base.lower().endswith("." + ext):
            base += "." + ext
        return base

    def add(self, vol, off, res, size, root):
        ext = res["ext"]
        ok, dims = FILTER.keep(ext, size, lambda n: vol.read(off, min(n, size)))
        if not ok:
            return
        f = make_found(name=self.name_for(res, ext), root=root, dir="", size=size, ext=ext,
                       mtime=res.get("mtime"), origin="carve", status=res.get("status", ST_OK),
                       extents=[(vol.start + off, size)], offset=vol.start + off,
                       note=("Süre: %d sn" % res["duration"]) if res.get("duration") else "",
                       w=dims[0] if dims else None, h=dims[1] if dims else None)
        register(f)
        self.emit("file", **f.to_event())

    def run(self, vol, runs, align, known, root, done_before):
        """runs: [(başlangıç, uzunluk)] taranacak alanlar (bölüm ofseti). known: {başlangıç: boyut}
        hızlı taramada zaten bulunan dosyalar (tekrar listelenmez, atlanır)."""
        skip_until = 0
        done = 0
        pending = None  # (ofset, sonuç, üst sınır)
        CH = max(align, (16 * MB // align) * align)

        def close_pending(at):
            nonlocal pending
            if pending:
                poff, pres, pcap = pending
                size = min(at, poff + pcap) - poff
                if size > 0:
                    size = trim_zeros(vol, poff, size) if size > 4096 else size
                    self.add(vol, poff, pres, size, root)
                pending = None

        for rs, rl in runs:
            if self.stop.is_set():
                break
            if rs % align:  # hizala
                k = align - rs % align
                rs, rl = rs + k, rl - k
            run_end = rs + rl
            pos = rs
            while pos < run_end and not self.stop.is_set():
                n = min(CH, run_end - pos)
                buf = vol.read(pos, n)
                for off, fn in find_candidates(buf, pos, align):
                    if off < skip_until:
                        continue
                    if off in known:
                        close_pending(off)
                        skip_until = off + max(known[off], 1)
                        continue
                    try:
                        res = fn(Reader(vol, off))
                    except Exception:  # bozuk veri işleyiciyi şaşırtabilir: aday geçilir
                        res = None
                    if not res:
                        continue
                    close_pending(off)
                    if res["size"] is None:
                        pending = (off, res, res.get("cap", 64 * MB))
                        skip_until = off + align
                    else:
                        size = res["size"]
                        if size <= 0:
                            continue
                        self.add(vol, off, res, size, root)
                        skip_until = off + size
                # video dizinleri (moov) dosyanın içinde herhangi bir baytta başlar, küme sınırında
                # değil: parçalı videoların sonu için hizasız aranır (bulunan dosyaların içi hariç)
                i = buf.find(b"mvhd")
                while i >= 0:
                    o = pos + i - 12
                    if i >= 12 and buf[i - 8:i - 4] == b"moov" and o >= skip_until:
                        bsz = be32(buf, i - 12)
                        if 108 <= bsz <= 64 * MB:
                            ORPHAN_MOOV.setdefault(vol.start + o, (bsz, align))
                    i = buf.find(b"mvhd", i + 4)
                vol.drop(pos, n)
                if TEST_SLOW:
                    time.sleep(TEST_SLOW)
                done += n
                pos += n
                self.progress(done_before + done)
            close_pending(run_end)
        close_pending(vol.size)
        return done


# ───────────────────────────── dosya sistemleri ─────────────────────────────


def bitmap_free_runs(bm, nbits, unit_off, unit_size, first_index=0):
    """Bit eşlemindeki 0 bitlerinin oluşturduğu sürekli alanlar → [(bayt ofseti, uzunluk)].
    Bit i, birim (first_index + i)'ye karşılık gelir; birim k'nin ofseti unit_off + k*unit_size."""
    runs = []
    CH = 4096
    cur_s = cur_e = None
    for co in range(0, len(bm), CH):
        nb = min(CH * 8, nbits - co * 8)
        if nb <= 0:
            break
        v = int.from_bytes(bm[co:co + CH], "little")
        free = ~v & ((1 << nb) - 1)
        if not free:
            continue
        bits = format(free, "b").zfill(nb)[::-1]  # bit 0 başta
        for m in re.finditer("1+", bits):
            s, e = co * 8 + m.start(), co * 8 + m.end()
            if cur_e == s:
                cur_e = e
            else:
                if cur_s is not None:
                    runs.append((cur_s, cur_e))
                cur_s, cur_e = s, e
    if cur_s is not None:
        runs.append((cur_s, cur_e))
    return [(unit_off + (s + first_index) * unit_size, (e - s) * unit_size) for s, e in runs]


def bits_any_set(bm, start, count):
    if count <= 0:
        return False
    sb, eb = start >> 3, (start + count + 7) >> 3
    chunk = bm[sb:eb]
    if not chunk:
        return False
    v = (int.from_bytes(chunk, "little") >> (start & 7)) & ((1 << count) - 1)
    return v != 0


def merge_runs(runs, min_len=0):
    out = []
    for s, l in sorted(runs):
        if out and out[-1][0] + out[-1][1] >= s:
            ps, pl = out[-1]
            out[-1] = (ps, max(ps + pl, s + l) - ps)
        else:
            out.append((s, l))
    return [(s, l) for s, l in out if l >= min_len]


class FsBase:
    named = False      # silinen dosyaları adıyla bulabiliyor mu
    kind = "?"
    label = ""
    cs = 512           # küme / blok boyutu (derin tarama hizası)

    def free_runs(self):
        return None    # None = bilinmiyor → tüm alan taranır

    def deleted_files(self, progress, stop):
        return []


class FatFS(FsBase):
    named = True

    def __init__(self, vol):
        self.vol = vol
        b = vol.read(0, 512)
        bps, spc, rsv, nf = u16(b, 11), b[13], u16(b, 14), b[16]
        rootent, ts16, fsz16, ts32, fsz32 = u16(b, 17), u16(b, 19), u16(b, 22), u32(b, 32), u32(b, 36)
        if bps not in (512, 1024, 2048, 4096) or spc == 0 or spc & (spc - 1) or rsv == 0 or nf not in (1, 2):
            raise ValueError("FAT değil")
        fatsz, total = fsz16 or fsz32, ts16 or ts32
        rootsecs = (rootent * 32 + bps - 1) // bps
        datasec = rsv + nf * fatsz + rootsecs
        self.nclusters = (total - datasec) // spc
        self.bits = 12 if self.nclusters < 4085 else 16 if self.nclusters < 65525 else 32
        self.kind = "FAT%d" % self.bits
        self.cs = bps * spc
        self.data_off = datasec * bps
        self.fat = vol.read(rsv * bps, fatsz * bps)
        if self.bits == 32:
            self.root_cluster = u32(b, 44)
            self.label = b[71:82].decode("latin-1").strip()
        else:
            self.root_cluster = None
            self.root_off, self.root_len = (rsv + nf * fatsz) * bps, rootent * 32
            self.label = b[43:54].decode("latin-1").strip()
        if self.label in ("NO NAME", ""):
            self.label = ""

    def entry(self, n):
        if self.bits == 32:
            o = 4 * n
            return u32(self.fat, o) & 0x0FFFFFFF if o + 4 <= len(self.fat) else 0x0FFFFFFF
        if self.bits == 16:
            o = 2 * n
            return u16(self.fat, o) if o + 2 <= len(self.fat) else 0xFFFF
        o = n + n // 2
        if o + 2 > len(self.fat):
            return 0xFFF
        v = u16(self.fat, o)
        return v >> 4 if n & 1 else v & 0xFFF

    def eoc(self, v):
        return v >= {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[self.bits]

    def chain(self, c, limit=1 << 22):
        out, seen = [], set()
        while 2 <= c < self.nclusters + 2 and c not in seen and len(out) < limit:
            seen.add(c)
            out.append(c)
            n = self.entry(c)
            if n < 2 or self.eoc(n):
                break
            c = n
        return out

    def coff(self, c):
        return self.data_off + (c - 2) * self.cs

    def allocated(self, c, n):
        if self.bits == 32:
            seg = self.fat[4 * c:4 * (c + n)]
            return seg.count(0) != len(seg)
        if self.bits == 16:
            seg = self.fat[2 * c:2 * (c + n)]
            return seg.count(0) != len(seg)
        return any(self.entry(k) for k in range(c, c + n))

    def free_runs(self):
        if self.bits == 12:
            runs, s = [], None
            for c in range(2, self.nclusters + 2):
                if self.entry(c) == 0:
                    s = c if s is None else s
                elif s is not None:
                    runs.append((s, c))
                    s = None
            if s is not None:
                runs.append((s, self.nclusters + 2))
        else:
            w = self.bits // 8
            fat = self.fat[:(self.nclusters + 2) * w]
            runs = []
            for m in re.finditer(rb"\x00+", fat):
                s = (m.start() + w - 1) // w
                e = m.end() // w
                s = max(s, 2)
                if e > s:
                    runs.append((s, e))
        return [(self.coff(s), (e - s) * self.cs) for s, e in runs]

    def read_dir(self, cluster, deleted):
        if cluster is None:
            return self.vol.read(self.root_off, self.root_len)
        if not deleted:
            cl = self.chain(cluster, limit=65536)
            return b"".join(self.vol.read(self.coff(c), self.cs) for c in cl)
        # silinmiş klasör: zinciri yok, ardışık kümeler varsayılır
        first = self.vol.read(self.coff(cluster), self.cs)
        if first[:11] != b".          " or first[32:43] != b"..         ":
            return b""
        data = first
        for k in range(1, 64):
            if b"\x00" * 32 in [data[i:i + 32] for i in range(len(data) - self.cs, len(data), 32)][:1] \
                    or self.allocated(cluster + k, 1):
                break
            nxt = self.vol.read(self.coff(cluster + k), self.cs)
            data += nxt
            if nxt[:1] == b"\x00":
                break
        return data

    @staticmethod
    def sfn_checksum(n11):
        s = 0
        for c in n11:
            s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
        return s

    def deleted_files(self, progress, stop):
        out = []
        stack = [(self.root_cluster, "", False)]
        seen_dirs = set()
        while stack and not stop.is_set():
            cl, path, parent_del = stack.pop()
            key = (cl, parent_del)
            if key in seen_dirs:
                continue
            seen_dirs.add(key)
            data = self.read_dir(cl, parent_del)
            lfn = []
            for i in range(0, len(data) - 31, 32):
                e = data[i:i + 32]
                if e[0] == 0:
                    break
                attr = e[11]
                if attr == 0x0F:
                    lfn.append(e)
                    continue
                parts, lfn = lfn, []
                deleted = e[0] == 0xE5
                if attr & 0x08 or e[:2] in (b". ", b".."):
                    continue
                if attr & 0xC0:  # geçersiz öznitelik: çöp
                    continue
                base, ext = e[0:8], e[8:11]
                long_name = None
                if parts:
                    chars = b""
                    ok = True
                    for p in reversed(parts):
                        if p[13] != parts[0][13]:
                            ok = False
                        chars += p[1:11] + p[14:26] + p[28:32]
                    if ok:
                        cks = parts[0][13]
                        if deleted:
                            ok = any(self.sfn_checksum(bytes([c]) + e[1:11]) == cks for c in range(0x20, 0x7F))
                        else:
                            ok = self.sfn_checksum(e[0:11]) == cks
                    if ok:
                        long_name = chars.decode("utf-16-le", "replace").split("\x00")[0]
                if long_name:
                    name = long_name
                else:
                    b0 = base.decode("latin-1").rstrip()
                    if deleted:
                        b0 = "_" + b0[1:]
                    x = ext.decode("latin-1").rstrip()
                    name = b0 + ("." + x if x else "")
                    if e[12] & 0x08:
                        name = name.lower() if not x else name.split(".")[0].lower() + "." + x
                if not name.isprintable():
                    continue
                first = (u16(e, 20) << 16 if self.bits == 32 else 0) | u16(e, 26)
                size = u32(e, 28)
                is_del = deleted or parent_del
                if attr & 0x10:
                    if 2 <= first < self.nclusters + 2:
                        stack.append((first, path + "/" + name, is_del))
                    continue
                if not is_del or size == 0 or not 2 <= first < self.nclusters + 2:
                    continue
                n = (size + self.cs - 1) // self.cs
                if first + n > self.nclusters + 2:
                    continue
                if not deleted:  # silinmiş klasörün içindeki silinmemiş görünen kayıt: zincir var mı
                    cl_list = self.chain(first)
                    contiguous = len(cl_list) >= n and cl_list[:n] == list(range(first, first + n))
                else:
                    contiguous = True
                extents = [(self.vol.start + self.coff(first), size)]
                status = ST_OK
                if deleted and self.allocated(first, n):
                    status = ST_OVERWRITTEN
                elif not contiguous:
                    status = ST_OVERWRITTEN
                out.append(dict(name=name, dir=path, size=size, ext=ext_of(name), extents=extents,
                                mtime=dos_time(u16(e, 24), u16(e, 22)), status=status,
                                offset=extents[0][0]))
            progress(len(seen_dirs))
        return out


class ExFatFS(FsBase):
    named = True
    kind = "exFAT"

    def __init__(self, vol):
        self.vol = vol
        b = vol.read(0, 512)
        bps, spc = 1 << b[0x6C], 1 << b[0x6D]
        self.cs = bps * spc
        self.fat_off, fat_len = u32(b, 0x50) * bps, u32(b, 0x54) * bps
        self.heap = u32(b, 0x58) * bps
        self.ncl = u32(b, 0x5C)
        self.root = u32(b, 0x60)
        self.fat = vol.read(self.fat_off, min(fat_len, (self.ncl + 2) * 4))
        self.bitmap = b""
        self.label = ""
        root = self.read_chain(self.root)
        for i in range(0, len(root) - 31, 32):
            e = root[i:i + 32]
            if e[0] == 0x81 and not self.bitmap:
                self.bitmap = self.read_contig_or_chain(u32(e, 20), u64(e, 24), False)
            elif e[0] == 0x83:
                self.label = e[2:2 + 2 * min(e[1], 11)].decode("utf-16-le", "replace")
            elif e[0] == 0:
                break

    def coff(self, c):
        return self.heap + (c - 2) * self.cs

    def fat_entry(self, c):
        o = 4 * c
        return u32(self.fat, o) if o + 4 <= len(self.fat) else 0xFFFFFFFF

    def chain(self, c, limit=1 << 22):
        out, seen = [], set()
        while 2 <= c < self.ncl + 2 and c not in seen and len(out) < limit:
            seen.add(c)
            out.append(c)
            c = self.fat_entry(c)
        return out

    def read_chain(self, c, limit=65536):
        return b"".join(self.vol.read(self.coff(x), self.cs) for x in self.chain(c, limit))

    def read_contig_or_chain(self, c, length, contig):
        if contig:
            return self.vol.read(self.coff(c), length)
        return self.read_chain(c)[:length]

    def allocated(self, c, n):
        return bits_any_set(self.bitmap, c - 2, n)

    def free_runs(self):
        if not self.bitmap:
            return None
        return bitmap_free_runs(self.bitmap, self.ncl, self.heap, self.cs, 0)

    def deleted_files(self, progress, stop):
        out = []
        stack = [(self.root, 0, False, "", False)]  # küme, uzunluk, ardışık mı, yol, silinmiş mi
        seen = set()
        while stack and not stop.is_set():
            cl, length, contig, path, pdel = stack.pop()
            if (cl, pdel) in seen or not 2 <= cl < self.ncl + 2:
                continue
            seen.add((cl, pdel))
            if cl == self.root:
                data = self.read_chain(cl)
            elif pdel:
                data = self.vol.read(self.coff(cl), min(length, 4 * MB))
            else:
                data = self.read_contig_or_chain(cl, min(length, 64 * MB), contig)
            i = 0
            while i + 32 <= len(data):
                t = data[i]
                if t == 0:
                    break
                if t not in (0x85, 0x05):
                    i += 32
                    continue
                e = data[i:i + 32]
                n2 = e[1]
                deleted = t == 0x05
                sets = [data[i + 32 * k:i + 32 * (k + 1)] for k in range(1, n2 + 1)]
                if n2 < 2 or len(sets) < n2 or len(sets[-1]) < 32:
                    i += 32
                    continue
                st = sets[0]
                if st[0] & 0x7F != 0x40 or (st[0] & 0x80) != (0 if deleted else 0x80):
                    i += 32
                    continue
                name_len = st[3]
                name = b"".join(s[2:32] for s in sets[1:] if s[0] & 0x7F == 0x41)
                name = name[:2 * name_len].decode("utf-16-le", "replace")
                flags, first, dlen = st[1], u32(st, 20), u64(st, 24)
                attrs = u16(e, 4)
                ts = u32(e, 12)
                mtime = dos_time(ts >> 16, ts & 0xFFFF)
                i += 32 * (n2 + 1)
                is_del = deleted or pdel
                if not name or not name.isprintable():
                    continue
                if attrs & 0x10:
                    stack.append((first, dlen, bool(flags & 2), path + "/" + name, is_del))
                    continue
                if not is_del or dlen == 0 or not 2 <= first < self.ncl + 2:
                    continue
                n = (dlen + self.cs - 1) // self.cs
                status = ST_OK
                extents = None
                if not flags & 2:  # FAT zinciri hâlâ duruyorsa onu kullan (parçalı dosya)
                    ch = self.chain(first, limit=n + 1)
                    if len(ch) == n and ch != list(range(first, first + n)):
                        extents = self.chain_extents(ch, dlen)
                if extents is None:
                    extents = [(self.vol.start + self.coff(first), dlen)]
                    if first + n > self.ncl + 2:
                        continue
                if deleted and self.allocated(first, n):
                    status = ST_OVERWRITTEN
                out.append(dict(name=name, dir=path, size=dlen, ext=ext_of(name), extents=extents,
                                mtime=mtime, status=status, offset=extents[0][0]))
            progress(len(seen))
        return out

    def chain_extents(self, ch, size):
        ext, rem = [], size
        for c in ch:
            o = self.vol.start + self.coff(c)
            take = min(self.cs, rem)
            if ext and ext[-1][0] + ext[-1][1] == o:
                ext[-1] = (ext[-1][0], ext[-1][1] + take)
            else:
                ext.append((o, take))
            rem -= take
            if rem <= 0:
                break
        return ext


class NtfsFS(FsBase):
    named = True
    kind = "NTFS"

    def __init__(self, vol):
        self.vol = vol
        b = vol.read(0, 512)
        self.bps = u16(b, 11)
        spc = b[13]
        if spc > 128:
            spc = 1 << (256 - spc)
        self.cs = self.bps * spc
        if not self.cs or self.bps not in (512, 1024, 2048, 4096):
            raise ValueError("NTFS değil")
        c = struct.unpack_from("b", b, 0x40)[0]
        self.rs = c * self.cs if c > 0 else 1 << (-c)
        self.nclusters = u64(b, 0x28) * self.bps // self.cs
        rec0 = self.fixup(vol.read(u64(b, 0x30) * self.cs, self.rs))
        if rec0 is None:
            raise ValueError("$MFT okunamadı")
        d = self.data_attr(rec0)
        if not d or d[0] != "runs":
            raise ValueError("$MFT verisi yok")
        self.mft_runs, self.mft_size = d[1], d[2]
        self.bitmap = b""
        self.label = ""
        rec6 = self.record(6)
        if rec6:
            d6 = self.data_attr(rec6)
            if d6 and d6[0] == "runs":
                self.bitmap = self.read_runs(d6[1], d6[2])
        rec3 = self.record(3)
        if rec3:
            for t, a in self.attrs(rec3):
                if t == 0x60 and a[8] == 0:
                    self.label = a[u16(a, 0x14):u16(a, 0x14) + u32(a, 0x10)].decode("utf-16-le", "replace")

    def fixup(self, rec, magic=b"FILE"):
        if len(rec) < 48 or rec[:4] != magic:
            return None
        uso, usc = u16(rec, 4), u16(rec, 6)
        if usc < 2 or uso + 2 * usc > len(rec) or len(rec) % (usc - 1):
            return None
        stride = len(rec) // (usc - 1)
        usn = rec[uso:uso + 2]
        buf = bytearray(rec)
        for i in range(1, usc):
            e = i * stride
            if buf[e - 2:e] != usn:
                return None
            buf[e - 2:e] = rec[uso + 2 * i:uso + 2 * i + 2]
        return bytes(buf)

    @staticmethod
    def attrs(rec):
        off = u16(rec, 0x14)
        while off + 8 <= len(rec):
            t = u32(rec, off)
            if t == 0xFFFFFFFF:
                break
            L = u32(rec, off + 4)
            if L < 16 or off + L > len(rec):
                break
            yield t, rec[off:off + L]
            off += L

    @staticmethod
    def decode_runs(rl):
        runs, pos, lcn = [], 0, 0
        while pos < len(rl) and rl[pos]:
            h = rl[pos]
            ls, os_ = h & 15, h >> 4
            pos += 1
            if ls == 0 or pos + ls + os_ > len(rl):
                break
            length = int.from_bytes(rl[pos:pos + ls], "little")
            pos += ls
            if os_ == 0:
                runs.append((None, length))
            else:
                lcn += int.from_bytes(rl[pos:pos + os_], "little", signed=True)
                pos += os_
                runs.append((lcn, length))
        return runs

    def data_attr(self, rec, ext_attrs=()):
        """İsimsiz $DATA: ('res', bayt, boyut, bayraklar) ya da ('runs', [(lcn, n)], boyut, bayraklar)."""
        pieces = []
        for t, a in list(self.attrs(rec)) + [(0x80, x) for x in ext_attrs]:
            if t != 0x80 or a[9] != 0:
                continue
            flags = u16(a, 12)
            if a[8] == 0:
                clen, coff = u32(a, 0x10), u16(a, 0x14)
                return ("res", a[coff:coff + clen], clen, flags)
            pieces.append((u64(a, 0x10), u64(a, 0x30), self.decode_runs(a[u16(a, 0x20):]), flags))
        if not pieces:
            return None
        pieces.sort(key=lambda p: p[0])
        runs = [r for p in pieces for r in p[2]]
        return ("runs", runs, pieces[0][1], pieces[0][3])

    def read_runs(self, runs, size):
        out, rem = bytearray(), size
        for lcn, n in runs:
            if rem <= 0:
                break
            take = min(n * self.cs, rem)
            out += bytes(take) if lcn is None else self.vol.read(lcn * self.cs, take)
            rem -= take
        return bytes(out)

    def record(self, i):
        pos = i * self.rs
        for lcn, n in self.mft_runs:
            if lcn is None:
                pos -= n * self.cs
                continue
            if pos < n * self.cs:
                return self.fixup(self.vol.read(lcn * self.cs + pos, self.rs))
            pos -= n * self.cs
        return None

    def iter_records(self, stop):
        idx, remaining = 0, self.mft_size
        for lcn, n in self.mft_runs:
            run_bytes = min(n * self.cs, remaining)
            if lcn is None:
                idx += run_bytes // self.rs
                remaining -= run_bytes
                continue
            p = 0
            while p < run_bytes and not stop.is_set():
                k = min(4 * MB, run_bytes - p)
                k -= k % self.rs
                if k <= 0:
                    break
                buf = self.vol.read(lcn * self.cs + p, k)
                for j in range(0, len(buf) - self.rs + 1, self.rs):
                    yield idx, buf[j:j + self.rs]
                    idx += 1
                p += k
            remaining -= run_bytes
            if remaining <= 0:
                break

    def free_runs(self):
        if not self.bitmap:
            return None
        return bitmap_free_runs(self.bitmap, self.nclusters, 0, self.cs)

    # ── klasör dizinleri ($I30), Geri Dönüşüm Kutusu, USN günlüğü ──

    @staticmethod
    def attr_named(rec, t, name):
        for tt, a in NtfsFS.attrs(rec):
            if tt == t and a[9] == len(name) and \
                    a[u16(a, 10):u16(a, 10) + 2 * a[9]].decode("utf-16-le", "replace") == name:
                return a
        return None

    @staticmethod
    def fn_parse(c):
        """$FILE_NAME içeriği → (üst no, üst sıra, ad, ad alanı, boyut, değişme zamanı) ya da None.
        Artıklardan okunurken çöpü elemek için katı: ad düzgün UTF-16, yazdırılabilir olmalı."""
        if len(c) < 0x44 or not c[0x40] or c[0x41] > 3 or len(c) < 0x42 + 2 * c[0x40]:
            return None
        try:
            name = c[0x42:0x42 + 2 * c[0x40]].decode("utf-16-le")
        except UnicodeDecodeError:
            return None
        if not name.isprintable() or "/" in name or "\\" in name:
            return None
        ref = u64(c, 0)
        return ref & 0xFFFFFFFFFFFF, ref >> 48, name, c[0x41], u64(c, 0x30), filetime(u64(c, 0x10))

    def _node(self, buf, start, end, out):
        """Dizin düğümündeki canlı girdiler → out: (kayıt no, sıra, fn)."""
        p = start
        while p + 16 <= end:
            ref, elen, clen, flags = u64(buf, p), u16(buf, p + 8), u16(buf, p + 10), u32(buf, p + 12)
            if elen < 16 or p + elen > end:
                break
            if not flags & 2 and clen:
                fn = self.fn_parse(buf[p + 16:p + 16 + clen])
                if fn:
                    out.append((ref & 0xFFFFFFFFFFFF, ref >> 48, fn))
            if flags & 2:
                break
            p += elen

    def _slack(self, buf, a, b, dirno, out):
        """Kullanılmayan dizin alanında silinmiş girdi artıkları. Girdinin $FILE_NAME'indeki üst
        klasör numarası bu klasör olmalı (çöpü eler); girdi başlığındaki kayıt no/sıra alınır."""
        pat = (dirno & 0xFFFFFFFFFFFF).to_bytes(6, "little")
        q = buf.find(pat, a + 16)
        while 0 <= q and q + 0x44 <= b:
            h = q - 16
            if not h & 7 and h >= a:
                clen = u16(buf, h + 10)
                fn = self.fn_parse(buf[q:q + clen]) if 0x44 <= clen <= 0x242 and q + clen <= b else None
                need = 0x42 + 2 * len(fn[2]) if fn else 0
                if fn and fn[0] == dirno and clen in (need, (need + 7) & ~7):
                    ref = u64(buf, h)
                    if ref & 0xFFFFFFFFFFFF < (self.mft_size // self.rs):
                        out.append((ref & 0xFFFFFFFFFFFF, ref >> 48, fn))
            q = buf.find(pat, q + 8)

    def index_entries(self, dirno, rec=None, slack=False):
        """Klasörün dizin girdileri: [(kayıt no, sıra, fn)]. slack=True ise yalnızca silinmiş girdi
        artıkları (kullanılmayan dizin blokları, blokların ve MFT kaydının boş kuyrukları)."""
        rec = rec or self.record(dirno)
        out = []
        if rec is None:
            return out
        root = self.attr_named(rec, 0x90, "$I30")
        if root is None or root[8] != 0:
            return out
        c = root[u16(root, 0x14):u16(root, 0x14) + u32(root, 0x10)]
        if len(c) < 0x20:
            return out
        bsize = u32(c, 0x08)
        if slack:
            self._slack(rec, u32(rec, 0x18), len(rec), dirno, out)
        else:
            self._node(c, 0x10 + u32(c, 0x10), min(len(c), 0x10 + u32(c, 0x14)), out)
        alloc = self.attr_named(rec, 0xA0, "$I30")
        if alloc is None or alloc[8] != 1 or bsize not in (1024, 2048, 4096, 8192, 16384, 32768, 65536):
            return out
        size = u64(alloc, 0x30)
        if size > 256 * MB:
            return out
        data = self.read_runs(self.decode_runs(alloc[u16(alloc, 0x20):]), size)
        bm = self.attr_named(rec, 0xB0, "$I30")
        bmap = bm[u16(bm, 0x14):u16(bm, 0x14) + u32(bm, 0x10)] if bm is not None and bm[8] == 0 else None
        for k in range(len(data) // bsize):
            blk = self.fixup(data[k * bsize:(k + 1) * bsize], b"INDX")
            if blk is None:
                continue
            used = bmap is None or (k >> 3 < len(bmap) and bmap[k >> 3] >> (k & 7) & 1)
            eo, ln = 0x18 + u32(blk, 0x18), min(bsize, 0x18 + u32(blk, 0x1C))
            if slack:
                self._slack(blk, ln if used else eo, bsize, dirno, out)
            elif used:
                self._node(blk, eo, ln, out)
        return out

    @staticmethod
    def recycle_info(b):
        """Windows Geri Dönüşüm Kutusu $I dosyası → (asıl tam yol, silinme zamanı, boyut) ya da None.
        Sürüm 1 (Vista/7): yol sabit 520 bayt; sürüm 2 (8.1/10/11): uzunluklu yol."""
        if len(b) < 28:
            return None
        ver, size, ft = struct.unpack_from("<QQQ", b, 0)
        if ver == 1:
            raw = b[24:24 + 520]
        elif ver == 2:
            n = u32(b, 24)
            raw = b[28:28 + 2 * n] if 0 < n <= 32768 else b""
        else:
            return None
        path = raw.decode("utf-16-le", "replace").split("\x00", 1)[0]
        if len(path) < 3 or not path.isprintable():
            return None
        return path, filetime(ft), size

    def usn_names(self, stop):
        """$Extend/$UsnJrnl:$J günlüğünden ad geçmişi: {(kayıt no, sıra): (ad, üst no, üst sıra, zaman)}.
        Windows her değişikliği buraya yazar (silme dahil); günlük dolunca eskiler düşer."""
        names = {}
        try:
            ent = [e for e in self.index_entries(11) if e[2][2] == "$UsnJrnl"]
        except Exception:
            return names
        if not ent:
            return names
        rec = self.record(ent[0][0])
        a = self.attr_named(rec, 0x80, "$J") if rec else None
        if a is None or a[8] != 1:
            return names
        runs = self.decode_runs(a[u16(a, 0x20):])
        size = u64(a, 0x30)
        pos = 0
        for lcn, n in runs:
            if stop.is_set() or pos >= size:
                break
            ln = min(n * self.cs, size - pos)
            pos += ln
            if lcn is None:  # günlüğün düşen başı seyrek (boş) alan
                continue
            for o in range(0, ln, 16 * MB):
                self._usn_parse(self.vol.read(lcn * self.cs + o, min(16 * MB, ln - o)), names)
        return names

    @staticmethod
    def _usn_parse(buf, names):
        p, n = 0, len(buf)
        while p + 60 <= n:
            rl = u32(buf, p)
            if rl == 0:  # sayfa sonu dolgusu: sonraki 8 bayt hizasına
                p += 8
                continue
            major = u16(buf, p + 4)
            if rl < 60 or rl > 4096 or rl & 7 or p + rl > n or major not in (2, 3):
                p += 8
                continue
            if major == 2:
                fr, pr = u64(buf, p + 8), u64(buf, p + 16)
                ts, nl, no = u64(buf, p + 32), u16(buf, p + 56), u16(buf, p + 58)
            else:
                fr, pr = u64(buf, p + 8), u64(buf, p + 24)
                ts, nl, no = u64(buf, p + 48), u16(buf, p + 72), u16(buf, p + 74)
            if no + nl <= rl and nl:
                try:
                    name = buf[p + no:p + no + nl].decode("utf-16-le")
                except UnicodeDecodeError:
                    name = None
                if name and name.isprintable():
                    names[(fr & 0xFFFFFFFFFFFF, fr >> 48)] = (name, pr & 0xFFFFFFFFFFFF, pr >> 48, filetime(ts))
            p += rl

    def _item(self, idx, rec, ext_attrs, live=False):
        """MFT kaydının verisi → dosya sözlüğü (ad / klasör hariç) ya da None."""
        d = self.data_attr(rec, ext_attrs)
        if not d or d[2] == 0:
            return None
        kind, val, size, aflags = d
        status, note = ST_OK, ""
        if kind == "res":
            return dict(data=val, extents=[], offset=None, size=size, status=status,
                        note="MFT kaydının içinde (küçük dosya)")
        extents, rem, over = [], size, False
        for lcn, n in val:
            if rem <= 0:
                break
            take = min(n * self.cs, rem)
            if lcn is None:
                extents.append((None, take))
            else:
                if lcn + n > self.nclusters:
                    over = True
                    break
                extents.append((self.vol.start + lcn * self.cs, take))
                if not live and self.bitmap and bits_any_set(self.bitmap, lcn, n):
                    over = True
            rem -= take
        if rem > 0 and not over:
            over = True
        if over:
            status = ST_OVERWRITTEN
        if aflags & 0x0001:
            status, note = ST_COMPRESSED, "NTFS sıkıştırması: ham veri kurtarılır"
        elif aflags & 0x4000:
            status, note = ST_ENCRYPTED, "EFS ile şifreli"
        return dict(extents=extents, data=None, offset=next((o for o, _ in extents if o is not None), None),
                    size=size, status=status, note=note)

    def deleted_files(self, progress, stop):
        dirs = {}       # kayıt no → (ad, üst no, üst sıra, sıra, kullanımda)
        files = []
        lost_dirs = {}  # adı kayıtta silinmiş klasörler: kayıt no → sıra
        ext_data = {}   # temel kayıt → uzantı kayıtlarındaki $DATA öznitelikleri
        total = max(1, self.mft_size // self.rs)
        for idx, raw in self.iter_records(stop):
            if idx % 4096 == 0:
                progress(idx * 100 // total)
            if raw[:4] != b"FILE":
                continue
            rec = self.fixup(raw)
            if rec is None:
                continue
            flags, seq, base = u16(rec, 0x16), u16(rec, 0x10), u64(rec, 0x20) & 0xFFFFFFFFFFFF
            if base:
                for t, a in self.attrs(rec):
                    if t == 0x80 and a[8] == 1 and a[9] == 0:
                        ext_data.setdefault(base, []).append(a)
                continue
            inuse, isdir = flags & 1, flags & 2
            if inuse and not isdir:
                continue
            fname, parent, pseq, fn_mtime, si_mtime = None, 0, 0, None, None
            best_ns = 99
            for t, a in self.attrs(rec):
                if t == 0x30 and a[8] == 0:
                    c = a[u16(a, 0x14):u16(a, 0x14) + u32(a, 0x10)]
                    if len(c) < 0x42:
                        continue
                    ns = c[0x41]
                    rank = {1: 0, 3: 0, 0: 1, 2: 2}.get(ns, 3)
                    if rank < best_ns:
                        best_ns = rank
                        ref = u64(c, 0)
                        parent, pseq = ref & 0xFFFFFFFFFFFF, ref >> 48
                        fname = c[0x42:0x42 + 2 * c[0x40]].decode("utf-16-le", "replace")
                        fn_mtime = filetime(u64(c, 0x10))
                elif t == 0x10 and a[8] == 0:
                    c = a[u16(a, 0x14):]
                    if len(c) >= 16:
                        si_mtime = filetime(u64(c, 8))
            if fname is None:
                # Linux ntfs3 sürücüsü silerken $FILE_NAME'i de siliyor: ad ve klasör kayıtta yok
                # (aşağıda USN günlüğünde ve klasör dizinlerinin artıklarında aranır)
                if not isdir and idx >= 24 and any(t == 0x80 for t, _ in self.attrs(rec)):
                    files.append((idx, rec, None, None, None, si_mtime))
                elif isdir and idx >= 24 and not inuse:
                    lost_dirs[idx] = seq
                continue
            if isdir:
                dirs[idx] = (fname, parent, pseq, seq, bool(inuse))
            elif idx >= 24:
                files.append((idx, rec, fname, parent, pseq, si_mtime or fn_mtime))

        # ── Windows Geri Dönüşüm Kutusu: $Recycle.Bin/<SID>/$Rxxxxxx (içerik) + $Ixxxxxx (asıl yol) ──
        rb_roots = {no for no, d in dirs.items() if d[1] == 5 and d[0].casefold() == "$recycle.bin"}
        sid_dirs = {no for no, d in dirs.items() if d[1] in rb_roots}
        iinfo = {}   # (SID klasörü, ek) → (asıl yol, atılma zamanı, boyut)
        for idx, rec, fname, parent, pseq, mtime in files:  # kutu boşaltılmış: $I kaydı da silinmiş
            if fname and parent in sid_dirs and fname.startswith("$I"):
                d = self.data_attr(rec, ext_data.get(idx, ()))
                info = self.recycle_info(d[1]) if d and d[0] == "res" else None
                if info:
                    iinfo[(parent, fname[2:])] = info
        live_rb = []  # kutuda duranlar (silinmemiş)
        for sid in sid_dirs:
            if stop.is_set() or not dirs[sid][4]:
                continue
            try:
                ents = self.index_entries(sid)
            except Exception:
                continue
            for no, sq, fn in ents:
                nm = fn[2]
                if fn[3] == 2:  # DOS 8.3 adı
                    continue
                if nm.startswith("$I"):
                    rec = self.record(no)
                    if rec and u16(rec, 0x10) == sq and u16(rec, 0x16) & 1:
                        d = self.data_attr(rec, ext_data.get(no, ()))
                        info = self.recycle_info(d[1]) if d and d[0] == "res" else None
                        if info:
                            iinfo[(sid, nm[2:])] = info
                elif nm.startswith("$R"):
                    live_rb.append((sid, no, sq, nm))

        def rb_orig(sid, rname):
            """$R adı → (görünen klasör, asıl ad, not)."""
            info = iinfo.get((sid, rname[2:]))
            if not info:
                return "/" + RB_DIR, rname, "Windows Geri Dönüşüm Kutusu (asıl yeri bilinmiyor)"
            path, t, _ = info
            parts = [x for x in path.replace("/", "\\").split("\\") if x]
            if parts and len(parts[0]) == 2 and parts[0][1] == ":":
                parts = parts[1:]  # sürücü harfi (C:) klasör adı olamaz
            name = parts[-1] if parts else rname
            note = "Windows Geri Dönüşüm Kutusu · asıl yeri: %s" % path
            if t:
                note += " · atılma: %s" % time.strftime("%d.%m.%Y %H:%M", time.localtime(t))
            return "/" + "/".join([RB_DIR] + parts[:-1]), name, note

        # ── adı kayıtta silinmiş dosyalar: USN günlüğü, sonra klasör dizinlerinin artıkları ──
        try:
            usn = self.usn_names(stop)
        except Exception:
            usn = {}
        seqs = {idx: u16(rec, 0x10) for idx, rec, fname, *_ in files if fname is None}
        seqs.update(lost_dirs)
        names_for = {}  # kayıt no → (ad, üst no, üst sıra, kaynak)
        for idx, S in seqs.items():
            u = usn.get((idx, S)) or usn.get((idx, (S - 1) & 0xFFFF))
            if u:
                names_for[idx] = (u[0], u[1], u[2], "Windows USN günlüğünden")
        rest = set(seqs) - set(names_for)
        if rest and not stop.is_set():
            progress(None)
            best = {}
            for no, raw in self.iter_records(stop):
                if raw[:4] != b"FILE" or not u16(raw, 0x16) & 2:
                    continue
                rec = self.fixup(raw)
                if rec is None:
                    continue
                try:
                    ents = self.index_entries(no, rec, slack=True)
                except Exception:
                    continue
                for ref_no, sq, fn in ents:
                    if ref_no in rest and fn[3] != 2 and sq in (seqs[ref_no], (seqs[ref_no] - 1) & 0xFFFF):
                        if ref_no not in best or (fn[5] or 0) > (best[ref_no][5] or 0):
                            best[ref_no] = fn
            for ref_no, fn in best.items():
                names_for[ref_no] = (fn[2], fn[0], fn[1], "klasör dizininin artığından")
        for no, S in lost_dirs.items():
            if no in names_for:
                n = names_for.pop(no)
                dirs[no] = (n[0], n[1], n[2], S, False)

        cache = {}

        def path_of(no, pseq_ref, depth=0):
            if no == 5:
                return ""
            if no in sid_dirs:
                return "/" + RB_DIR
            key = (no, pseq_ref)
            if key in cache:
                return cache[key]
            d = dirs.get(no)
            if d is None or depth > 64 or d[4] and pseq_ref and d[3] != pseq_ref:
                u = usn.get(key) if pseq_ref and depth <= 64 else None
                if u:  # klasörün kaydı yok / yeniden kullanılmış: adı USN günlüğünde
                    p = path_of(u[1], u[2], depth + 1) + "/" + u[0]
                else:
                    p = "/Kayıp klasör %d" % no
            else:
                name, pno, ppseq, seq, inuse = d
                if pno in sid_dirs and name.startswith("$R"):  # kutuya atılmış klasör
                    vdir, oname, _ = rb_orig(pno, name)
                    p = vdir + "/" + oname
                else:
                    p = path_of(pno, ppseq, depth + 1) + "/" + name
            cache[key] = p
            return p

        out = []
        for idx, rec, fname, parent, pseq, mtime in files:
            if stop.is_set():
                break
            notes = []
            if fname is None and idx in names_for:
                fname, parent, pseq, how = names_for[idx]
                notes.append("Ad %s (MFT kaydındaki ad silinmişti)" % how)
            if fname is None:
                path = "/" + UNNAMED_DIR
            elif parent in sid_dirs:
                if not fname.startswith("$R"):  # $I (bilgi dosyası), desktop.ini
                    continue
                path, fname, rbnote = rb_orig(parent, fname)
                notes.append(rbnote)
            else:
                path = path_of(parent, pseq)
                if path.startswith("/$") or fname.startswith("$") and parent == 5:
                    continue
            f = self._item(idx, rec, ext_data.get(idx, ()))
            if f is None:
                continue
            if f["note"]:
                notes.insert(0, f["note"])
            if fname is None:
                if f["data"] is not None:
                    res = identify(BytesVolume(f["data"]), 0)
                elif f["extents"] and f["extents"][0][0] is not None:
                    res = identify(self.vol, f["extents"][0][0] - self.vol.start)
                else:
                    res = None
                ext = res["ext"] if res else "bin"
                fname = (safe_name(res["name"]) if res and res.get("name") else "kayit_%d" % idx)
                if not fname.lower().endswith("." + ext):
                    fname += "." + ext
                mtime = (res or {}).get("mtime") or mtime
                notes.append("Adı silinmiş (MFT kaydı %d)" % idx)
            self._finish(f, fname, path, mtime, notes)
            out.append(f)
        for sid, no, sq, nm in live_rb:
            if stop.is_set():
                break
            vdir, oname, rbnote = rb_orig(sid, nm)
            self._rb_live(no, sq, oname, vdir, rbnote + " · kutuda duruyor", ext_data, out, stop, 0)
        return out

    @staticmethod
    def si_mtime(rec):
        for t, a in NtfsFS.attrs(rec):
            if t == 0x10 and a[8] == 0:
                c = a[u16(a, 0x14):]
                if len(c) >= 16:
                    return filetime(u64(c, 8))
        return None

    @staticmethod
    def _finish(f, fname, path, mtime, notes):
        f.update(name=fname, dir=path, ext=ext_of(fname), mtime=mtime, note=" · ".join(n for n in notes if n))
        if path == "/" + RB_DIR or path.startswith("/" + RB_DIR + "/"):
            f["orig_dir"] = path[len(RB_DIR) + 1:]  # klasör süzgeci asıl yere göre

    def _rb_live(self, no, sq, name, vdir, note, ext_data, out, stop, depth):
        """Kutuda duran $R dosyası ya da klasörü (içindekilerle)."""
        rec = self.record(no)
        if rec is None or u16(rec, 0x10) != sq or not u16(rec, 0x16) & 1 or depth > 32:
            return
        if u16(rec, 0x16) & 2:
            for cno, csq, fn in self.index_entries(no, rec):
                if stop.is_set():
                    return
                if fn[3] != 2:
                    self._rb_live(cno, csq, fn[2], vdir + "/" + name, note, ext_data, out, stop, depth + 1)
            return
        f = self._item(no, rec, ext_data.get(no, ()), live=True)
        if f is not None:
            self._finish(f, name, vdir, self.si_mtime(rec), [f["note"], note])
            out.append(f)


VSS_GUID = bytes.fromhex("6b87083876c1484eb7ae04046e6cc752")


def vss_snapshots(vol):
    """Windows gölge kopyaları (Volume Shadow Copy, geri yükleme noktaları): NTFS bölümünün
    0x1E00'ündeki başlık ve katalog blokları → [{created, size}]; VSS yoksa None."""
    h = vol.read(0x1E00, 128)
    if len(h) < 0x40 or h[:16] != VSS_GUID or u32(h, 0x14) != 1:
        return None
    out, seen, cat = [], set(), u64(h, 0x30)
    while cat and cat not in seen and len(seen) < 256 and cat + 16384 <= vol.size:
        seen.add(cat)
        blk = vol.read(cat, 16384)
        if len(blk) < 16384 or blk[:16] != VSS_GUID or u32(blk, 0x14) != 2:
            break
        for o in range(128, 16384, 128):
            if u64(blk, o) == 2:
                out.append(dict(created=filetime(u64(blk, o + 0x30)), size=u64(blk, o + 8)))
        cat = u64(blk, 0x28)
    out.sort(key=lambda x: x["created"] or 0)
    return out


class ExtFS(FsBase):
    """ext2/3/4. Silinen dosyalar üç kaynaktan bulunur:
    - Parçalı büyük dosyalar: ext4 silerken inode'daki blok listesini (extent) ve boyutu sıfırlar, ama
      dosya 4'ten çok parçalıysa liste ayrı bir "yaprak" blokta durur; inode'daki göstergesi ve yaprak
      blok silinmez. Boyut içerikten (identify) bulunur.
    - Kayıt defteri (jbd2 journal, inode 8): inode tablosu ve klasör bloklarının eski kopyaları. Silmeden
      önceki inode kopyası tam boyutu ve blok listesini verir (küçük dosyalar için tek yol). Defter
      döngüseldir: silmeden sonra çok yazıldıysa eski kopyalar gider.
    - Adlar: ext4 silinen klasör girişini öncekinin rec_len'ini uzatarak gizler; ad ve inode numarası
      boşlukta kalır. Defterdeki klasör bloğu kopyaları ve silinen klasörlerin (defterdeki inode
      kopyasıyla bulunan) blokları da okunur. ext2'de blok listesi silinmez, doğrudan kullanılır."""
    named = True
    kind = "ext4"
    JMAGIC = 0xC03B3998

    def __init__(self, vol):
        self.vol = vol
        sb = vol.read(1024, 1024)
        if len(sb) < 1024 or u16(sb, 0x38) != 0xEF53:
            raise ValueError("ext değil")
        self.bs = 1024 << u32(sb, 0x18)
        self.cs = self.bs
        incompat = self.incompat = u32(sb, 0x60)
        self.ro_compat = u32(sb, 0x64)
        self.is64 = bool(incompat & 0x80)
        self.blocks = u32(sb, 4) | ((u32(sb, 0x150) << 32) if self.is64 else 0)
        self.first = u32(sb, 0x14)
        self.bpg = u32(sb, 0x20)
        self.ipg = u32(sb, 0x28)
        self.ninodes = u32(sb, 0)
        self.isz = u16(sb, 0x58) if u32(sb, 0x4C) >= 1 else 128
        self.jinum = u32(sb, 0xE0) if u32(sb, 0x5C) & 4 else 0
        self.desc = (u16(sb, 0xFE) if self.is64 else 32) or 32
        self.kind = "ext4" if incompat & 0x40 else "ext3" if u32(sb, 0x5C) & 4 else "ext2"
        self.label = sb[0x78:0x88].split(b"\x00")[0].decode("utf-8", "replace")
        # meta_bg: grup tanımlayıcıları dağınık; okunmuyor (yalnızca derin tarama)
        self.named = not incompat & 0x10 and bool(self.ipg) and self.isz >= 128
        self.ngroups = (self.blocks - self.first + self.bpg - 1) // self.bpg
        gdt = vol.read((self.first + 1) * self.bs, self.ngroups * self.desc)
        self.groups = []
        for g in range(self.ngroups):
            d = gdt[g * self.desc:(g + 1) * self.desc]
            if len(d) < 32:
                self.groups.append(None)
                continue
            hi = self.is64 and self.desc >= 64
            self.groups.append(dict(
                bbm=u32(d, 0) | ((u32(d, 0x20) << 32) if hi else 0),
                itable=u32(d, 8) | ((u32(d, 0x28) << 32) if hi else 0),
                flags=u16(d, 0x12), unused=u16(d, 0x1C) | ((u16(d, 0x32) << 16) if hi else 0)))
        self._bm = None

    def _bitmap(self):
        if self._bm is None:
            per = self.bpg // 8
            parts = []
            for g in self.groups:
                if g is None:
                    parts.append(b"\xff" * per)
                elif g["flags"] & 2:  # BLOCK_UNINIT: hiç kullanılmamış
                    parts.append(bytes(per))
                else:
                    bm = self.vol.read(g["bbm"] * self.bs, per)
                    parts.append(bm + b"\xff" * (per - len(bm)))
            self._bm = b"".join(parts)
        return self._bm

    def free_runs(self):
        return bitmap_free_runs(self._bitmap(), self.blocks - self.first, 0, self.bs, self.first)

    def used(self, blk):
        i = blk - self.first
        bm = self._bitmap()
        return i < 0 or i >> 3 >= len(bm) or bm[i >> 3] >> (i & 7) & 1

    def block(self, b):
        return self.vol.read(b * self.bs, self.bs) if 0 < b < self.blocks else b""

    def inode(self, n):
        g, i = divmod(n - 1, self.ipg)
        gd = self.groups[g] if 0 <= g < len(self.groups) else None
        if gd is None:
            return b""
        return self.vol.read(gd["itable"] * self.bs + i * self.isz, self.isz)

    # ── blok listesi ──
    def _ext_node(self, b, out, depth, seen):
        if len(b) < 12 or u16(b, 0) != 0xF30A:
            return False
        n, mx, d = u16(b, 2), u16(b, 4), u16(b, 6)
        if n > mx or 12 + 12 * n > len(b) or d != depth or d > 5:
            return False
        for k in range(n):
            e = 12 + 12 * k
            if d == 0:
                ln = u16(b, e + 4)
                uninit = ln > 32768
                ln -= 32768 if uninit else 0
                p = u32(b, e + 8) | (u16(b, e + 6) << 32)
                if not ln or p + ln > self.blocks or p < self.first:
                    return False
                out.append((u32(b, e), p, ln, uninit))
            else:
                leaf = u32(b, e + 4) | (u16(b, e + 8) << 32)
                if leaf in seen or not self.first < leaf < self.blocks or len(seen) > 100000:
                    return False
                seen.add(leaf)
                if not self._ext_node(self.block(leaf), out, d - 1, seen):
                    return False
        return True

    def _indirect(self, ib, limit):
        """ext2/3 blok göstergeleri → [(mantıksal, fiziksel, 1, False)]"""
        out, per = [], self.bs // 4
        ptrs = struct.unpack_from("<15I", ib)

        def walk(blk, level, lbase):
            if not blk or len(out) > limit:
                return
            if level == 0:
                if blk < self.blocks:
                    out.append((lbase, blk, 1, False))
                return
            b = self.block(blk)
            if len(b) < self.bs:
                return
            span = per ** (level - 1)
            for i, p in enumerate(struct.unpack_from("<%dI" % per, b)):
                if p:
                    walk(p, level - 1, lbase + i * span)
        for i in range(12):
            walk(ptrs[i], 0, i)
        walk(ptrs[12], 1, 12)
        walk(ptrs[13], 2, 12 + per)
        walk(ptrs[14], 3, 12 + per + per * per)
        return out

    def block_map(self, ino, deleted=False):
        """inode → [(mantıksal blok, fiziksel blok, uzunluk, yazılmamış)] ya da None. deleted: ext4'ün
        sildiği inode'da yaprak blok göstergeleri aranır (başlıktaki sayı ve derinlik sıfırlanmış)."""
        ib, flags = ino[0x28:0x28 + 60], u32(ino, 0x20)
        if flags & 0x10000000:  # satır içi veri (inline_data)
            return None
        if not flags & 0x80000:
            m = self._indirect(ib, 1 << 22)
            return m or None
        out = []
        if u16(ib, 0) != 0xF30A:
            return None
        if u16(ib, 2):
            return out if self._ext_node(ib, out, u16(ib, 6), set()) and out else None
        if not deleted:
            return None
        seen = set()
        for k in range(4):
            e = 12 + 12 * k
            leaf = u32(ib, e + 4) | (u16(ib, e + 8) << 32)
            if not self.first < leaf < self.blocks or leaf in seen:
                continue
            b = self.block(leaf)
            if len(b) < 12 or u16(b, 0) != 0xF30A or not u16(b, 2):
                continue
            seen.add(leaf)
            part = []
            if self._ext_node(b, part, u16(b, 6), seen) and (not part or part[0][0] == u32(ib, e)):
                out += part
        out.sort()
        return out or None

    def _layout(self, m, size):
        """blok listesi → dosyanın extents listesi [(mutlak ofset ya da None, bayt)] (size'a kesilir)"""
        ext, pos, bs = [], 0, self.bs
        for lb, pb, ln, uninit in m:
            if lb * bs >= size:
                break
            if lb * bs > pos:
                ext.append((None, lb * bs - pos))
                pos = lb * bs
            take = min(ln * bs, size - pos)
            if take <= 0:
                continue
            ext.append((None if uninit else self.vol.start + pb * bs, take))
            pos += take
        if pos < size:
            ext.append((None, size - pos))
        return ext

    # ── klasörler ──
    def _dir_block(self, b):
        """Klasör bloğu → (girişler, silinmiş girişler) ya da None (klasör bloğu değilse).
        Giriş: (inode, ad, tür)."""
        live, gone, p, bs = [], [], 0, len(b)
        while p < bs:
            if p + 8 > bs:
                return None
            ino, rl, nl, ft = u32(b, p), u16(b, p + 4), b[p + 6], b[p + 7]
            if rl < 8 or rl % 4 or p + rl > bs or (nl and 8 + nl > rl) or ino > self.ninodes:
                return None
            if ino and nl:
                nm = self._name(b[p + 8:p + 8 + nl])
                if nm is None:
                    return None
                live.append((ino, nm, ft))
            q, end = p + ((8 + nl + 3) & ~3), p + rl
            while q + 12 <= end:  # boşlukta silinmiş girişler
                gi, grl, gnl, gft = u32(b, q), u16(b, q + 4), b[q + 6], b[q + 7]
                if 0 < gi <= self.ninodes and gnl and 1 <= gft <= 7 and q + 8 + gnl <= end \
                        and grl >= 8 + gnl and not grl % 4:
                    nm = self._name(b[q + 8:q + 8 + gnl])
                    if nm is not None and nm not in (".", ".."):
                        gone.append((gi, nm, gft))
                        q += (8 + gnl + 3) & ~3
                        continue
                q += 4
            p = end
        return live, gone

    @staticmethod
    def _name(raw):
        if b"\x00" in raw or b"/" in raw:
            return None
        try:
            s = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return s if s.isprintable() else None

    def _dir_blocks(self, m):
        for lb, pb, ln, uninit in (m or [])[:4096]:
            if uninit:
                continue
            for k in range(min(ln, 65536)):
                yield pb + k, self.block(pb + k)

    # ── kayıt defteri ──
    def _journal(self, want, progress, stop):
        """Defterdeki eski kopyalar: ({inode: [(sıra, inode baytları)]}, [(sıra, blok, girişler)])."""
        icopies, dcopies = collections.defaultdict(list), []
        if not self.jinum:
            return icopies, dcopies
        jm = self.block_map(self.inode(self.jinum))
        if not jm:
            return icopies, dcopies
        jphys = {}
        for lb, pb, ln, _ in jm:
            for k in range(ln):
                jphys[lb + k] = pb + k
        jsb = self.block(jphys.get(0, 0))
        if len(jsb) < 64 or be32(jsb, 0) != self.JMAGIC or be32(jsb, 4) not in (3, 4) \
                or be32(jsb, 12) != self.bs:
            return icopies, dcopies
        maxlen, jfirst = min(be32(jsb, 16), len(jphys)), be32(jsb, 20)
        inc = be32(jsb, 0x28) if be32(jsb, 4) == 4 else 0
        csum3, csum2, b64 = bool(inc & 0x10), bool(inc & 0x8), bool(inc & 0x2)
        tsz = 16 if csum3 else (12 + (2 if csum2 else 0)) - (0 if b64 else 4)
        tail = 4 if csum3 or csum2 else 0
        itab = sorted((g["itable"], g["itable"] + (self.ipg * self.isz + self.bs - 1) // self.bs, n)
                      for n, g in enumerate(self.groups) if g)
        starts = [a for a, _, _ in itab]
        per_blk = self.bs // self.isz
        pending = {}  # defter bloğu → (sıra, hedef blok, kaçış)

        def use(seq, target, data):
            i = bisect.bisect_right(starts, target) - 1
            if i >= 0 and target < itab[i][1]:
                a, _, g = itab[i]
                base = g * self.ipg + (target - a) * per_blk + 1
                for k in range(per_blk):
                    if base + k in want:
                        icopies[base + k].append((seq, data[k * self.isz:(k + 1) * self.isz]))
                return
            d = self._dir_block(data)
            if d and (d[0] or d[1]):
                dcopies.append((seq, target, d))

        def blk(i):
            return self.block(jphys.get(i, 0))

        for i in range(jfirst, maxlen):
            if stop.is_set():
                break
            if i % 4096 == 0:
                progress(i)
            b = blk(i)
            if i in pending:
                seq, target, esc = pending.pop(i)
                if esc:
                    b = struct.pack(">I", self.JMAGIC) + b[4:]
                use(seq, target, b)
                continue
            if len(b) < 12 or be32(b, 0) != self.JMAGIC or be32(b, 4) != 1:
                continue
            seq, p, d = be32(b, 8), 12, i
            while p + tsz <= self.bs - tail:
                target = be32(b, p)
                if csum3:
                    flags = be32(b, p + 4)
                    if b64:
                        target |= be32(b, p + 8) << 32
                else:
                    flags = struct.unpack_from(">H", b, p + 6)[0]
                    if b64:
                        target |= be32(b, p + 8) << 32
                d += 1
                if d >= maxlen:
                    d = jfirst
                pending[d] = (seq, target, flags & 1)
                p += tsz + (0 if flags & 2 else 16)
                if flags & 8:
                    break
        for d, (seq, target, esc) in list(pending.items()):  # defterin başına sarılanlar
            if d < maxlen and not stop.is_set():
                b = blk(d)
                if esc:
                    b = struct.pack(">I", self.JMAGIC) + b[4:]
                if b:
                    use(seq, target, b)
        return icopies, dcopies

    # ── silinen dosyalar ──
    def deleted_files(self, progress, stop):
        csum = self.ro_compat & 0x410  # GDT_CSUM / METADATA_CSUM: kullanılmamış inode'lar okunmaz
        deleted, dirs_del = {}, {}
        for g, gd in enumerate(self.groups):
            if stop.is_set():
                return []
            if gd is None or csum and gd["flags"] & 1:
                continue
            used = self.ipg - gd["unused"] if csum else self.ipg
            if used <= 0:
                continue
            tb = self.vol.read(gd["itable"] * self.bs, used * self.isz)
            for k in range(len(tb) // self.isz):
                ino = tb[k * self.isz:(k + 1) * self.isz]
                n = g * self.ipg + k + 1
                if n <= 11 or u16(ino, 0x1A) or not u32(ino, 0x14):
                    continue
                t = u16(ino, 0) & 0xF000
                if t == 0x8000:
                    deleted[n] = ino
                elif t == 0x4000:
                    dirs_del[n] = ino
            progress(g)
        if not deleted:
            return []
        icopies, dcopies = self._journal(set(deleted) | set(dirs_del), progress, stop)

        def before(n, cur):
            """silinmeden önceki son inode kopyası (defterde)"""
            for seq, c in sorted(icopies.get(n, ()), key=lambda x: -x[0]):
                if u16(c, 0x1A) and not u32(c, 0x14) and u16(c, 0) & 0xF000 == u16(cur, 0) & 0xF000 \
                        and u32(c, 0x64) == u32(cur, 0x64):
                    return c
            return None

        # klasör ağacı: mevcut klasörler, sonra silinen klasörler (defterdeki kopyasıyla)
        dinfo, owner, names = {2: ("", 0)}, {}, {}

        def read_dir(dn, m, rank):
            for pb, b in self._dir_blocks(m):
                if stop.is_set():
                    return
                owner[pb] = dn
                d = self._dir_block(b)
                if not d:
                    continue
                for ino, nm, ft in d[0]:
                    if nm == "..":
                        dinfo.setdefault(dn, ("?", ino))
                    elif nm != "." and ft == 2 or (ino in dirs_del and nm != "."):
                        if ino not in dinfo or dinfo[ino][0] == "?":
                            dinfo[ino] = (nm, dn)
                        if ino not in seen_dirs and ino not in dirs_del:
                            seen_dirs.add(ino)
                            queue_.append(ino)
                    if ino in deleted and nm not in (".", ".."):  # silinmiş klasörün içinde kalan
                        names.setdefault(ino, (rank, nm, dn))
                for ino, nm, ft in d[1]:
                    if ino in deleted or ino in dirs_del:
                        if names.get(ino, (-1,))[0] <= rank:
                            names[ino] = (rank, nm, dn)
                        if ino in dirs_del and ino not in dinfo:
                            dinfo[ino] = (nm, dn)

        seen_dirs, queue_ = {2}, [2]
        while queue_ and not stop.is_set():
            dn = queue_.pop()
            ino = self.inode(dn)
            if u16(ino, 0) & 0xF000 != 0x4000 or not u16(ino, 0x1A):
                continue
            read_dir(dn, self.block_map(ino), 1)
            if len(seen_dirs) % 256 == 0:
                progress(len(seen_dirs))
        # defterdeki klasör blokları (sıraya göre; yenisi öncekini geçer)
        for seq, pb, d in sorted(dcopies, key=lambda x: x[0]):
            dn = owner.get(pb)
            for ino, nm, ft in d[0]:
                if nm == "." and dn is None:
                    dn = ino
            if dn is None:
                continue
            for ino, nm, ft in d[0] + d[1]:
                if nm in (".", ".."):
                    if nm == ".." and dn not in dinfo:
                        dinfo[dn] = ("?", ino)
                    continue
                if ino in deleted or ino in dirs_del:
                    names[ino] = (2, nm, dn)
                if ft == 2 and (ino not in dinfo or dinfo[ino][0] == "?"):
                    dinfo[ino] = (nm, dn)
        # silinen klasörlerin bloklarındaki girişler
        for dn, cur in dirs_del.items():
            if stop.is_set():
                break
            c = before(dn, cur)
            if c is not None:
                read_dir(dn, self.block_map(c), 0)
        for dn in list(names):
            if dn in dirs_del and dn not in dinfo or dinfo.get(dn, ("",))[0] == "?":
                _, nm, par = names[dn]
                dinfo[dn] = (nm, par)

        cache = {}

        def path_of(dn, depth=0):
            if dn == 2:
                return ""
            if dn in cache:
                return cache[dn]
            i = dinfo.get(dn)
            if i is None or i[0] == "?" or depth > 64 or i[1] == dn:
                p = "/Kayıp klasör %d" % dn
            else:
                p = path_of(i[1], depth + 1) + "/" + i[0]
            cache[dn] = p
            return p

        out = []
        for n, cur in sorted(deleted.items()):
            if stop.is_set():
                break
            notes, status = [], ST_OK
            c = before(n, cur)
            m = self.block_map(c) if c is not None else None
            if m:
                size = u32(c, 4) | (u32(c, 0x6C) << 32)
                mtime = u32(c, 0x10)
                notes.append("Boyutu ve blok listesi kayıt defterindeki (journal) kopyasından")
            else:
                m = self.block_map(cur, deleted=True)
                if not m:
                    continue
                size, mtime = None, u32(cur, 0x10)
            if size == 0:
                continue
            span = max(lb + ln for lb, _, ln, _ in m) * self.bs
            if size is None or size > span + self.bs:
                fake = make_found(extents=self._layout(m, span), size=span, origin="fs")
                v = _FoundVolume(fake, self.vol.src)
                res = identify(v, 0) if m[0][0] == 0 else None
                if res and res.get("size") and res["size"] <= span:
                    size = res["size"]
                    notes.append("Boyutu içerikten bulundu")
                else:
                    size = trim_zeros(v, 0, span)
                    status = ST_PARTIAL
                    notes.append("Boyut tahmini (blok listesi diskte kalmış, boyut silinmiş)")
            if any(self.used(pb + k) for _, pb, ln, uninit in m if not uninit
                   for k in range(0, ln, max(1, ln // 64))):
                status = ST_OVERWRITTEN
                notes.append("blokların bir kısmı başka dosyaya verilmiş")
            ext = self._layout(m, size)
            nm = names.get(n)
            if nm:
                fname, path = nm[1], path_of(nm[2])
            else:
                head = make_found(extents=ext, size=size, origin="fs")
                res = identify(_FoundVolume(head, self.vol.src), 0)
                e = res["ext"] if res else "bin"
                fname = safe_name(res["name"]) if res and res.get("name") else "inode_%d" % n
                if not fname.lower().endswith("." + e):
                    fname += "." + e
                path = "/" + UNNAMED_DIR
                notes.append("Adı bulunamadı (inode %d)" % n)
            out.append(dict(name=fname, dir=path, size=size, ext=ext_of(fname), extents=ext,
                            mtime=mtime if 315532800 < mtime < 4102444800 else None, status=status,
                            offset=next((o for o, _ in ext if o is not None), None), note=" · ".join(notes)))
        return out


class _FoundVolume:
    """Bulunan (parçalı) dosyayı Volume gibi okumak için: identify / trim_zeros."""

    def __init__(self, f, src):
        self.f, self.src, self.start, self.size, self.label = f, src, 0, f.size, ""

    def read(self, off, n):
        return read_range(self.f, self.src, off, n) if 0 <= off < self.size else b""

    def drop(self, off, n):
        pass


def detect_fs(vol):
    """(sınıf ya da None, tür adı)"""
    b = vol.read(0, 512)
    if len(b) < 512:
        return None, ""
    if b[3:11] == b"NTFS    ":
        return NtfsFS, "NTFS"
    if b[3:11] == b"EXFAT   ":
        return ExFatFS, "exFAT"
    if b[510:512] == b"\x55\xaa" and (b[0x52:0x57] == b"FAT32" or b[0x36:0x39] == b"FAT"):
        return FatFS, "FAT"
    sb = vol.read(1024, 1024)
    if len(sb) > 0x3A and u16(sb, 0x38) == 0xEF53:
        return ExtFS, "ext4"
    if vol.read(0x10040, 8) == b"_BHRfS_M":
        return None, "btrfs"
    if b[:4] == b"XFSB":
        return None, "xfs"
    if vol.read(1024, 4) == b"\x10\x20\xf5\xf2":
        return None, "f2fs"
    if b[:6] == b"LUKS\xba\xbe":
        return None, "LUKS (şifreli)"
    if vol.read(4086, 10) in (b"SWAPSPACE2", b"SWAP-SPACE"):
        return None, "swap"
    if vol.read(1024, 2) in (b"H+", b"HX"):
        return None, "HFS+"
    if b[32:36] == b"NXSB":
        return None, "APFS"
    return None, ""


def partitions(src):
    """[(başlangıç, uzunluk, ad)] — GPT ya da MBR (genişletilmiş bölümler dahil)."""
    for ss in (512, 4096):
        h = src.read(ss, 92)
        if h[:8] == b"EFI PART":
            lba, n, esz = u64(h, 0x48), u32(h, 0x50), u32(h, 0x54)
            if not 0 < n <= 1024 or esz < 128:
                break
            tbl = src.read(lba * ss, n * esz)
            out = []
            for i in range(n):
                e = tbl[i * esz:(i + 1) * esz]
                if len(e) < 128 or e[:16] == bytes(16):
                    continue
                first, last = u64(e, 0x20), u64(e, 0x28)
                name = e[0x38:0x80].decode("utf-16-le", "replace").split("\x00")[0]
                if last >= first:
                    out.append((first * ss, (last - first + 1) * ss, name))
            return out
    mbr = src.read(0, 512)
    if len(mbr) < 512 or mbr[510:512] != b"\x55\xaa":
        return []
    out = []
    for i in range(4):
        e = mbr[446 + 16 * i:462 + 16 * i]
        typ, start, cnt = e[4], u32(e, 8), u32(e, 12)
        if typ == 0 or cnt == 0 or e[0] not in (0, 0x80):
            continue
        if typ == 0xEE:
            continue
        if typ in (0x05, 0x0F, 0x85):
            cur = start
            for _ in range(128):
                ebr = src.read(cur * 512, 512)
                if ebr[510:512] != b"\x55\xaa":
                    break
                e1, e2 = ebr[446:462], ebr[462:478]
                if e1[4] and u32(e1, 12):
                    out.append(((cur + u32(e1, 8)) * 512, u32(e1, 12) * 512, "mantıksal"))
                if e2[4] in (0x05, 0x0F, 0x85) and u32(e2, 8):
                    cur = start + u32(e2, 8)
                else:
                    break
        else:
            out.append((start * 512, cnt * 512, ""))
    return out


# ───────────────────────────── çöp kutusu ─────────────────────────────


def trash_dirs(home, uid):
    dirs = [os.path.join(home, ".local/share/Trash")]
    try:
        with open("/proc/self/mounts") as f:
            for line in f:
                mnt = line.split()[1].replace("\\040", " ")
                if mnt.startswith(("/media/", "/mnt/", "/run/media/")):
                    dirs += [os.path.join(mnt, ".Trash-%d" % uid), os.path.join(mnt, ".Trash", str(uid))]
    except OSError:
        pass
    return [d for d in dirs if os.path.isdir(os.path.join(d, "files"))]


def scan_trash(home, uid, emit, stop):
    n = 0
    for td in trash_dirs(home, uid):
        topdir = os.path.dirname(td) if not td.endswith("Trash") else None
        if td.endswith("/.Trash/%d" % uid):
            topdir = os.path.dirname(os.path.dirname(td))
        files_dir = os.path.join(td, "files")
        try:
            items = os.listdir(files_dir)
        except OSError:
            continue
        for it in items:
            if stop.is_set():
                return n
            orig, dtime = None, None
            try:
                with open(os.path.join(td, "info", it + ".trashinfo"), encoding="utf-8", errors="replace") as f:
                    for line in f:
                        if line.startswith("Path="):
                            orig = urllib.parse.unquote(line[5:].strip())
                        elif line.startswith("DeletionDate="):
                            dtime = parse_date_str(line[13:].strip())
            except OSError:
                pass
            if orig and not orig.startswith("/") and topdir:
                orig = os.path.join(topdir, orig)
            orig = orig or "/" + it
            full = os.path.join(files_dir, it)
            entries = []
            if os.path.isdir(full) and not os.path.islink(full):
                for dp, dns, fns in os.walk(full):
                    for fn in fns:
                        p = os.path.join(dp, fn)
                        rel = os.path.relpath(p, full)
                        entries.append((p, os.path.join(orig, rel)))
            else:
                entries.append((full, orig))
            for p, op in entries:
                if not FILTER.in_trash_folder(op):
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                name = os.path.basename(op)
                f = make_found(name=name, root="Çöp kutusu", dir=os.path.dirname(op), size=st.st_size,
                               ext=ext_of(name), mtime=st.st_mtime, origin="trash", status=ST_OK,
                               path=p, note=("Silinme: " + time.strftime("%d.%m.%Y %H:%M", time.localtime(dtime)))
                               if dtime else "")

                def head(k, p=p):
                    with open(p, "rb") as fp:
                        return fp.read(k)
                ok, dims = FILTER.keep(f.ext, f.size, head)
                if not ok:
                    continue
                if dims:
                    f.w, f.h = dims
                register(f)
                emit("file", **f.to_event())
                n += 1
    return n


# ───────────────────────────── tarama ─────────────────────────────


def fmt_size(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%.0f %s" if u == "B" else "%.1f %s") % (n, u)
        n /= 1024


FILTER_KEYS = ("types", "min_image_px", "folder_rel", "trash_folder")


def run_scan(req, emit, stop):
    global FILTER
    t0 = time.time()
    quick, deep = req.get("quick", True), req.get("deep", True)
    SESSION.begin(req)
    FILTER = ScanFilter(req)
    if SESSION.path:
        why = dest_conflict(req["source"], os.path.dirname(os.path.abspath(SESSION.path)))
        if why:
            emit("autosave_error", path=SESSION.path, error=why)
            SESSION.path = None
    if req.get("source") == "trash":
        n = scan_trash(req["home"], req["uid"], emit, stop)
        SESSION.complete, SESSION.phase = not stop.is_set(), "done"
        SESSION.checkpoint(emit)
        emit("done", stopped=stop.is_set(), seconds=time.time() - t0, count=n, skipped=dict(FILTER.skipped))
        return
    loaded, skip = [], 0
    if req.get("resume"):
        h, fp = open_scan(req["resume"], req["source"], emit)
        if h is None:
            emit("done", stopped=True, seconds=0, count=0)
            return
        prog = h.get("progress") or {}
        prm = prog.get("params") or {}
        for k in FILTER_KEYS:  # yarıda kalan tarama, başta seçilenlerle sürsün
            if req.get(k) is None and prm.get(k) is not None:
                req[k] = prm[k]
        SESSION.params.update({k: req.get(k) for k in FILTER_KEYS})
        FILTER = ScanFilter(req)
        if prog.get("phase") == "deep":
            loaded = load_items(fp, emit, stop, emit_volumes=False)
            if stop.is_set():  # yükleme yarıda kesildi: yarım listeyi kaydın üzerine YAZMA
                SESSION.path = None
                emit("done", stopped=True, seconds=time.time() - t0, count=len(loaded))
                return
            skip = int(prog.get("deep_done") or 0)
            quick, deep = False, True
            emit("resumed", count=len(loaded), deep_done=skip, deep_total=prog.get("deep_total"))
        elif prog.get("complete", True):  # tarama zaten bitmiş: yalnızca yükle
            loaded = load_items(fp, emit, stop, emit_volumes=False)
            if stop.is_set():
                SESSION.path = None
                emit("done", stopped=True, seconds=time.time() - t0, count=len(loaded))
                return
            quick = deep = False
        else:
            fp.close()  # hızlı tarama bitmemişti: baştan (hızlı tarama kısa sürer)
    try:
        src = SOURCES.get(req["source"]) or Source(req["source"])
    except OSError as e:
        emit("error", message="Kaynak açılamadı: %s" % e.strerror)
        emit("done", stopped=True, seconds=0, count=0)
        return
    SOURCES[req["source"]] = src
    tick_stop = threading.Event()
    threading.Thread(target=SESSION.ticker, args=(emit, tick_stop), daemon=True).start()
    ORPHAN_MOOV.clear()
    try:
        _run_scan_body(req, emit, stop, src, quick, deep, loaded, skip)
        if deep and ORPHAN_MOOV and not stop.is_set():
            emit("phase", text="Parçalı videolar birleştiriliyor", fraction=None)
            try:
                n = rebuild_bifragment(src, emit, stop)
            except Exception as e:
                n = 0
                emit("warning", message="Parçalı video birleştirme hatası: %s" % e)
            if n:
                emit("warning", message="%d parçalı video birleştirildi (adlarında \"birleştirildi\" yazar)." % n)
    finally:
        tick_stop.set()
    SESSION.complete = not stop.is_set()
    if SESSION.complete:
        SESSION.phase = "done"
    SESSION.checkpoint(emit)  # "done"dan önce: pencere kapandıysa da kayıt yapılsın
    emit("done", stopped=stop.is_set(), seconds=time.time() - t0, count=len(FOUND), skipped=dict(FILTER.skipped))


def _run_scan_body(req, emit, stop, src, quick, deep, loaded, skip):
    whole = Volume(src, 0, src.size)
    cls, kind = detect_fs(whole)
    vols = []
    if cls or kind:
        vols.append((whole, cls, kind))
    else:
        parts = partitions(src)
        used = []
        for i, (s, l, pname) in enumerate(parts):
            v = Volume(src, s, l)
            c, k = detect_fs(v)
            v.label = "Bölüm %d" % (i + 1)
            vols.append((v, c, k))
            used.append((s, l))
        # bölümlenmemiş alanlar (silinmiş bölümler burada olabilir)
        pos = 0
        for s, l in sorted(used) + [(src.size, 0)]:
            if s - pos >= 1 * MB:
                g = Volume(src, pos, s - pos, "Bölümlenmemiş alan")
                vols.append((g, None, ""))
            pos = max(pos, s + l)
        if not vols:
            vols.append((whole, None, ""))
    multi = len(vols) > 1
    plan, count = [], 0
    emitted_roots = set()
    for v, cls, kind in vols:
        if stop.is_set():
            break
        fs = None
        if cls:
            try:
                fs = cls(v)
            except Exception as e:  # bozuk dosya sistemi: yalnızca derin tarama
                emit("warning", message="%s okunamadı (%s); yalnızca derin tarama yapılacak." % (kind, e))
        label = (fs.label if fs else "") or ""
        kind = fs.kind if fs else kind
        if fs and fs.kind == "NTFS":
            try:
                snaps = vss_snapshots(v)
            except Exception:
                snaps = None
            if snaps:
                emit("warning", message=(
                    "%s bölümünde %d Windows gölge kopyası (geri yükleme noktası) var: %s. Silinen "
                    "dosyaların eski hâlleri bunların içinde olabilir; bu uygulama gölge kopyaların "
                    "içini okuyamıyor. Okumak için: 'sudo apt install libvshadow-utils', sonra "
                    "'sudo vshadowmount -X allow_other <bölüm aygıtı> <boş klasör>' ve buradan "
                    "'Disk görüntüsü aç…' ile o klasördeki vss1, vss2… dosyalarını tarayın.") % (
                    label or kind, len(snaps), ", ".join(
                        time.strftime("%d.%m.%Y", time.localtime(x["created"])) if x["created"] else "?"
                        for x in snaps)))
        if v.label == "Bölümlenmemiş alan":
            root = v.label
        else:
            root = " · ".join(x for x in ((v.label if multi else ""), label or kind or "Bilinmeyen alan") if x)
        if root not in emitted_roots:
            emitted_roots.add(root)
            vev = dict(root=root, fs=kind, named=bool(fs and fs.named), size=v.size, label=label)
            VOLUMES.append(vev)
            emit("volume", **vev)
        known = {}
        for f in loaded:  # devam: önceki kısımda bulunanlar yeniden listelenmesin
            if f.offset is not None and v.start <= f.offset < v.start + v.size and f.status != ST_OVERWRITTEN:
                known[f.offset - v.start] = max(f.size, 1)
        if quick and fs and fs.named:
            emit("phase", text="Dosya sistemi okunuyor: %s" % root, fraction=None)
            try:
                items = fs.deleted_files(lambda p: emit("phase", text="Dosya sistemi okunuyor: %s" % root,
                                                        fraction=None), stop)
            except Exception as e:
                items = []
                emit("warning", message="%s kayıtları okunurken hata: %s" % (root, e))
            for it in items:
                if it.get("offset") is not None and it.get("status") != ST_OVERWRITTEN:
                    known[it["offset"] - v.start] = it["size"]
                if it.get("status") == ST_OK and it["extents"] and it["extents"][0][0] is not None:
                    head = src.read(it["extents"][0][0], min(4096, it["size"]))
                    it["status"] = content_status(it["ext"], head)
                elif it.get("data") is not None and it.get("status") == ST_OK:
                    it["status"] = content_status(it["ext"], it["data"][:4096])
                if not FILTER.in_folder(it.get("orig_dir", it.get("dir"))):
                    continue
                f = make_found(root=root, origin="fs", **it)
                ok, dims = FILTER.keep(f.ext, f.size or 0, lambda n, f=f: read_range(f, src, 0, n))
                if not ok:
                    continue
                if dims:
                    f.w, f.h = dims
                register(f)
                emit("file", **f.to_event())
                count += 1
        if deep:
            runs = fs.free_runs() if fs else None
            # Desteklenmeyen dosya sistemi (btrfs, xfs…): boş alan bilinmiyor → mevcut dosyalar da çıkar
            free_known = runs is not None or not kind
            if runs is None:
                runs = [(0, v.size)]
            runs = merge_runs(runs)
            align = fs.cs if fs else 512
            if align > 64 * 1024 or align < 512:
                align = 512
            plan.append((v, runs, align, known, root, free_known))
    if deep and not stop.is_set():
        total = sum(l for _, runs, _, _, _, _ in plan for _, l in runs)
        last = [0.0]
        SESSION.phase, SESSION.deep_total, SESSION.deep_done = "deep", total, min(skip, total)
        SESSION.checkpoint(emit)  # hızlı tarama sonuçları hemen kayda geçsin

        def progress(done):
            SESSION.deep_done = done
            now = time.time()
            if now - last[0] >= 0.25:
                last[0] = now
                emit("phase", text="Derin tarama", fraction=done / total if total else 1.0,
                     done=done, total=total)

        emit("deep_start", total=total, skip=skip)
        carver = Carver(emit, stop, progress)
        carver.counter = carve_counters(loaded)
        done = 0
        for v, runs, align, known, root, free_known in plan:
            if stop.is_set():
                break
            tot = sum(l for _, l in runs)
            if done + tot <= skip:  # devam: bu bölüm önceden tarandı
                done += tot
                continue
            if skip > done:
                runs = drop_prefix(runs, skip - done)
                done = skip
            if not free_known:
                emit("warning", message="%s: boş alan bilinmiyor, tüm alan taranıyor; mevcut "
                     "(silinmemiş) dosyalar da listelenebilir." % root)
            done += carver.run(v, runs, align, known, "Derin tarama", done)
    if req.get("trash"):
        scan_trash(req["home"], req["uid"], emit, stop)
    if src.bad_reads:
        emit("warning", message="%d okunamayan bölge sıfırla dolduruldu (disk hatası olabilir)." % src.bad_reads)


# ───────────────────────────── kurtarma ─────────────────────────────

SOURCES = {}


def block_ancestors(rdev):
    """Bir blok aygıtın kendisi, üst diski ve altındaki aygıtlar (LVM/LUKS) → ad kümesi."""
    names = set()
    try:
        p = os.path.realpath("/sys/dev/block/%d:%d" % (os.major(rdev), os.minor(rdev)))
    except OSError:
        return names
    todo = [p]
    while todo:
        q = todo.pop()
        name = os.path.basename(q)
        if name in names:
            continue
        names.add(name)
        if os.path.exists(os.path.join(q, "partition")):
            todo.append(os.path.dirname(q))
        sl = os.path.join(q, "slaves")
        if os.path.isdir(sl):
            todo += [os.path.realpath(os.path.join(sl, s)) for s in os.listdir(sl)]
    return names


def dest_conflict(source, dest):
    """Hedef klasör kaynakla aynı bölümde / diskte mi? Sorun varsa açıklama döndürür."""
    if source == "trash":
        return None
    try:
        st = os.stat(source)
    except OSError:
        return None
    if not stat.S_ISBLK(st.st_mode):
        try:
            if os.path.realpath(dest).startswith(os.path.realpath(source)):
                return "Hedef, kaynak görüntünün içinde olamaz."
        except OSError:
            pass
        return None
    d = os.stat(dest).st_dev
    src_name = os.path.basename(os.path.realpath("/sys/dev/block/%d:%d" % (os.major(st.st_rdev), os.minor(st.st_rdev))))
    if d == st.st_rdev or src_name in block_ancestors(d):
        return ("Kurtarılan dosyalar taranan bölüme kaydedilemez: yazılan her dosya henüz kurtarılmamış "
                "silinmiş dosyaların üzerine yazabilir. Başka bir disk ya da USB bellek seçin.")
    return None


def unique_path(path):
    if not os.path.lexists(path):
        return path
    base, ext = os.path.splitext(path)
    if base.endswith(".tar"):
        base, ext = base[:-4], ".tar" + ext
    for i in range(2, 100000):
        p = "%s (%d)%s" % (base, i, ext)
        if not os.path.lexists(p):
            return p
    raise OSError("benzersiz ad bulunamadı")


def makedirs_owned(path, uid, gid):
    missing = []
    p = path
    while not os.path.isdir(p):
        missing.append(p)
        p = os.path.dirname(p)
    for d in reversed(missing):
        os.mkdir(d, 0o755)
        if uid is not None:
            try:  # FAT32 / exFAT / NTFS USB bellekler sahipliği desteklemez
                os.chown(d, uid, gid)
            except OSError:
                pass


def out_path(f, dest, flat):
    if flat:
        return os.path.join(dest, safe_name(f.name))
    if f.origin == "carve":
        parts = ["Derin tarama", category(f.ext)]
    elif f.origin == "trash":
        parts = ["Çöp kutusu"] + [safe_name(p) for p in f.dir.split("/") if p]
    else:
        parts = [safe_name(f.root, "Bölüm")] + [safe_name(p) for p in f.dir.split("/") if p]
    return os.path.join(dest, *parts, safe_name(f.name))


def write_found(f, path, uid, gid, src, progress=None):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    ok = False
    try:
        if uid is not None:
            try:
                os.fchown(fd, uid, gid)
            except OSError:
                pass
        written = 0
        if f.origin == "trash":
            with open(f.path, "rb") as inp:
                while True:
                    b = inp.read(4 * MB)
                    if not b:
                        break
                    os.write(fd, b)
                    written += len(b)
                    if progress:
                        progress(len(b))
        elif f.data is not None:
            os.write(fd, f.data[:f.size])
            written = f.size
        else:
            for off, length in f.extents:
                if off is None:
                    os.lseek(fd, length, os.SEEK_CUR)
                    written += length
                    continue
                p = 0
                while p < length:
                    k = min(4 * MB, length - p)
                    b = src.read(off + p, k)
                    if len(b) < k:
                        b += bytes(k - len(b))
                    os.write(fd, b)
                    p += k
                    written += k
                    if progress:
                        progress(k)
            os.ftruncate(fd, written)
        ok = True
    finally:
        os.close(fd)
        if not ok:  # yarım kalan dosyayı bırakma (ör. hedefte yer kalmadı)
            try:
                os.unlink(path)
            except OSError:
                pass
    if f.mtime:
        try:
            os.utime(path, (f.mtime, f.mtime))
        except OSError:
            pass


PREVIEWS = {}  # id → önizleme dosyası: aynı dosya bir daha yazılmaz


def free_bytes(path):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def room_problem(dest, size):
    """Geçici klasöre (küçük bir tmpfs) size bayt yazılabilir mi? Oturumun geri kalanına yer bırakılır:
    en az 1 GB ya da alanın yarısı (hangisi küçükse) boş kalmalı. Sorun yoksa None."""
    try:
        st = os.statvfs(dest)
    except OSError:
        return None
    free, total = st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize
    if free - size < min(1 << 30, total // 2):
        return "geçici bellek alanında yer yok (%s boş, dosya %s)" % (fmt_size(free), fmt_size(size))
    return None


def do_preview(req, emit):
    """Tek dosyayı geçici klasöre yazar. Daha önce yazıldıysa aynı yolu döndürür."""
    dest, uid, gid = req["dest"], req.get("uid"), req.get("gid")
    fid = req["ids"][0] if req.get("ids") else None

    def done(path=None, error=None):
        emit("rec_done", ok=1 if path else 0, failed=0 if path else 1, dest=dest, path=path, error=error,
             preview=True, id=fid)

    f = FOUND.get(fid)
    if f is None:
        return done(error="dosya artık listede yok")
    old = PREVIEWS.get(fid)
    if old and os.path.isfile(old) and os.path.getsize(old) == f.size:
        return done(old)
    why = dest_conflict(req["source"], dest)
    if why:
        return done(error=why)
    room = room_problem(dest, f.size)
    if room:
        return done(error=room)
    try:
        p = unique_path(out_path(f, dest, True))
        write_found(f, p, uid, gid, SOURCES.get(req["source"]))
    except OSError as e:
        return done(error=e.strerror or str(e))
    PREVIEWS[fid] = p
    done(p)


def do_recover(req, emit, cancel):
    if req.get("preview"):
        return do_preview(req, emit)
    dest, uid, gid = req["dest"], req.get("uid"), req.get("gid")
    ids = req["ids"]
    flat = req.get("flat", False)
    source = req["source"]
    why = dest_conflict(source, dest)
    if why:
        emit("rec_done", ok=0, failed=0, dest=dest, error=why, preview=False)
        return
    src = SOURCES.get(source)
    items = [FOUND[i] for i in ids if i in FOUND]
    total = sum(f.size for f in items) or 1
    done, ok, failed, errors = [0], 0, 0, []
    last = [0.0]

    def prog(n):
        done[0] += n
        now = time.time()
        if now - last[0] > 0.2:
            last[0] = now
            emit("rec_progress", fraction=min(1.0, done[0] / total))

    first_path = None
    verify = req.get("verify", True)
    corrupt, verified = [], 0
    for f in items:
        if cancel.is_set():
            break
        try:
            p = out_path(f, dest, flat)
            makedirs_owned(os.path.dirname(p), uid, gid)
            p = unique_path(p)
            write_found(f, p, uid, gid, src, prog)
            ok += 1
            first_path = first_path or p
            if verify and (f.ext or "").lower() in VERIFIERS and f.status != ST_ENCRYPTED:
                # yazılan dosya denetlenir (az önce yazıldı: çoğu sayfa önbelleğinde)
                with open(p, "rb") as vf:
                    def rd(o, n, vf=vf):
                        vf.seek(o)
                        return vf.read(n)
                    st, why = verify_reader(f.ext, rd, f.size)
                apply_verdict(f, st, why)
                emit("verified", id=f.id, status=f.status, chk=why)
                if st == ST_CORRUPT:
                    corrupt.append(f.name)
                elif st == ST_VERIFIED:
                    verified += 1
        except OSError as e:
            failed += 1
            if len(errors) < 20:
                errors.append("%s: %s" % (f.name, e.strerror or e))
    emit("rec_done", ok=ok, failed=failed, errors=errors, dest=dest, path=first_path,
         verified=verified, corrupt=corrupt[:200], corrupt_n=len(corrupt),
         preview=bool(req.get("preview")), id=ids[0] if req.get("preview") and ids else None,
         cancelled=cancel.is_set())


# ───────────────────────────── öncelik ─────────────────────────────


def lower_priority():
    """Tarama arka planda kalsın: işlemci önceliği düşük (nice 10), disk önceliği "idle" (disk başka
    bir program tarafından kullanılırken tarama bekler). Sonradan açılan iş parçacıkları devralır."""
    try:
        os.setpriority(os.PRIO_PROCESS, 0, 10)
    except (OSError, AttributeError):
        pass
    nr = {"x86_64": 251, "aarch64": 30, "i686": 289, "i386": 289}.get(os.uname().machine)
    if nr:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall(nr, 1, 0, 3 << 13)  # ioprio_set(IOPRIO_WHO_PROCESS, bu iş parçacığı, IDLE)
        except (OSError, AttributeError):
            pass


# ───────────────────────────── tarama kaydı ─────────────────────────────

SCAN_FORMAT = "dosya-kurtarma-tarama"


def disk_ids(source):
    """Kaynağın /dev/disk/by-id adları: aygıt adı (sdb → sdc) değişse de diski bulmak için."""
    out = []
    try:
        real = os.path.realpath(source)
        for n in sorted(os.listdir("/dev/disk/by-id")):
            if os.path.realpath(os.path.join("/dev/disk/by-id", n)) == real:
                out.append(n)
    except OSError:
        pass
    return out


def source_head_sha(src):
    return hashlib.sha256(src.read(0, MB)).hexdigest() if src else None


AUTOSAVE_SEC = 60  # tarama sürerken oturum kaydının yenilenme aralığı


def write_scan_file(path, source, uid, gid, meta, progress):
    """Bulunan dosyaların listesini (ad, klasör, diskteki yer; içerik değil) gzip'li JSON satırlarına
    yazar: önce geçici dosyaya, sonra yerine taşır (yarım kayıt kalmaz). Yazılan dosya sayısını döndürür."""
    src = SOURCES.get(source)
    with _found_lock:
        items = list(FOUND.values())
        vols = list(VOLUMES)
    header = dict(type="header", format=SCAN_FORMAT, version=1, saved=time.time(), source=source,
                  size=src.size if src else None, head_sha=source_head_sha(src),
                  by_id=disk_ids(source) if src and src.is_block else [], count=len(items),
                  gui=meta or {}, progress=progress or {"complete": True})
    tmp = path + ".yaziliyor"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        if uid is not None:
            try:
                os.fchown(fd, uid, gid)
            except OSError:
                pass
        with os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6) as gz:
            def line(d):
                gz.write((json.dumps(d, ensure_ascii=False) + "\n").encode("utf-8"))
            line(header)
            for v in vols:
                line(dict(v, type="volume"))
            for f in items:
                d = {k: getattr(f, k) for k in Found.__slots__}
                if d["data"] is not None:
                    d["data"] = base64.b64encode(bytes(d["data"])).decode("ascii")
                d["type"] = "file"
                line(d)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return len(items)


class Session:
    """Süren taramanın oturum kaydı: motor kendisi yazar (pencere donsa / kapansa da). Derin taramanın
    vardığı yer (deep_done) kaydedilir; yeniden açılınca kaldığı yerden devam edilir."""

    def __init__(self):
        self.write_lock = threading.Lock()
        self.reset()

    def reset(self):
        self.path = None
        self.source = None
        self.uid = self.gid = None
        self.meta = {}
        self.params = {}
        self.phase = "quick"
        self.deep_done = self.deep_total = 0
        self.complete = False
        self.stopped_by_user = False
        self.saved_count = self.saved_done = -1
        self.error_reported = False

    def begin(self, req):
        self.reset()
        a = req.get("autosave") or {}
        self.path = a.get("path")
        self.meta = a.get("meta") or {}
        self.source = req.get("source")
        self.uid, self.gid = req.get("uid"), req.get("gid", req.get("uid"))
        self.params = {k: req.get(k) for k in ("quick", "deep", "trash", "home", "uid") + FILTER_KEYS}

    def progress(self):
        return dict(phase=self.phase, deep_done=self.deep_done, deep_total=self.deep_total,
                    complete=self.complete, stopped_by_user=self.stopped_by_user, params=self.params)

    def checkpoint(self, emit):
        if not self.path:
            return
        with self.write_lock:
            prog = self.progress()
            done = self.deep_done
            meta = dict(self.meta, incomplete=not self.complete)
            try:
                n = write_scan_file(self.path, self.source, self.uid, self.gid, meta, prog)
            except OSError as e:
                if not self.error_reported:
                    self.error_reported = True
                    emit("autosave_error", path=self.path, error=e.strerror or str(e))
                return
            self.error_reported = False
            self.saved_count, self.saved_done = n, done
            emit("autosaved", path=self.path, count=n, complete=self.complete, phase=self.phase,
                 deep_done=done, deep_total=self.deep_total)

    def ticker(self, emit, until):
        """Tarama sürerken AUTOSAVE_SEC'te bir, değişiklik varsa kaydet."""
        while not until.wait(AUTOSAVE_SEC):
            if len(FOUND) != self.saved_count or self.deep_done != self.saved_done:
                self.checkpoint(emit)


SESSION = Session()


def save_scan(req, emit):
    """Kullanıcının istediği yere (ek) kopya."""
    path, uid, gid, source = req["path"], req.get("uid"), req.get("gid"), req["source"]
    why = dest_conflict(source, os.path.dirname(os.path.abspath(path)))
    if why:
        return emit("saved", path=path, error=why.replace("Kurtarılan dosyalar", "Tarama kaydı"), count=0)
    prog = SESSION.progress() if SESSION.path else {"complete": True}
    try:
        n = write_scan_file(path, source, uid, gid, req.get("meta") or {}, prog)
    except OSError as e:
        return emit("saved", path=path, error=e.strerror or str(e), count=0)
    emit("saved", path=path, error=None, count=n)


def read_scan_header(path):
    with gzip.open(path, "rt", encoding="utf-8") as fp:
        h = json.loads(fp.readline())
    if h.get("type") != "header" or h.get("format") != SCAN_FORMAT:
        raise ValueError("bu dosya bir tarama kaydı değil")
    return h


def open_scan(path, source, emit):
    """Kaydı açar, kaynağın aynı disk olduğunu denetler. (başlık, dosya) ya da hata olayı + None."""
    try:
        fp = gzip.open(path, "rt", encoding="utf-8")
        h = json.loads(fp.readline())
        if h.get("type") != "header" or h.get("format") != SCAN_FORMAT:
            raise ValueError("bu dosya bir tarama kaydı değil")
    except (OSError, ValueError, EOFError) as e:
        emit("error", message="Tarama kaydı okunamadı: %s" % (getattr(e, "strerror", None) or e))
        return None, None
    if source != "trash":
        src = SOURCES.get(source)
        if src is None:
            try:
                src = Source(source)
            except OSError as e:
                fp.close()
                emit("error", message="Kaynak açılamadı: %s" % e.strerror)
                return None, None
        if h.get("size") is not None and h["size"] != src.size:
            fp.close()
            emit("error", message="Bu kayıt seçilen diske ait değil: boyutlar farklı (kayıt %s, disk %s)."
                 % (fmt_size(h["size"]), fmt_size(src.size)))
            return None, None
        SOURCES[source] = src
        if h.get("head_sha") and h["head_sha"] != source_head_sha(src):
            emit("warning", message="Diskin başı kayıttan sonra değişmiş. Disk o zamandan beri kullanıldıysa "
                 "bazı dosyaların üzerine yazılmış olabilir; kurtarmadan önce önizleyin.")
    return h, fp


def load_items(fp, emit, stop, emit_volumes=True):
    """Kayıttaki bölüm ve dosyaları FOUND'a yükler ve yayımlar. Yüklenen Found listesini döndürür."""
    out, top = [], 0
    with fp:
        for raw in fp:
            if stop.is_set():
                break
            d = json.loads(raw)
            t = d.pop("type", None)
            if t == "volume":
                if emit_volumes:
                    VOLUMES.append(d)
                    emit("volume", **d)
            elif t == "file":
                if d.get("data") is not None:
                    d["data"] = base64.b64decode(d["data"])
                if d.get("extents") is not None:
                    d["extents"] = [tuple(x) for x in d["extents"]]
                fid = d.get("id")
                f = make_found(**d)
                f.id = fid
                with _found_lock:
                    FOUND[fid] = f
                top = max(top, fid)
                out.append(f)
                emit("file", **f.to_event())
                if len(out) % 5000 == 0:
                    emit("phase", text="Tarama kaydı açılıyor", fraction=None)
    with _found_lock:
        _next_id[0] = max(_next_id[0], top + 1)
    return out


def load_scan(req, emit, stop):
    """Kaydı açıp sonuçları taranmış gibi yeniden yayımlar (devam etmeden)."""
    t0 = time.time()
    h, fp = open_scan(req["path"], req["source"], emit)
    if h is None:
        emit("done", stopped=True, seconds=0, count=0)
        return
    n = len(load_items(fp, emit, stop))
    emit("loaded", meta=h.get("gui") or {}, saved=h.get("saved"), count=n, progress=h.get("progress") or {})
    emit("done", stopped=stop.is_set(), seconds=time.time() - t0, count=n, loaded=True)


def drop_prefix(runs, k):
    """Alan listesinin ilk k baytını at (derin taramaya kaldığı yerden devam)."""
    out = []
    for s, l in runs:
        if k >= l:
            k -= l
            continue
        out.append((s + k, l - k))
        k = 0
    return out


def carve_counters(items):
    """Yüklenen derin tarama dosyalarından ad sayaçları (fotograf_00012 → 12): devamda ad çakışmasın."""
    c = {}
    for f in items:
        if f.origin == "carve":
            m = re.search(r"_(\d{5,})\.[^.]+$", f.name or "")
            if m:
                c[f.ext] = max(c.get(f.ext, 0), int(m.group(1)))
    return c


# ───────────────────────────── galeri küçük resimleri ─────────────────────────────

THUMB_MAX = 40 * MB
# Yalnızca testler için: derin taramada her parçadan sonra bekleme (kesip devam etmeyi denemek için).
# pkexec ortamı temizlediğinden gerçek (root) taramada etkisi yok.
TEST_SLOW = float(os.environ.get("DOSYA_KURTARMA_TEST_YAVAS") or 0)


def read_range(f, src, off, n):
    """Bulunan dosyanın [off, off+n) baytları; parçalı (extent) ve boşluklu dosyalar dahil."""
    n = min(n, f.size - off)
    if off < 0 or n <= 0:
        return b""
    if f.origin == "trash":
        with open(f.path, "rb") as fp:
            fp.seek(off)
            data = fp.read(n)
    elif f.data is not None:
        data = bytes(f.data[off:off + n])
    else:
        out, pos, end = [], 0, off + n
        for eoff, length in f.extents:
            s, e = pos, pos + length
            if e > off and s < end:
                a, b = max(off, s), min(end, e)
                if eoff is None:
                    out.append(bytes(b - a))
                else:
                    d = src.read(eoff + (a - s), b - a)
                    out.append(d + bytes(b - a - len(d)))
            pos = e
            if pos >= end:
                break
        data = b"".join(out)
    return data + bytes(n - len(data)) if len(data) < n else data


# ───────────────────────────── doğrulama (yapı denetimi) ─────────────────────────────
# Kurtarılan dosyanın yapısı baştan sona yürünür: JPEG işaretçileri ve sıkıştırılmış verideki geçersiz
# baytlar, PNG/ZIP/gzip sağlama toplamları (CRC) ve açılması, MP4'te her örneğin (karenin) diskte
# yeri ve H.264/HEVC NAL yapısı, MP3 çerçeve zinciri, PDF xref tablosu. Saf Python: motor root
# çalıştığı için resim/video çözücüsü (C kütüphanesi) güvenilmeyen veriyle burada çalıştırılmaz.


class Bad(Exception):
    def __init__(self, why, at=None):
        super().__init__(why)
        self.why, self.at = why, at


class VReader:
    """Doğrulayıcılar için okuma: 1 MB'lık pencere önbelleği; dosya sonunu aşan okuma = kesik dosya."""

    def __init__(self, rd, size):
        self.rd, self.size = rd, size
        self.base, self.buf = 0, b""

    def get(self, off, n):
        if off < 0 or n < 0 or off + n > self.size:
            raise Bad("dosya kesik: yapı dosyanın sonundan sonra da sürüyor", min(max(off, 0), self.size))
        b = self.base
        if b <= off and off + n <= b + len(self.buf):
            return self.buf[off - b:off - b + n]
        if n >= MB:
            return self.rd(off, n)
        self.base, self.buf = off, self.rd(off, min(MB, self.size - off))
        return self.buf[:n]


ZERO4K = bytes(4096)


def chk_jpeg(r):
    if r.get(0, 3) != b"\xff\xd8\xff":
        raise Bad("JPEG başlığı yok", 0)
    pos, scans = 2, 0
    while True:
        b = r.get(pos, 2)
        if b[0] != 0xFF:
            raise Bad("JPEG yapısı bozuk", pos)
        m = b[1]
        if m == 0xFF:
            pos += 1
            continue
        if m == 0xD9:
            if not scans:
                raise Bad("JPEG'de görüntü verisi yok", pos)
            return "JPEG yapısı baştan sona sağlam (%d tarama, bitiş işareti yerinde)" % scans
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            pos += 2
            continue
        if m < 0xC0 or m == 0xD8:
            raise Bad("JPEG'in içinde başka veri" if m == 0xD8 else "JPEG yapısı bozuk", pos)
        ln = struct.unpack(">H", r.get(pos + 2, 2))[0]
        if ln < 2:
            raise Bad("JPEG yapısı bozuk", pos)
        pos += 2 + ln
        if m == 0xDA:
            pos = _jpeg_entropy(r, pos)
            scans += 1


def _jpeg_entropy(r, p):
    """Sıkıştırılmış görüntü verisi: 0xFF'ten sonra yalnızca 00, RST ya da bir işaretçi gelebilir;
    4 KB sıfır görüntü verisinde olmaz (silinmiş / TRIM / başka dosya)."""
    while True:
        n = min(MB, r.size - p)
        if n <= 1:
            raise Bad("JPEG kesik: bitiş işareti yok", r.size)
        chunk = r.get(p, n)
        z = chunk.find(ZERO4K)
        lim = n - 1 if z < 0 else z
        i = chunk.find(b"\xff", 0, lim)
        while i >= 0:
            nb = chunk[i + 1]
            if nb != 0 and nb != 0xFF and not 0xD0 <= nb <= 0xD7:
                if nb < 0xC0 and nb != 0x01:
                    raise Bad("JPEG görüntü verisi bozuk (başka veri)", p + i)
                return p + i
            i = chunk.find(b"\xff", i + 1, lim)
        if z >= 0:
            raise Bad("JPEG görüntü verisi sıfırlarla dolu (silinmiş / üzerine yazılmış)", p + z)
        p += n - 1


def chk_png(r):
    if r.get(0, 8) != b"\x89PNG\r\n\x1a\n":
        raise Bad("PNG başlığı yok", 0)
    pos, d, idat = 8, zlib.decompressobj(), 0
    while True:
        h = r.get(pos, 8)
        ln, typ = struct.unpack(">I4s", h)
        if ln > 1 << 31 or not typ.isalpha():
            raise Bad("PNG parça yapısı bozuk", pos)
        crc = zlib.crc32(typ)
        o, rem = pos + 8, ln
        while rem:
            k = min(rem, MB)
            data = r.get(o, k)
            crc = zlib.crc32(data, crc)
            if typ == b"IDAT":
                try:
                    d.decompress(data, MB)
                    while d.unconsumed_tail:
                        d.decompress(d.unconsumed_tail, MB)
                except zlib.error:
                    raise Bad("PNG görüntü verisi açılamıyor (bozuk)", o)
            o += k
            rem -= k
        if struct.unpack(">I", r.get(o, 4))[0] != crc & 0xFFFFFFFF:
            raise Bad("PNG sağlama toplamı (CRC) tutmuyor: %s parçası bozuk" % typ.decode(), pos)
        idat += typ == b"IDAT"
        if typ == b"IEND":
            if not idat or not d.eof:
                raise Bad("PNG görüntü verisi eksik", pos)
            return "PNG: tüm parçaların sağlama toplamı tutuyor, görüntü verisi açılıyor"
        pos = o + 4


def chk_gif(r):
    h = r.get(0, 13)
    if h[:6] not in (b"GIF87a", b"GIF89a"):
        raise Bad("GIF başlığı yok", 0)
    pos = 13 + (3 << ((h[10] & 7) + 1) if h[10] & 0x80 else 0)
    frames = 0

    def blocks(p):
        while True:
            n = r.get(p, 1)[0]
            p += 1
            if not n:
                return p
            p += n

    while True:
        c = r.get(pos, 1)[0]
        if c == 0x3B:
            if not frames:
                raise Bad("GIF'te kare yok", pos)
            return "GIF yapısı sağlam (%d kare, bitiş işareti yerinde)" % frames
        if c == 0x21:
            pos = blocks(pos + 2)
        elif c == 0x2C:
            d = r.get(pos, 10)
            pos += 10 + (3 << ((d[9] & 7) + 1) if d[9] & 0x80 else 0)
            if r.get(pos, 1)[0] > 12:
                raise Bad("GIF görüntü verisi bozuk", pos)
            pos = blocks(pos + 1)
            frames += 1
        else:
            raise Bad("GIF yapısı bozuk (başka veri)", pos)


def chk_zip(r):
    """ZIP ve ZIP tabanlı belgeler (docx, xlsx, odt…): merkez dizin, her girdinin açılması ve CRC'si."""
    tail_off = max(0, r.size - 65558)
    tail = r.get(tail_off, r.size - tail_off)
    e = tail.rfind(b"PK\x05\x06")
    if e < 0:
        raise Bad("ZIP dizini (sondaki) yok: dosya kesik ya da sonu üzerine yazılmış", r.size)
    eo = tail_off + e
    n, cd_size, cd_off = struct.unpack_from("<HII", tail, e + 10)
    if 0xFFFFFFFF in (cd_size, cd_off) or n == 0xFFFF:
        loc = r.get(eo - 20, 20)
        if loc[:4] != b"PK\x06\x07":
            raise Bad("ZIP64 dizini bulunamadı", eo)
        z = r.get(struct.unpack_from("<Q", loc, 8)[0], 56)
        if z[:4] != b"PK\x06\x06":
            raise Bad("ZIP64 dizini bozuk", eo)
        n, cd_size, cd_off = struct.unpack_from("<QQQ", z, 32)
    shift = eo - cd_size - cd_off  # başına veri eklenmiş (SFX) arşivler
    cd = r.get(cd_off + shift, cd_size)
    p, checked = 0, 0
    for _ in range(n):
        if cd[p:p + 4] != b"PK\x01\x02":
            raise Bad("ZIP merkez dizini bozuk", cd_off + shift + p)
        flags, method = struct.unpack_from("<HH", cd, p + 8)
        crc, csize, usize = struct.unpack_from("<III", cd, p + 16)
        nl, xl, cl = struct.unpack_from("<HHH", cd, p + 28)
        lho = struct.unpack_from("<I", cd, p + 42)[0]
        name = cd[p + 46:p + 46 + nl].decode("utf-8", "replace")
        x, xe = p + 46 + nl, p + 46 + nl + xl
        while x + 4 <= xe:  # ZIP64 ek alanı
            hid, hl = struct.unpack_from("<HH", cd, x)
            if hid == 1:
                q = x + 4
                if usize == 0xFFFFFFFF:
                    usize, q = struct.unpack_from("<Q", cd, q)[0], q + 8
                if csize == 0xFFFFFFFF:
                    csize, q = struct.unpack_from("<Q", cd, q)[0], q + 8
                if lho == 0xFFFFFFFF:
                    lho = struct.unpack_from("<Q", cd, q)[0]
            x += 4 + hl
        p = xe + cl
        lh = r.get(lho + shift, 30)
        if lh[:4] != b"PK\x03\x04":
            raise Bad("ZIP girdisi yerinde değil: %s" % name, lho + shift)
        o = lho + shift + 30 + struct.unpack_from("<H", lh, 26)[0] + struct.unpack_from("<H", lh, 28)[0]
        if flags & 1 or method not in (0, 8):  # şifreli ya da başka sıkıştırma: yalnızca yeri denetlenir
            r.get(o + csize - 1, 1) if csize else None
            continue
        d = zlib.decompressobj(-15) if method == 8 else None
        c, rem, got = 0, csize, 0
        try:
            while rem:
                k = min(rem, MB)
                data = r.get(o, k)
                if d:
                    out = d.decompress(data, 4 * MB)
                    while True:
                        c, got = zlib.crc32(out, c), got + len(out)
                        if not d.unconsumed_tail:
                            break
                        out = d.decompress(d.unconsumed_tail, 4 * MB)
                else:
                    c, got = zlib.crc32(data, c), got + len(data)
                o += k
                rem -= k
            if d:
                out = d.flush()
                c, got = zlib.crc32(out, c), got + len(out)
        except zlib.error:
            raise Bad("ZIP girdisi açılamıyor: %s" % name, o)
        if c & 0xFFFFFFFF != crc or got != usize:
            raise Bad("ZIP girdisinin sağlama toplamı tutmuyor: %s" % name, o)
        checked += 1
    return "Arşiv yapısı sağlam: %d girdinin hepsi açılıyor, sağlama toplamları tutuyor" % checked


def chk_gzip(r):
    d, o = zlib.decompressobj(31), 0
    try:
        while o < r.size and not d.eof:
            k = min(MB, r.size - o)
            d.decompress(r.get(o, k), 4 * MB)
            while d.unconsumed_tail:
                d.decompress(d.unconsumed_tail, 4 * MB)
            o += k
    except zlib.error:
        raise Bad("gzip verisi açılamıyor ya da sağlama toplamı tutmuyor", o)
    if not d.eof:
        raise Bad("gzip kesik", r.size)
    return "gzip: açılıyor, sağlama toplamı (CRC) tutuyor"


def chk_mp3(r):
    pos = 0
    h = r.get(0, 10) if r.size >= 10 else b""
    if h[:3] == b"ID3":
        pos = 10 + ((h[6] & 127) << 21 | (h[7] & 127) << 14 | (h[8] & 127) << 7 | (h[9] & 127))
        pos += 10 if h[5] & 0x10 else 0
        while pos < r.size and r.get(pos, 1) == b"\0":  # ID3 dolgusu
            pos += 1
    end = r.size
    if end >= 128 and r.get(end - 128, 3) == b"TAG":
        end -= 128
    frames = 0
    while pos + 4 <= end:
        ln = mp3_frame_len(r.get(pos, 4))
        if not ln:
            rest = r.get(pos, min(end - pos, 64))
            if frames and (rest[:8] == b"APETAGEX" or rest[:6] == b"LYRICS"):
                break  # sondaki etiket
            if frames and not rest.strip(b"\0"):
                q = pos  # sıfırlar: dosyanın sonuna kadar sürüyorsa boşluk, sonra veri varsa bozulma
                while q < end:
                    k = min(MB, end - q)
                    if r.get(q, k).strip(b"\0"):
                        raise Bad("MP3'ün ortası sıfırlarla dolu (silinmiş / üzerine yazılmış)", pos)
                    q += k
                break
            if not frames:
                raise Bad("MP3 çerçevesi bulunamadı (Layer III değil ya da baş bozuk)", pos)
            raise Bad("MP3 çerçeve zinciri kopuyor (başka veri)", pos)
        if pos + ln > end:
            raise Bad("MP3 kesik: son çerçeve eksik", pos)
        if frames % 64 == 0 and r.get(pos + 4, min(ln - 4, 512)) == bytes(min(ln - 4, 512)) and ln > 200:
            # ses verisi tamamen sıfırsa (sessiz kısımlar bile sıfır değildir) silinmiştir
            if r.get(pos, ln)[36:] == bytes(ln - 36):
                raise Bad("MP3 ses verisi sıfırlarla dolu (silinmiş)", pos)
        pos += ln
        frames += 1
    if not frames:
        raise Bad("MP3 çerçevesi yok", pos)
    return "MP3: %d çerçevenin zinciri baştan sona sağlam" % frames


def chk_pdf(r):
    head = r.get(0, min(1024, r.size))
    if b"%PDF-" not in head:
        raise Bad("PDF başlığı yok", 0)
    to = max(0, r.size - 2048)
    tail = r.get(to, r.size - to)
    if b"%%EOF" not in tail:
        raise Bad("PDF kesik: bitiş (%%EOF) yok", r.size)
    m = list(re.finditer(rb"startxref\s+(\d+)", tail))
    if not m:
        raise Bad("PDF'te çapraz başvuru (startxref) yok", r.size)
    x = int(m[-1].group(1))
    if x >= r.size:
        raise Bad("PDF çapraz başvurusu dosyanın dışını gösteriyor (kesik)", r.size)
    t = r.get(x, min(64, r.size - x))
    if re.match(rb"\s*\d+\s+\d+\s+obj", t):
        return "PDF: bitiş ve çapraz başvuru akışı yerinde (nesneler sıkıştırılmış, tek tek denetlenmedi)"
    if not t.lstrip().startswith(b"xref"):
        raise Bad("PDF çapraz başvuru tablosu yerinde değil", x)
    p = x + t.index(b"xref") + 4
    checked = 0
    while True:
        h = r.get(p, min(64, r.size - p))
        mm = re.match(rb"\s*(\d+)\s+(\d+)\s*?\r?\n?", h)
        if not mm or h.lstrip().startswith(b"trailer"):
            break
        first, cnt = int(mm.group(1)), int(mm.group(2))
        p += mm.end()
        while r.get(p, 1) in b" \r\n":
            p += 1
        tab = r.get(p, 20 * cnt)
        for i in range(cnt):
            e = tab[20 * i:20 * i + 20]
            if e[17:18] != b"n":
                continue
            off = int(e[:10])
            if checked < 20000:
                s = r.get(off, min(40, r.size - off)) if off < r.size else b""
                if not re.match(rb"\s*%d\s+\d+\s+obj" % (first + i), s):
                    raise Bad("PDF nesnesi %d yerinde değil (bozuk / üzerine yazılmış)" % (first + i), off)
                checked += 1
        p += 20 * cnt
    return "PDF: %d nesnenin hepsi yerinde, bitiş işareti var" % checked


# ── MP4 / MOV ──

MP4_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf"}


def mp4_boxes(buf, a, b):
    """[a, b) aralığındaki kutular: (tür, içerik başı, içerik sonu)."""
    p = a
    while p + 8 <= b:
        sz, typ = struct.unpack_from(">I4s", buf, p)
        hl = 8
        if sz == 1:
            sz, hl = struct.unpack_from(">Q", buf, p + 8)[0], 16
        elif sz == 0:
            sz = b - p
        if sz < hl or p + sz > b:
            return
        yield typ, p + hl, p + sz
        p += sz


def mp4_top(r):
    """Üst düzey kutular: [(tür, başlangıç, boyut)]; yapı bozuksa Bad."""
    out, pos = [], 0
    while pos + 8 <= r.size:
        h = r.get(pos, 16 if pos + 16 <= r.size else 8)
        sz, typ = struct.unpack_from(">I4s", h)
        if sz == 1:
            sz = struct.unpack_from(">Q", h, 8)[0]
        elif sz == 0:
            sz = r.size - pos
        if sz < 8 or not all(32 <= c < 127 for c in typ):
            if out and not h.strip(b"\0"):
                break  # sondaki sıfırlar (derin taramanın boyut tahmini)
            raise Bad("MP4 kutu yapısı bozuk", pos)
        out.append((typ, pos, sz))
        if pos + sz > r.size:
            break
        pos += sz
    return out


def mp4_tracks(moov):
    """moov içeriği → izler: dict(kind, codec, nal (uzunluk alanı baytı ya da 0), samples=[(ofset, boyut)],
    timescale, duration, stsd (ham))."""
    tracks = []
    for typ, a, b in mp4_boxes(moov, 0, len(moov)):
        if typ != b"trak":
            continue
        t = dict(kind=None, codec=None, nal=0, sizes=[], chunks=[], stsc=[], timescale=0, duration=0,
                 stsd=None, sync=None)

        def walk(a, b):
            for ty, x, y in mp4_boxes(moov, a, b):
                if ty in MP4_CONTAINERS:
                    walk(x, y)
                elif ty == b"hdlr":
                    t["kind"] = moov[x + 8:x + 12].decode("latin-1")
                elif ty == b"mdhd":
                    if moov[x] == 1:
                        t["timescale"], t["duration"] = struct.unpack_from(">IQ", moov, x + 20)
                    else:
                        t["timescale"], t["duration"] = struct.unpack_from(">II", moov, x + 12)
                elif ty == b"stsd":
                    t["stsd"] = moov[x:y]
                    if y - x >= 16:
                        t["codec"] = moov[x + 12:x + 16].decode("latin-1")
                        e_end = x + 8 + struct.unpack_from(">I", moov, x + 8)[0]
                        for cy, cx, cz in mp4_boxes(moov, x + 8 + 86, min(e_end, y)):
                            if cy == b"avcC" and cz - cx > 5:
                                t["nal"] = (moov[cx + 4] & 3) + 1
                            elif cy == b"hvcC" and cz - cx > 22:
                                t["nal"] = (moov[cx + 21] & 3) + 1
                elif ty == b"stsz":
                    ss, n = struct.unpack_from(">II", moov, x + 4)
                    t["sizes"] = [ss] * n if ss else list(struct.unpack_from(">%dI" % n, moov, x + 12))
                elif ty == b"stco":
                    n = struct.unpack_from(">I", moov, x + 4)[0]
                    t["chunks"] = list(struct.unpack_from(">%dI" % n, moov, x + 8))
                elif ty == b"co64":
                    n = struct.unpack_from(">I", moov, x + 4)[0]
                    t["chunks"] = list(struct.unpack_from(">%dQ" % n, moov, x + 8))
                elif ty == b"stss":
                    n = struct.unpack_from(">I", moov, x + 4)[0]
                    t["sync"] = [v - 1 for v in struct.unpack_from(">%dI" % n, moov, x + 8)]
                elif ty == b"stsc":
                    n = struct.unpack_from(">I", moov, x + 4)[0]
                    t["stsc"] = [struct.unpack_from(">II", moov, x + 8 + 12 * i) for i in range(n)]
        walk(a, b)
        samples, si, sizes, stsc = [], 0, t["sizes"], t["stsc"]
        k = 0
        for ci, co in enumerate(t["chunks"], 1):
            while k + 1 < len(stsc) and stsc[k + 1][0] <= ci:
                k += 1
            spc = stsc[k][1] if stsc else 1
            for _ in range(spc):
                if si >= len(sizes):
                    break
                samples.append((co, sizes[si]))
                co += sizes[si]
                si += 1
        t["samples"] = samples
        tracks.append(t)
    return tracks


NAL_FORBIDDEN = re.compile(rb"\x00\x00[\x00-\x02]")


def nal_ok(r, off, size, nl, hevc, deep=False):
    """Bir video örneği (kare) uzunluk önekli NAL birimlerinden oluşmalı ve tam dolmalı. deep: NAL
    içeriği de okunur; H.264/HEVC'de "öykünme önleme" yüzünden içerikte 00 00 00/01/02 olamaz
    (sıfırlanmış ya da araya başka veri girmiş kare)."""
    p, end, n = off, off + size, 0
    if size >= 4096 and r.get(off, 4096) == ZERO4K:
        return False
    data = r.get(off, size) if deep else None
    while p < end:
        if p + nl + 1 > end:
            return False
        h = r.get(p, nl + 2)
        ln = int.from_bytes(h[:nl], "big")
        if ln == 0 or p + nl + ln > end or h[nl] & 0x80:
            return False
        if hevc:
            if (h[nl] >> 1) & 0x3F > 47 or not h[nl + 1] & 7:
                return False
        elif not 1 <= h[nl] & 0x1F <= 23:
            return False
        if data is not None:
            a = p - off + nl
            if NAL_FORBIDDEN.search(data, a, a + ln):
                return False
        p += nl + ln
        n += 1
    return n > 0


def chk_mp4(r):
    top = mp4_top(r)
    moov = next(((p, s) for t, p, s in top if t == b"moov"), None)
    if moov is None:
        raise Bad("moov (video dizini) yok: oynatılamaz; onarım için aynı cihazdan bir örnek video gerekir",
                  None)
    if moov[0] + moov[1] > r.size:
        raise Bad("moov kesik", r.size)
    if moov[1] > 256 * MB:
        raise Bad("moov anormal büyük", moov[0])
    m = r.get(moov[0], moov[1])
    hl = 16 if struct.unpack_from(">I", m)[0] == 1 else 8
    tracks = mp4_tracks(m[hl:])
    if not any(t["samples"] for t in tracks):
        raise Bad("MP4 dizininde örnek yok", moov[0])
    worst = None
    total = 0
    for t in tracks:
        s = t["samples"]
        total += len(s)
        if not s:
            continue
        inside = sum(1 for o, z in s if o + z <= r.size)
        if inside < len(s):
            first_out = next(i for i, (o, z) in enumerate(s) if o + z > r.size)
            raise Bad("video kesik: %s izinin yalnızca %%%d kadarı dosyada" % (t["kind"] or "?",
                                                                                first_out * 100 // len(s)),
                      s[first_out][0])
        n = len(s)
        if t["kind"] == "vide" and t["nal"]:
            hevc = t["codec"] in ("hvc1", "hev1")
            step = max(1, n // 3000)
            # içeriği de okunan kareler: toplam en çok ~64 MB
            avg = max(1, sum(z for _, z in s[::step]) // max(1, len(s[::step])))
            dstep = max(step, n * avg // (64 * MB) + 1)
            prev = 0
            for i in range(0, n, step):
                deep = i % dstep < step
                if not nal_ok(r, s[i][0], s[i][1], t["nal"], hevc, deep):
                    j = prev
                    while j < i and nal_ok(r, s[j][0], s[j][1], t["nal"], hevc, deep):
                        j += 1
                    if worst is None or s[j][0] < worst[0]:
                        worst = (s[j][0], j * 100 // n)
                    break
                prev = i
        else:  # ses vb.: yalnızca tamamen sıfırlanmış örnekler yakalanabilir
            for i in range(0, n, max(1, n // 3000)):
                o, z = s[i]
                if z >= 64 and r.get(o, min(z, 4096)) == bytes(min(z, 4096)):
                    if worst is None or o < worst[0]:
                        worst = (o, i * 100 // n)
                    break
    if worst:
        raise Bad("veri, videonun yaklaşık %%%d noktasından sonra bozuk (başka veri ya da sıfır)" % worst[1],
                  worst[0])
    kinds = ", ".join(sorted({t["kind"] or "?" for t in tracks}))
    return "MP4/MOV: dizin sağlam, %d örneğin hepsi dosyanın içinde (%s); görüntü verisi denetlendi" % (
        total, kinds)


# ───────────────────────────── video onarımı ─────────────────────────────
# 1) İki parçalı video: kamera/telefon videoyu yazarken veri (mdat) bir yere, dizin (moov) dosyanın
#    sonuna yazılır. Disk parçalıysa derin tarama başlığı + verinin başını bulur ama dizini bulamaz
#    (ST_PARTIAL); dizin ise diskte başka yerde "tek başına moov" olarak durur. Dizindeki örnek
#    (kare) ofsetleri başlıktaki mdat ile eşleşirse ikisi birleştirilir; aradaki kopma noktası
#    karelerin NAL yapısıyla bulunur.
# 2) Örnek videoyla onarım (untrunc benzeri): dizini hiç yazılmamış videoda (kayıt yarıda kesilmiş,
#    dizin üzerine yazılmış) mdat'taki H.264/HEVC NAL birimleri tek tek ayıklanır, aynı cihazın sağlam
#    bir videosundan alınan ayarlarla (SPS/PPS) ffmpeg ile yeniden MP4 yapılır. Ses kurtarılmaz.

ORPHAN_MOOV = {}  # derin taramada tek başına bulunan moov kutuları: mutlak ofset → (boyut, küme hizası)


def mp4_video_track(tracks):
    for t in tracks:
        if t["kind"] == "vide" and t["nal"] and t["samples"]:
            return t
    return None


def param_sets(t):
    """İzin avcC/hvcC kutusundaki parametre kümeleri (VPS/SPS/PPS) → [NAL baytları]."""
    st = t.get("stsd") or b""
    if len(st) < 16:
        return []
    e_end = min(len(st), 8 + struct.unpack_from(">I", st, 8)[0])
    out = []
    for typ, a, b in mp4_boxes(st, 8 + 86, e_end):
        c = st[a:b]
        try:
            if typ == b"avcC":
                p, n = 6, c[5] & 31
                for _ in range(n):
                    ln = struct.unpack_from(">H", c, p)[0]
                    out.append(c[p + 2:p + 2 + ln])
                    p += 2 + ln
                n, p = c[p], p + 1
                for _ in range(n):
                    ln = struct.unpack_from(">H", c, p)[0]
                    out.append(c[p + 2:p + 2 + ln])
                    p += 2 + ln
            elif typ == b"hvcC":
                p = 23
                for _ in range(c[22]):
                    cnt = struct.unpack_from(">H", c, p + 1)[0]
                    p += 3
                    for _ in range(cnt):
                        ln = struct.unpack_from(">H", c, p)[0]
                        out.append(c[p + 2:p + 2 + ln])
                        p += 2 + ln
        except (struct.error, IndexError):
            pass
    return [x for x in out if x]


def rebuild_bifragment(src, emit, stop, root_of=None):
    """Derin tarama sonunda: dizini (moov) olmayan videolar ile tek başına bulunan dizinleri eşleştirir,
    birleşenleri yeni dosya olarak listeler. Bulunan sayısı."""
    if not ORPHAN_MOOV or src is None:
        return 0
    moovs = []
    for off, (sz, align) in sorted(ORPHAN_MOOV.items()):
        try:
            m = src.read(off, sz)
            hl = 16 if struct.unpack_from(">I", m)[0] == 1 else 8
            tracks = mp4_tracks(m[hl:])
        except Exception:
            continue
        t = mp4_video_track(tracks)
        allsm = [s for tr in tracks for s in tr["samples"]]
        if t is None or not allsm:
            continue
        moovs.append((off, sz, min(o for o, _ in allsm), max(o + z for o, z in allsm), align))
    if not moovs:
        return 0
    with _found_lock:
        broken = [f for f in FOUND.values() if f.origin == "carve" and f.status == ST_PARTIAL
                  and (f.ext or "") in ("mp4", "mov", "m4v", "3gp") and len(f.extents or ()) == 1]
    made = 0
    used = set()
    for f in broken:
        if stop.is_set():
            break
        A = f.extents[0][0]
        try:
            top = mp4_top(VReader(lambda o, n, A=A: src.read(A + o, n), f.size))
        except Bad:
            continue
        if any(t == b"moov" for t, _, _ in top):
            continue
        md = next(((p, s) for t, p, s in top if t == b"mdat"), None)
        if md is None:
            continue
        hl = 16 if struct.unpack(">I", src.read(A + md[0], 4))[0] == 1 else 8
        P, E = md[0] + hl, md[0] + md[1]
        for moff, msz, lo, hi, align in moovs:
            if moff in used or not (P <= lo < P + MB and hi <= E and E - hi < 4 * MB):
                continue
            g = _splice(src, A, E, moff, msz, align, f)
            if g is None:
                continue
            K, why, sure = g
            used.add(moff)
            ext = f.ext
            name = os.path.splitext(f.name)[0] + " (birleştirildi)." + ext
            ext2 = [(A, E), (moff, msz)] if K == E else [(A, K), (moff - (E - K), E - K + msz)]
            note = ("Video birleştirildi: dizini (moov) diskte ayrı bir yerde bulundu" if K == E else
                    "Parçalı video birleştirildi: ilk %s bir yerde, kalanı ve dizini başka yerde" % fmt_size(K))
            if not sure:
                note += " · kopma noktası kesin bulunamadı: birleşme yerinde birkaç karede bozulma olabilir"
            nf = make_found(name=name, root=f.root, dir="", size=E + msz, ext=ext, mtime=f.mtime,
                            origin="carve", status=ST_VERIFIED if sure else ST_PARTIAL, extents=ext2,
                            offset=A, chk=why, note=note)
            register(nf)
            emit("file", **nf.to_event())
            made += 1
            break
    return made


def _splice(src, A, E, moff, msz, align, f):
    """Başlık A'da (verinin başı), dizin moff'ta (önünde verinin sonu). Kopma noktası K: [0, K) A'dan,
    [K, E) dizinin önündeki parçadan. İki parça da küme sınırında başlar. Adaylar: ileri yönde (A'dan)
    bozulan ilk kare ile geri yönde (dizin parçasından) bozulan son kare arası; NAL yapısı ve gerekirse
    ffmpeg ile çözme denemesi eler. (K, açıklama, kesin mi) ya da None."""
    try:
        m = src.read(moff, msz)
        tracks = mp4_tracks(m[16 if struct.unpack_from(">I", m)[0] == 1 else 8:])
    except Exception:
        return None
    t = mp4_video_track(tracks)
    if t is None:
        return None
    s = sorted(t["samples"])
    hevc, nl = t["codec"] in ("hvc1", "hev1"), t["nal"]
    shift = moff - E  # dizin parçasında dosya ofseti o'nun diskteki yeri: moff - E + o

    def reader(K):
        ext = [(A, E), (moff, msz)] if K == E else [(A, K), (moff - (E - K), E - K + msz)]
        g = make_found(extents=ext, size=E + msz, origin="carve")
        return lambda o, n: read_range(g, src, o, n)

    def rd2(o, n):
        if shift + o < 0:
            return bytes(n)
        return src.read(shift + o, n)

    r1, r2 = VReader(lambda o, n: src.read(A + o, n), E), VReader(rd2, E)
    j = next((i for i, (o, z) in enumerate(s) if not nal_ok(r1, o, z, nl, hevc)), None)
    k = next((i for i in range(len(s) - 1, -1, -1) if not nal_ok(r2, s[i][0], s[i][1], nl, hevc)), None)
    hi = s[j][0] + s[j][1] if j is not None else E
    lo = s[k][0] + 1 if k is not None else 1
    cands = []
    if (shift - A) % align == 0:
        cands = list(range((lo + align - 1) // align * align, min(hi, E - 1) + 1, align))
    if (moff - A) % align == 0 and hi >= E:
        cands.append(E)
    # pencerenin kareleri içerik dahil (00 00 0x kuralı) geçerli olmalı
    win = [x for x in s if x[0] + x[1] > lo - 1 and x[0] < hi + 1] or s[-1:]
    ok = []
    for K in cands:
        if K != E and shift + K < 0:
            continue
        rK = VReader(reader(K), E + msz)
        if all(nal_ok(rK, o, z, nl, hevc, True) for o, z in win[:64]):
            ok.append(K)
    if not ok:
        return None
    sure = len(ok) == 1
    if not sure:
        at = next((x for x in tracks if x["kind"] == "soun" and x["codec"] == "mp4a" and x["samples"]), None)
        best = _decode_pick(ok, reader, s, win, t, E + msz, at, align)
        if best is not None:
            ok, sure = [best[0]], best[1]
    K = ok[0]
    st, why = verify_reader("mp4", reader(K), E + msz)
    if st != ST_VERIFIED:
        return None
    return K, why, sure


DECODE_ERR = re.compile(rb"concealing|corrupt decoded frame|error while decoding|Reference \d+ >=|"
                        rb"Invalid NAL|decode_slice_header error|illegal|out of range", re.I)


def _decode_pick(cands, reader, s, win, t, size, at, align):
    """Birden çok kopma noktası adayı. Puan: (1) pencere çevresindeki kareler ffmpeg ile çözülür
    (kullanıcı yetkisiyle, veri boru üzerinden; anahtar kareden başlanır), çözme hatası az olan;
    (2) aradaki ses (AAC) çerçevelerinin ilk baytı geçerli öğe (SCE/CPE) olan. (K, kesin mi) ya da None."""
    hevc, nl = t["codec"] in ("hvc1", "hev1"), t["nal"]
    w0 = s.index(win[0])
    order = {x: i for i, x in enumerate(t["samples"])}  # dosyadaki sıra → kare sırası
    keys = t["sync"] if t["sync"] is not None else [0]
    k0 = max([k for k in keys if k <= order.get(s[w0], w0)] or [max(0, w0 - 30)])
    first = min(w0, k0)  # anahtar kareden başla: önceki karelere başvurma hatası çıkmasın
    last = min(len(s), s.index(win[-1]) + 4)
    ps = param_sets(t)
    uid, gid = (SESSION.uid, SESSION.gid) if os.geteuid() == 0 else (None, None)
    a_lo, a_hi = min(cands), max(cands) + align
    aud = [o for o, z in (at["samples"] if at else ()) if a_lo - 4096 <= o < a_hi and z >= 8]
    scores = []
    for K in cands[:96]:
        r = VReader(reader(K), size)
        err = jump = 0
        if FFMPEG:
            buf = bytearray(b"".join(b"\x00\x00\x00\x01" + x for x in ps))
            for o, z in s[first:last]:
                nal_extract(r, o, o + z, nl, hevc, buf.extend)
            try:
                # çöp veri çözücüyü her zaman "error" düzeyinde hataya düşürmez; hata gizleme
                # ("concealing … errors") ve "corrupt decoded frame" info düzeyinde yazılır
                # HEVC çözücüsü gizlemeyi bildirmez: küçük gri kareler de alınır, çöp veri karede
                # gürültü olarak görünür (ardışık kareler arası en büyük fark sıçrar)
                pr = run_as_user([FFMPEG, "-hide_banner", "-v", "info", "-nostdin", "-threads", "1", "-f",
                                  "hevc" if hevc else "h264", "-i", "pipe:0", "-vf", "scale=64:36,format=gray",
                                  "-f", "rawvideo", "pipe:1"], uid, gid, 60, data=bytes(buf))
                err = len(DECODE_ERR.findall(pr.stderr))
                fr = [pr.stdout[i:i + 2304] for i in range(0, len(pr.stdout) - 2303, 2304)]
                jump = max([sum(abs(x - y) for x, y in zip(fr[i], fr[i - 1])) for i in range(1, len(fr))] or [0])
            except (OSError, RuntimeError, subprocess.SubprocessError):
                err = 0
        bad_aud = sum(1 for o in aud if r.get(o, 1)[0] >> 4 not in (0, 2))
        scores.append((err + bad_aud, jump, K))
    scores.sort()
    if not scores:
        return None
    # kesin: tek aday hatasız (gizlenen hata yok, ses çerçeveleri geçerli); hatasızlar birden çoksa
    # kare sıçraması belirgin (%30) küçük olan
    sure = scores[0][0] == 0 and (len(scores) == 1 or scores[1][0] > 0 or scores[0][1] * 1.3 < scores[1][1])
    return scores[0][2], sure


def nal_start_key(h, hevc):
    """Kare başı NAL'inin "imzası": başlık + dilim başlığının sabit kalan ilk bitleri (H.264'te
    first_mb_in_slice, slice_type, pps_id; HEVC'de first_slice_segment ve pps_id). Bir kayıt boyunca
    aynı kalır; yeniden eşzamanlamada yanlış yerleri eler."""
    return bytes((h[0], h[1], h[2] & 0xE0)) if hevc else bytes((h[0], h[1] & 0xFE))


def _nal_cap(typ, hevc):
    """NAL türüne göre makul en büyük uzunluk: ayar (SPS/PPS/VPS), ayraç ve SEI birimleri küçüktür;
    yalnızca kare dilimleri büyüktür. Ses verisinde yakalanan uzun sahte "NAL"leri eler."""
    if hevc:
        return MB * 64 if typ <= 31 else 4096 if typ <= 34 else 16 if typ in (35, 36, 37) else 256 * 1024
    return MB * 64 if 1 <= typ <= 5 else 4096 if typ in (7, 8, 13, 15) else 16 if typ in (9, 10, 11, 12) \
        else 256 * 1024


def _nal_at(r, p, end, nl, hevc, strict=False, max_len=32 * MB, starts=None):
    """p'de geçerli bir NAL varsa uzunluğu (önek dahil), yoksa 0. strict: yeniden eşzamanlamada
    kullanılır: karenin başı olmalı (dilimse ilk dilim; starts verilmişse NAL başlığı örnek videoda kare
    başında görülenlerden biri), içerikte 00 00 0x olmamalı."""
    if p + nl + 3 > end:
        return 0
    h = r.get(p, nl + 3)
    ln = int.from_bytes(h[:nl], "big")
    if ln < 3 or p + nl + ln > end or ln > max_len or h[nl] & 0x80:
        return 0
    if hevc:
        typ = (h[nl] >> 1) & 0x3F
        if typ > 40 or not h[nl + 1] & 7 or h[nl + 1] >> 3 or ln > _nal_cap(typ, True):
            return 0
        if strict and not (32 <= typ <= 40 or typ <= 21 and h[nl + 2] & 0x80):
            return 0
    else:
        typ = h[nl] & 0x1F
        if not 1 <= typ <= 23 or ln > _nal_cap(typ, False):
            return 0
        if strict and not (typ in (6, 7, 8, 9) or typ in (1, 5) and h[nl + 1] & 0x80):
            return 0
    if strict and starts and nal_start_key(h[nl:nl + 3], hevc) not in starts:
        return 0
    if strict and NAL_FORBIDDEN.search(r.get(p + nl, ln)):
        return 0
    return nl + ln


def nal_extract(r, start, end, nl, hevc, write, stop=None, max_len=32 * MB, starts=None):
    """[start, end) arasındaki uzunluk önekli NAL'ler → write(Annex-B baytları). Aradaki ses ya da
    bozuk veri atlanır: sonraki "karenin başı" NAL'i aranır. (NAL sayısı, atlanan bayt)."""
    p, n, skipped = start, 0, 0
    sc = b"\x00\x00\x00\x01"
    while p < end:
        if stop is not None and n % 4096 == 0 and stop.is_set():
            break
        k = _nal_at(r, p, end, nl, hevc, max_len=max_len)
        if k:
            write(sc + r.get(p + nl, k - nl))
            p += k
            n += 1
            continue
        # eşzamanlama kayboldu (ses verisi ya da bozuk bölüm): aday yerler uzunluk önekinin ilk
        # baytı 00 olan konumlar (uzunluk < 16 MB)
        q, found = p + 1, None
        while q < end and found is None:
            chunk = r.get(q, min(MB, end - q))
            i = chunk.find(b"\x00") if nl >= 3 else 0
            while 0 <= i < len(chunk):
                c = q + i
                k1 = _nal_at(r, c, end, nl, hevc, True, max_len, starts)
                if k1 and (c + k1 == end or k1 >= 64 or _nal_at(r, c + k1, end, nl, hevc, max_len=max_len)):
                    found = c
                    break
                i = chunk.find(b"\x00", i + 1) if nl >= 3 else i + 1
            q += len(chunk)
        if found is None:
            skipped += end - p
            break
        skipped += found - p
        p = found
    return n, skipped


def _swallows(r, p, k, nl, hevc):
    """Uzun bir NAL adayının içinde art arda üç geçerli NAL zinciri varsa aday sahtedir (ses verisinde
    yakalanmış bir "uzunluk" gerçek kareleri yutuyordur)."""
    data, end = r.get(p + nl, k - nl), p + k
    i = data.find(b"\x00")
    while 0 <= i < len(data) - nl:
        q, n = p + nl + i, 0
        while n < 3:
            k1 = _nal_at(r, q, end, nl, hevc, max_len=k)
            if not k1:
                break
            q, n = q + k1, n + 1
            if q == end:
                n = 3
        if n == 3:
            return True
        i = data.find(b"\x00", i + 1)
    return False


def nal_iter(r, start, end, nl, hevc, stop=None, max_len=32 * MB, starts=None, skipped=None):
    """[start, end) arasındaki uzunluk önekli NAL'ler: (ofset, NAL baytları). Aradaki ses ya da bozuk
    veri atlanır (nal_extract ile aynı yeniden eşzamanlama); atlanan bayt skipped[0]'a eklenir."""
    p, n = start, 0
    while p < end:
        if stop is not None and n % 1024 == 0 and stop.is_set():
            return
        k = _nal_at(r, p, end, nl, hevc, max_len=max_len)
        nal = r.get(p + nl, k - nl) if k else b""
        if k and not NAL_FORBIDDEN.search(nal):  # ses verisindeki sahte "NAL"ler 00 00 0x içerir
            yield p, nal
            p += k
            n += 1
            continue
        q, found = p + 1, None
        while q < end and found is None:
            chunk = r.get(q, min(MB, end - q))
            i = chunk.find(b"\x00") if nl >= 3 else 0
            while 0 <= i < len(chunk):
                c = q + i
                k1 = _nal_at(r, c, end, nl, hevc, True, max_len, starts)
                if k1 and (c + k1 == end or k1 >= 64 or _nal_at(r, c + k1, end, nl, hevc, max_len=max_len)) \
                        and (k1 < 32 * 1024 or not _swallows(r, c, k1, nl, hevc)):
                    found = c
                    break
                i = chunk.find(b"\x00", i + 1) if nl >= 3 else i + 1
            q += len(chunk)
        if skipped is not None:
            skipped[0] += (found if found is not None else end) - p
        if found is None:
            return
        p = found


def nal_type(nal, hevc):
    return (nal[0] >> 1) & 0x3F if hevc else nal[0] & 0x1F


def _is_param(t, hevc):
    return t in (32, 33, 34) if hevc else t in (7, 8)


def _is_key(t, hevc):
    return 16 <= t <= 21 if hevc else t == 5


def video_param_candidates(f, src, r, ref_path=None, limit=24):
    """Kare çözmek için ayar adayları; sırayla videonun kendi dizini, örnek video, aynı taramada bulunan
    dizinli videolar. Her aday: dict(label, hevc, nl, ps [VPS/SPS/PPS], mx [makul en büyük NAL],
    starts [kare başı imzaları], track [yalnızca videonun kendi dizini için])."""
    out, seen = [], set()

    def add(label, rd, size, own=False):
        try:
            rr = VReader(rd, size)
            mv = next(((p, z) for t, p, z in mp4_top(rr) if t == b"moov"), None)
            if mv is None or mv[0] + mv[1] > size or mv[1] > 64 * MB:
                return
            m = rr.get(mv[0], mv[1])
            t = mp4_video_track(mp4_tracks(m[16 if struct.unpack_from(">I", m)[0] == 1 else 8:]))
        except (Bad, struct.error, ValueError, IndexError):
            return
        if t is None:
            return
        ps = param_sets(t)
        key = b"|".join(ps)
        if not (ps or own) or key in seen:
            return
        seen.add(key)
        hevc = t["codec"] in ("hvc1", "hev1")
        starts = set()
        for o, z in t["samples"][:300]:
            if o + t["nal"] + 3 <= size:
                h = rd(o + t["nal"], 3)
                if len(h) == 3:
                    starts.add(nal_start_key(h, hevc))
        mx = max(4 * max((z for _, z in t["samples"]), default=0), MB)
        out.append(dict(label=label, hevc=hevc, nl=t["nal"], ps=ps, mx=mx, starts=starts,
                        track=t if own else None))

    add("videonun kendi dizini", r.get, r.size, True)
    if ref_path:
        with open(ref_path, "rb") as fp:
            size = os.fstat(fp.fileno()).st_size

            def rd(o, n):
                fp.seek(o)
                return fp.read(n)
            add("örnek video", rd, size)
    with _found_lock:
        others = [g for g in FOUND.values() if g is not f and (g.ext or "") in ("mp4", "mov", "m4v", "3gp")
                  and g.status in (ST_OK, ST_VERIFIED, ST_PARTIAL) and g.size > 0]
    others.sort(key=lambda g: g.status != ST_VERIFIED)
    for g in others[:200]:
        if len(out) >= limit:
            break
        add("aynı diskteki video: %s" % g.name, lambda o, n, g=g: read_range(g, src, o, n), g.size)
    return out


def _decode_jpeg(annexb, hevc, uid, gid):
    """Tek bir anahtar kareyi ffmpeg ile JPEG'e çevir (kullanıcı yetkisiyle, boru üzerinden).
    (JPEG baytları ya da b"", hata sayısı)."""
    try:
        pr = run_as_user([FFMPEG, "-hide_banner", "-v", "info", "-nostdin", "-threads", "1", "-f",
                          "hevc" if hevc else "h264", "-i", "pipe:0", "-frames:v", "1", "-q:v", "2",
                          "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"], uid, gid, 60, data=annexb)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return b"", 99
    return (pr.stdout if pr.stdout[:2] == b"\xff\xd8" else b""), len(DECODE_ERR.findall(pr.stderr))


FRAME_SALVAGE_MAX = 400


def _keys_from_track(r, t):
    """Dizini (moov) okunabilen videonun anahtar kareleri, örnek tablosundan: [(ofset, [(NAL ofseti,
    uzunluk)], [])]. Bellek şişmesin diye NAL baytları değil yerleri tutulur."""
    hevc, nl, keys = t["codec"] in ("hvc1", "hev1"), t["nal"], []
    sync = t.get("sync")
    idx = sorted(sync) if sync else range(len(t["samples"]))  # sync 0 tabanlı
    for i in idx:
        if not 0 <= i < len(t["samples"]):
            continue
        o, z = t["samples"][i]
        if o + z > r.size or z <= nl:
            continue
        b, p, nals = r.get(o, z), 0, []
        while p + nl < z:
            ln = int.from_bytes(b[p:p + nl], "big")
            if ln < 1 or p + nl + ln > z:
                break
            if not _is_param(nal_type(b[p + nl:p + nl + 1], hevc), hevc):
                nals.append((o + p + nl, ln))
            p += nl + ln
        if nals:
            keys.append((o, nals, []))
    return keys


def _keys_by_walk(r, start, end, nl, hevc, stop, mx, starts):
    """Dizin yoksa: veriyi NAL NAL yürüyerek anahtar kareleri bul. (anahtar kareler, veri içindeki
    ayar kümeleri, atlanan bayt)."""
    keys, inband, cur, cur_ps, skipped = [], [], None, [], [0]
    for pos, nal in nal_iter(r, start, end, nl, hevc, stop, mx, starts, skipped):
        t = nal_type(nal, hevc)
        if _is_param(t, hevc):
            cur_ps = (cur_ps + [nal])[-6:]
            if not inband or inband[-1] != cur_ps:
                inband.append(list(cur_ps))
            cur = None
            continue
        if _is_key(t, hevc):
            if cur is None:
                cur = (pos, [(pos + nl, len(nal))], list(cur_ps))
                keys.append(cur)
            else:
                cur[1].append((pos + nl, len(nal)))
        elif not (t in (6, 9) if not hevc else t in (35, 39, 40)):
            cur = None
    return keys, inband, skipped[0]


def salvage_frames(f, src, dest, uid, gid, stop, ref_path=None, emit=None):
    """Oynatılamayan videodan anahtar kareleri (IDR / IRAP) JPEG olarak çıkar. Yalnızca anahtar kareler
    tek başına çözülebilir; aradaki kareler öncekilere dayandığı için kurtarılamaz."""
    if not FFMPEG:
        raise ValueError("ffmpeg kurulu değil (sudo apt install ffmpeg).")
    r = VReader(lambda o, n: read_range(f, src, o, n), f.size)
    try:
        top = mp4_top(r)
    except Bad:
        top = []
    md = next(((p, z) for t, p, z in top if t == b"mdat"), None)
    start, end = (md[0] + (16 if struct.unpack(">I", r.get(md[0], 4))[0] == 1 else 8),
                  min(f.size, md[0] + md[1])) if md else (0, f.size)
    cands = video_param_candidates(f, src, r, ref_path=ref_path)
    own = cands[0] if cands and cands[0]["track"] else None
    best = None
    if own:
        keys = _keys_from_track(r, own["track"])
        if keys:
            best = (own["hevc"], own["nl"], keys, [], 0)
    if best is None:
        # yürüyüş seçenekleri: her adayın codec / NAL uzunluğu / kare başı imzaları / en büyük NAL'i,
        # sonra imzasız genel yürüyüş; en çok anahtar kare bulan seçilir
        walks, seen = [], set()
        for c in cands:
            k = (c["hevc"], c["nl"], frozenset(c["starts"]), c["mx"])
            if k not in seen and len(walks) < 6:
                seen.add(k)
                walks.append(k)
        for hv in (False, True):
            walks.append((hv, 4, frozenset(), 4 * MB))
        for hevc, nl, starts, mx in walks:
            if stop.is_set():
                break
            keys, inband, skipped = _keys_by_walk(r, start, end, nl, hevc, stop, mx, starts or None)
            if len(keys) > (len(best[2]) if best else 0):
                best = (hevc, nl, keys, inband, skipped)
            if keys and skipped < (end - start) // 10:  # yürüyüş verinin çoğunu okudu: yeterli
                break
    if not best or not best[2]:
        raise ValueError("Videoda anahtar kare (IDR) bulunamadı: veri tamamen silinmiş / üzerine yazılmış "
                         "ya da H.264 / HEVC değil.")
    hevc, nl, keys, inband, skipped = best
    sets = [(c["label"], c["ps"]) for c in cands if c["hevc"] == hevc and c["ps"]]
    sets += [("videonun içindeki ayarlar", ps) for ps in inband[:4]]
    if not sets and not any(k[2] for k in keys):
        raise ValueError("Kareleri çözmek için gereken ayarlar (SPS/PPS) bulunamadı. Aynı telefon / kamerayla "
                         "çekilmiş sağlam bir örnek video seçerek tekrar deneyin.")
    # ayar seçimi: yayılmış birkaç anahtar kareyi hatasız çözen
    def unit(ps, spans):
        return b"".join(b"\x00\x00\x00\x01" + x for x in ps + [r.get(o, n) for o, n in spans])

    probe = keys[:: max(1, len(keys) // 3)][:3]
    scored = []
    for lab, ps in sets:
        if stop.is_set():
            break
        good = 0
        for k in probe:
            jpg, err = _decode_jpeg(unit(ps, k[1]), hevc, uid, gid)
            good += bool(jpg) and err == 0
        scored.append((good, lab, ps))
        if good == len(probe):
            break
    scored.sort(key=lambda x: -x[0])
    lab, ps = (scored[0][1], scored[0][2]) if scored and scored[0][0] else ("videonun içindeki ayarlar", [])
    if len(keys) > FRAME_SALVAGE_MAX:  # çok uzun video: kareler süreye yayılsın
        step = len(keys) / FRAME_SALVAGE_MAX
        keys = [keys[int(i * step)] for i in range(FRAME_SALVAGE_MAX)]
    outdir = unique_path(os.path.join(dest, os.path.splitext(safe_name(f.name))[0] + " - kareler"))
    makedirs_owned(outdir, uid, gid)
    saved = partial = 0
    for i, (pos, nals, inb) in enumerate(keys):
        if stop.is_set():
            break
        jpg, err = b"", 99
        for use in ([ps] if ps else []) + ([inb] if inb and inb != ps else []):
            j, e = _decode_jpeg(unit(use, nals), hevc, uid, gid)
            if j and e < err:
                jpg, err = j, e
            if jpg and not err:
                break
        if emit:
            emit("salvage_progress", id=f.id, done=i + 1, total=len(keys))
        if not jpg:
            continue
        name = "kare %03d%s.jpg" % (i + 1, " (kısmen bozuk)" if err else "")
        fd = os.open(os.path.join(outdir, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o644)
        try:
            if uid is not None:
                try:
                    os.fchown(fd, uid, gid)
                except OSError:
                    pass
            os.write(fd, jpg)
        finally:
            os.close(fd)
        saved += 1
        partial += bool(err)
    if not saved:
        try:
            os.rmdir(outdir)
        except OSError:
            pass
        raise ValueError("%d anahtar kare bulundu ama hiçbiri çözülemedi. Aynı telefon / kamerayla çekilmiş "
                         "sağlam bir örnek video seçerek tekrar deneyin." % len(keys))
    return dict(path=outdir, saved=saved, partial=partial, keys=len(keys), codec="HEVC" if hevc else "H.264",
                params=lab, skipped=skipped)


def do_salvage(req, emit, cancel):
    dest, uid, gid = req["dest"], req.get("uid"), req.get("gid")
    why = dest_conflict(req["source"], dest)
    f = FOUND.get(req.get("id"))
    if why or f is None:
        return emit("salvage_done", id=req.get("id"), error=why or "Dosya listede yok")
    try:
        makedirs_owned(dest, uid, gid)
        res = salvage_frames(f, SOURCES.get(req["source"]), dest, uid, gid, cancel, req.get("ref"), emit)
    except (ValueError, OSError) as e:
        return emit("salvage_done", id=f.id, error=str(e))
    emit("salvage_done", id=f.id, **res)


def repair_with_reference(f, src, ref_path, dest, uid, gid, stop):
    """Örnek videoyla onarım. Dönüş: dict(path, nals, skipped, note) ya da hata için ValueError."""
    with open(ref_path, "rb") as fp:
        rsize = os.fstat(fp.fileno()).st_size

        def rrd(o, n):
            fp.seek(o)
            return fp.read(n)
        rr = VReader(rrd, rsize)
        try:
            top = mp4_top(rr)
        except Bad as e:
            raise ValueError("Örnek video okunamadı: %s" % e.why)
        mv = next(((p, s) for t, p, s in top if t == b"moov"), None)
        if mv is None or mv[1] > 256 * MB:
            raise ValueError("Örnek videonun dizini (moov) yok; sağlam bir video seçin.")
        m = rr.get(mv[0], mv[1])
    tracks = mp4_tracks(m[16 if struct.unpack_from(">I", m)[0] == 1 else 8:])
    t = mp4_video_track(tracks)
    if t is None:
        raise ValueError("Örnek videoda H.264 / HEVC görüntü izi yok.")
    hevc = t["codec"] in ("hvc1", "hev1")
    ps = param_sets(t)
    fps = len(t["samples"]) * t["timescale"] / t["duration"] if t["duration"] and t["timescale"] else 30.0
    fps = round(fps, 3) if 1 <= fps <= 300 else 30.0
    r = VReader(lambda o, n: read_range(f, src, o, n), f.size)
    start, end = 0, f.size
    try:
        top = mp4_top(r)
    except Bad:
        top = []
    md = next(((p, s) for ty, p, s in top if ty == b"mdat"), None)
    if md is not None:
        start = md[0] + (16 if struct.unpack(">I", r.get(md[0], 4))[0] == 1 else 8)
        end = min(f.size, md[0] + md[1])
    base = os.path.splitext(safe_name(f.name))[0] + " (onarıldı)"
    raw = unique_path(os.path.join(dest, base + (".h265" if hevc else ".h264")))
    fd = os.open(raw, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    if uid is not None:
        try:
            os.fchown(fd, uid, gid)
        except OSError:
            pass
    with os.fdopen(fd, "wb") as out:
        for x in ps:
            out.write(b"\x00\x00\x00\x01" + x)
        # yanlış eşzamanlamayı elemek için örnek videodan: en büyük kare (×4, en az 1 MB) ve karelerin
        # ilk NAL'lerinin imzaları (nal_start_key)
        mx = max(4 * max(z for _, z in t["samples"]), MB)
        starts = set()
        with open(ref_path, "rb") as fp:
            for o, z in t["samples"][:3000]:
                fp.seek(o + t["nal"])
                h = fp.read(3)
                if len(h) == 3:
                    starts.add(nal_start_key(h, hevc))
        nals, skipped = nal_extract(r, start, end, t["nal"], hevc, out.write, stop, mx, starts)
    if nals < 3:
        os.unlink(raw)
        raise ValueError("Dosyada %s görüntü verisi bulunamadı (örnek video başka bir codec ile "
                         "çekilmiş olabilir)." % ("HEVC" if hevc else "H.264"))
    res = dict(nals=nals, skipped=skipped, fps=fps, codec="HEVC" if hevc else "H.264")
    if FFMPEG:
        mp4 = unique_path(os.path.join(dest, base + ".mp4"))
        # dts2pts (ffmpeg ≥ 6, yalnızca H.264): B-karelerin gösterim zamanını POC'tan hesaplar; yoksa
        # ham akıştan MP4'te bazı kareler sırasız / eksik çıkar
        tries = ([["-bsf:v", "dts2pts"]] if not hevc else []) + [[]]
        ok = False
        for extra in tries:
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "hevc" if hevc else "h264",
                   "-framerate", str(fps), "-i", raw, "-c:v", "copy", *extra, "-movflags", "+faststart",
                   "-y", mp4]
            try:
                pr = run_as_user(cmd, uid, gid, 600)
                ok = pr.returncode == 0 and os.path.getsize(mp4) > 0
            except (OSError, RuntimeError, subprocess.SubprocessError):
                ok = False
            if ok:
                res["exact_pts"] = bool(extra)
                break
        if ok:
            os.unlink(raw)
            res.update(path=mp4, note="")
            # örnek video uymuyorsa (başka çözünürlük / ayar) görüntü çözülemez
            try:
                pr = run_as_user([FFMPEG, "-hide_banner", "-v", "error", "-nostdin", "-i", mp4, "-f", "null", "-"],
                                 uid, gid, 600)
                res["decode_errors"] = pr.stderr.count(b"\n")
            except (OSError, RuntimeError, subprocess.SubprocessError):
                pass
            if res.get("decode_errors", 0) > max(20, nals // 20):
                res["note"] = ("Çözülürken çok hata çıktı (%d): örnek video bu videoyla aynı cihaz / ayarla "
                               "(çözünürlük, kare hızı, HDR) çekilmemiş olabilir; başka bir örnek deneyin."
                               % res["decode_errors"])
            elif hevc:
                res["note"] = "HEVC: ilk / son birkaç karenin sırası kaybolmuş olabilir."
            return res
        try:
            os.unlink(mp4)
        except OSError:
            pass
    res.update(path=raw, note="ffmpeg ile MP4'e çevrilemedi; ham görüntü akışı kaydedildi (VLC / mpv açar).")
    return res


def do_repair(req, emit, cancel):
    dest, uid, gid = req["dest"], req.get("uid"), req.get("gid")
    why = dest_conflict(req["source"], dest)
    f = FOUND.get(req.get("id"))
    if why or f is None:
        return emit("repair_done", id=req.get("id"), error=why or "Dosya listede yok")
    try:
        makedirs_owned(dest, uid, gid)
        res = repair_with_reference(f, SOURCES.get(req["source"]), req["ref"], dest, uid, gid, cancel)
    except (ValueError, OSError) as e:
        return emit("repair_done", id=f.id, error=str(e))
    if res["path"].endswith(".mp4"):
        with open(res["path"], "rb") as vf:
            def rd(o, n):
                vf.seek(o)
                return vf.read(n)
            st, chk = verify_reader("mp4", rd, os.path.getsize(res["path"]))
        res.update(status=st, chk=chk)
    emit("repair_done", id=f.id, **res)


VERIFIERS = {"jpg": chk_jpeg, "jpeg": chk_jpeg, "jpe": chk_jpeg, "png": chk_png, "gif": chk_gif,
             "zip": chk_zip, "docx": chk_zip, "xlsx": chk_zip, "pptx": chk_zip, "odt": chk_zip,
             "ods": chk_zip, "odp": chk_zip, "epub": chk_zip, "jar": chk_zip, "apk": chk_zip,
             "mp4": chk_mp4, "m4v": chk_mp4, "mov": chk_mp4, "m4a": chk_mp4, "3gp": chk_mp4,
             "3g2": chk_mp4, "mp3": chk_mp3, "pdf": chk_pdf, "gz": chk_gzip, "tgz": chk_gzip,
             "tar.gz": chk_gzip}


def verify_reader(ext, rd, size):
    """(durum, açıklama): ST_VERIFIED / ST_CORRUPT; tür desteklenmiyorsa (None, açıklama)."""
    fn = VERIFIERS.get((ext or "").lower())
    if fn is None:
        return None, "Bu tür için yapı denetimi yok"
    if size <= 0:
        return ST_CORRUPT, "Dosya boş"
    try:
        return ST_VERIFIED, fn(VReader(rd, size))
    except Bad as e:
        why = e.why
        if e.at is not None and size:
            why += " · konum %s / %s" % (fmt_size(e.at), fmt_size(size))
        return ST_CORRUPT, why
    except (struct.error, ValueError, IndexError, OverflowError, MemoryError) as e:
        return ST_CORRUPT, "Yapı okunamıyor (%s)" % type(e).__name__


def verify_found(f, src):
    if f.status == ST_ZEROED:
        return ST_CORRUPT, "İçerik sıfırlanmış (TRIM)"
    if f.status == ST_ENCRYPTED:
        return None, "Şifreli dosya denetlenemez"
    return verify_reader(f.ext, lambda o, n: read_range(f, src, o, n), f.size)


def apply_verdict(f, st, why):
    """Sonuç bulunan dosyaya işlenir (oturum kaydına da girer)."""
    if st is not None and f.status not in (ST_COMPRESSED, ST_ENCRYPTED):
        f.status = st
    f.chk = why


class Verifier:
    """'verify' komutu: istenen dosyaları sırayla denetler. Toplu istek kuyruğu değiştirir (boş liste
    durdurur); front=True olan (sağ panelde açılan dosya) kuyruğun başına girer."""

    def __init__(self, emit):
        self.emit = emit
        self.cond = threading.Condition()
        self.queue = collections.deque()
        self.bulk = set()
        self.source = None
        self.total = self.done = 0
        threading.Thread(target=self._run, daemon=True).start()

    def set(self, req):
        with self.cond:
            self.source = req.get("source")
            ids = [i for i in (req.get("ids") or []) if i in FOUND]
            if req.get("front"):
                for i in reversed(ids):
                    self.queue.appendleft(i)
            else:
                self.queue = collections.deque(ids)
                self.bulk = set(ids)
                self.total, self.done = len(ids), 0
                if not ids:
                    self.emit("verify_done", total=0, stopped=True)
            self.cond.notify()

    def _run(self):
        thumb_io_priority()
        changed = False
        while True:
            with self.cond:
                while not self.queue:
                    if changed and SESSION.path and SESSION.complete:
                        threading.Thread(target=SESSION.checkpoint, args=(self.emit,), daemon=True).start()
                    changed = False
                    self.cond.wait()
                fid = self.queue.popleft()
                src = SOURCES.get(self.source)
            f = FOUND.get(fid)
            if f is not None and (f.chk is None or fid not in self.bulk):
                try:
                    st, why = verify_found(f, src)
                except Exception as e:
                    st, why = None, "denetlenemedi: %s" % e
                apply_verdict(f, st, why)
                changed = True
            ev = dict(id=fid, status=f.status if f else None, chk=f.chk if f else None)
            with self.cond:
                if fid in self.bulk:
                    self.bulk.discard(fid)
                    self.done += 1
                    ev.update(done=self.done, total=self.total)
                    last = self.done == self.total
                else:
                    last = False
            self.emit("verified", **ev)
            if last:
                self.emit("verify_done", total=self.total)


def jpeg_size(b):
    """JPEG'in (genişlik, yükseklik) değeri, SOF bölümünden; bulunamazsa None."""
    pos = 2
    while pos + 9 <= len(b):
        if b[pos] != 0xFF:
            return None
        m = b[pos + 1]
        if m == 0xFF:
            pos += 1
            continue
        if 0xD0 <= m <= 0xD8 or m == 0x01:
            pos += 2
            continue
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            return be16(b, pos + 7), be16(b, pos + 5)
        if m in (0xDA, 0xD9):
            return None
        pos += 2 + be16(b, pos + 2)
    return None


def exif_thumbnail(head):
    """JPEG başındaki EXIF'e gömülü küçük resim (telefon / kamera fotoğraflarında ~160×120):
    (JPEG baytları, yön 1-8, ana resmin en/boy oranı ya da None). Yoksa None.
    Fotoğrafın tamamı (MB'larca) yerine ilk 128 KB okunur."""
    if head[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            return None
        m = head[pos + 1]
        if m == 0xFF:
            pos += 1
            continue
        if 0xD0 <= m <= 0xD8 or m == 0x01:
            pos += 2
            continue
        if m in (0xDA, 0xD9):
            return None
        L = be16(head, pos + 2)
        if L < 2:
            return None
        if m == 0xE1 and head[pos + 4:pos + 10] == b"Exif\x00\x00":
            seg = head[pos + 10:pos + 2 + L]
            return _exif_thumb(seg) if len(seg) == L - 8 else None
        pos += 2 + L
    return None


def _exif_thumb(t):
    if t[:2] == b"II":
        bo = "<"
    elif t[:2] == b"MM":
        bo = ">"
    else:
        return None

    def ifd(off):
        tags, nxt = {}, 0
        if not 8 <= off <= len(t) - 2:
            return tags, 0
        n = struct.unpack_from(bo + "H", t, off)[0]
        if n > 500 or off + 2 + 12 * n + 4 > len(t):
            return tags, 0
        for i in range(n):
            e = off + 2 + 12 * i
            tag, typ = struct.unpack_from(bo + "HH", t, e)
            if typ == 3:
                tags[tag] = struct.unpack_from(bo + "H", t, e + 8)[0]
            elif typ == 4:
                tags[tag] = struct.unpack_from(bo + "I", t, e + 8)[0]
        nxt = struct.unpack_from(bo + "I", t, off + 2 + 12 * n)[0]
        return tags, nxt

    try:
        i0, i1off = ifd(struct.unpack_from(bo + "I", t, 4)[0])
        i1, _ = ifd(i1off) if i1off else ({}, 0)
        off, ln = i1.get(0x0201), i1.get(0x0202)
        if not off or not ln or off + ln > len(t):
            return None
        th = bytes(t[off:off + ln])
        sz = jpeg_size(th) if th[:2] == b"\xff\xd8" else None
        if not sz or sz[0] < 120 or sz[1] < 80:  # çok küçükse tam resimden yapılsın
            return None
        orient = i0.get(0x0112, 1)
        aspect = None
        if isinstance(i0.get(0x8769), int):
            ex, _ = ifd(i0[0x8769])
            w, h = ex.get(0xA002), ex.get(0xA003)
            if w and h:
                aspect = w / h
        return th, orient if 1 <= orient <= 8 else 1, aspect
    except struct.error:
        return None


def thumb_io_priority():
    """Küçük resimler kullanıcının gözü önünde: bu iş parçacığı diski normal öncelikle (best-effort)
    okusun; motorun geri kalanı (tarama) "idle"da kalır, disk meşgulken küçük resimler beklemez."""
    nr = {"x86_64": 251, "aarch64": 30, "i686": 289, "i386": 289}.get(os.uname().machine)
    if nr:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall(nr, 1, 0, (2 << 13) | 4)  # ioprio_set(bu iş parçacığı, BE, düzey 4)
        except (OSError, AttributeError):
            pass


FFMPEG = shutil.which("ffmpeg", path="/usr/bin:/bin:/usr/local/bin")
FFPROBE = shutil.which("ffprobe", path="/usr/bin:/bin:/usr/local/bin")
FRAME_EXTS = set("mp4 m4v mov 3gp 3g2 mkv webm avi wmv flv mpg mpeg vob mts m2ts ogv".split())
# ffmpeg yalnızca bu adresten, yalnızca bu video biçimlerini açsın (dosya bir oynatma listesi ya da
# başka dosyalara bağlantı içeren bir biçim kılığındaysa diskteki başka bir şeyi okumasın)
FF_SAFE = ["-protocol_whitelist", "http,tcp",
           "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpeg,mpegts,mpegvideo,ogg"]


class RangeServer:
    """Bulunan bir dosyayı yalnızca 127.0.0.1'de, rastgele bir adreste HTTP aralık istekleriyle sunar.
    ffmpeg videonun tamamını değil yalnızca gereken parçaları (dizin + birkaç kare) okur; dosya
    geçici klasöre kopyalanmaz. Tek dosya, tek kullanım: iş bitince kapatılır."""

    def __init__(self, f, src):
        token = secrets.token_urlsafe(24)
        size = f.size

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_HEAD(self):
                self._serve(False)

            def do_GET(self):
                self._serve(True)

            def _serve(self, body):
                if self.path != "/" + token:
                    self.send_error(404)
                    return
                start, end = 0, size - 1
                m = re.match(r"bytes=(\d*)-(\d*)$", (self.headers.get("Range") or "").strip())
                if m and (m[1] or m[2]):
                    if m[1]:
                        start = int(m[1])
                        end = min(int(m[2]) if m[2] else size - 1, size - 1)
                    else:
                        start = max(0, size - int(m[2]))
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", "bytes */%d" % size)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
                else:
                    self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                pos = start
                try:
                    while body and pos <= end:
                        k = min(256 * 1024, end - pos + 1)
                        self.wfile.write(read_range(f, src, pos, k))
                        pos += k
                except (BrokenPipeError, ConnectionResetError):
                    pass  # ffmpeg başka bir yere atladı

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = "http://127.0.0.1:%d/%s" % (self.httpd.server_address[1], token)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def run_as_user(cmd, uid, gid, timeout, data=None):
    """ffmpeg / ffprobe root olarak çalışmasın: bozuk ya da kötü niyetli bir videoyu kullanıcının
    yetkisiyle açsın (motor pkexec ile root)."""
    kw = {}
    if os.geteuid() == 0:
        if uid is None:
            raise RuntimeError("kullanıcı bilinmiyor")
        kw = dict(user=uid, group=gid, extra_groups=[])
    if data is None:
        kw["stdin"] = subprocess.DEVNULL
    else:
        kw["input"] = data
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, timeout=timeout, **kw)


FRAME_W, FRAME_H = 480, 360


def video_frames(f, src, dest, fid, uid, gid, still_wanted=lambda: True):
    """Videonun süresine yayılmış kareler: kısa videoda 3, uzunda 6. [(saniye, jpg yolu)], süre."""
    srv = RangeServer(f, src)
    try:
        dur = None
        if FFPROBE:
            r = run_as_user([FFPROBE, "-v", "error", *FF_SAFE, "-show_entries", "format=duration",
                             "-of", "default=nw=1:nk=1", srv.url], uid, gid, 30)
            try:
                dur = float(r.stdout.decode().split()[0])
                if not 0 < dur < 1e6:
                    dur = None
            except (IndexError, ValueError):
                dur = None
        n = 1 if not dur else 3 if dur < 8 else 6
        times = [dur * (i + 0.5) / n for i in range(n)] if dur else [0.0]
        vf = "scale=%d:%d:force_original_aspect_ratio=decrease" % (FRAME_W, FRAME_H)
        paths = [os.path.join(dest, "kare-%d-%d.jpg" % (fid, i)) for i in range(n)]
        for path in paths:
            try:
                os.unlink(path)
            except OSError:
                pass
        # Tek ffmpeg, her kare için ayrı girdi (-ss). Yalnızca anahtar kareler çözülür (-skip_frame
        # nokey), tek iş parçacığıyla: istenen saniyeye kadar onlarca kareyi çözmek yerine en yakın
        # anahtar kare. 4K HEVC 30 sn'lik videoda 6 kare: 2,7 sn / 12,8 sn işlemci → 1,3 sn / 1,5 sn
        # (05.12.2026, 5800X3D). CUDA (-hwaccel cuda) ölçüldü: anahtar kare yolunda kazanç yok, her
        # girdide aygıt açmak yüzünden biraz daha yavaş; kullanılmıyor.
        cmd = [FFMPEG, "-v", "error", "-nostdin", "-y"]
        for t in times:
            cmd += [*FF_SAFE, "-skip_frame", "nokey", "-threads", "1", "-ss", "%.3f" % t, "-i", srv.url]
        for i, path in enumerate(paths):
            cmd += ["-map", "%d:v:0" % i, "-frames:v", "1", "-an", "-sn", "-vf", vf, "-q:v", "4", path]
        if still_wanted():
            try:
                run_as_user(cmd, uid, gid, 90)
            except subprocess.TimeoutExpired:
                pass

        def ok(path):
            return os.path.isfile(path) and os.path.getsize(path) > 0
        # son anahtar kareden sonraki bir saniye istendiyse o kare çıkmaz: eksikleri tam konumla tek tek
        for i, t in enumerate(times):
            if ok(paths[i]):
                continue
            if not still_wanted():
                break
            path = paths[i]
            try:
                run_as_user([FFMPEG, "-v", "error", "-nostdin", "-y", *FF_SAFE, "-ss", "%.3f" % t, "-i", srv.url,
                                 "-frames:v", "1", "-an", "-sn", "-vf", vf, "-q:v", "4", path], uid, gid, 60)
            except subprocess.TimeoutExpired:
                continue
        return [(round(t, 2), p) for t, p in zip(times, paths) if ok(p)], dur
    finally:
        srv.close()


class Thumbs:
    """Galerinin istediği resimleri sırayla geçici klasöre yazar. Yeni istek eskisinin yerini alır:
    sayfa değişince önceki sayfanın kalan resimleri okunmaz."""

    def __init__(self, emit):
        self.emit = emit
        self.cond = threading.Condition()
        self.req = None
        self.queue = collections.deque()
        self.busy = set()
        # iki iş parçacığı: yavaş bir video arkasındaki fotoğrafları bekletmesin
        for _ in range(2):
            threading.Thread(target=self._run, daemon=True).start()

    def set(self, req):
        with self.cond:
            self.req = req
            self.queue = collections.deque(req.get("ids") or [])
            self.cond.notify()

    def clear(self):
        with self.cond:
            self.queue.clear()

    def _run(self):
        thumb_io_priority()
        while True:
            with self.cond:
                fid = None
                while fid is None:
                    while not self.queue:
                        self.cond.wait()
                    fid = self.queue.popleft()
                    if fid in self.busy:  # öteki iş parçacığı zaten yapıyor
                        fid = None
                self.busy.add(fid)
                req = self.req
            try:
                self._one(fid, req)
            except Exception as e:
                self.emit("thumb", id=fid, error=str(e))
            finally:
                with self.cond:
                    self.busy.discard(fid)

    def _one(self, fid, req):
        f = FOUND.get(fid)
        if f is None:
            return self.emit("thumb", id=fid, error="listede yok")
        if (f.ext or "").lower() in FRAME_EXTS and f.status != ST_ZEROED and f.size > 0:
            return self._video(fid, f, req)
        if f.size > THUMB_MAX or f.status == ST_ZEROED:
            return self.emit("thumb", id=fid, error="atlandı")
        dest = req["dest"]
        if (f.ext or "").lower() in ("jpg", "jpeg", "jpe") and f.size > 256 * 1024:
            got = exif_thumbnail(read_range(f, SOURCES.get(req["source"]), 0, 128 * 1024))
            if got:
                if dest_conflict(req["source"], dest):
                    return self.emit("thumb", id=fid, error="hedef taranan diskte")
                path = os.path.join(dest, "kucuk-%d-exif.jpg" % fid)
                try:
                    os.unlink(path)
                except OSError:
                    pass
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
                try:
                    if req.get("uid") is not None:
                        try:
                            os.fchown(fd, req["uid"], req["gid"])
                        except OSError:
                            pass
                    os.write(fd, got[0])
                finally:
                    os.close(fd)
                return self.emit("thumb", id=fid, path=path, orient=got[1], aspect=got[2])
        path = os.path.join(dest, "kucuk-%d.%s" % (fid, safe_name(f.ext or "bin")))
        if os.path.isfile(path) and os.path.getsize(path) == f.size:
            return self.emit("thumb", id=fid, path=path)
        if room_problem(dest, f.size):
            return self.emit("thumb", id=fid, error="geçici alanda yer yok")
        if dest_conflict(req["source"], dest):
            return self.emit("thumb", id=fid, error="hedef taranan diskte")
        try:
            os.unlink(path)
        except OSError:
            pass
        write_found(f, path, req.get("uid"), req.get("gid"), SOURCES.get(req["source"]))
        self.emit("thumb", id=fid, path=path)

    def _video(self, fid, f, req):
        if not FFMPEG:
            return self.emit("thumb", id=fid, error="ffmpeg kurulu değil")
        dest = req["dest"]
        if room_problem(dest, 8 * MB):
            return self.emit("thumb", id=fid, error="geçici alanda yer yok")
        if dest_conflict(req["source"], dest):
            return self.emit("thumb", id=fid, error="hedef taranan diskte")
        def wanted():  # kaydırınca gelen yeni istekte de varsa yarıda bırakma
            return self.req is req or fid in self.queue
        frames, dur = video_frames(f, SOURCES.get(req["source"]), dest, fid, req.get("uid"), req.get("gid"),
                                   wanted)
        with self.cond:
            ok = wanted()
            if fid in self.queue:
                self.queue.remove(fid)
        if not ok:
            for _, path in frames:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            return self.emit("thumb", id=fid, error="atlandı")
        if frames:
            self.emit("thumb", id=fid, frames=frames, duration=dur)
        else:
            self.emit("thumb", id=fid, error="videodan kare alınamadı")


# ───────────────────────────── komut döngüsü ─────────────────────────────


def serve():
    out = sys.stdout
    sys.stdout = sys.stderr  # yanlışlıkla yazılan print'ler protokolü bozmasın
    emit = Emitter(out)
    stop = threading.Event()
    cancel = threading.Event()
    jobs = queue.Queue()
    scan_thread = None

    def worker():
        while True:
            req = jobs.get()
            if req is None:
                return
            try:
                cancel.clear()
                if req.get("cmd") == "save":
                    save_scan(req, emit)
                elif req.get("cmd") == "repair":
                    do_repair(req, emit, cancel)
                elif req.get("cmd") == "salvage":
                    do_salvage(req, emit, cancel)
                else:
                    do_recover(req, emit, cancel)
            except Exception as e:
                if req.get("cmd") == "save":
                    emit("saved", path=req.get("path"), error=str(e), count=0)
                    continue
                if req.get("cmd") in ("repair", "salvage"):
                    emit(req["cmd"] + "_done", id=req.get("id"), error=str(e))
                    continue
                ids = req.get("ids") or [None]
                emit("rec_done", ok=0, failed=0, dest=req.get("dest"), error=str(e),
                     preview=bool(req.get("preview")), id=ids[0] if req.get("preview") else None)

    lower_priority()
    threading.Thread(target=worker, daemon=True).start()
    thumbs = Thumbs(emit)
    verifier = Verifier(emit)
    emit("ready", root=os.geteuid() == 0, pid=os.getpid())
    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        cmd = req.get("cmd")
        if cmd in ("scan", "load"):
            if scan_thread and scan_thread.is_alive():
                continue
            stop.clear()

            def scan_job(r=req):
                try:
                    (load_scan if r.get("cmd") == "load" else run_scan)(r, emit, stop)
                except Exception as e:
                    import traceback
                    traceback.print_exc()
                    emit("error", message="Tarama hatası: %s" % e)
                    emit("done", stopped=True, seconds=0, count=len(FOUND))
            scan_thread = threading.Thread(target=scan_job, daemon=True)
            scan_thread.start()
        elif cmd == "stop":
            SESSION.stopped_by_user = True
            stop.set()
        elif cmd == "reset":  # yeni tarama öncesi: önceki sonuçları bırak
            stop.set()
            if scan_thread:
                scan_thread.join(10)
            thumbs.clear()
            SESSION.reset()
            with _found_lock:
                FOUND.clear()
                PREVIEWS.clear()
                VOLUMES.clear()
            for s in SOURCES.values():
                s.close()
            SOURCES.clear()
            emit("reset_done")
        elif cmd in ("recover", "preview"):
            if cmd == "preview":
                req["preview"] = True
                req["flat"] = True
            jobs.put(req)
        elif cmd in ("save", "repair", "salvage"):
            jobs.put(req)
        elif cmd == "thumbs":
            thumbs.set(req)
        elif cmd == "verify":
            verifier.set(req)
        elif cmd == "cancel":
            cancel.set()
        elif cmd == "quit":
            break
    # Pencere kapandı (ya da "quit"): tarama durur, oturum kaydı son haliyle yazılır, sonra çıkılır.
    # Yeniden açılınca kaldığı yerden devam edilir.
    stop.set()
    cancel.set()
    if scan_thread and scan_thread.is_alive():
        scan_thread.join(300)


def cli_test(argv):
    """Geliştirme için: kurtarma_motoru.py --test [--deep-only] <görüntü> [hedef klasör]"""
    quick = True
    if argv and argv[0] == "--deep-only":
        quick, argv = False, argv[1:]
    src = argv[0]
    emit_lines = []

    def emit(ev, **kw):
        emit_lines.append((ev, kw))
        if ev in ("volume", "warning", "error", "done"):
            print(ev, kw, file=sys.stderr)

    stop = threading.Event()
    run_scan({"source": src, "quick": quick, "deep": True}, emit, stop)
    for ev, kw in emit_lines:
        if ev == "file":
            print("%-6s %-12s %-34s %10s  %-9s %s" % (kw["origin"], kw["status"], (kw["dir"] + "/" + kw["name"])[-34:],
                                                    kw["size"], kw["ext"], kw["note"]))
    if len(argv) > 1:
        cancel = threading.Event()
        do_recover({"source": src, "dest": argv[1], "ids": sorted(FOUND), "uid": None}, emit, cancel)
        print([kw for ev, kw in emit_lines if ev == "rec_done"], file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        cli_test(sys.argv[2:])
    else:
        serve()
