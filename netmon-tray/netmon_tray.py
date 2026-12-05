#!/usr/bin/env python3
"""Ağ Monitörü — Ubuntu/GNOME paneli için ağ kalitesi göstergesi ve DNS değiştirici.

"İnternet mi yavaş, ağ mı?" sorusunu cevaplar: modeme (ağ geçidi) ve internete
(1.1.1.1 / 8.8.8.8) sürekli ping atar, DNS yanıt süresini ölçer; gecikme, titreşim
(jitter), paket kaybı ve kesintileri gösterir, sorunun nerede olduğunu yorumlar.
Ethernet'te bağlantı hızı, çift yönlülük, kablo kopmaları ve hatalı paketleri,
Wi-Fi'de ağ adı, bant ve sinyali gösterir. Menüden tek tıkla DNS sunucusu değiştirilir
(NetworkManager / nmcli).

Ek Python paketi gerektirmez: GTK3 + (Ayatana)AppIndicator3, /proc, /sys, nmcli.
Ping için yetki gerekmez (ICMP datagram soketi; Ubuntu'da net.ipv4.ping_group_range açık).
"""

import fcntl
import json
import math
import os
import random
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime


def _sanitize_snap_env():
    """Snap ile kurulu VS Code vb. terminalinden başlatılınca sızan GTK/GIO yollarını temizle
    (yoksa /snap kütüphaneleri yüklenip glibc sembol hatasıyla çöker)."""
    keys = ("GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE", "GIO_MODULE_DIR",
            "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "GSETTINGS_SCHEMA_DIR", "LOCPATH")
    bad = [k for k in keys if "/snap/" in os.environ.get(k, "")]
    if not bad or os.environ.get("NETMON_TRAY_SANITIZED"):
        return
    env = dict(os.environ)
    for k in bad:
        env.pop(k, None)
    for k in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        orig = env.pop(f"{k}_VSCODE_SNAP_ORIG", None)
        if orig is not None:
            env[k] = orig
    env["NETMON_TRAY_SANITIZED"] = "1"
    os.execve(sys.executable, [sys.executable] + sys.argv, env)


if __name__ == "__main__":
    _sanitize_snap_env()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    gi.require_version("AppIndicator3", "0.1")
    from gi.repository import AppIndicator3 as AppIndicator

from gi.repository import GLib, Gtk  # noqa: E402

try:  # Ubuntu'da python3-gi-cairo paketi; yoksa sabit simgeye düşülür
    import cairo
except ImportError:
    cairo = None

APP_ID = "netmon-tray"
APP_NAME = "Ağ Monitörü"

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), APP_ID)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
RUNTIME_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/{APP_ID}-{os.getuid()}", APP_ID)
AUTOSTART_FILE = os.path.expanduser(f"~/.config/autostart/{APP_ID}.desktop")
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), APP_ID)


def _log_dir():
    """Kayıtlar uygulama klasöründeki kayit/ altında (git'e girmez, .gitignore); klasöre
    yazılamıyorsa ~/.local/state/netmon-tray."""
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kayit")
    try:
        os.makedirs(d, exist_ok=True)
        if os.access(d, os.W_OK):
            return d
    except OSError:
        pass
    return STATE_DIR


LOG_DIR = _log_dir()
OUTAGE_LOG = os.path.join(LOG_DIR, "kesintiler.log")   # kalıcı kesinti kaydı (sekmeyle ayrılmış)
STATUS_LOG = os.path.join(LOG_DIR, "durum.log")        # 15 dakikalık bağlantı / kanal özeti
SCAN_LOG = os.path.join(LOG_DIR, "taramalar.log")      # her taramada görülen tüm Wi-Fi ağları
LOG_MAX = 1024 * 1024 * 1024   # durum / tarama kaydı 1 GB'ı aşınca eski yarısı budanır (~40 + ~150 KB/gün)
OUTAGE_KEEP = 50          # bellekte tutulan kesinti sayısı (dosyada hepsi kalır)
OUTAGE_MENU = 10          # menüde gösterilen kesinti sayısı
STATUS_INTERVAL = 15 * 60      # durum kaydı ve Wi-Fi kanal taraması aralığı (saat başı, :15, :30, :45)
STRONG_NEIGHBOR = 40           # bu sinyal (%) ve üstündeki komşu ağ "güçlü" sayılır
SILENT_KIND = "sessiz kopma (internet kesilmedi)"  # Wi-Fi koptu ama bilgisayar hemen başka noktaya geçti
WIFI_CHECK_EVERY = 60          # sessiz kopmalar için sistem günlüğüne bakma aralığı (sn)
WIFI_CLUSTER_GAP = 30          # aralarında bundan az süre olan Wi-Fi olayları tek kopma sayılır (sn)
NOTIFY_GAP = 6 * 3600          # aynı kanal uyarısı en fazla 6 saatte bir

# İnternet hedefleri: ikisine birden ping atılır, en hızlı yanıt alınır. Biri ICMP'yi
# engellese bile "internet yok" yanlış alarmı verilmez.
INTERNET_TARGETS = ("1.1.1.1", "8.8.8.8")
DNS_TEST_NAME = "www.google.com"
DNS_EVERY_N_TICKS = 5            # DNS yanıt süresi her 5 ölçümde bir
DNS_BENCH_INTERVAL = 15 * 60     # DNS sağlayıcı karşılaştırması 15 dk'da bir

# (anahtar, menü adı, IPv4 sunucuları, IPv6 sunucuları)
DNS_PROVIDERS = [
    ("auto", "Otomatik (modem / DHCP)", [], []),
    ("cloudflare", "Cloudflare", ["1.1.1.1", "1.0.0.1"],
     ["2606:4700:4700::1111", "2606:4700:4700::1001"]),
    ("google", "Google", ["8.8.8.8", "8.8.4.4"],
     ["2001:4860:4860::8888", "2001:4860:4860::8844"]),
    ("quad9", "Quad9 (zararlı siteleri engeller)", ["9.9.9.9", "149.112.112.112"],
     ["2620:fe::fe", "2620:fe::9"]),
    ("adguard", "AdGuard (reklamları engeller)", ["94.140.14.14", "94.140.15.15"],
     ["2a10:50c0::ad1:ff", "2a10:50c0::ad2:ff"]),
]
PROVIDERS = {p[0]: p for p in DNS_PROVIDERS}

# Yerelde dinleyen proxy'ler (opera-vpn uygulaması)
PROXIES = [("Opera VPN", 18080), ("Tor", 9050)]

# (saniye, menüdeki ad, kısa ad)
HISTORY_OPTIONS = [
    (60, "1 dakika", "1 dk"),
    (300, "5 dakika", "5 dk"),
    (900, "15 dakika", "15 dk"),
    (1800, "30 dakika", "30 dk"),
    (3600, "1 saat", "1 sa"),
]
MAX_HISTORY = max(h[0] for h in HISTORY_OPTIONS)
GRAPH_COLUMNS = 16

# Gecikme eşikleri (ms): (iyi, orta). Modem için ethernet ile Wi-Fi ayrı.
INET_LIMITS = (50, 120)
GW_LIMITS = {"ethernet": (5, 20), "wifi": (30, 80), "virtual": (30, 80), None: (30, 80)}

GREEN, AMBER, RED = (0.36, 0.84, 0.45), (0.98, 0.75, 0.20), (0.95, 0.30, 0.25)

DEFAULTS = {"interval": 2, "history": 300, "notify": True, "dot": False}


# ───────────────────────────── yardımcılar ──────────────────────────────


def read_file(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def read_int(path):
    try:
        return int(read_file(path))
    except (TypeError, ValueError):
        return None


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


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w") as f:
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
        # titreşim: art arda gelen başarılı ölçümler arasındaki ortalama fark
        "jitter": (sum(abs(a - b) for a, b in zip(ok, ok[1:])) / (len(ok) - 1)) if len(ok) > 1 else 0.0,
    }


# ───────────────────────────── ölçüm ─────────────────────────────


class Pinger:
    """Yetkisiz ICMP echo (SOCK_DGRAM + IPPROTO_ICMP). Çekirdek kimlik ve sağlama
    toplamını kendisi doldurur; yanıtlar yalnızca bu sokete gelir."""

    def __init__(self):
        self.seq = 0
        self.error = None
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
            self.sock.setblocking(False)
        except OSError as e:
            self.sock = None
            self.error = str(e)

    def ping_many(self, hosts, timeout=1.0):
        res = {h: None for h in hosts}
        if not self.sock or not hosts:
            return res
        try:  # önceki turdan geç gelen yanıtları at
            while True:
                self.sock.recv(2048)
        except OSError:
            pass
        sent = {}
        for h in hosts:
            self.seq = (self.seq + 1) & 0xFFFF
            pkt = struct.pack("!BBHHH", 8, 0, 0, 0, self.seq) + b"netmon-tray"
            try:
                self.sock.sendto(pkt, (h, 0))
                sent[self.seq] = (h, time.monotonic())
            except OSError:
                pass  # ağ yoksa ENETUNREACH
        deadline = time.monotonic() + timeout
        while sent:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            r, _, _ = select.select([self.sock], [], [], rem)
            if not r:
                break
            try:
                data, addr = self.sock.recvfrom(2048)
            except OSError:
                continue
            if len(data) < 8 or data[0] != 0:  # 0 = echo reply
                continue
            seq = struct.unpack("!H", data[6:8])[0]
            item = sent.get(seq)
            if item and item[0] == addr[0]:
                del sent[seq]
                res[item[0]] = (time.monotonic() - item[1]) * 1000
        return res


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
        t0 = time.monotonic()
        s.sendto(q, (server, 53))
        while True:
            data, _ = s.recvfrom(4096)
            if len(data) >= 12 and struct.unpack("!H", data[:2])[0] == qid:
                rcode = data[3] & 0x0F
                return (time.monotonic() - t0) * 1000 if rcode in (0, 3) else None
    except OSError:
        return None
    finally:
        s.close()


def default_route():
    """(arayüz, ağ geçidi IP) — en düşük metrikli varsayılan rota."""
    best = None
    for line in (read_file("/proc/net/route", "") or "").splitlines()[1:]:
        p = line.split()
        if len(p) > 6 and p[1] == "00000000":
            metric = int(p[6])
            gw = socket.inet_ntoa(struct.pack("<L", int(p[2], 16)))
            if best is None or metric < best[2]:
                best = (p[0], None if gw == "0.0.0.0" else gw, metric)
    return (best[0], best[1]) if best else (None, None)


def iface_ip(iface):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", iface[:15].encode()))
        return socket.inet_ntoa(packed[20:24])
    except OSError:
        return None
    finally:
        s.close()


