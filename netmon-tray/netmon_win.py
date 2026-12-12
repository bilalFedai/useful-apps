#!/usr/bin/env python3
"""Ağ Monitörü — Windows sürümü (bildirim alanı / sistem tepsisi simgesi).

Linux sürümü (netmon_tray.py, GTK + AppIndicator) Windows'ta çalışmaz; bu dosya aynı işi
Windows'un kendi arayüzleriyle (ctypes: iphlpapi, user32, shell32, gdi32) yapar. Ek Python
paketi ve yönetici yetkisi gerekmez.

- Modeme (ağ geçidi) ve internete (1.1.1.1 / 8.8.8.8) sürekli ping (IcmpSendEcho), DNS süresi.
- Ethernet bağlantısını (kablo / switch / modem portu) yarım saniyede bir yoklar: bağlantı
  düşüp geri geldiğinde süresini ve geri geldiği hızı kaydeder. Bu, kopmanın kablo tarafında mı
  (switch, kablo, port, enerji tasarrufu) yoksa internette mi olduğunu ayırır.
- Kayıtlar Linux sürümüyle aynı biçimde `kayit/` altında: kesintiler.log, durum.log.
- Açılışta, uygulama kapalıyken olan kablolu ağ kopmalarını Windows olay günlüğünden
  (NetworkProfile 10001 / 10000) kesinti kaydına ekler.

Çalıştırma:  pythonw netmon_win.py          (konsolsuz, tepside)
             python netmon_win.py --konsol [sn]   (tepsi yok, ölçümleri yazar; test için)
"""

import ctypes
import json
import math
import os
import queue
import random
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as wt
from datetime import datetime

if sys.platform != "win32":
    sys.exit("netmon_win.py yalnızca Windows içindir; Linux'ta netmon_tray.py'yi çalıştırın.")

import winreg  # noqa: E402

APP_ID = "netmon-tray"
APP_NAME = "Ağ Monitörü"
HERE = os.path.dirname(os.path.abspath(__file__))

CONFIG_DIR = os.environ.get("NETMON_AYAR_DIR") or os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), APP_ID)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")


def _log_dir():
    """Kayıtlar uygulama klasöründeki kayit/ altında (git'e girmez); yazılamıyorsa %LOCALAPPDATA%."""
    d = os.environ.get("NETMON_KAYIT_DIR") or os.path.join(HERE, "kayit")
    try:
        os.makedirs(d, exist_ok=True)
        if os.access(d, os.W_OK):
            return d
    except OSError:
        pass
    d = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_ID)
    os.makedirs(d, exist_ok=True)
    return d


LOG_DIR = _log_dir()
OUTAGE_LOG = os.path.join(LOG_DIR, "kesintiler.log")
STATUS_LOG = os.path.join(LOG_DIR, "durum.log")
LOG_MAX = 1024 * 1024 * 1024
OUTAGE_KEEP = 50
OUTAGE_MENU = 10
STATUS_INTERVAL = 15 * 60
LINK_POLL = 0.5                  # ethernet bağlantı yoklama aralığı (sn)
SLEEP_GAP = 15                   # iki ölçüm arası bundan uzunsa bilgisayar uyumuştur (sn)
WINLOG_FIRST_DAYS = 14           # ilk açılışta olay günlüğünden bu kadar gün geriye bakılır
WINLOG_MAX_GAP = 15 * 60         # kopma ile geri gelme arası daha uzunsa kapanma / uyku sayılır

INTERNET_TARGETS = ("1.1.1.1", "8.8.8.8")
DNS_TEST_NAME = "www.google.com"
DNS_EVERY_N_TICKS = 5

HISTORY_OPTIONS = [(60, "1 dakika", "1 dk"), (300, "5 dakika", "5 dk"), (900, "15 dakika", "15 dk"),
                   (1800, "30 dakika", "30 dk"), (3600, "1 saat", "1 sa")]
INTERVAL_OPTIONS = [(1, "1 saniye"), (2, "2 saniye"), (5, "5 saniye")]
MAX_HISTORY = max(h[0] for h in HISTORY_OPTIONS)
GRAPH_COLUMNS = 16

INET_LIMITS = (50, 120)
GW_LIMITS = {"ethernet": (5, 20), "wifi": (30, 80), None: (30, 80)}
GREEN, AMBER, RED = (92, 214, 115), (250, 191, 51), (242, 77, 64)

DEFAULTS = {"interval": 2, "history": 300, "notify": True}

ETH_KIND = "ethernet bağlantısı koptu"


# ───────────────────────────── yardımcılar ──────────────────────────────


def fmt_ms(v):
    if v is None:
        return "—"
    return f"{v:.1f} ms" if v < 10 else f"{v:.0f} ms"


def fmt_dur(sec):
    sec = int(sec)
    if sec < 60:
        return f"{sec} sn"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} dk {s} sn"
    h, m = divmod(m, 60)
    return f"{h} sa {m} dk"


def hms(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp, CONFIG_FILE)
    except OSError as e:
        print(f"Ayarlar kaydedilemedi: {e}", file=sys.stderr)


def summarize(vals):
    """vals: ölçümler (None = yanıt yok). Kayıp, ortalama, en kötü, titreşim."""
    if not vals:
        return None
    ok = [v for v in vals if v is not None]
    return {
        "n": len(vals),
        "loss": 100.0 * (len(vals) - len(ok)) / len(vals),
        "avg": sum(ok) / len(ok) if ok else None,
        "worst": max(ok) if ok else None,
        "jitter": (sum(abs(a - b) for a, b in zip(ok, ok[1:])) / (len(ok) - 1)) if len(ok) > 1 else 0.0,
    }


class Series:
    def __init__(self):
        self.d = deque()

    def add(self, t, v):
        self.d.append((t, v))
        cutoff = t - MAX_HISTORY - 30
        while self.d and self.d[0][0] < cutoff:
            self.d.popleft()

    def window(self, now, sec):
        return [v for t, v in self.d if t >= now - sec]

    def last(self, n):
        return [v for _, v in list(self.d)[-n:]]

    def columns(self, now, sec, n):
        start = now - sec
        buckets = [[] for _ in range(n)]
        for t, v in self.d:
            if t >= start:
                buckets[min(n - 1, int((t - start) / sec * n))].append(v)
        out, last = [], None
        for b in buckets:
            if b:
                ok = [v for v in b if v is not None]
                last = (sum(ok) / len(ok) if ok else None, len(ok) < len(b))
            out.append(last)
        return out


# ───────────────────────────── kayıtlar (Linux sürümüyle aynı biçim) ─────────────────────────────


def _clean(x):
    return str(x).replace("\t", " ").replace("\n", " ")


