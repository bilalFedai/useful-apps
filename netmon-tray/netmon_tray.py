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

DEFAULTS = {"interval": 2, "history": 300, "notify": True}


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
                for line in self._run("-t", "-f", "ipv4.ignore-auto-dns,ipv4.dns,ipv6.method",
                                      "con", "show", info["uuid"]).splitlines():
                    key, _, val = line.partition(":")
                    if key == "ipv4.ignore-auto-dns":
                        info["ignore_auto"] = val.strip() == "yes"
                    elif key == "ipv4.dns":
                        info["manual_dns4"] = [x for x in val.replace(" ", ",").split(",") if x]
                    elif key == "ipv6.method":
                        info["ipv6_method"] = val.strip()
            if iface_type(iface) == "wifi":
                for line in self._run("-t", "-f", "IN-USE,SSID,FREQ,RATE,SIGNAL", "dev", "wifi", "list",
                                      "ifname", iface, "--rescan", "no").splitlines():
                    f = self._split_t(line)
                    if len(f) >= 5 and f[0] == "*":
                        def num(x):
                            try:
                                return float(x.split()[0])
                            except (IndexError, ValueError):
                                return None
                        info.update(ssid=f[1], freq=num(f[2]), rate=num(f[3]), signal=num(f[4]))
                        break
        self.cache = (iface, now, info)
        return info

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
        self.carrier_base = {}           # arayüz -> uygulama açıldığındaki carrier_changes
        self.inet_fail_run = 0
        self.outage = None               # sürmekte olan kesinti: {"start": wall, "kind": ...}
        self.outages = deque(maxlen=20)  # (başlangıç wall, süre sn, tür)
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
        self.ln_link = Lines(m, 5)
        sep()
        self.mi_proxy = item()
        sep()
        self.mi_outages = Gtk.MenuItem(label="Kesintiler")
        sub = Gtk.Menu()
        self.ln_outages = Lines(sub, 20, indent=False)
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
        self._set_dns(key)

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

        def job():
            args = ["con", "mod", uuid]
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
            GLib.idle_add(self._dns_done, ok, name, msg)

        threading.Thread(target=job, daemon=True).start()

    def _nmcli(self, args, timeout):
        try:
            r = subprocess.run([self.nm.nmcli, *args], capture_output=True, text=True, timeout=timeout)
            return r.returncode == 0, (r.stderr or r.stdout).strip()
        except (OSError, subprocess.SubprocessError) as e:
            return False, str(e)

    def _dns_done(self, ok, name, msg):
        if ok:
            self._notify("DNS değiştirildi", f"Yeni DNS: {name}")
        else:
            self._notify("DNS değiştirilemedi", msg or "nmcli hata verdi")
        self.nm.cache = (None, 0.0, {})  # sonraki ölçümde taze bilgi
        self.wake_event.set()
        return False

    def _sync_dns_radios(self, nm):
        cur = self.nm.current_provider(nm)
        self._syncing = True
        try:
            self.dns_radios["custom"].set_visible(cur == "custom")
            if cur in self.dns_radios and not self.dns_radios[cur].get_active():
                self.dns_radios[cur].set_active(True)
        finally:
            self._syncing = False
        self.mi_dns_choice.set_sensitive(cur is not None)
        label = "DNS sunucusu"
        if cur and cur != "custom":
            label += ": " + PROVIDERS[cur][1].split(" (")[0]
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
            self._track_outage(s)
            self.last = s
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
            if self.inet_fail_run == 2 and not self.outage:
                if not s["iface"]:
                    kind = "ağ bağlantısı yok"
                elif s["gw"] and s["gw_rtt"] is None:
                    kind = "modeme ulaşılamadı"
                else:
                    kind = "internet yok"
                start = s["wall"] - self.cfg["interval"]
                self.outage = {"start": start, "kind": kind}
                if self.cfg["notify"]:
                    self._notify("İnternet bağlantısı kesildi", kind.capitalize())
        else:
            if self.outage:
                dur = s["wall"] - self.outage["start"]
                self.outages.appendleft((self.outage["start"], dur, self.outage["kind"]))
                if self.cfg["notify"]:
                    self._notify("İnternet bağlantısı geri geldi", f"Kesinti {fmt_dur(dur)} sürdü")
                self.outage = None
            self.inet_fail_run = 0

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
                where = "Kablo, Wi-Fi ya da modem sorunu" if s["type"] != "ethernet" else \
                        "Kablo ya da modem sorunu (modemi yeniden başlatmayı deneyin)"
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
            self.mi_dns.set_label(f"DNS ({server}, {who})  " + (fmt_ms(ms) if ms is not None else "yanıt vermiyor"))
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
            if nm.get("signal") is not None and nm["signal"] < 40:
                lines.append("⚠ Sinyal zayıf: modeme yaklaşın ya da 5 GHz ağı deneyin")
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
        n_today = sum(1 for st, _, _ in self.outages if datetime.fromtimestamp(st).date() == today)
        ongoing = self.outage is not None
        self.mi_outages.set_label(f"Kesintiler: bugün {n_today + (1 if ongoing else 0)}"
                                  + (" (şu an kesinti var)" if ongoing else ""))
        rows = []
        if ongoing:
            rows.append(f"{datetime.fromtimestamp(self.outage['start']):%H:%M:%S}  sürüyor · {self.outage['kind']}")
        for st, dur, kind in self.outages:
            rows.append(f"{datetime.fromtimestamp(st):%d.%m %H:%M:%S}  {fmt_dur(dur)} · {kind}")
        self.ln_outages.set(rows or ["Uygulama açıldığından beri kesinti yok"])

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