def iface_type(iface):
    if os.path.isdir(f"/sys/class/net/{iface}/wireless"):
        return "wifi"
    if os.path.exists(f"/sys/class/net/{iface}/device"):
        return "ethernet"
    return "virtual"


def ethernet_ifaces():
    out = []
    for name in sorted(os.listdir("/sys/class/net")):
        if name != "lo" and iface_type(name) == "ethernet":
            out.append(name)
    return out


def listening_ports():
    ports = set()
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in (read_file(f, "") or "").splitlines()[1:]:
            p = line.split()
            if len(p) > 3 and p[3] == "0A":  # LISTEN
                ports.add(int(p[1].rsplit(":", 1)[1], 16))
    return ports


def eth_info(iface):
    base = f"/sys/class/net/{iface}"
    st = f"{base}/statistics"
    speed = read_int(f"{base}/speed")
    return {
        "carrier": read_int(f"{base}/carrier") == 1,
        "speed": speed if speed and speed > 0 else None,
        "duplex": read_file(f"{base}/duplex"),
        "carrier_changes": read_int(f"{base}/carrier_changes"),
        "rx_errors": read_int(f"{st}/rx_errors") or 0,
        "tx_errors": read_int(f"{st}/tx_errors") or 0,
        "rx_crc_errors": read_int(f"{st}/rx_crc_errors") or 0,
        "rx_dropped": read_int(f"{st}/rx_dropped") or 0,
    }


def gateway_mac(ip):
    """Ağ geçidinin (modemin) MAC adresi, ARP tablosundan."""
    for line in (read_file("/proc/net/arp", "") or "").splitlines()[1:]:
        p = line.split()
        if len(p) >= 4 and p[0] == ip and p[3] != "00:00:00:00:00:00":
            return p[3].lower()
    return None


def _mac_bytes(mac):
    try:
        b = [int(x, 16) for x in mac.split(":")]
        return b if len(b) == 6 else None
    except (AttributeError, ValueError):
        return None


def device_key(mac):
    """Aynı cihazın MAC'lerini eşler: bir modem/genişletici her bant ve gizli mesh ağı için
    yalnızca son baytı (ve ilk bayttaki "yerel yönetilen" bitlerini) farklı MAC kullanır.
    Örn. modem c0:2e:5f:fd:15:38 (LAN) / :39 (2.4 GHz) / :3a (5 GHz)."""
    b = _mac_bytes(mac)
    return (b[0] & 0xF1, *b[1:5]) if b else None


def band_name(freq):
    if not freq:
        return ""
    return "2.4 GHz" if freq < 3000 else "5 GHz" if freq < 5925 else "6 GHz"


def freq_channel(freq):
    if not freq:
        return None
    freq = int(freq)
    if freq == 2484:
        return 14
    if 2400 < freq < 2500:
        return (freq - 2407) // 5
    if 5000 < freq < 5925:
        return (freq - 5000) // 5
    if freq >= 5925:
        return (freq - 5950) // 5
    return None


def channel_overlap(band, mine, other):
    """İki kanal birbirine parazit yapar mı?
    2.4 GHz: 20 MHz yayın 4 kanal genişliğinde; 1-5-9-13 birbirine karışmaz, aradakiler karışır.
    5/6 GHz: modem ve genişletici 80 MHz kullanıyor; aynı 80 MHz blokta (36-48, 52-64, …) olanlar."""
    if mine is None or other is None:
        return False
    if band == "2.4 GHz":
        return abs(mine - other) <= 3
    return (mine - 36) // 16 == (other - 36) // 16 if band == "5 GHz" else (mine - 1) // 16 == (other - 1) // 16


def same_device(a, b):
    """Gevşek cihaz eşleşmesi: device_key aynı ya da 2-3. ve 5. baytlar aynı (modemin gizli mesh
    ağı c2:2e:5f:9d:15:39 gibi 4. baytı da değiştiren MAC'ler için)."""
    x, y = _mac_bytes(a), _mac_bytes(b)
    if not x or not y:
        return False
    return device_key(a) == device_key(b) or (x[1:3] == y[1:3] and x[4] == y[4])


def wifi_survey(rows, own_macs, ssid, bssid, freq):
    """Tarama satırlarından (bssid, ssid, kanal, frekans, sinyal) bağlı olunan kanalın durumu.
    own_macs: kendi cihazlarımızın (modem, genişletici) bilinen MAC'leri."""
    band, mine = band_name(freq), freq_channel(freq)

    def is_own(r):
        return (ssid and r[1] == ssid) or any(same_device(r[0], m) for m in own_macs)

    same_band = [r for r in rows if band_name(r[3]) == band]
    neighbors = sorted((r for r in same_band if not is_own(r) and channel_overlap(band, mine, r[2])),
                       key=lambda r: -(r[4] or 0))
    strong = [r for r in neighbors if (r[4] or 0) >= STRONG_NEIGHBOR]
    level = "kalabalık" if len(strong) >= 3 else "orta" if strong else "sakin"
    # aynı adı yayınlayan kendi erişim noktalarımızın bu banttaki kanalları
    own = {}
    for r in same_band:
        if ssid and r[1] == ssid and r[2]:
            own[r[0]] = r[2]
    clash = None
    if band == "2.4 GHz":
        chans = sorted(set(own.values()))
        if len(chans) > 1 and chans[-1] - chans[0] <= 3:
            clash = chans   # kendi cihazlarımız yan yana kanallarda: birbirine parazit yapıyor
    best = None
    if band == "2.4 GHz":
        others = [r for r in same_band if not is_own(r) and r[2]]
        weight = {0: 1.0, 1: 0.7, 2: 0.4, 3: 0.15}

        def score(ch):
            return sum((r[4] or 0) * weight.get(abs(ch - r[2]), 0) for r in others)
        best = min(range(1, 12), key=lambda ch: (score(ch), ch not in (1, 6, 11), ch))
    return {"t": time.time(), "band": band, "chan": mine, "bssid": bssid, "neighbors": neighbors,
            "strong": strong, "level": level, "own": own, "clash": clash, "best": best,
            "rows": rows}


# 802.11 bağlantı kesme neden kodları (sık görülenler)
WIFI_REASONS = {
    1: "neden belirtilmedi",
    2: "kimlik doğrulama geçersiz",
    3: "cihaz kapandı ya da yeniden başladı",
    4: "uzun süre işlem olmadı",
    5: "cihaz aşırı yüklü",
    6: "protokol hatası", 7: "protokol hatası",
    8: "cihazdan ayrılındı",
    12: "başka erişim noktasına yönlendirildi",
    14: "şifreleme hatası",
    15: "Wi-Fi şifresi el sıkışması zaman aşımı",
    16: "Wi-Fi şifresi el sıkışması zaman aşımı",
    23: "kimlik doğrulama başarısız",
    34: "çok fazla paket kaybı (zayıf sinyal ya da parazit)",
}

_RE_DISC = re.compile(r"CTRL-EVENT-DISCONNECTED bssid=(\S+) reason=(\d+)(.*locally_generated=1)?")
_RE_CONN = re.compile(r"CTRL-EVENT-CONNECTED - Connection to (\S+) completed")
_RE_ASSOC = re.compile(r"Trying to associate with (\S+) \(SSID='.*' freq=(\d+) MHz\)")
_RE_LOST = re.compile(r"Connection to AP (\S+) lost")
_journal_ok = None