def append_tsv(path, header, rows):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX:
            with open(path, encoding="utf-8") as f:
                lines = f.readlines()
            head = [x for x in lines[:5] if x.startswith("#")]
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(head + lines[len(lines) // 2:])
        new = not os.path.exists(path)
        with open(path, "a", encoding="utf-8") as f:
            if new:
                f.write(header)
            for fields in rows:
                f.write("\t".join(_clean(x) for x in fields) + "\n")
    except OSError as e:
        print(f"Kayıt yazılamadı ({path}): {e}", file=sys.stderr)


def append_status(fields):
    append_tsv(STATUS_LOG,
               "# Ağ Monitörü durum kaydı (15 dakikada bir) — sekmeyle ayrılmış sütunlar:\n"
               "# zaman\tbağlantı\tinternet (ort / en kötü / kayıp / titreşim)\tmodem (ort / kayıp)"
               "\tkesinti\tkanal durumu\tkendi cihazlar\tçakışan komşular\n", [fields])


def append_outage(rec):
    append_tsv(OUTAGE_LOG,
               "# Ağ Monitörü kesinti kaydı — sekmeyle ayrılmış sütunlar:\n"
               "# başlangıç\tsüre (sn)\ttür\tbağlantı\tolaylar\tyorum\n",
               [(datetime.fromtimestamp(rec["start"]).strftime("%Y-%m-%d %H:%M:%S"), f"{rec['dur']:.0f}",
                 rec["kind"], rec.get("context", ""), " → ".join(rec.get("steps", [])), rec.get("hint", ""))])


def load_outages():
    out = []
    try:
        with open(OUTAGE_LOG, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return out
    for line in lines[-OUTAGE_KEEP:]:
        if line.startswith("#"):
            continue
        p = line.rstrip("\n").split("\t")
        if len(p) < 3:
            continue
        try:
            start = datetime.strptime(p[0], "%Y-%m-%d %H:%M:%S").timestamp()
            dur = float(p[1])
        except ValueError:
            continue
        out.append({"start": start, "dur": dur, "kind": p[2], "context": p[3] if len(p) > 3 else "",
                    "steps": [x for x in p[4].split(" → ") if x] if len(p) > 4 and p[4] else [],
                    "hint": p[5] if len(p) > 5 else ""})
    out.reverse()
    return out


# ───────────────────────────── Windows ağ arayüzleri (iphlpapi) ─────────────────────────────

iphlp = ctypes.WinDLL("iphlpapi", use_last_error=True)


class MIB_IPFORWARDROW(ctypes.Structure):
    _fields_ = [(n, wt.DWORD) for n in (
        "dwForwardDest", "dwForwardMask", "dwForwardPolicy", "dwForwardNextHop", "dwForwardIfIndex",
        "dwForwardType", "dwForwardProto", "dwForwardAge", "dwForwardNextHopAS", "dwForwardMetric1",
        "dwForwardMetric2", "dwForwardMetric3", "dwForwardMetric4", "dwForwardMetric5")]


class MIB_IF_ROW2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ctypes.c_uint64), ("InterfaceIndex", wt.ULONG), ("InterfaceGuid", ctypes.c_ubyte * 16),
        ("Alias", ctypes.c_wchar * 257), ("Description", ctypes.c_wchar * 257),
        ("PhysicalAddressLength", wt.ULONG), ("PhysicalAddress", ctypes.c_ubyte * 32),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * 32), ("Mtu", wt.ULONG), ("Type", wt.ULONG),
        ("TunnelType", ctypes.c_int), ("MediaType", ctypes.c_int), ("PhysicalMediumType", ctypes.c_int),
        ("AccessType", ctypes.c_int), ("DirectionType", ctypes.c_int),
        ("InterfaceAndOperStatusFlags", ctypes.c_ubyte), ("OperStatus", ctypes.c_int),
        ("AdminStatus", ctypes.c_int), ("MediaConnectState", ctypes.c_int),
        ("NetworkGuid", ctypes.c_ubyte * 16), ("ConnectionType", ctypes.c_int),
        ("TransmitLinkSpeed", ctypes.c_uint64), ("ReceiveLinkSpeed", ctypes.c_uint64),
    ] + [(n, ctypes.c_uint64) for n in (
        "InOctets", "InUcastPkts", "InNUcastPkts", "InDiscards", "InErrors", "InUnknownProtos",
        "InUcastOctets", "InMulticastOctets", "InBroadcastOctets", "OutOctets", "OutUcastPkts",
        "OutNUcastPkts", "OutDiscards", "OutErrors", "OutUcastOctets", "OutMulticastOctets",
        "OutBroadcastOctets", "OutQLen")]


assert ctypes.sizeof(MIB_IF_ROW2) == 1352, ctypes.sizeof(MIB_IF_ROW2)

IF_TYPE_ETHERNET, IF_TYPE_WIFI = 6, 71
FLAG_HARDWARE, FLAG_FILTER = 0x01, 0x02
MEDIA_CONNECTED = 1

iphlp.GetBestRoute.argtypes = [wt.DWORD, wt.DWORD, ctypes.POINTER(MIB_IPFORWARDROW)]
iphlp.GetIfEntry2.argtypes = [ctypes.POINTER(MIB_IF_ROW2)]
iphlp.GetIfTable2.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
iphlp.FreeMibTable.argtypes = [ctypes.c_void_p]
iphlp.FreeMibTable.restype = None


def ip_dword(ip):
    return struct.unpack("<I", socket.inet_aton(ip))[0]


def dword_ip(v):
    return socket.inet_ntoa(struct.pack("<I", v))


def default_route():
    """(arayüz numarası, ağ geçidi IP) — 1.1.1.1'e giden en iyi rota."""
    row = MIB_IPFORWARDROW()
    if iphlp.GetBestRoute(ip_dword(INTERNET_TARGETS[0]), 0, ctypes.byref(row)) != 0:
        return None, None
    gw = dword_ip(row.dwForwardNextHop) if row.dwForwardNextHop else None
    return row.dwForwardIfIndex, gw


def _row_info(r):
    return {
        "index": r.InterfaceIndex, "alias": r.Alias, "desc": r.Description, "type": r.Type,
        "hardware": bool(r.InterfaceAndOperStatusFlags & FLAG_HARDWARE)
        and not r.InterfaceAndOperStatusFlags & FLAG_FILTER,
        "connected": r.MediaConnectState == MEDIA_CONNECTED,
        "speed": (r.ReceiveLinkSpeed // 1_000_000) if r.MediaConnectState == MEDIA_CONNECTED
        and 0 < r.ReceiveLinkSpeed < (1 << 62) else None,
        "errors": r.InErrors + r.OutErrors, "discards": r.InDiscards + r.OutDiscards,
    }


def if_entry(index):
    r = MIB_IF_ROW2()
    r.InterfaceIndex = index
    if iphlp.GetIfEntry2(ctypes.byref(r)) != 0:
        return None
    return _row_info(r)


def physical_ifaces():
    """Fiziksel ethernet ve Wi-Fi kartları (sanal / VPN / süzgeç arayüzleri hariç)."""
    p = ctypes.c_void_p()
    if iphlp.GetIfTable2(ctypes.byref(p)) != 0:
        return []
    try:
        n = ctypes.c_ulong.from_address(p.value).value
        rows = (MIB_IF_ROW2 * n).from_address(p.value + 8)
        out = [_row_info(r) for r in rows]
    finally:
        iphlp.FreeMibTable(p)
    return [i for i in out if i["hardware"] and i["type"] in (IF_TYPE_ETHERNET, IF_TYPE_WIFI)]


def iface_kind(t):
    return "ethernet" if t == IF_TYPE_ETHERNET else "wifi" if t == IF_TYPE_WIFI else "virtual"


def local_ip():
    """Varsayılan rotadaki yerel IP (paket göndermeden, UDP soketini bağlayarak)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((INTERNET_TARGETS[0], 53))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


class IP_ADDR_STRING(ctypes.Structure):
    pass


IP_ADDR_STRING._fields_ = [("Next", ctypes.POINTER(IP_ADDR_STRING)), ("IpAddress", ctypes.c_char * 16),
                           ("IpMask", ctypes.c_char * 16), ("Context", wt.DWORD)]


class FIXED_INFO(ctypes.Structure):
    _fields_ = [("HostName", ctypes.c_char * 132), ("DomainName", ctypes.c_char * 132),
                ("CurrentDnsServer", ctypes.POINTER(IP_ADDR_STRING)), ("DnsServerList", IP_ADDR_STRING),
                ("NodeType", ctypes.c_uint), ("ScopeId", ctypes.c_char * 260),
                ("EnableRouting", ctypes.c_uint), ("EnableProxy", ctypes.c_uint), ("EnableDns", ctypes.c_uint)]


def dns_servers():
    size = wt.ULONG(0)
    iphlp.GetNetworkParams(None, ctypes.byref(size))
    buf = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(FIXED_INFO)))
    if iphlp.GetNetworkParams(buf, ctypes.byref(size)) != 0:
        return []
    fi = ctypes.cast(buf, ctypes.POINTER(FIXED_INFO)).contents
    out, a = [], fi.DnsServerList
    while True:
        ip = a.IpAddress.decode(errors="ignore")
        if ip and ip != "0.0.0.0":
            out.append(ip)
        if not a.Next:
            break
        a = a.Next.contents
    return out


def dns_query_ms(server, name=DNS_TEST_NAME, timeout=2.0):
    """Sunucuya doğrudan tek bir A sorgusu gönderip yanıt süresini ölçer (önbelleği atlar)."""
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    qid = random.randint(0, 0xFFFF)
    q = struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    q += b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    q += struct.pack("!HH", 1, 1)
    s = socket.socket(family, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        t0 = time.perf_counter()
        s.sendto(q, (server, 53))
        while True:
            data, _ = s.recvfrom(4096)
            if len(data) >= 12 and struct.unpack("!H", data[:2])[0] == qid:
                return (time.perf_counter() - t0) * 1000 if (data[3] & 0x0F) in (0, 3) else None
    except OSError:
        return None
    finally:
        s.close()


# ── ping (IcmpSendEcho: yönetici yetkisi gerekmez) ──

class IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte),
                ("OptionsSize", ctypes.c_ubyte), ("OptionsData", ctypes.c_void_p)]


class ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [("Address", wt.ULONG), ("Status", wt.ULONG), ("RoundTripTime", wt.ULONG),
                ("DataSize", ctypes.c_ushort), ("Reserved", ctypes.c_ushort), ("Data", ctypes.c_void_p),
                ("Options", IP_OPTION_INFORMATION)]


iphlp.IcmpCreateFile.restype = wt.HANDLE
iphlp.IcmpCloseHandle.argtypes = [wt.HANDLE]
iphlp.IcmpSendEcho.argtypes = [wt.HANDLE, wt.ULONG, ctypes.c_void_p, wt.WORD, ctypes.c_void_p,
                               ctypes.c_void_p, wt.DWORD, wt.DWORD]
iphlp.IcmpSendEcho.restype = wt.DWORD


class Pinger:
    PAYLOAD = b"netmon-tray"

    def __init__(self):
        self.local = threading.local()
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ping")

    def _one(self, host, timeout):
        h = getattr(self.local, "h", None)
        if h is None:
            h = self.local.h = iphlp.IcmpCreateFile()
        reply = ctypes.create_string_buffer(ctypes.sizeof(ICMP_ECHO_REPLY) + len(self.PAYLOAD) + 64)
        dest = ip_dword(host)
        t0 = time.perf_counter()
        n = iphlp.IcmpSendEcho(h, dest, self.PAYLOAD, len(self.PAYLOAD), None, reply, len(reply),
                               int(timeout * 1000))
        el = (time.perf_counter() - t0) * 1000
        if n == 0:
            return None
        r = ICMP_ECHO_REPLY.from_buffer(reply)
        if r.Status != 0 or r.Address != dest:
            return None
        return el

    def ping_many(self, hosts, timeout=1.0):
        futs = {h: self.pool.submit(self._one, h, timeout) for h in hosts}
        out = {}
        for h, f in futs.items():
            try:
                out[h] = f.result(timeout + 2)
            except Exception:  # noqa: BLE001
                out[h] = None
        return out


# ── ethernet bağlantı izleyici: kablo / switch tarafındaki kopmalar ──

class LinkWatch(threading.Thread):
    """Fiziksel ethernet kartlarının bağlantı durumunu LINK_POLL'de bir yoklar. Her düşüş ve geri
    gelişi olay olarak kuyruğa koyar: ("down"|"up", zaman, arayüz bilgisi)."""

    def __init__(self, stop):
        super().__init__(daemon=True, name="link")
        self.stop = stop
        self.events = queue.Queue()
        self.state = {}       # index → connected
        self.flaps = {}       # index → uygulama açıkken düşüş sayısı
        self.lock = threading.Lock()

    def run(self):
        ifaces, refreshed = [], 0
        while not self.stop.is_set():
            try:
                now = time.monotonic()
                if now - refreshed > 30 or not ifaces:
                    ifaces = [i["index"] for i in physical_ifaces() if i["type"] == IF_TYPE_ETHERNET]
                    refreshed = now
                for idx in ifaces:
                    info = if_entry(idx)
                    if info is None:
                        continue
                    prev = self.state.get(idx)
                    self.state[idx] = info["connected"]
                    if prev is None or prev == info["connected"]:
                        continue
                    if not info["connected"]:
                        with self.lock:
                            self.flaps[idx] = self.flaps.get(idx, 0) + 1
                    self.events.put(("up" if info["connected"] else "down", time.time(), info))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            self.stop.wait(LINK_POLL)

    def flap_count(self, idx):
        with self.lock:
            return self.flaps.get(idx, 0)


# ── Windows olay günlüğü: uygulama kapalıyken olan kablolu ağ kopmaları ──

_PS_HISTORY = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$p = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | ForEach-Object { @{alias=$_.InterfaceAlias; name=$_.Name} })
$e = @(Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-NetworkProfile/Operational'; Id=10000,10001; StartTime=(Get-Date).AddSeconds(-SECONDS)} -ErrorAction SilentlyContinue |
  ForEach-Object { @{t=$_.TimeCreated.ToUniversalTime().ToString('o'); id=$_.Id; name=[string]$_.Properties[0].Value; guid=[string]$_.Properties[2].Value} })
@{profiles=$p; events=$e} | ConvertTo-Json -Depth 3 -Compress
"""


def windows_history(seconds):
    """(profiller [{alias, name}], olaylar [(unix zamanı, id, ad, guid)]) — PowerShell ile."""
    cmd = _PS_HISTORY.replace("SECONDS", str(int(seconds)))
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                       capture_output=True, timeout=60, creationflags=0x08000000)  # CREATE_NO_WINDOW
    data = json.loads(r.stdout.decode("utf-8-sig", "replace") or "{}")
    events = []
    for ev in data.get("events") or []:
        t = datetime.fromisoformat(_iso_trim(ev["t"])).timestamp()
        events.append((t, int(ev["id"]), ev.get("name") or "", (ev.get("guid") or "").lower()))
    events.sort()
    return data.get("profiles") or [], events