def journal_readable():
    """Sistem günlüğü okunabiliyor mu (kullanıcı adm / systemd-journal grubunda mı)."""
    global _journal_ok
    if _journal_ok is None:
        try:
            r = subprocess.run(["journalctl", "-q", "--no-pager", "-n", "1", "-t", "kernel", "-o", "cat"],
                               capture_output=True, text=True, timeout=10)
            _journal_ok = r.returncode == 0 and bool(r.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            _journal_ok = False
    return _journal_ok


def wifi_events(iface, since, until, limit=3000):
    """Günlükten Wi-Fi olayları: (zaman, tür, bssid, neden, yerel) listesi ve bssid -> frekans.
    Günlük okunamıyorsa None."""
    if not iface or not journal_readable():
        return None
    base = ["journalctl", "-q", "--no-pager", "-o", "json", "--output-fields=MESSAGE,SYSLOG_IDENTIFIER",
            "-t", "wpa_supplicant", "-t", "kernel"]

    def read(args):
        try:
            r = subprocess.run(base + args, capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return None
        out = []
        for line in r.stdout.splitlines():
            try:
                j = json.loads(line)
                out.append((int(j["__REALTIME_TIMESTAMP"]) / 1e6, j))
            except (ValueError, KeyError, TypeError):
                continue
        return out

    # Önce günlüğün sonundan oku: --since/--until zamana göre ikili arama yapar ve açılışta saat
    # geri alındıysa (örn. Windows'la çift açılışta donanım saati yerel saatte) o açılışın olaylarını
    # kaçırır. Son kayıtlar pencereyi kapsamıyorsa zamana göre aramayla tamamla.
    entries = read(["-n", str(limit)])
    if entries is None:
        return None
    if len(entries) >= limit and min(t for t, _ in entries) > since:
        more = read(["--since", f"@{int(since)}", "--until", f"@{int(until) + 1}"]) or []
        seen = {j.get("__CURSOR") for _, j in entries}
        entries = sorted(entries + [e for e in more if e[1].get("__CURSOR") not in seen], key=lambda e: e[0])
    events, freqs = [], {}
    prefix = f"{iface}: "
    for t, j in entries:
        if not since <= t <= until + 1:
            continue
        msg = j.get("MESSAGE")
        if not isinstance(msg, str) or not msg.startswith(prefix):
            continue
        ident = j.get("SYSLOG_IDENTIFIER")
        if ident == "wpa_supplicant":
            if m := _RE_DISC.search(msg):
                events.append((t, "disc", m[1].lower(), int(m[2]), bool(m[3])))
            elif m := _RE_CONN.search(msg):
                events.append((t, "conn", m[1].lower(), None, False))
            elif m := _RE_ASSOC.search(msg):
                freqs[m[1].lower()] = int(m[2])
            elif "CTRL-EVENT-BEACON-LOSS" in msg:
                events.append((t, "beacon", None, None, False))
        elif ident == "kernel" and (m := _RE_LOST.search(msg)):
            events.append((t, "lost", m[1].lower(), None, False))
    events.sort(key=lambda e: e[0])
    return events, freqs


def describe_wifi(events, freqs, start, role_of):
    """Wi-Fi olaylarını okunur adımlara çevir. (adımlar, ilk kopma zamanı)"""
    steps, first_disc, signal_lost_t = [], None, None

    def where_of(bssid):
        return f"{role_of(bssid)} {band_name(freqs.get(bssid))}".strip()

    for i, (t, kind, bssid, reason, local) in enumerate(events):
        if kind in ("beacon", "lost"):
            if bssid is None:   # beacon kaybında BSSID yazmaz; hemen ardından gelen kopmadan al
                bssid = next((e[2] for e in events[i + 1:] if e[1] == "disc" and e[0] - t < 15), None)
            text = f"{where_of(bssid)} sinyali kayboldu" if bssid else "sinyal kayboldu"
            if (signal_lost_t is not None and t - signal_lost_t <= 5 and steps
                    and steps[-1].endswith("kayboldu")):
                if bssid:
                    steps[-1] = text   # aynı olay: ayrıntılı olanı tut
            else:
                steps.append(text)
            signal_lost_t = t
            continue
        where = where_of(bssid)
        if kind == "disc":
            if first_disc is None:
                first_disc = t
            if local:
                if signal_lost_t is not None and t - signal_lost_t < 15:
                    continue  # "sinyal kayboldu" zaten yazıldı
                steps.append(f"bilgisayar {where} bağlantısını kesti")
            else:
                steps.append(f"{where} bağlantıyı kesti ({WIFI_REASONS.get(reason, f'neden {reason}')})")
        elif kind == "conn":
            steps.append(f"bağlandı: {where}")
    return steps, first_disc


def wifi_clusters(events, gap=WIFI_CLUSTER_GAP):
    """Wi-Fi olaylarını aralarında `gap` saniyeden az olan gruplara böl."""
    out = []
    for e in events:
        if out and e[0] - out[-1][-1][0] < gap:
            out[-1].append(e)
        else:
            out.append([e])
    return out


def is_drop(cluster):
    """Grupta istemeden olan bir kopma var mı: sinyal kaybı ya da erişim noktasının attığı kopma.
    (Bilgisayarın kendi kestiği bağlantılar, örn. uyku / kapanma, sayılmaz.)"""
    return any(k in ("lost", "beacon") or (k == "disc" and not loc) for _, k, _, _, loc in cluster)


def wrap_steps(steps, width=95):
    """Adımları ' → ' ile birleştirip menü için satırlara böl."""
    lines, cur = [], ""
    for st in steps:
        add = st if not cur else " → " + st
        if cur and len(cur) + len(add) > width:
            lines.append(cur)
            cur = "→ " + st
        else:
            cur += add
    if cur:
        lines.append(cur)
    return lines


def load_outages():
    """Kalıcı kayıttan son kesintiler (en yenisi başta)."""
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
        out.append({"start": start, "dur": dur, "kind": p[2],
                    "context": p[3] if len(p) > 3 else "",
                    "steps": [x for x in p[4].split(" → ") if x] if len(p) > 4 and p[4] else [],
                    "hint": p[5] if len(p) > 5 else ""})
    out.reverse()
    return out


def migrate_old_log():
    """Eski konumdaki (~/.local/state/netmon-tray) kesinti kaydını kayit/ klasörüne taşı."""
    old = os.path.join(STATE_DIR, "kesintiler.log")
    if old != OUTAGE_LOG and os.path.exists(old) and not os.path.exists(OUTAGE_LOG):
        try:
            shutil.move(old, OUTAGE_LOG)
        except OSError as e:
            print(f"Eski kesinti kaydı taşınamadı: {e}", file=sys.stderr)


def append_tsv(path, header, rows):
    """Sekmeyle ayrılmış kayda satır(lar) ekle; dosya LOG_MAX'ı aştıysa eski yarısını at."""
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
                f.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in fields) + "\n")
    except OSError as e:
        print(f"Kayıt yazılamadı ({path}): {e}", file=sys.stderr)


def append_status(fields):
    append_tsv(STATUS_LOG,
               "# Ağ Monitörü durum kaydı (15 dakikada bir) — sekmeyle ayrılmış sütunlar:\n"
               "# zaman\tbağlantı\tinternet (ort / en kötü / kayıp / titreşim)\tmodem (ort / kayıp)"
               "\tkesinti\tkanal durumu\tkendi cihazlar\tçakışan komşular\n", [fields])


def append_scan(rows):
    """Bir Wi-Fi taramasında görülen bütün ağlar (iki bant, tüm kanallar), ağ başına bir satır.
    rows: (zaman, bant, kanal, sinyal, kim, ssid, bssid)"""
    append_tsv(SCAN_LOG,
               "# Ağ Monitörü Wi-Fi taramaları (15 dakikada bir; görülen her ağ bir satır) — sekmeyle ayrılmış:\n"
               "# zaman\tbant\tkanal\tsinyal %\tkim (modem / genişletici / komşu)\tağ adı\tBSSID\n", rows)


def append_outage_header():
    os.makedirs(LOG_DIR, exist_ok=True)
    if not os.path.exists(OUTAGE_LOG):
        with open(OUTAGE_LOG, "w", encoding="utf-8") as f:
            f.write("# Ağ Monitörü kesinti kaydı — sekmeyle ayrılmış sütunlar:\n"
                    "# başlangıç\tsüre (sn)\ttür\tbağlantı\tolaylar\tyorum\n")


def append_outage(rec):
    try:
        append_outage_header()
        with open(OUTAGE_LOG, "a", encoding="utf-8") as f:
            clean = lambda x: str(x).replace("\t", " ").replace("\n", " ")  # noqa: E731
            f.write("\t".join(clean(x) for x in (
                datetime.fromtimestamp(rec["start"]).strftime("%Y-%m-%d %H:%M:%S"),
                f"{rec['dur']:.0f}", rec["kind"], rec.get("context", ""),
                " → ".join(rec.get("steps", [])), rec.get("hint", ""))) + "\n")
    except OSError as e:
        print(f"Kesinti kaydı yazılamadı: {e}", file=sys.stderr)


class NetworkManagerInfo:
    """nmcli ile etkin bağlantı, DNS sunucuları ve Wi-Fi bilgisi (10 sn önbellekli)."""

    def __init__(self):
        self.nmcli = shutil.which("nmcli")
        self.cache = (None, 0.0, {})

    def _run(self, *args, timeout=5):
        try:
            r = subprocess.run([self.nmcli, *args], capture_output=True, text=True, timeout=timeout)
            return r.stdout if r.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    @staticmethod
    def _split_t(line):
        """nmcli -t satırını kaçışlı ':' karakterlerine dikkat ederek böl."""
        parts, cur, esc = [], "", False
        for ch in line:
            if esc:
                cur += ch
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == ":":
                parts.append(cur)
                cur = ""
            else:
                cur += ch
        parts.append(cur)
        return parts

    def get(self, iface, force=False):
        now = time.monotonic()
        c_iface, c_t, c_info = self.cache
        if not force and c_iface == iface and now - c_t < 10:
            return c_info
        info = {}
        if self.nmcli and iface:
            dns4, dns6 = [], []
            for line in self._run("-t", "-f", "GENERAL.CONNECTION,IP4.DNS,IP6.DNS", "dev", "show", iface).splitlines():
                key, _, val = line.partition(":")
                val = val.replace("\\:", ":").replace("\\\\", "\\")
                if key.startswith("IP4.DNS") and val:
                    dns4.append(val)
                elif key.startswith("IP6.DNS") and val:
                    dns6.append(val)
                elif key == "GENERAL.CONNECTION":
                    info["connection"] = val
            info["dns4"], info["dns6"] = dns4, dns6
            for line in self._run("-t", "-f", "UUID,DEVICE", "con", "show", "--active").splitlines():
                f = self._split_t(line)
                if len(f) >= 2 and f[1] == iface:
                    info["uuid"] = f[0]
                    break
            if info.get("uuid"):
                for line in self._run("-t", "-f", "ipv4.ignore-auto-dns,ipv4.dns,ipv6.method,"
                                      "connection.dns-over-tls", "con", "show", info["uuid"]).splitlines():
                    key, _, val = line.partition(":")
                    if key == "ipv4.ignore-auto-dns":
                        info["ignore_auto"] = val.strip() == "yes"
                    elif key == "ipv4.dns":
                        info["manual_dns4"] = [x for x in val.replace(" ", ",").split(",") if x]
                    elif key == "ipv6.method":
                        info["ipv6_method"] = val.strip()
                    elif key == "connection.dns-over-tls":
                        # -1 varsayılan, 0 kapalı, 1 fırsatçı, 2 zorunlu (sürüme göre sayı ya da ad)
                        info["dot"] = val.strip().split()[0] in ("2", "yes")
            if iface_type(iface) == "wifi":
                def num(x):
                    try:
                        return float(x.split()[0])
                    except (IndexError, ValueError):
                        return None
                rows = [self._split_t(line) for line in self._run(
                    "-t", "-f", "IN-USE,BSSID,SSID,FREQ,RATE,SIGNAL", "dev", "wifi", "list",
                    "ifname", iface, "--rescan", "no").splitlines()]
                rows = [f for f in rows if len(f) >= 6]
                for f in rows:
                    if f[0] == "*":
                        info.update(bssid=f[1].lower(), ssid=f[2], freq=num(f[3]), rate=num(f[4]),
                                    signal=num(f[5]))
                        break
                # aynı adı yayınlayan tüm erişim noktaları (modem, genişletici / mesh)
                if info.get("ssid"):
                    info["aps"] = [(f[1].lower(), num(f[3]), num(f[5])) for f in rows if f[2] == info["ssid"]]
        self.cache = (iface, now, info)
        return info

    def scan(self, iface):
        """Taze Wi-Fi taraması (birkaç saniye sürer; arka planda çağır).
        [(bssid, ssid, kanal, frekans, sinyal)]"""
        def num(x):
            try:
                return int(x.split()[0])
            except (IndexError, ValueError):
                return None
        # "--rescan yes" bazen tarama bitmeden döner (liste yarım): birkaç saniye sonra yeniden oku
        # ve birleştir (aynı BSSID'de en güçlü sinyal kalır)
        found = {}
        for rescan in ("yes", "no"):
            if rescan == "no":
                time.sleep(5)
            for line in self._run("-t", "-f", "BSSID,SSID,CHAN,FREQ,SIGNAL", "dev", "wifi", "list",
                                  "ifname", iface, "--rescan", rescan, timeout=40).splitlines():
                f = self._split_t(line)
                if len(f) >= 5 and f[0]:
                    r = (f[0].lower(), f[1], num(f[2]), num(f[3]), num(f[4]))
                    if r[0] not in found or (r[4] or 0) > (found[r[0]][4] or 0):
                        found[r[0]] = r
        return list(found.values())

    def current_provider(self, info):
        if not info.get("uuid"):
            return None
        if not info.get("ignore_auto"):
            return "auto"
        manual = info.get("manual_dns4") or []
        for key, _, v4, _ in DNS_PROVIDERS:
            if v4 and manual and manual[0] == v4[0]:
                return key
        return "custom"