def _iso_trim(s):
    """'2026-12-12T10:23:11.9268472Z' → fromisoformat'ın okuyacağı biçim (mikrosaniye, +00:00)."""
    s = s.replace("Z", "+00:00")
    head, _, tz = s.partition("+")
    if "." in head:
        a, b = head.split(".", 1)
        head = a + "." + b[:6].ljust(6, "0")
    return head + "+" + (tz or "00:00")


def wired_drops(events, guids, since, until):
    """Kablolu ağ (guid kümesi) için (kopma, geri gelme) çiftleri; çok uzunlar (kapanma / uyku) atlanır."""
    out, down = [], None
    for t, eid, _name, guid in events:
        if guid not in guids:
            continue
        if eid == 10001:
            down = t
        elif eid == 10000 and down is not None:
            if 0 <= t - down <= WINLOG_MAX_GAP and since <= down < until:
                out.append((down, t))
            down = None
    return out


# ───────────────────────────── izleme mantığı (arayüzden bağımsız) ─────────────────────────────


class Monitor:
    def __init__(self, notify=None, verbose=False):
        self.cfg = load_config()
        self.notify_cb = notify
        self.verbose = verbose
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.snaps = queue.Queue()
        self.pinger = Pinger()
        self.links = LinkWatch(self.stop)
        self.s_inet, self.s_gw, self.s_dns = Series(), Series(), Series()
        self.dns_last = None
        self.tick = 0
        self.last = None
        self.last_ok = None
        self.outage = None
        self.armed = False          # ilk başarılı ölçümden önce kesinti sayılmaz
        self.inet_fail_run = 0
        self.prev_wall = None
        self.outages = deque(load_outages(), maxlen=OUTAGE_KEEP)
        self.status_slot = int(time.time() // STATUS_INTERVAL)
        self.period_outages = 0
        self.period_flaps = 0
        self.eth_down = {}          # index → (düşüş zamanı, bilgi) — şu an kopuk ethernet'ler
        self.history_note = ""

    # ── arka plan ──
    def start(self):
        self.links.start()
        threading.Thread(target=self._worker, daemon=True, name="olcum").start()
        threading.Thread(target=self._import_history, daemon=True, name="gecmis").start()

    def _worker(self):
        while not self.stop.is_set():
            t0 = time.monotonic()
            try:
                self.snaps.put(self._measure())
                if self.on_snapshot:
                    self.on_snapshot()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            self.wake.wait(max(0.2, self.cfg["interval"] - (time.monotonic() - t0)))
            self.wake.clear()

    on_snapshot = None   # arayüz: ana iş parçacığını uyandıran işlev

    def _measure(self):
        self.tick += 1
        idx, gw = default_route()
        hosts = list(INTERNET_TARGETS) + ([gw] if gw else [])
        res = self.pinger.ping_many(hosts, timeout=min(1.0, max(0.5, self.cfg["interval"] * 0.6)))
        inet_vals = [res[h] for h in INTERNET_TARGETS if res.get(h) is not None]
        phys = physical_ifaces()
        cur = if_entry(idx) if idx else None
        snap = {
            "t": time.monotonic(), "wall": time.time(), "index": idx, "gw": gw,
            "inet": min(inet_vals) if inet_vals else None,
            "gw_rtt": res.get(gw) if gw else None,
            "iface": cur, "type": iface_kind(cur["type"]) if cur else None,
            "ip": local_ip() if idx else None, "phys": phys,
        }
        if self.tick % DNS_EVERY_N_TICKS == 1:
            servers = dns_servers()
            if servers:
                snap["dns"] = (servers[0], dns_query_ms(servers[0]))
        return snap

    # ── ana iş parçacığında: ölçümleri işle ──
    def process(self):
        while True:
            try:
                s = self.snaps.get_nowait()
            except queue.Empty:
                return
            try:
                if isinstance(s, tuple):      # geçmiş içe aktarma sonuçları
                    self.handle_history(s)
                else:
                    self._apply(s)
            except Exception:  # noqa: BLE001
                traceback.print_exc()

    def _apply(self, s):
        t = s["t"]
        self.s_inet.add(t, s["inet"])
        if s["gw"]:
            self.s_gw.add(t, s["gw_rtt"])
        if "dns" in s:
            self.dns_last = s["dns"]
            self.s_dns.add(t, s["dns"][1])
        # Uyku: ölçüm iş parçacığı uykuda durur; iki ölçüm arası çok uzunsa uyanılmıştır.
        if self.prev_wall and s["wall"] - self.prev_wall > max(SLEEP_GAP, 3 * self.cfg["interval"]):
            if self.outage:
                self._end_outage(self.prev_wall, s, note="bilgisayar uyku moduna geçti")
            self.eth_down.clear()
            self.armed = False
            while not self.links.events.empty():
                self.links.events.get_nowait()
        self.prev_wall = s["wall"]
        self._link_events(s)
        self._track_outage(s)
        self.last = s
        self._periodic(s)
        if self.verbose:
            self._print(s)

    def _link_events(self, s):
        while True:
            try:
                kind, when, info = self.links.events.get_nowait()
            except queue.Empty:
                return
            idx = info["index"]
            if kind == "down":
                self.period_flaps += 1
                self.eth_down[idx] = (when, info)
                if not self.armed:
                    continue
                step = f"{hms(when)} ethernet bağlantısı koptu ({info['alias']})"
                if self.outage:
                    self.outage["steps"].append(step)
                    if self.outage["kind"] != ETH_KIND and when - self.outage["start"] > 1.5:
                        self.outage["steps"][-1] += f", kesintiden {when - self.outage['start']:.0f} sn sonra"
                else:
                    ref = self.last_ok or s
                    self.outage = {"start": when, "kind": ETH_KIND, "context": self._context(ref),
                                   "steps": [step], "eth": idx}
                    self.period_outages += 1
                    self._notify("Ethernet bağlantısı koptu",
                                 f"{info['alias']}: kablo / switch / modem portu tarafında")
            else:
                down = self.eth_down.pop(idx, None)
                if self.outage and down:
                    sp = f", {info['speed']} Mbit/s" if info.get("speed") else ""
                    self.outage["steps"].append(
                        f"{hms(when)} bağlantı geri geldi ({fmt_dur(when - down[0])} sonra{sp})")

    def _track_outage(self, s):
        if s["inet"] is None:
            self.inet_fail_run += 1
            if self.inet_fail_run == 2 and not self.outage and self.armed:
                if not s["index"]:
                    kind = "ağ bağlantısı yok"
                elif s["gw"] and s["gw_rtt"] is None:
                    kind = "modeme ulaşılamadı"
                else:
                    kind = "internet yok"
                ref = self.last_ok or s
                self.outage = {"start": s["wall"] - self.cfg["interval"], "kind": kind,
                               "context": self._context(ref), "steps": [], "eth": None}
                self.period_outages += 1
                self._notify("İnternet bağlantısı kesildi", kind.capitalize())
        else:
            self.armed = True
            self.inet_fail_run = 0
            self.last_ok = s
            o = self.outage
            if o:
                eth_back = o["eth"] is None or o["eth"] not in self.eth_down
                if eth_back:
                    dur = self._end_outage(s["wall"], s)
                    self._notify("İnternet bağlantısı geri geldi", f"Kesinti {fmt_dur(dur)} sürdü")
                elif s["wall"] - o["start"] > 30:
                    self._end_outage(s["wall"], s,
                                     note="ethernet hâlâ kopuk; internet başka bağlantıdan (Wi-Fi?) sürüyor")

    def _end_outage(self, end, s, note=""):
        o, self.outage = self.outage, None
        rec = {"start": o["start"], "dur": max(0.0, end - o["start"]), "kind": o["kind"],
               "context": o["context"], "steps": list(o["steps"]), "hint": note}
        if not note:
            if o["kind"] == ETH_KIND:
                rec["hint"] = ("Kablo bağlantısı (fiziksel) düştü: switch, kablo, kart ya da modem portu; "
                               "internet servis sağlayıcısı değil")
            elif any("ethernet bağlantısı koptu" in x for x in o["steps"]):
                rec["hint"] = "İnternet önce gitti, sonra ethernet bağlantısı da düştü (switch / modem yeniden başladı?)"
            elif o["kind"] == "modeme ulaşılamadı":
                rec["hint"] = "Ethernet bağlı kaldı ama modem yanıt vermedi: switch takılmış ya da modem meşgul"
            elif o["kind"] == "internet yok":
                rec["hint"] = "Modem yanıt verdi; sorun modemin internet bağlantısında ya da servis sağlayıcıda"
        if not note:
            rec["steps"].append(f"{hms(end)} internet geri geldi")
        self.outages.appendleft(rec)
        append_outage(rec)
        if self.verbose:
            print("KESİNTİ:", json.dumps(rec, ensure_ascii=False), flush=True)
        return rec["dur"]

    def _context(self, s):
        if not s.get("index") or not s.get("iface"):
            return "Windows · bağlantı yok"
        i = s["iface"]
        if s["type"] == "ethernet":
            return f"Windows · Ethernet “{i['alias']}”" + (f" · {i['speed']} Mbit/s" if i.get("speed") else "")
        if s["type"] == "wifi":
            return f"Windows · Wi-Fi “{i['alias']}”" + (f" · {i['speed']} Mbit/s" if i.get("speed") else "")
        return f"Windows · {i['alias']} (sanal / VPN)"

    # ── 15 dakikalık durum kaydı ──
    def _periodic(self, s):
        slot = int(s["wall"] // STATUS_INTERVAL)
        if slot == self.status_slot:
            return
        self.status_slot = slot
        t = s["t"]
        inet = summarize(self.s_inet.window(t, STATUS_INTERVAL))
        gw = summarize(self.s_gw.window(t, STATUS_INTERVAL)) if s["gw"] else None
        conn = self._context(s)
        if s["type"] == "ethernet" and s["iface"]:
            conn += (f" · kablo kopması (15 dk) {self.period_flaps} · hatalı paket {s['iface']['errors']}"
                     f" · düşen paket {s['iface']['discards']}")
        inet_txt = (f"{fmt_ms(inet['avg'])} / {fmt_ms(inet['worst'])} / %{inet['loss']:.1f} / "
                    f"{fmt_ms(inet['jitter'])}" if inet else "—")
        gw_txt = f"{fmt_ms(gw['avg'])} / %{gw['loss']:.1f}" if gw else "—"
        outs = str(self.period_outages) + (" (sürüyor)" if self.outage else "")
        self.period_outages = self.period_flaps = 0
        append_status([datetime.fromtimestamp(s["wall"]).strftime("%Y-%m-%d %H:%M"), conn, inet_txt,
                       gw_txt, outs, "—", "—", "—"])

    # ── geçmiş: uygulama kapalıyken olan kopmalar ──
    def _import_history(self):
        try:
            started = time.time()
            since = self.cfg.get("winlog_until") or started - WINLOG_FIRST_DAYS * 86400
            profiles, events = windows_history(started - since + 60)
            eth_aliases = {i["alias"] for i in physical_ifaces() if i["type"] == IF_TYPE_ETHERNET}
            names = {p["name"] for p in profiles if p.get("alias") in eth_aliases}
            guids = set(self.cfg.get("eth_networks", []))
            for _t, _id, name, guid in events:
                if name in names and guid:
                    guids.add(guid)
            drops = wired_drops(events, guids, since, started)
            for down, up in drops:
                rec = {"start": down, "dur": up - down, "kind": ETH_KIND,
                       "context": "Windows · Ethernet (olay günlüğünden)",
                       "steps": [f"{hms(down)} ağ bağlantısı koptu", f"{hms(up)} ağ yeniden bağlandı"],
                       "hint": "Uygulama kapalıyken oldu, Windows olay günlüğünden alındı"}
                self.snaps.put(("history", rec))
            self.cfg["eth_networks"] = sorted(guids)
            self.cfg["winlog_until"] = started
            self.snaps.put(("history-done", len(drops)))
            if self.on_snapshot:
                self.on_snapshot()
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    def _notify(self, title, body):
        if self.cfg.get("notify", True) and self.notify_cb:
            self.notify_cb(title, body)

    def _print(self, s):
        i = s["iface"] or {}
        print(f"{datetime.fromtimestamp(s['wall']):%H:%M:%S}  {i.get('alias', '—')} "
              f"{i.get('speed') or '?'} Mbit/s  internet {fmt_ms(s['inet'])}  modem {fmt_ms(s['gw_rtt'])}"
              + (f"  DNS {s['dns'][0]} {fmt_ms(s['dns'][1])}" if "dns" in s else "")
              + ("  [KESİNTİ: " + self.outage["kind"] + "]" if self.outage else ""), flush=True)

    def shutdown(self):
        if self.outage:
            o = self.outage
            rec = {"start": o["start"], "dur": time.time() - o["start"], "kind": o["kind"],
                   "context": o["context"], "steps": o["steps"], "hint": "uygulama kapatılırken sürüyordu"}
            append_outage(rec)
            self.outage = None
        self.stop.set()
        self.wake.set()

    # ── menü ve ipucu metinleri ──
    def diagnose(self):
        s = self.last
        if not s:
            return ["Ölçülüyor…"]
        win = self.cfg["history"]
        inet = summarize(self.s_inet.window(s["t"], win))
        gw = summarize(self.s_gw.window(s["t"], win)) if s["gw"] else None
        recent = self.s_inet.last(3)
        down = len(recent) >= 2 and all(v is None for v in recent[-2:])
        gw_answers = any(v is not None for v in self.s_gw.window(s["t"], win))
        if self.eth_down and not s["index"]:
            return ["✖  Ethernet bağlantısı koptu", "Kablo, switch ya da modem portu tarafında"]
        if not s["index"]:
            return ["✖  Ağ bağlantısı yok", "Bilgisayar hiçbir ağa bağlı değil"]
        if down:
            gw_recent = self.s_gw.last(3)
            if s["gw"] and gw_answers and gw_recent and all(v is None for v in gw_recent[-2:]):
                return ["✖  Modeme ulaşılamıyor", "Kablo, switch ya da modem sorunu"]
            return ["✖  Modem çalışıyor ama internete çıkılamıyor",
                    "Sorun modemin internet bağlantısında ya da servis sağlayıcıda"]
        out = []
        limits = GW_LIMITS.get(s["type"], GW_LIMITS[None])
        if inet and inet["loss"] >= 2:
            local = gw and gw_answers and gw["loss"] >= 2
            out += [f"⚠  Paket kaybı %{inet['loss']:.0f} — bağlantı kararsız",
                    "Kayıp yerel ağda (kablo / switch / modem)" if local else
                    "Modem sağlıklı; kayıp servis sağlayıcı tarafında"]
        elif inet and inet["avg"] is not None and inet["avg"] >= INET_LIMITS[1]:
            local = gw and gw["avg"] is not None and gw["avg"] >= limits[1]
            out += [f"⚠  İnternet yavaş (ortalama {fmt_ms(inet['avg'])})",
                    "Yerel ağ yavaş: kablo, switch ya da modem" if local else
                    "Modem hızlı yanıt veriyor; yavaşlık servis sağlayıcı tarafında"]
        elif inet and inet["jitter"] >= 30:
            out += [f"⚠  Gecikme dalgalı (titreşim {fmt_ms(inet['jitter'])})",
                    "Oyun ve görüntülü görüşmede takılma olabilir"]
        if self.dns_last and (self.dns_last[1] is None or self.dns_last[1] >= 150):
            out += ["⚠  DNS " + ("yanıt vermiyor" if self.dns_last[1] is None
                                 else f"yavaş ({fmt_ms(self.dns_last[1])})")]
        return out[:3] or ["✔  Bağlantı iyi"]

    def hist_short(self):
        return next((h[2] for h in HISTORY_OPTIONS if h[0] == self.cfg["history"]), "?")

    def menu_sections(self):
        """[(satırlar)] — her bölüm: [(metin, vurgulu mu)]"""
        s = self.last
        if not s:
            return [[("Ölçülüyor…", True)]]
        win, hs = self.cfg["history"], self.hist_short()
        inet = summarize(self.s_inet.window(s["t"], win))
        gw = summarize(self.s_gw.window(s["t"], win)) if s["gw"] else None
        secs = [[(x, i == 0) for i, x in enumerate(self.diagnose())]]

        q = []
        if inet:
            q.append((f"İnternet  {fmt_ms(s['inet'])} · titreşim {fmt_ms(inet['jitter'])} · kayıp %{inet['loss']:.0f}", True))
            q.append((f"    Son {hs}: ortalama {fmt_ms(inet['avg'])} · en kötü {fmt_ms(inet['worst'])}", False))
        if s["gw"]:
            if gw and not any(v is not None for v in self.s_gw.window(s["t"], win)):
                q.append((f"Modem ({s['gw']})  ping'e yanıt vermiyor", True))
            else:
                q.append((f"Modem ({s['gw']})  {fmt_ms(s['gw_rtt'])}"
                          + (f" · ortalama {fmt_ms(gw['avg'])} · kayıp %{gw['loss']:.0f}" if gw else ""), True))
        if self.dns_last:
            q.append((f"DNS ({self.dns_last[0]})  " + (fmt_ms(self.dns_last[1]) if self.dns_last[1] is not None
                                                       else "yanıt vermiyor"), True))
        secs.append(q)

        lk = []
        i = s["iface"]
        if not s["index"] or not i:
            lk.append(("Bağlantı yok", True))
            for p in s["phys"]:
                if p["type"] == IF_TYPE_ETHERNET:
                    lk.append((f"    {p['alias']}: " + ("kablo takılı" if p["connected"] else "kablo takılı değil"), False))
        else:
            kind = {"ethernet": "Kablolu (ethernet)", "wifi": "Wi-Fi"}.get(s["type"], "Sanal arayüz / VPN")
            lk.append((f"{kind} · {i['alias']}" + (f" · {i['speed']} Mbit/s" if i.get("speed") else ""), True))
            lk.append((f"    {i['desc']}", False))
            lk.append((f"    IP {s['ip'] or '—'}", False))
            if s["type"] == "ethernet":
                lk.append((f"    Kablo kopması (uygulama açıkken): {self.links.flap_count(i['index'])} · "
                           f"hatalı paket: {i['errors']} · düşen paket: {i['discards']}", False))
                if i.get("speed") and i["speed"] < 1000:
                    lk.append((f"    ⚠ Hız {i['speed']} Mbit/s: kablo, switch ya da port gigabit değil olabilir", False))
            if s["type"] == "wifi":
                plugged = [p for p in s["phys"] if p["type"] == IF_TYPE_ETHERNET and p["connected"]]
                if plugged:
                    lk.append((f"    Not: ethernet ({plugged[0]['alias']}) takılı ama kullanılmıyor", False))
        secs.append(lk)

        today = datetime.now().date()
        todays = [o for o in self.outages if datetime.fromtimestamp(o["start"]).date() == today]
        ongoing = self.outage is not None
        ko = [(f"Kesintiler: bugün {len(todays) + (1 if ongoing else 0)}"
               + (" (şu an kesinti var)" if ongoing else ""), True)]
        if ongoing:
            ko.append((f"    {hms(self.outage['start'])}  sürüyor · {self.outage['kind']}", False))
        for o in list(self.outages)[:OUTAGE_MENU]:
            ko.append((f"    {datetime.fromtimestamp(o['start']):%d.%m %H:%M:%S}  {fmt_dur(o['dur'])} · {o['kind']}", False))
        if len(ko) == 1:
            ko.append(("    Kayıtlı kesinti yok", False))
        if self.history_note:
            ko.append((f"    {self.history_note}", False))
        secs.append(ko)
        return secs

    def tooltip(self):
        s = self.last
        if not s:
            return APP_NAME
        if self.outage:
            line = "Kesinti: " + self.outage["kind"]
        elif not s["index"]:
            line = "Ağ yok"
        else:
            inet = summarize(self.s_inet.window(s["t"], self.cfg["history"]))
            line = f"Ping {fmt_ms(s['inet'])}" + (f" · %{inet['loss']:.0f} kayıp" if inet and inet["loss"] >= 1 else "")
        today = datetime.now().date()
        n = sum(1 for o in self.outages if datetime.fromtimestamp(o["start"]).date() == today)
        return f"{APP_NAME}\n{line}\nBugün {n} kesinti"[:127]

    def handle_history(self, item):
        """Geçmiş içe aktarma sonuçları (ana iş parçacığında)."""
        if item[0] == "history":
            rec = item[1]
            self.outages.appendleft(rec)
            append_outage(rec)
            if self.verbose:
                print("GEÇMİŞ:", json.dumps(rec, ensure_ascii=False), flush=True)
        elif item[0] == "history-done":
            save_config(self.cfg)
            if item[1]:
                self.history_note = f"(olay günlüğünden {item[1]} eski kopma eklendi)"
            # kayıtta sıra: en yeni başta
            self.outages = deque(sorted(self.outages, key=lambda o: -o["start"]), maxlen=OUTAGE_KEEP)


# ───────────────────────────── tepsi simgesi (user32 / shell32) ─────────────────────────────

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", ctypes.c_wchar * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", ctypes.c_wchar * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_ubyte * 16), ("hBalloonIcon", wt.HICON)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.SetMenuDefaultItem.argtypes = [wt.HMENU, wt.UINT, wt.UINT]
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.CreateIconIndirect.restype = wt.HICON
user32.DestroyIcon.argtypes = [wt.HICON]
user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID]
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wt.HANDLE, wt.DWORD]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, ctypes.c_void_p]
gdi32.CreateBitmap.restype = wt.HBITMAP
gdi32.DeleteObject.argtypes = [wt.HANDLE]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.CreateMutexW.restype = wt.HANDLE

WM_DESTROY, WM_CLOSE, WM_COMMAND, WM_TIMER, WM_NULL = 0x0002, 0x0010, 0x0111, 0x0113, 0x0000
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
WM_APP = 0x8000
WM_TRAY, WM_SNAP = WM_APP + 1, WM_APP + 2
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10
MF_STRING, MF_GRAYED, MF_CHECKED, MF_POPUP, MF_SEPARATOR = 0x0, 0x1, 0x8, 0x10, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80
SM_CXSMICON = 49

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

CMD_OPEN_LOG, CMD_OPEN_DIR, CMD_NOTIFY, CMD_AUTOSTART, CMD_QUIT = 1, 2, 3, 4, 5
CMD_HISTORY, CMD_INTERVAL = 100, 200


def render_icon(cols, size):
    """Gecikme çubuk grafiği: size×size BGRA (yukarıdan aşağı) baytlar."""
    px = bytearray(size * size * 4)
    r = max(2, size // 6)

    def put(x, y, rgb, a):
        o = (y * size + x) * 4
        px[o], px[o + 1], px[o + 2], px[o + 3] = rgb[2], rgb[1], rgb[0], a

    for y in range(size):          # yarı saydam yuvarlak köşeli zemin
        for x in range(size):
            dx = max(r - x, x - (size - 1 - r), 0)
            dy = max(r - y, y - (size - 1 - r), 0)
            if dx * dx + dy * dy <= r * r:
                put(x, y, (128, 128, 128), 90)
    pad = max(1, size // 12)
    n = len(cols)
    if n:
        gw = size - 2 * pad
        bw = gw / n
        for i, c in enumerate(cols):
            if c is None:
                continue
            v, lost = c
            color = RED if lost or v is None else GREEN if v < INET_LIMITS[0] else AMBER if v < INET_LIMITS[1] else RED
            h = gw if (lost and v is None) else max(2, round(math.sqrt(min(v, 200.0) / 200.0) * gw))
            x0 = pad + int(i * bw)
            x1 = max(x0 + 1, pad + int((i + 1) * bw) - (1 if bw >= 3 else 0))
            for y in range(size - pad - h, size - pad):
                for x in range(x0, min(x1, size - pad)):
                    put(x, y, color, 255)
    return bytes(px)


def make_hicon(pixels, size):
    bmi = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=size, biHeight=-size,
                           biPlanes=1, biBitCount=32, biCompression=0)
    bits = ctypes.c_void_p()
    hdc = user32.GetDC(None)
    hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    user32.ReleaseDC(None, hdc)
    ctypes.memmove(bits, pixels, len(pixels))
    mask = ctypes.create_string_buffer(((size + 15) // 16 * 2) * size)
    hmask = gdi32.CreateBitmap(size, size, 1, 1, mask)
    ii = ICONINFO(fIcon=True, hbmMask=hmask, hbmColor=hbm)
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))
    gdi32.DeleteObject(hbm)
    gdi32.DeleteObject(hmask)
    return hicon


def autostart_command():
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return f'"{w if os.path.exists(w) else exe}" "{os.path.abspath(__file__)}"'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_ID)
            return True
    except OSError:
        return False