# ───────────────────────────── geçmiş ─────────────────────────────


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
        """Her sütun: (ortalama gecikme ya da None, o aralıkta kayıp var mı). Verisi olmayan
        baştaki sütunlar None; grafik sağdan sola dolar."""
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


# ─────────────────────────────── arayüz ────────────────────────────────


class Lines:
    """Menüde sabit sayıda satır; kullanılmayanlar gizlenir."""

    def __init__(self, menu, count, indent=True):
        self.indent = indent
        self.items = []
        for _ in range(count):
            it = Gtk.MenuItem(label="")
            it.set_no_show_all(True)
            menu.append(it)
            self.items.append(it)

    def set(self, lines):
        for i, it in enumerate(self.items):
            if i < len(lines):
                it.set_label(("     " if self.indent else "") + lines[i])
                it.show()
            else:
                it.hide()


class TrayApp:
    def __init__(self):
        self.cfg = load_config()
        os.makedirs(RUNTIME_DIR, exist_ok=True)
        migrate_old_log()
        self._cleanup_icons()

        self.pinger = Pinger()
        self.nm = NetworkManagerInfo()
        self.s_inet, self.s_gw, self.s_dns = Series(), Series(), Series()
        self.tick = 0
        self.last = None
        self.dns_last = None             # (sunucu, ms ya da None)
        self.dns_bench = {}              # sağlayıcı anahtarı -> ms ya da None
        self.dns_bench_t = 0.0
        self.dns_busy = False
        self.dns_job = False             # DNS değişikliği uygulanıyor
        self.carrier_base = {}           # arayüz -> uygulama açıldığındaki carrier_changes
        self.inet_fail_run = 0
        self.outage = None               # sürmekte olan kesinti (bkz. _track_outage)
        # geçmiş kesintiler, en yenisi başta; kalıcı kayıttan (OUTAGE_LOG) yüklenir
        self.outages = deque(load_outages(), maxlen=OUTAGE_KEEP)
        self.armed = False               # ilk başarılı ölçümden (ve uykudan uyanınca) önce kesinti sayma
        self.last_ok = None              # son başarılı ölçüm (kesinti anındaki bağlantı bilgisi için)
        self.ok_carrier = {}             # son başarılı ölçümdeki ethernet carrier_changes
        self.prev_clock = None           # (wall, monotonic): uykudan uyanmayı fark etmek için
        self.gw_mac = self.cfg.get("modem_mac")  # modemin MAC adresi (internet çalışırkenki ağ geçidi)
        # aynı Wi-Fi adını yayınlayan erişim noktaları: bssid -> frekans. Ayarlarda saklanır, çünkü
        # NetworkManager'ın tarama önbelleği bir süre sonra yalnızca bağlı olunanı tutar.
        self.known_aps = dict(self.cfg.get("known_aps") or {})
        self.survey = None               # son Wi-Fi kanal taraması (wifi_survey)
        self.survey_busy = False
        self.survey_t = -STATUS_INTERVAL  # monotonic: son tarama başlangıcı
        self.status_slot = int(time.time() // STATUS_INTERVAL)  # ilk durum satırı bir sonraki çeyrekte
        self.period_outages = 0          # bu 15 dakikada başlayan kesinti sayısı
        self.period_silent = 0           # bu 15 dakikada kaydedilen sessiz kopma sayısı
        # Sessiz kopmalar için günlük bu andan itibaren okunur: son kayıttan sonrası (uygulama
        # kapalıyken olanlar da yakalansın), en fazla 2 gün geriye.
        last_end = max((o["start"] + o["dur"] for o in self.outages), default=0)
        self.wifi_check_t = max(time.time() - 2 * 86400, last_end + 1)
        self.wifi_check_busy = False
        self.notified = {}               # uyarı türü -> son bildirim zamanı
        self.icon_seq = 0
        self.icon_files = []
        self._syncing = False

        self.menu = self._build_menu()
        self.ind = AppIndicator.Indicator.new(APP_ID, self._render_icon([]),
                                              AppIndicator.IndicatorCategory.SYSTEM_SERVICES)
        self.ind.set_title(APP_NAME)
        self.ind.set_menu(self.menu)
        self.ind.set_label("Ping …", "")
        self.ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)

        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        threading.Thread(target=self._worker, daemon=True).start()
        GLib.timeout_add_seconds(5, lambda: (self._start_dns_bench(), False)[1])

    # ── menü ──
    def _build_menu(self):
        m = Gtk.Menu()

        def item(text="", cb=None):
            it = Gtk.MenuItem(label=text)
            if cb:
                it.connect("activate", cb)
            m.append(it)
            return it

        def sep():
            m.append(Gtk.SeparatorMenuItem())

        self.ln_status = Lines(m, 3, indent=False)
        sep()
        self.mi_inet = item()
        self.ln_inet = Lines(m, 2)
        self.mi_gw = item()
        self.mi_dns = item()
        sep()
        self.mi_link = item()
        self.ln_link = Lines(m, 8)
        sep()
        self.mi_proxy = item()
        sep()
        self.mi_outages = Gtk.MenuItem(label="Kesintiler")
        sub = Gtk.Menu()
        self.ln_outages = Lines(sub, OUTAGE_MENU * 5 + 1, indent=False)
        sub.append(Gtk.SeparatorMenuItem())
        open_log = Gtk.MenuItem(label="Kayıt dosyasını aç (tüm kesintiler)")
        open_log.connect("activate", self._on_open_log)
        sub.append(open_log)
        open_dir = Gtk.MenuItem(label="Kayıt klasörünü aç (kesintiler + 15 dakikalık durum)")
        open_dir.connect("activate", lambda *_: subprocess.Popen(["xdg-open", LOG_DIR], start_new_session=True))
        sub.append(open_dir)
        self.mi_outages.set_submenu(sub)
        m.append(self.mi_outages)
        sep()

        # DNS sunucusu seçimi
        self.mi_dns_choice = Gtk.MenuItem(label="DNS sunucusu")
        sub = Gtk.Menu()
        self.dns_radios = {}
        group = None
        for key, name, _, _ in DNS_PROVIDERS + [("custom", "Elle ayarlanmış (bu menü dışında)", [], [])]:
            r = Gtk.RadioMenuItem.new_with_label_from_widget(group, name)
            group = r
            r.connect("toggled", self._on_dns_choice, key)
            if key == "custom":
                r.set_sensitive(False)
                r.set_no_show_all(True)
            sub.append(r)
            self.dns_radios[key] = r
        sub.append(Gtk.SeparatorMenuItem())
        self.mi_dot = Gtk.CheckMenuItem(label="Şifreli DNS (DNS-over-TLS)")
        self.mi_dot.set_active(bool(self.cfg.get("dot")))
        self.mi_dot.connect("toggled", self._on_dot)
        sub.append(self.mi_dot)
        sub.append(Gtk.SeparatorMenuItem())
        bench = Gtk.MenuItem(label="DNS hızlarını şimdi ölç")
        bench.connect("activate", lambda *_: self._start_dns_bench())
        sub.append(bench)
        self.mi_dns_choice.set_submenu(sub)
        m.append(self.mi_dns_choice)

        self.mi_history = Gtk.MenuItem(label="")
        sub = Gtk.Menu()
        group = None
        for sec, name, _ in HISTORY_OPTIONS:
            r = Gtk.RadioMenuItem.new_with_label_from_widget(group, name)
            group = r
            r.set_active(self.cfg["history"] == sec)
            r.connect("toggled", self._on_history, sec)
            sub.append(r)
        self.mi_history.set_submenu(sub)
        m.append(self.mi_history)

        int_item = Gtk.MenuItem(label="Ölçüm aralığı")
        sub = Gtk.Menu()
        group = None
        for sec in (1, 2, 5, 10):
            r = Gtk.RadioMenuItem.new_with_label_from_widget(group, f"{sec} saniye")
            group = r
            r.set_active(self.cfg["interval"] == sec)
            r.connect("toggled", self._on_interval, sec)
            sub.append(r)
        int_item.set_submenu(sub)
        m.append(int_item)

        notify = Gtk.CheckMenuItem(label="Kesinti bildirimleri")
        notify.set_active(self.cfg["notify"])
        notify.connect("toggled", self._on_notify)
        m.append(notify)

        autostart = Gtk.CheckMenuItem(label="Oturum açılışında başlat")
        autostart.set_active(os.path.exists(AUTOSTART_FILE))
        autostart.connect("toggled", self._on_autostart)
        m.append(autostart)

        sep()
        if shutil.which("gnome-control-center"):
            item("Ağ ayarlarını aç", lambda *_: subprocess.Popen(
                ["gnome-control-center", "network"], start_new_session=True))
        item("Çıkış", lambda *_: self.quit())

        self._update_setting_labels()
        m.show_all()
        return m

    def _hist_short(self):
        return next((s for sec, _, s in HISTORY_OPTIONS if sec == self.cfg["history"]),
                    f"{self.cfg['history']} sn")

    def _update_setting_labels(self):
        name = next((n for sec, n, _ in HISTORY_OPTIONS if sec == self.cfg["history"]), "")
        self.mi_history.set_label(f"Grafik süresi: {name}")

    # ── menü olayları ──
    def _on_history(self, item, sec):
        if item.get_active():
            self.cfg["history"] = sec
            save_config(self.cfg)
            self._update_setting_labels()
            if self.last:
                self._refresh(self.last)

    def _on_interval(self, item, sec):
        if item.get_active():
            self.cfg["interval"] = sec
            save_config(self.cfg)
            self.wake_event.set()

    def _on_open_log(self, *_):
        if not os.path.exists(OUTAGE_LOG):
            append_outage_header()
        subprocess.Popen(["xdg-open", OUTAGE_LOG], start_new_session=True)

    def _on_notify(self, item):
        self.cfg["notify"] = item.get_active()
        save_config(self.cfg)

    def _on_autostart(self, item):
        try:
            if item.get_active():
                os.makedirs(os.path.dirname(AUTOSTART_FILE), exist_ok=True)
                with open(AUTOSTART_FILE, "w") as f:
                    f.write(
                        "[Desktop Entry]\n"
                        "Type=Application\n"
                        f"Name={APP_NAME}\n"
                        "Comment=Panelde ağ gecikmesi, paket kaybı ve DNS\n"
                        f"Exec={sys.executable} {os.path.abspath(__file__)}\n"
                        "Icon=network-workgroup\n"
                        "X-GNOME-Autostart-enabled=true\n"
                        "X-GNOME-Autostart-Delay=5\n"
                    )
            elif os.path.exists(AUTOSTART_FILE):
                os.remove(AUTOSTART_FILE)
        except OSError as e:
            self._notify("Otomatik başlatma ayarlanamadı", str(e))

    def _on_dns_choice(self, item, key):
        if self._syncing or not item.get_active() or key == "custom":
            return
        nm = self.last["nm"] if self.last else {}
        if self.nm.current_provider(nm) == key:
            return
        if key == "auto" and self.cfg.get("dot"):
            # ev modemi şifreli DNS desteklemez; tercih de kapansın ki sonra sessizce açılmasın
            self.cfg["dot"] = False
            save_config(self.cfg)
        self._set_dns(key)

    def _on_dot(self, item):
        if self._syncing:
            return
        want = item.get_active()
        self.cfg["dot"] = want
        save_config(self.cfg)
        nm = self.last["nm"] if self.last else {}
        cur = self.nm.current_provider(nm)
        if cur == "custom":
            self._notify("Şifreli DNS", "DNS elle ayarlanmış; önce menüden bir sağlayıcı seçin.")
            self._sync_dns_radios(nm)
            return
        if want and cur in ("auto", None):
            # Ev modemi şifreli DNS desteklemez: Cloudflare'e geç
            self._set_dns("cloudflare")
        elif cur:
            self._set_dns(cur)

    # ── DNS değiştirme ──
    def _set_dns(self, key):
        nm = self.last["nm"] if self.last else {}
        iface = self.last["iface"] if self.last else None
        uuid = nm.get("uuid")
        if not self.nm.nmcli or not uuid or not iface:
            self._notify("DNS değiştirilemedi", "Etkin bir NetworkManager bağlantısı bulunamadı.")
            self._sync_dns_radios(nm)
            return
        _, name, v4, v6 = PROVIDERS[key]
        dot = bool(self.cfg.get("dot")) and key != "auto"
        self.dns_job = True

        def job():
            args = ["con", "mod", uuid, "connection.dns-over-tls", "yes" if dot else "-1"]
            if key == "auto":
                args += ["ipv4.ignore-auto-dns", "no", "ipv4.dns", ""]
            else:
                args += ["ipv4.ignore-auto-dns", "yes", "ipv4.dns", ",".join(v4)]
            if nm.get("ipv6_method") in ("auto", "dhcp", "manual"):
                if key == "auto":
                    args += ["ipv6.ignore-auto-dns", "no", "ipv6.dns", ""]
                else:
                    args += ["ipv6.ignore-auto-dns", "yes", "ipv6.dns", ",".join(v6)]
            ok, msg = self._nmcli(args, timeout=90)  # polkit şifre sorabilir
            if ok:
                # Bağlantıyı koparmadan uygula; olmazsa bağlantıyı yeniden kur
                ok2, _ = self._nmcli(["dev", "reapply", iface], timeout=30)
                if not ok2:
                    ok, msg = self._nmcli(["con", "up", uuid], timeout=60)
            fallback = False
            if ok and dot and not self._resolve_works():
                # 853 portu engelliyse zorunlu şifreli DNS'te hiçbir ad çözülmez: şifresize dön
                self._nmcli(["con", "mod", uuid, "connection.dns-over-tls", "-1"], timeout=30)
                self._nmcli(["dev", "reapply", iface], timeout=30)
                fallback = True
            GLib.idle_add(self._dns_done, ok, name + (" (şifreli)" if dot and not fallback else ""),
                          msg, fallback)

        threading.Thread(target=job, daemon=True).start()

    def _nmcli(self, args, timeout):
        try:
            r = subprocess.run([self.nm.nmcli, *args], capture_output=True, text=True, timeout=timeout)
            return r.returncode == 0, (r.stderr or r.stdout).strip()
        except (OSError, subprocess.SubprocessError) as e:
            return False, str(e)

    @staticmethod
    def _resolve_works():
        """Sistem çözümleyicisi (önbelleksiz) gerçekten yanıt veriyor mu?"""
        time.sleep(1)
        for _ in range(3):
            try:
                r = subprocess.run(["resolvectl", "query", "--cache=no", "example.com"],
                                   capture_output=True, text=True, timeout=10)
                if r.returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                return True  # resolvectl yoksa doğrulama yapılamaz; değişikliği bozma
            time.sleep(1)
        return False

    def _dns_done(self, ok, name, msg, fallback=False):
        self.dns_job = False
        if ok and fallback:
            self._notify("Şifreli DNS bu ağda çalışmadı",
                         f"{name} şifresiz kullanılıyor (853 portu engelli olabilir).")
        elif ok:
            self._notify("DNS değiştirildi", f"Yeni DNS: {name}")
        else:
            self._notify("DNS değiştirilemedi", msg or "nmcli hata verdi")
        self.nm.cache = (None, 0.0, {})  # sonraki ölçümde taze bilgi
        self.wake_event.set()
        return False

    def _sync_dns_radios(self, nm):
        if self.dns_job:  # değişiklik sürerken eski durumu geri yansıtma
            return
        cur = self.nm.current_provider(nm)
        self._syncing = True
        try:
            self.dns_radios["custom"].set_visible(cur == "custom")
            if cur in self.dns_radios and not self.dns_radios[cur].get_active():
                self.dns_radios[cur].set_active(True)
            # onay kutusu gerçek durumu gösterir (başka yerden değiştirilmiş olabilir)
            if cur is not None and self.mi_dot.get_active() != bool(nm.get("dot")):
                self.mi_dot.set_active(bool(nm.get("dot")))
        finally:
            self._syncing = False
        self.mi_dns_choice.set_sensitive(cur is not None)
        label = "DNS sunucusu"
        if cur and cur != "custom":
            label += ": " + PROVIDERS[cur][1].split(" (")[0]
        if nm.get("dot"):
            label += " (şifreli)"
        self.mi_dns_choice.set_label(label)

    # ── DNS karşılaştırma ──
    def _start_dns_bench(self):
        if self.dns_busy:
            return
        self.dns_busy = True
        auto_servers = list((self.last or {}).get("nm", {}).get("dns4") or [])

        def job():
            res = {}
            for key, _, v4, _ in DNS_PROVIDERS:
                servers = v4 or auto_servers
                if key == "auto" and (self.last or {}).get("nm", {}).get("ignore_auto"):
                    servers = []  # otomatik DNS şu an kapalı; modemin DNS'i bilinmiyor
                if not servers:
                    continue
                times = sorted(t for t in (dns_query_ms(servers[0]) for _ in range(3)) if t is not None)
                res[key] = times[len(times) // 2] if times else None
            GLib.idle_add(self._bench_done, res)

        threading.Thread(target=job, daemon=True).start()

    def _bench_done(self, res):
        self.dns_bench = res
        self.dns_bench_t = time.monotonic()
        self.dns_busy = False
        self._update_dns_labels()
        return False

    def _update_dns_labels(self):
        nm = (self.last or {}).get("nm", {})
        valid = {k: v for k, v in self.dns_bench.items() if v is not None}
        best = min(valid, key=valid.get) if valid else None
        for key, name, v4, _ in DNS_PROVIDERS:
            servers = v4 or (nm.get("dns4") if not nm.get("ignore_auto") else [])
            label = name + (f" — {servers[0]}" if servers else "")
            if key in self.dns_bench:
                ms = self.dns_bench[key]
                label += f" · {fmt_ms(ms)}" if ms is not None else " · yanıt yok"
                if key == best:
                    label += "  ★ en hızlı"
            self.dns_radios[key].set_label(label)

    # ── ölçüm döngüsü (arka plan) ──
    def _worker(self):
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            try:
                snap = self._measure()
                GLib.idle_add(self._apply, snap)
            except Exception:
                traceback.print_exc()
            self.wake_event.wait(max(0.2, self.cfg["interval"] - (time.monotonic() - t0)))
            self.wake_event.clear()

    def _measure(self):
        self.tick += 1
        iface, gw = default_route()
        hosts = list(INTERNET_TARGETS) + ([gw] if gw else [])
        res = self.pinger.ping_many(hosts, timeout=min(1.0, max(0.5, self.cfg["interval"] * 0.6)))
        inet_vals = [res[h] for h in INTERNET_TARGETS if res[h] is not None]
        nm = self.nm.get(iface) if iface else {}
        snap = {
            "t": time.monotonic(), "wall": time.time(),
            "iface": iface, "gw": gw,
            "inet": min(inet_vals) if inet_vals else None,
            "gw_rtt": res.get(gw) if gw else None,
            "type": iface_type(iface) if iface else None,
            "ip": iface_ip(iface) if iface else None,
            "nm": nm,
            "eth": {e: eth_info(e) for e in ethernet_ifaces()},
            "ports": listening_ports(),
            "gw_mac": gateway_mac(gw) if gw else None,
        }
        if self.tick % DNS_EVERY_N_TICKS == 1:
            servers = nm.get("dns4") or []
            if not servers:
                for line in (read_file("/run/systemd/resolve/resolv.conf", "") or "").splitlines():
                    if line.startswith("nameserver"):
                        servers.append(line.split()[1])
            if servers:
                snap["dns"] = (servers[0], dns_query_ms(servers[0]))
        return snap

    # ── arayüz güncelleme (ana iş parçacığı) ──
    def _apply(self, s):
        try:
            t = s["t"]
            self.s_inet.add(t, s["inet"])
            if s["gw"]:
                self.s_gw.add(t, s["gw_rtt"])
            if "dns" in s:
                self.dns_last = s["dns"]
                self.s_dns.add(t, s["dns"][1])
            for e, info in s["eth"].items():
                if info["carrier_changes"] is not None:
                    self.carrier_base.setdefault(e, info["carrier_changes"])
            # Modemin MAC'i yalnızca internet çalışırken alınır: genişletici modemle bağlantısını
            # kaybedince kendi DHCP'siyle kendini ağ geçidi yapıyor, o an modem sanılmasın.
            if s["gw_mac"] and s["inet"] is not None and s["gw_mac"] != self.gw_mac:
                self.gw_mac = s["gw_mac"]
                self.cfg["modem_mac"] = self.gw_mac
                save_config(self.cfg)
            new = {b: f for b, f, _ in s["nm"].get("aps", []) if b not in self.known_aps}
            if new:
                self.known_aps.update(new)
                self.cfg["known_aps"] = dict(list(self.known_aps.items())[-30:])
                save_config(self.cfg)
            # Uykudan uyanma: duvar saati ilerlemiş, monotonic saat (uykuda durur) ilerlememiş.
            # Uyanınca Wi-Fi yeniden bağlanırken geçen süre kesinti sayılmasın.
            if self.prev_clock and (s["wall"] - self.prev_clock[0]) - (t - self.prev_clock[1]) > 10:
                if self.outage:
                    self._end_outage(self.prev_clock[0], s, note="bilgisayar uyku moduna geçti")
                self.armed = False
            self.prev_clock = (s["wall"], t)
            self._track_outage(s)
            self.last = s
            self._periodic(s)
            self._refresh(s)
            if time.monotonic() - self.dns_bench_t > DNS_BENCH_INTERVAL and self.dns_bench_t:
                self._start_dns_bench()
        except Exception:
            traceback.print_exc()
        return False

    def _track_outage(self, s):
        if s["inet"] is None:
            self.inet_fail_run += 1
            # iki ardışık başarısız ölçüm = kesinti (tek kayıp paket kesinti sayılmaz)
            if self.inet_fail_run == 2 and not self.outage and self.armed:
                if not s["iface"]:
                    kind = "ağ bağlantısı yok"
                elif s["gw"] and s["gw_rtt"] is None:
                    kind = "modeme ulaşılamadı"
                else:
                    kind = "internet yok"
                ref = self.last_ok or s
                self.outage = {"start": s["wall"] - self.cfg["interval"], "kind": kind,
                               "context": self._context(ref), "iface": ref["iface"], "type": ref["type"],
                               "bssid": ref["nm"].get("bssid"), "carrier": dict(self.ok_carrier)}
                self.period_outages += 1
                if self.cfg["notify"]:
                    self._notify("İnternet bağlantısı kesildi", kind.capitalize())
        else:
            self.armed = True
            if self.outage:
                dur = self._end_outage(s["wall"], s)
                if self.cfg["notify"]:
                    self._notify("İnternet bağlantısı geri geldi", f"Kesinti {fmt_dur(dur)} sürdü")
            self.inet_fail_run = 0
            self.last_ok = s
            self.ok_carrier = {e: i["carrier_changes"] for e, i in s["eth"].items()
                               if i["carrier_changes"] is not None}

    def _ap_role(self, bssid):
        """Erişim noktası modemin kendisi mi, genişletici / mesh noktası mı?"""
        gk = device_key(self.gw_mac) if self.gw_mac else None
        if not gk or not bssid:
            return "erişim noktası"
        if device_key(bssid) == gk:
            return "modem"
        if any(device_key(b) == gk for b in self.known_aps):
            return "genişletici"   # modem de aynı adı yayınlıyor, bu başka bir cihaz
        return "erişim noktası"

    # ── 15 dakikalık durum kaydı ve Wi-Fi kanal taraması ──
    def _periodic(self, s):
        slot = int(s["wall"] // STATUS_INTERVAL)
        wifi = s["type"] == "wifi" and bool(s["nm"].get("bssid")) and bool(self.nm.nmcli)
        if slot != self.status_slot:
            self.status_slot = slot
            if wifi and not self.survey_busy:
                self._start_survey(s, log=True)   # satır tarama bitince yazılır
            else:
                self._write_status(s)
        elif (wifi and self.armed and not self.survey_busy
              and time.monotonic() - self.survey_t > STATUS_INTERVAL):
            self._start_survey(s, log=False)       # açılışta: menü için, kayda yazmadan
        if (s["type"] == "wifi" and self.armed and not self.outage and not self.wifi_check_busy
                and time.time() - self.wifi_check_t >= WIFI_CHECK_EVERY + 2 * WIFI_CLUSTER_GAP):
            self._start_wifi_check(s["iface"])

    # ── sessiz kopmalar: Wi-Fi koptu ama bilgisayar hemen başka erişim noktasına geçti ──
    def _start_wifi_check(self, iface):
        self.wifi_check_busy = True
        since, until = self.wifi_check_t, time.time() - WIFI_CLUSTER_GAP

        def job():
            ev = None
            try:
                ev = wifi_events(iface, since, until, limit=500 if until - since < 600 else 3000)
            except Exception:
                traceback.print_exc()
            GLib.idle_add(self._wifi_checked, ev, since, until)
        threading.Thread(target=job, daemon=True).start()

    def _wifi_checked(self, ev, since, until):
        self.wifi_check_busy = False
        if self.outage:
            return False   # kesinti bitince yeniden bakılır; o ana denk gelen olaylar kesinti kaydına girer
        try:
            next_t = until
            if ev is not None:
                events = [e for e in ev[0] if since <= e[0] < until]
                freqs = {**self.known_aps, **ev[1]}
                for cl in wifi_clusters(events):
                    if cl[-1][0] > until - WIFI_CLUSTER_GAP:
                        next_t = cl[0][0]   # grup sürüyor olabilir: bir sonraki bakışta tamamı okunur
                        break
                    a, b = cl[0][0], cl[-1][0]
                    # kesintiye denk gelen olaylar zaten kesinti kaydında anlatılıyor
                    if (not is_drop(cl)
                            or any(o["start"] - WIFI_CLUSTER_GAP <= b
                                   and a <= o["start"] + o["dur"] + WIFI_CLUSTER_GAP for o in self.outages)):
                        continue
                    self._record_silent(cl, freqs)
            self.wifi_check_t = next_t
        except Exception:
            traceback.print_exc()
            self.wifi_check_t = until
        return False

    def _record_silent(self, cl, freqs):
        steps, _ = describe_wifi(cl, freqs, cl[0][0], self._ap_role)
        gone = {b for _, k, b, _, loc in cl if b and (k == "lost" or (k == "disc" and not loc))}
        if not gone:   # yalnızca beacon kaybı: kopan, ardından kesilen bağlantı
            gone = {b for _, k, b, *_ in cl if b and k == "disc"}
        roles = {self._ap_role(b) for b in gone}
        ext_bands = {band_name(freqs.get(b)) for b in gone if self._ap_role(b) == "genişletici"}
        if len(ext_bands) >= 2:
            hint = ("genişleticinin iki bandı birden gitti: genişletici yeniden başlamış ya da modemle "
                    "bağlantısı kopmuş olabilir")
        elif roles == {"genişletici"}:
            hint = "genişleticiyle bağlantı koptu"
        elif roles == {"modem"}:
            hint = "modemle bağlantı koptu (sinyal zayıf olabilir)"
        else:
            hint = "Wi-Fi bağlantısı koptu"
        hint += "; bilgisayar hemen başka erişim noktasına geçtiği için internet kesilmedi"
        ssid = ((self.last or {}).get("nm") or {}).get("ssid")
        rec = {"start": cl[0][0], "dur": cl[-1][0] - cl[0][0], "kind": SILENT_KIND,
               "context": f"Wi-Fi “{ssid}”" if ssid else "Wi-Fi", "steps": steps, "hint": hint}
        self.outages = deque(sorted([*self.outages, rec], key=lambda o: o["start"], reverse=True),
                             maxlen=OUTAGE_KEEP)
        append_outage(rec)
        self.period_silent += 1

    def _start_survey(self, s, log):
        self.survey_busy = True
        self.survey_t = time.monotonic()
        iface = s["iface"]
        own = list(self.known_aps) + ([self.gw_mac] if self.gw_mac else [])

        def job():
            rows = []
            try:
                rows = self.nm.scan(iface)
            except Exception:
                traceback.print_exc()
            GLib.idle_add(self._survey_done, rows, own, log)
        threading.Thread(target=job, daemon=True).start()

    def _survey_done(self, rows, own, log):
        self.survey_busy = False
        try:
            nm = self.last["nm"] if self.last else {}
            if rows:
                ts = datetime.now().strftime("%Y-%m-%d %H:%M")

                def who(b, name):
                    if self.gw_mac and same_device(b, self.gw_mac):
                        return "modem"
                    if (nm.get("ssid") and name == nm["ssid"]) or any(same_device(b, m) for m in own):
                        return "genişletici"
                    return "komşu"
                append_scan(sorted(((ts, band_name(f), ch, sig, who(b, name), name or "(gizli)", b.upper())
                                    for b, name, ch, f, sig in rows), key=lambda r: (r[1], r[2] or 0, -(r[3] or 0))))
            if rows and nm.get("bssid"):
                prev, self.survey = self.survey, wifi_survey(rows, own, nm.get("ssid"), nm["bssid"], nm.get("freq"))
                self._survey_notify(self.survey, prev)
            if log and self.last:
                self._write_status(self.last)
            if self.last:
                self._refresh(self.last)
        except Exception:
            traceback.print_exc()
        return False

    def _fresh_survey(self, s, max_age=2 * STATUS_INTERVAL + 60):
        sv = self.survey
        if (not sv or time.time() - sv["t"] > max_age or s["type"] != "wifi"
                or sv["band"] != band_name(s["nm"].get("freq"))):
            return None
        return sv

    def _may_notify(self, kind):
        if not self.cfg["notify"] or time.time() - self.notified.get(kind, 0) < NOTIFY_GAP:
            return False
        self.notified[kind] = time.time()
        return True

    def _own_text(self, sv):
        """Kendi cihazlarımızın bu banttaki kanalları, örn. 'modem 1, genişletici 2'."""
        by_role = {}
        for b, ch in sv["own"].items():
            by_role.setdefault(self._ap_role(b), set()).add(ch)
        return ", ".join(f"{r} {'/'.join(map(str, sorted(c)))}" for r, c in sorted(by_role.items()))

    def _survey_notify(self, sv, prev):
        if sv["clash"] and self._may_notify("clash"):
            self._notify("Modem ve genişletici yan yana kanallarda",
                         f"{sv['band']}: {self._own_text(sv)}. Birbirlerine parazit yapıyorlar; "
                         "ikisini aynı kanala alın.")
        was = prev and prev["band"] == sv["band"] and prev["level"] == "kalabalık"
        if sv["level"] == "kalabalık" and not was and self._may_notify("crowded"):
            top = ", ".join(f"{r[1] or '(gizli ağ)'} %{r[4]}" for r in sv["strong"][:3])
            self._notify("Wi-Fi kanalı kalabalık",
                         f"{sv['band']} kanal {sv['chan']}: {len(sv['strong'])} güçlü komşu ağ ({top}). "
                         "Hız düşebilir, gecikme dalgalanabilir.")

    def _survey_lines(self, sv):
        n = len(sv["neighbors"])
        head = f"Kanal {sv['chan']} ({sv['band']}) · {sv['level']}: "
        if n:
            head += (f"{n} komşu ağ çakışıyor, {len(sv['strong'])} tanesi güçlü"
                     f" (en güçlüsü %{sv['neighbors'][0][4]})")
        else:
            head += "çakışan komşu ağ yok"
        lines = [head + f" · tarama {datetime.fromtimestamp(sv['t']):%H:%M}"]
        if sv["clash"]:
            lines.append(f"⚠ Modem ve genişletici yan yana kanallarda ({self._own_text(sv)}): "
                         "aynı kanala alın")
        return lines

    def _write_status(self, s):
        t = s["t"]
        inet = summarize(self.s_inet.window(t, STATUS_INTERVAL))
        gw = summarize(self.s_gw.window(t, STATUS_INTERVAL)) if s["gw"] else None
        conn = self._context(s)
        if s["type"] == "ethernet":
            e = s["eth"].get(s["iface"], {})
            base = self.carrier_base.get(s["iface"])
            flaps = ((e["carrier_changes"] - base + 1) // 2
                     if base is not None and e.get("carrier_changes") is not None else 0)
            conn += (f" · {e.get('duplex') or '?'} · kablo kopması {flaps} · hatalı paket "
                     f"{e.get('rx_errors', 0) + e.get('tx_errors', 0)} · CRC {e.get('rx_crc_errors', 0)}")
        inet_txt = (f"{fmt_ms(inet['avg'])} / {fmt_ms(inet['worst'])} / %{inet['loss']:.1f} / "
                    f"{fmt_ms(inet['jitter'])}" if inet else "—")
        gw_txt = f"{fmt_ms(gw['avg'])} / %{gw['loss']:.1f}" if gw else "—"
        outs = str(self.period_outages) + (" (sürüyor)" if self.outage else "")
        if self.period_silent:
            outs += f" + {self.period_silent} sessiz kopma"
        self.period_outages = self.period_silent = 0
        sv = self._fresh_survey(s, max_age=10 * 60)
        if sv:
            chan_txt = self._survey_lines(sv)[0].rsplit(" · tarama", 1)[0]
            if sv["best"] and sv["best"] != sv["chan"]:
                chan_txt += f" · en sakin 2.4 GHz kanalı {sv['best']}"
            own = {}
            for b, ssid, ch, f, _ in sv["rows"]:
                if ssid and ssid == s["nm"].get("ssid"):
                    own.setdefault(self._ap_role(b), {})[band_name(f)] = ch
            own_txt = " · ".join(f"{r} " + " ".join(f"{bd}:{ch}" for bd, ch in sorted(v.items()))
                                 for r, v in sorted(own.items()))
            if sv["clash"]:
                own_txt += " · ⚠ yan yana kanal"
            nb_txt = ", ".join(f"{r[1] or '(gizli)'} k{r[2]} %{r[4]}" for r in sv["neighbors"][:5]) or "—"
        else:
            chan_txt = own_txt = nb_txt = "—"
        append_status([datetime.fromtimestamp(s["wall"]).strftime("%Y-%m-%d %H:%M"), conn, inet_txt,
                       gw_txt, outs, chan_txt, own_txt, nb_txt])

    def _context(self, s):
        """Kesinti anındaki bağlantının kısa tarifi (kayıt için)."""
        if not s["iface"]:
            return "bağlantı yok"
        nm = s["nm"]
        if s["type"] == "wifi":
            parts = [f"Wi-Fi “{nm.get('ssid', '?')}”"]
            if nm.get("bssid"):
                parts.append(f"{self._ap_role(nm['bssid'])} {nm['bssid'].upper()}")
            if nm.get("freq"):
                parts.append(f"{band_name(nm['freq'])} kanal {freq_channel(nm['freq'])}")
            if nm.get("signal") is not None:
                parts.append(f"sinyal %{nm['signal']:.0f}")
            return " · ".join(parts)
        if s["type"] == "ethernet":
            e = s["eth"].get(s["iface"], {})
            return f"Ethernet {s['iface']}" + (f" · {e['speed']} Mbit/s" if e.get("speed") else "")
        return f"{s['iface']} (sanal / VPN)"

    def _end_outage(self, end, s, note=""):
        """Kesintiyi kapat, kayda ekle; Wi-Fi'de günlükten kopma nedenini arka planda bul."""
        o, self.outage = self.outage, None
        rec = {"start": o["start"], "dur": max(0.0, end - o["start"]), "kind": o["kind"],
               "context": o["context"], "steps": [], "hint": note}
        for e, base in o["carrier"].items():
            cur = s["eth"].get(e, {}).get("carrier_changes")
            n = (cur - base + 1) // 2 if cur is not None else 0
            if n > 0:
                rec["steps"].append(f"ethernet bağlantısı ({e}) {n} kez koptu: kablo çıktı ya da modem "
                                    "yeniden başladı")
        self.outages.appendleft(rec)
        if o["type"] == "wifi" and not note:
            def job():
                ev = wifi_events(o["iface"], o["start"] - 2 * self.cfg["interval"] - 5, end + 2)
                GLib.idle_add(self._outage_analyzed, rec, o, ev)
            threading.Thread(target=job, daemon=True).start()
        else:
            append_outage(rec)
        return rec["dur"]

    def _outage_analyzed(self, rec, o, ev):
        try:
            role = self._ap_role(o["bssid"])
            if ev is not None:
                steps, first_disc = describe_wifi(ev[0], {**self.known_aps, **ev[1]}, o["start"], self._ap_role)
                rec["steps"] = steps + rec["steps"]
                if first_disc is not None:
                    role = self._ap_role(next(b for t, k, b, *_ in ev[0] if k == "disc"))
                behind = ("genişleticinin modemle bağlantısı kopmuş olabilir" if role == "genişletici" else
                          "modem takılmış ya da yeniden başlamış olabilir" if role == "modem" else
                          "erişim noktası ile modem arasındaki bağlantı kopmuş olabilir")
                if o["kind"] == "modeme ulaşılamadı":
                    if first_disc is None:
                        rec["hint"] = "Wi-Fi bağlı kaldı ama modem yanıt vermedi: " + behind
                    elif first_disc - o["start"] > 1.5:
                        rec["hint"] = (f"Bağlantı, Wi-Fi kopmadan {first_disc - o['start']:.0f} sn önce gitti: "
                                       + behind)
                if not rec["hint"] and any(st.endswith("kayboldu") for st in steps):
                    rec["hint"] = "Wi-Fi sinyali kayboldu: uzaklık, duvar ya da parazit"
        except Exception:
            traceback.print_exc()
        append_outage(rec)
        return False

    def _diagnose(self, s, inet, gw):
        """Durum satırları: (başlık, açıklama...)"""
        recent = self.s_inet.last(3)
        recent_down = len(recent) >= 2 and all(v is None for v in recent[-2:])
        gw_recent = self.s_gw.last(3)
        gw_answers = any(v is not None for v in self.s_gw.window(s["t"], self.cfg["history"]))
        gw_limits = GW_LIMITS.get(s["type"], GW_LIMITS[None])

        if not s["iface"]:
            unplugged = [e for e, i in s["eth"].items() if not i["carrier"]]
            if unplugged and len(unplugged) == len(s["eth"]):
                return ["✖  Ağ bağlantısı yok",
                        "Ethernet kablosu takılı değil ya da modem kapalı",
                        "(kabloyu ve modem ışıklarını kontrol edin)"]
            return ["✖  Ağ bağlantısı yok", "Bilgisayar hiçbir ağa bağlı değil"]
        if recent_down:
            if s["gw"] and gw_answers and gw_recent and all(v is None for v in gw_recent[-2:]):
                if s["type"] == "ethernet":
                    where = "Kablo ya da modem sorunu (modemi yeniden başlatmayı deneyin)"
                elif self._ap_role(s["nm"].get("bssid")) == "genişletici":
                    where = "Genişletici ya da modem sorunu (genişleticinin modemle bağlantısı?)"
                else:
                    where = "Kablo, Wi-Fi ya da modem sorunu"
                return ["✖  Modeme ulaşılamıyor", where]
            return ["✖  Modem çalışıyor ama internete çıkılamıyor",
                    "Sorun modemin internet bağlantısında ya da servis sağlayıcıda"]

        out = []
        if inet and inet["loss"] >= 2:
            local = gw and gw_answers and gw["loss"] >= 2
            out += [f"⚠  Paket kaybı %{inet['loss']:.0f} — bağlantı kararsız",
                    "Kayıp yerel ağda (kablo / Wi-Fi / modem)" if local else
                    "Modem sağlıklı; kayıp servis sağlayıcı tarafında"]
        elif inet and inet["avg"] is not None and inet["avg"] >= INET_LIMITS[1]:
            local = gw and gw["avg"] is not None and gw["avg"] >= gw_limits[1]
            out += [f"⚠  İnternet yavaş (ortalama {fmt_ms(inet['avg'])})",
                    ("Yerel ağ yavaş: " + ("Wi-Fi sinyali zayıf olabilir" if s["type"] == "wifi"
                                           else "kablo ya da modem")) if local else
                    "Modem hızlı yanıt veriyor; yavaşlık servis sağlayıcı tarafında"]
        elif inet and inet["jitter"] >= 30:
            out += [f"⚠  Gecikme dalgalı (titreşim {fmt_ms(inet['jitter'])})",
                    "Oyun ve görüntülü görüşmede takılma olabilir"]
        dns_ms = self.dns_last[1] if self.dns_last else 0
        if self.dns_last and (dns_ms is None or dns_ms >= 150):
            out += ["⚠  DNS " + ("yanıt vermiyor" if dns_ms is None else f"yavaş ({fmt_ms(dns_ms)})"),
                    "\"DNS sunucusu\" menüsünden daha hızlı bir DNS seçebilirsiniz"]
        return out[:3] or ["✔  Bağlantı iyi"]

    def _refresh(self, s):
        now, win = s["t"], self.cfg["history"]
        hs = self._hist_short()
        inet = summarize(self.s_inet.window(now, win))
        gw = summarize(self.s_gw.window(now, win)) if s["gw"] else None

        # Panel etiketi
        if not s["iface"]:
            label = "Ağ yok"
        elif self.inet_fail_run >= 2:
            label = "İnternet yok"
        else:
            label = f"Ping {fmt_ms(s['inet'])}" if s["inet"] is not None else "Ping —"
            if inet and inet["loss"] >= 1:
                label += f" · %{inet['loss']:.0f} kayıp"
        self.ind.set_label(label, "")
        self._update_icon(now, win)

        self.ln_status.set(self._diagnose(s, inet, gw))

        # İnternet / modem / DNS
        if inet:
            self.mi_inet.set_label(f"İnternet  {fmt_ms(s['inet'])} · titreşim {fmt_ms(inet['jitter'])}"
                                   f" · kayıp %{inet['loss']:.0f}")
            self.ln_inet.set([
                f"Son {hs}: ortalama {fmt_ms(inet['avg'])} · en kötü {fmt_ms(inet['worst'])}",
                f"Ölçüm: {' / '.join(INTERNET_TARGETS)} (Cloudflare / Google)",
            ])
        if s["gw"]:
            if gw and not any(v is not None for v in self.s_gw.window(now, win)):
                self.mi_gw.set_label(f"Modem ({s['gw']})  ping'e yanıt vermiyor (bazı modemlerde normal)")
            else:
                self.mi_gw.set_label(f"Modem ({s['gw']})  {fmt_ms(s['gw_rtt'])}"
                                     + (f" · ortalama {fmt_ms(gw['avg'])} · kayıp %{gw['loss']:.0f}" if gw else ""))
            self.mi_gw.show()
        else:
            self.mi_gw.hide()
        nm = s["nm"]
        if self.dns_last:
            server, ms = self.dns_last
            prov = self.nm.current_provider(nm)
            who = "otomatik" if prov == "auto" else (PROVIDERS[prov][1].split(" (")[0] if prov in PROVIDERS else "elle")
            enc = ", şifreli" if nm.get("dot") else ""
            self.mi_dns.set_label(f"DNS ({server}, {who}{enc})  " + (fmt_ms(ms) if ms is not None else "yanıt vermiyor"))
        else:
            self.mi_dns.set_label("DNS  ölçülüyor…")

        # Bağlantı
        lines = []
        if not s["iface"]:
            self.mi_link.set_label("Bağlantı yok")
            for e, i in s["eth"].items():
                lines.append(f"Ethernet {e}: " + ("kablo takılı" if i["carrier"] else "kablo takılı değil"))
        elif s["type"] == "ethernet":
            e = s["eth"].get(s["iface"], {})
            head = f"Kablolu (ethernet) · {s['iface']}"
            if e.get("speed"):
                head += f" · {e['speed']} Mbit/s"
            if e.get("duplex") in ("full", "half"):
                head += " · " + ("tam çift yönlü" if e["duplex"] == "full" else "YARIM çift yönlü")
            self.mi_link.set_label(head)
            lines.append(f"IP {s['ip'] or '—'}" + (f" · bağlantı: {nm['connection']}" if nm.get("connection") else ""))
            base = self.carrier_base.get(s["iface"])
            flaps = (e["carrier_changes"] - base + 1) // 2 if base is not None and e.get("carrier_changes") is not None else 0
            errs = e.get("rx_errors", 0) + e.get("tx_errors", 0)
            lines.append(f"Kablo kopması (uygulama açıkken): {flaps} · hatalı paket: {errs}"
                         f" · düşen paket: {e.get('rx_dropped', 0)}")
            if e.get("speed") and e["speed"] < 1000:
                lines.append(f"⚠ Hız {e['speed']} Mbit/s: kablo (Cat5 ya da hasarlı) veya port gigabit "
                             "desteklemiyor olabilir; Cat5e/Cat6 kablo deneyin")
            if e.get("duplex") == "half":
                lines.append("⚠ Yarım çift yönlü bağlantı: kablo ya da port sorunu olabilir")
            if e.get("rx_crc_errors"):
                lines.append(f"⚠ {e['rx_crc_errors']} bozuk (CRC) paket: kablo ya da konnektör hasarlı olabilir")
            if flaps:
                lines.append("⚠ Kablo bağlantısı koptu: konnektörün oturduğundan emin olun")
        elif s["type"] == "wifi":
            parts = ["Wi-Fi"]
            if nm.get("ssid"):
                parts.append(f"“{nm['ssid']}”")
            if nm.get("freq"):
                f = nm["freq"]
                parts.append("2.4 GHz" if f < 3000 else "5 GHz" if f < 5925 else "6 GHz")
            if nm.get("rate"):
                parts.append(f"{nm['rate']:.0f} Mbit/s")
            if nm.get("signal") is not None:
                parts.append(f"sinyal %{nm['signal']:.0f}")
            self.mi_link.set_label(" · ".join(parts))
            lines.append(f"Arayüz {s['iface']} · IP {s['ip'] or '—'}")
            if nm.get("bssid"):
                ap_line = f"Bağlı cihaz: {self._ap_role(nm['bssid'])} ({nm['bssid'].upper()})"
                cur_key, others = device_key(nm["bssid"]), {}
                for b, _, sig in nm.get("aps", []):
                    k = device_key(b)
                    if k != cur_key and sig is not None and sig > others.get(k, ("", -1))[1]:
                        others[k] = (self._ap_role(b), sig)
                if others:
                    ap_line += " · " + ", ".join(f"{r} sinyali %{sig:.0f}" for r, sig in
                                                 sorted(others.values(), key=lambda x: -x[1])[:2])
                lines.append(ap_line)
            sv = self._fresh_survey(s)
            if sv:
                lines += self._survey_lines(sv)
            if nm.get("signal") is not None and nm["signal"] < 40:
                lines.append("⚠ Sinyal zayıf: modeme / genişleticiye yaklaşın ya da 5 GHz ağı deneyin")
            plugged = [e for e, i in s["eth"].items() if i["carrier"]]
            if plugged:
                lines.append(f"Not: ethernet ({plugged[0]}) takılı ama kullanılmıyor")
        else:
            self.mi_link.set_label(f"Sanal arayüz / VPN · {s['iface']}")
            lines.append(f"IP {s['ip'] or '—'}")
        self.ln_link.set(lines)

        # Proxy'ler (opera-vpn)
        self.mi_proxy.set_label("  ·  ".join(
            f"{name}: " + ("açık" if port in s["ports"] else "kapalı") for name, port in PROXIES))

        # Kesintiler
        today = datetime.now().date()
        todays = [o for o in self.outages if datetime.fromtimestamp(o["start"]).date() == today]
        n_silent = sum(1 for o in todays if o["kind"] == SILENT_KIND)
        ongoing = self.outage is not None
        self.mi_outages.set_label(f"Kesintiler: bugün {len(todays) - n_silent + (1 if ongoing else 0)}"
                                  + (f" + {n_silent} sessiz kopma" if n_silent else "")
                                  + (" (şu an kesinti var)" if ongoing else ""))
        rows = []
        if ongoing:
            rows.append(f"{datetime.fromtimestamp(self.outage['start']):%H:%M:%S}  sürüyor · {self.outage['kind']}")
        for o in list(self.outages)[:OUTAGE_MENU]:
            rows.append(f"{datetime.fromtimestamp(o['start']):%d.%m %H:%M:%S}  {fmt_dur(o['dur'])} · {o['kind']}")
            detail = wrap_steps(o["steps"]) if o["steps"] else ([o["context"]] if o["context"] else [])
            if o["hint"]:
                detail.append("ⓘ " + o["hint"])
            rows += ["        " + x for x in detail[:4]]
        self.ln_outages.set(rows or ["Kayıtlı kesinti yok"])

        self._sync_dns_radios(nm)
        self._update_dns_labels()

    # ── simge: gecikme çubuk grafiği ──
    @staticmethod
    def _color(v, lost):
        if lost or v is None:
            return RED
        if v < INET_LIMITS[0]:
            return GREEN
        if v < INET_LIMITS[1]:
            return AMBER
        return RED

    def _render_icon(self, cols):
        if cairo is None:
            return "network-workgroup"
        size, pad, r = 48, 3, 7
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        cr = cairo.Context(surf)
        x0, y0, x1, y1 = 0.5, 0.5, size - 0.5, size - 0.5
        cr.new_sub_path()
        cr.arc(x1 - r, y0 + r, r, -math.pi / 2, 0)
        cr.arc(x1 - r, y1 - r, r, 0, math.pi / 2)
        cr.arc(x0 + r, y1 - r, r, math.pi / 2, math.pi)
        cr.arc(x0 + r, y0 + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.set_source_rgba(1, 1, 1, 0.14)
        cr.fill_preserve()
        cr.clip()
        n = len(cols)
        if n:
            gw = size - 2 * pad
            bw = gw / n
            bottom = size - pad
            for i, c in enumerate(cols):
                if c is None:
                    continue
                v, lost = c
                if lost and v is None:
                    h = gw  # tamamen kayıp: tam boy kırmızı
                else:
                    # karekök ölçek: düşük gecikmeler de görünür; 200 ms ve üstü tam boy
                    h = max(3.0, math.sqrt(min(v, 200.0) / 200.0) * gw)
                cr.set_source_rgb(*self._color(v, lost))
                cr.rectangle(pad + i * bw + 0.5, bottom - h, max(1.0, bw - 1), h)
                cr.fill()
        # GNOME eklentisi simgeyi dosya yoluna göre önbellekliyor: her seferinde yeni ad
        self.icon_seq += 1
        path = os.path.join(RUNTIME_DIR, f"icon-{self.icon_seq}.png")
        surf.write_to_png(path)
        self.icon_files.append(path)
        while len(self.icon_files) > 2:
            try:
                os.remove(self.icon_files.pop(0))
            except OSError:
                pass
        return path

    def _update_icon(self, now, win):
        n = max(2, min(GRAPH_COLUMNS, round(win / self.cfg["interval"])))
        self.ind.set_icon_full(self._render_icon(self.s_inet.columns(now, win, n)), "Gecikme geçmişi")

    # ── yardımcılar ──
    def _notify(self, title, body):
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", APP_NAME, "-i", "network-workgroup", title, body])

    @staticmethod
    def _cleanup_icons():
        for f in os.listdir(RUNTIME_DIR):
            if f.endswith(".png"):
                try:
                    os.remove(os.path.join(RUNTIME_DIR, f))
                except OSError:
                    pass

    def quit(self):
        if self.outage:   # sürmekte olan kesinti kayıtta kalsın
            o = self.outage
            append_outage({"start": o["start"], "dur": time.time() - o["start"], "kind": o["kind"],
                           "context": o["context"], "steps": [], "hint": "uygulama kapatılırken sürüyordu"})
            self.outage = None
        self.stop_event.set()
        self.wake_event.set()
        Gtk.main_quit()
        self._cleanup_icons()


def single_instance_lock():
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    fd = os.open(os.path.join(RUNTIME_DIR, "lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"{APP_NAME} zaten çalışıyor.", file=sys.stderr)
        sys.exit(0)
    return fd


def main():
    _lock = single_instance_lock()  # noqa: F841 — süreç boyunca açık kalmalı
    app = TrayApp()
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda *_: (app.quit(), False)[1])
    Gtk.main()


if __name__ == "__main__":
    main()