def set_autostart(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, APP_ID)
            except FileNotFoundError:
                pass


class Tray:
    def __init__(self):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (OSError, AttributeError):
            user32.SetProcessDPIAware()
        self.mon = Monitor(notify=self.balloon)
        self.mon.on_snapshot = lambda: user32.PostMessageW(self.hwnd, WM_SNAP, 0, 0)
        self.hicon = None
        self.taskbar_created = 0   # pencere oluşurken gelen mesajlar için önceden tanımlı
        self.size =user32.GetSystemMetrics(SM_CXSMICON) or 16
        self._proc = WNDPROC(self._wndproc)   # referans tutulmalı
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._proc, hInstance=hinst,
                         lpszClassName="NetmonTrayWin")
        user32.RegisterClassExW(ctypes.byref(wc))
        # Görünmez üst düzey pencere (yalnız mesaj penceresi olsaydı Explorer'ın yeniden başladığı
        # "TaskbarCreated" yayınını alamazdı)
        self.hwnd = user32.CreateWindowExW(0, "NetmonTrayWin", APP_NAME, 0, 0, 0, 0, 0, None, None, hinst, None)
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._add_icon()
        user32.SetTimer(self.hwnd, 1, 1000, None)   # olası kaçan uyandırmalara karşı

    def _nid(self, flags):
        nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1, uFlags=flags,
                              uCallbackMessage=WM_TRAY)
        return nid

    def _add_icon(self):
        self._set_icon(render_icon([], self.size))
        nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        nid.hIcon = self.hicon
        nid.szTip = APP_NAME
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def _set_icon(self, pixels):
        old = self.hicon
        self.hicon = make_hicon(pixels, self.size)
        if old:
            user32.DestroyIcon(old)

    def update(self):
        m = self.mon
        if m.last:
            # 16 px simgede çubuk başına en az 2 px (16 sütun birbirine karışıyordu)
            n = max(2, min(GRAPH_COLUMNS, self.size // 2, round(m.cfg["history"] / m.cfg["interval"])))
            self._set_icon(render_icon(m.s_inet.columns(m.last["t"], m.cfg["history"], n), self.size))
        nid = self._nid(NIF_ICON | NIF_TIP)
        nid.hIcon = self.hicon
        nid.szTip = m.tooltip()
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def balloon(self, title, body):
        nid = self._nid(NIF_INFO)
        nid.szInfoTitle = title[:63]
        nid.szInfo = body[:255]
        nid.dwInfoFlags = 0x1   # NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _menu(self):
        m = self.mon
        h = user32.CreatePopupMenu()
        first = True
        for sec in m.menu_sections():
            if not sec:
                continue
            if not first:
                user32.AppendMenuW(h, MF_SEPARATOR, 0, None)
            first = False
            for text, strong in sec:
                user32.AppendMenuW(h, MF_STRING if strong else MF_STRING | MF_GRAYED, 0, text.replace("&", "&&"))
        user32.AppendMenuW(h, MF_SEPARATOR, 0, None)
        sub = user32.CreatePopupMenu()
        for i, (sec, name, _) in enumerate(HISTORY_OPTIONS):
            user32.AppendMenuW(sub, MF_STRING | (MF_CHECKED if m.cfg["history"] == sec else 0), CMD_HISTORY + i, name)
        user32.AppendMenuW(h, MF_POPUP, sub, f"Grafik süresi ({m.hist_short()})")
        sub2 = user32.CreatePopupMenu()
        for i, (sec, name) in enumerate(INTERVAL_OPTIONS):
            user32.AppendMenuW(sub2, MF_STRING | (MF_CHECKED if m.cfg["interval"] == sec else 0), CMD_INTERVAL + i, name)
        user32.AppendMenuW(h, MF_POPUP, sub2, "Ölçüm aralığı")
        user32.AppendMenuW(h, MF_STRING, CMD_OPEN_LOG, "Kesinti kaydını aç")
        user32.AppendMenuW(h, MF_STRING, CMD_OPEN_DIR, "Kayıt klasörünü aç")
        user32.AppendMenuW(h, MF_STRING | (MF_CHECKED if m.cfg.get("notify", True) else 0), CMD_NOTIFY, "Bildirimler")
        user32.AppendMenuW(h, MF_STRING | (MF_CHECKED if autostart_enabled() else 0), CMD_AUTOSTART,
                           "Oturum açılışında başlat")
        user32.AppendMenuW(h, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(h, MF_STRING, CMD_QUIT, "Çıkış")
        return h

    def _show_menu(self):
        h = self._menu()
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(h, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(h)
        if cmd:
            self._command(cmd)

    def _command(self, cmd):
        m = self.mon
        if cmd == CMD_QUIT:
            user32.DestroyWindow(self.hwnd)
        elif cmd == CMD_OPEN_LOG:
            if os.path.exists(OUTAGE_LOG):
                os.startfile(OUTAGE_LOG)
            else:
                os.startfile(LOG_DIR)
        elif cmd == CMD_OPEN_DIR:
            os.startfile(LOG_DIR)
        elif cmd == CMD_NOTIFY:
            m.cfg["notify"] = not m.cfg.get("notify", True)
            save_config(m.cfg)
        elif cmd == CMD_AUTOSTART:
            try:
                set_autostart(not autostart_enabled())
            except OSError as e:
                self.balloon("Ayarlanamadı", str(e))
        elif CMD_HISTORY <= cmd < CMD_HISTORY + len(HISTORY_OPTIONS):
            m.cfg["history"] = HISTORY_OPTIONS[cmd - CMD_HISTORY][0]
            save_config(m.cfg)
            self.update()
        elif CMD_INTERVAL <= cmd < CMD_INTERVAL + len(INTERVAL_OPTIONS):
            m.cfg["interval"] = INTERVAL_OPTIONS[cmd - CMD_INTERVAL][0]
            save_config(m.cfg)
            m.wake.set()

    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_SNAP or msg == WM_TIMER:
                self.mon.process()
                if msg == WM_SNAP:
                    self.update()
                return 0
            if msg == WM_TRAY:
                if lp in (WM_RBUTTONUP, WM_LBUTTONUP):
                    self.mon.process()
                    self._show_menu()
                return 0
            if msg == self.taskbar_created and msg:
                self._add_icon()
                return 0
            if msg == WM_DESTROY:
                self.mon.shutdown()
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid(0)))
                user32.PostQuitMessage(0)
                return 0
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def run(self):
        self.mon.start()
        # Konsoldan başlatıldıysa Ctrl+C pencereyi kapatsın
        self._ctrl = ctypes.WINFUNCTYPE(wt.BOOL, wt.DWORD)(
            lambda _t: bool(user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)))
        kernel32.SetConsoleCtrlHandler(self._ctrl, True)
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def run_console(seconds):
    """Tepsi olmadan: ölçümleri ve kesintileri konsola yazar (test / gözlem için)."""
    mon = Monitor(verbose=True)
    ev = threading.Event()
    mon.on_snapshot = ev.set
    mon.start()
    end = time.monotonic() + seconds if seconds else None
    try:
        while end is None or time.monotonic() < end:
            ev.wait(1)
            ev.clear()
            mon.process()
    except KeyboardInterrupt:
        pass
    mon.process()
    mon.shutdown()
    for sec in mon.menu_sections():
        for text, _ in sec:
            print("  " + text)
        print("  ---")


def main():
    if "--konsol" in sys.argv:
        i = sys.argv.index("--konsol")
        sec = float(sys.argv[i + 1]) if len(sys.argv) > i + 1 else 0
        run_console(sec)
        return
    _mutex = kernel32.CreateMutexW(None, False, "Local\\netmon-tray-win")  # noqa: F841 — süreç boyunca
    if ctypes.get_last_error() == 183:   # ERROR_ALREADY_EXISTS
        print(f"{APP_NAME} zaten çalışıyor.", file=sys.stderr)
        return
    Tray().run()


if __name__ == "__main__":
    main()
