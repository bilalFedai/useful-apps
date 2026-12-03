#!/usr/bin/env python3
"""Opera VPN için üst çubukta (sağ üst) sürekli duran simge.

- VPN açıkken simge yeşil, kapalıyken kırmızı.
- Menü: başlat / yeniden bağlan / durdur, sunucu listesi (ping süreleriyle),
  otomatik sunucu değiştirme, açılışta VPN'i başlatma, simgeyi kapatma.
- Ayarlar opera-vpn.conf dosyasında tutulur.
- Oturum açılınca otomatik başlar (~/.config/autostart/opera-vpn-tray.desktop).
- Ek paket gerektirmez: StatusNotifierItem ve menüsünü (com.canonical.dbusmenu)
  doğrudan DBus üzerinden yayınlar; Ubuntu'nun AppIndicator eklentisi bunu gösterir.
  Not: Eklenti, menüsü olmayan simgeyi "hazır" saymıyor ve yerinde "⋯" gösteriyor.
"""
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request

import json

import gi
from gi.repository import Gio, GLib

HERE = os.path.dirname(os.path.realpath(__file__))
BIN = os.path.join(HERE, "opera-proxy")
STOP_SCRIPT = os.path.join(HERE, "opera-vpn-durdur.sh")
CHECK_SCRIPT = os.path.join(HERE, "guvenlik-kontrolu.py")
OWN_TOR_SOCKS = "socks5h://127.0.0.1:9250"     # tor-yonetici.py'nin Tor'u
TOR_STATUS = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                          "opera-vpn", "tor", "durum.json")
CHECK_STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                           "opera-vpn", "son-kontrol.json")
START_SCRIPT = os.path.join(HERE, "opera-vpn.sh")
CONF_FILE = os.path.join(HERE, "opera-vpn.conf")
PID_FILE = os.path.join(HERE, ".tray.pid")
PROXY = "http://127.0.0.1:18080"
# icons/opera-vpn.png varsa o (kişisel, repoda yok), yoksa repodaki varsayılan simge
ICON_FILE = next((p for p in (os.path.join(HERE, "icons", "opera-vpn.png"),
                              os.path.join(HERE, "icons", "opera-vpn-default.png"))
                  if os.path.exists(p)), "")
FALLBACK_ON, FALLBACK_OFF = "network-vpn-symbolic", "network-vpn-disabled-symbolic"

COLOR_ON = (46, 204, 64)     # bağlı: yeşil
COLOR_OFF = (229, 57, 53)    # bağlı değil: kırmızı

BUSY_TIMEOUT = 360           # sn: "bağlanıyor…" en fazla bu kadar (Tor + köprü denemeleri)
HEALTH_INTERVAL = 120        # sn: otomatik değiştirme için bağlantı testi aralığı
SILENT_CHECK_FIRST = 180     # sn: açılıştan sonra ilk otomatik güvenlik kontrolü
SILENT_CHECK_EVERY = 24 * 3600   # sn: sonra bu aralıkla tekrarlanır
HEALTH_URL = "https://www.gstatic.com/generate_204"
HEALTH_SLOW = 4.0            # sn: bundan yavaş cevap "yavaş" sayılır
HEALTH_SLOW_TOR = 12.0       # sn: Tor açıkken aynı sınır
HEALTH_FAILS = 2             # üst üste bu kadar kötü test → sunucu değiştir
SWITCH_COOLDOWN = 300        # sn: iki otomatik değişim arası en az bekleme
SERVER_LIST_MAX_AGE = 600    # sn: sunucu listesi bundan eskiyse menü açılınca yenilenir

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

# Menü öğeleri
ID_STATUS, ID_SEP1, ID_RECONNECT, ID_STOP, ID_START, ID_SEP2, ID_QUIT = 1, 2, 3, 4, 5, 6, 7
ID_SERVER_MENU, ID_SERVER_AUTO, ID_SERVER_SEP, ID_SERVER_REFRESH = 10, 11, 12, 13
ID_AUTO_SWITCH, ID_LOGIN, ID_SEP3 = 14, 15, 16
ID_TOR, ID_SNI, ID_SEP4 = 17, 18, 19
ID_CHECK, ID_LASTCHECK, ID_SEP5 = 20, 21, 22
ID_BRIDGE = 23
ID_SERVER_BASE = 100         # 100, 101, … : listedeki sunucular

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <method name="ContextMenu"><arg name="x" type="i" direction="in"/><arg name="y" type="i" direction="in"/></method>
    <method name="Scroll"><arg name="delta" type="i" direction="in"/><arg name="orientation" type="s" direction="in"/></method>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewTitle"/>
    <signal name="NewStatus"><arg name="status" type="s"/></signal>
  </interface>
</node>
"""

MENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" name="events" direction="in"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="ai" name="updatesNeeded" direction="out"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/>
      <arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision"/>
      <arg type="i" name="parent"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg type="i" name="id"/>
      <arg type="u" name="timestamp"/>
    </signal>
  </interface>
</node>
"""


# ---------------------------------------------------------------- yardımcılar

def proxy_pid():
    r = subprocess.run(["pgrep", "-x", "opera-proxy"], capture_output=True, text=True)
    return int(r.stdout.split()[0]) if r.returncode == 0 and r.stdout.strip() else None


def notify(text):
    subprocess.Popen(["notify-send", "-i", "network-vpn", "Opera VPN", text],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run_detached(cmd):
    """Komutu bu programdan bağımsız çalıştırır."""
    subprocess.Popen(["bash", "-c", cmd], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def load_conf():
    conf = {"COUNTRY": "EU", "SERVER": "", "AUTO_SWITCH": "1", "START_VPN_AT_LOGIN": "0",
            "USE_TOR": "0", "OWN_TOR": "1", "TOR_BRIDGE": "auto",
            "TOR_PROXY": "socks5h://127.0.0.1:9050",
            "HIDE_SNI": "1", "FAKE_SNI": "www.wikipedia.org"}
    try:
        with open(CONF_FILE) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    conf[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    return conf


def save_conf(conf):
    """Yorumları koruyarak değerleri günceller."""
    try:
        with open(CONF_FILE) as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    done = set()
    for i, line in enumerate(lines):
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in conf:
                lines[i] = f"{k}={conf[k]}"
                done.add(k)
    lines += [f"{k}={v}" for k, v in conf.items() if k not in done]
    tmp = CONF_FILE + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, CONF_FILE)


class NetOpts:
    """Opera'ya nasıl bağlanılacağı: Tor üzerinden mi, sahte alan adıyla mı.

    Sunucu listeleme ve hız ölçümü de bu ayarlara uyar; yoksa Tor açıkken gerçek IP,
    sahte alan adı açıkken gerçek alan adı yine Opera'ya / internet sağlayıcıya görünür.
    """
    def __init__(self, conf):
        self.country = conf.get("COUNTRY", "EU")
        self.real_host = f"{self.country.lower()}0.sec-tunnel.com"
        self.tor = conf.get("USE_TOR") == "1"
        self.own_tor = conf.get("OWN_TOR", "1") == "1"
        self.tor_proxy = (OWN_TOR_SOCKS if self.own_tor
                          else conf.get("TOR_PROXY", "socks5h://127.0.0.1:9050"))
        hp = self.tor_proxy.split("://", 1)[-1].rsplit("@", 1)[-1]
        host, _, port = hp.rpartition(":")
        self.tor_addr = (host or "127.0.0.1", int(port or 9050))
        self.sni = conf.get("FAKE_SNI", "") if conf.get("HIDE_SNI", "1") == "1" else ""

    def proxy_args(self):
        args = []
        if self.tor:
            args += ["-proxy", self.tor_proxy]
        if self.sni:
            args += ["-fake-SNI", self.sni]
        return args


def tor_available(net):
    """Tor açılabilir mi? Kendi Tor'umuz için programın kurulu olması yeter."""
    return bool(shutil.which("tor")) if net.own_tor else tor_reachable(net.tor_addr)


def transports_available():
    return any(shutil.which(b) for b in ("obfs4proxy", "lyrebird", "snowflake-client"))


def tor_reachable(addr):
    try:
        with socket.create_connection(addr, timeout=1):
            return True
    except OSError:
        return False


def list_servers(net):
    """opera-proxy -list-proxies çıktısından {ip: host} döndürür (giriş bilgileri atılır)."""
    out = {}
    if net.tor and not tor_reachable(net.tor_addr):
        return out          # Tor yokken doğrudan Opera'ya gidip gerçek IP gösterme
    r = subprocess.run([BIN, "-country", net.country, "-list-proxies", *net.proxy_args()],
                       capture_output=True, text=True, timeout=120 if net.tor else 40)
    in_csv = False
    for line in r.stdout.splitlines():
        if line.startswith("host,ip_address,port"):
            in_csv = True
            continue
        if in_csv and line.count(",") == 2:
            host, ip, _port = line.split(",")
            out[ip] = host.split(".")[0]
    return out


def _recv_exact(s, n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise OSError("bağlantı kapandı")
        buf += chunk
    return buf


def socks5_connect(proxy_addr, ip, port, timeout):
    """SOCKS5 (Tor) üzerinden ip:port'a bağlanır."""
    s = socket.create_connection(proxy_addr, timeout=timeout)
    try:
        s.sendall(b"\x05\x01\x00")                       # kimlik doğrulama yok
        if _recv_exact(s, 2) != b"\x05\x00":
            raise OSError("SOCKS5 el sıkışması başarısız")
        s.sendall(b"\x05\x01\x00\x01" + socket.inet_aton(ip) + port.to_bytes(2, "big"))
        head = _recv_exact(s, 4)
        if head[1] != 0:
            raise OSError(f"SOCKS5 bağlantı hatası {head[1]}")
        _recv_exact(s, {1: 4 + 2, 4: 16 + 2}.get(head[3], 0) or 0)   # bağlanan adres
        return s
    except Exception:
        s.close()
        raise


def socks5_resolve(proxy_addr, host, timeout=30):
    """Ad çözümlemeyi Tor üzerinden yapar (Tor'un SOCKS5 RESOLVE eklentisi).

    Sistem DNS'i kullanılsaydı internet sağlayıcısı sorguyu görürdü.
    """
    s = socket.create_connection(proxy_addr, timeout=timeout)
    try:
        s.sendall(b"\x05\x01\x00")
        if _recv_exact(s, 2) != b"\x05\x00":
            raise OSError("SOCKS5 el sıkışması başarısız")
        name = host.encode()
        s.sendall(b"\x05\xf0\x00\x03" + bytes([len(name)]) + name + b"\x00\x00")
        head = _recv_exact(s, 4)
        if head[1] != 0 or head[3] != 1:
            raise OSError(f"Tor ad çözümleme hatası {head[1]}")
        return socket.inet_ntoa(_recv_exact(s, 4))
    finally:
        s.close()


def doh_resolve(host):
    """Ad çözümlemeyi şifreli DNS (Cloudflare DoH) ile yapar; IPv4 adresleri döner."""
    req = urllib.request.Request(
        f"https://1.1.1.1/dns-query?name={host}&type=A",
        headers={"Accept": "application/dns-json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.load(r)
    return {a["data"] for a in data.get("Answer", []) if a.get("type") == 1}


def _cert_matches(cert, host):
    for kind, name in cert.get("subjectAltName", ()):
        if kind != "DNS":
            continue
        if name == host or (name.startswith("*.") and host.split(".", 1)[-1] == name[2:]):
            return True
    return False


def server_ping(ip, net, tries=2):
    """Sunucuyla güvenli (TLS) bağlantı kurma süresi (ms), en iyisi.

    Sadece ping yetmiyor: Opera'nın listesinde sertifikası süresi dolmuş, çalışmayan
    sunucular da var. Sertifika doğrulanamazsa ya da ulaşılamazsa None döner.
    Tor açıksa ölçüm Tor üzerinden, sahte alan adı açıksa o adla yapılır.
    """
    if net.tor and not tor_reachable(net.tor_addr):
        return None
    ctx = ssl.create_default_context()
    if net.sni:
        ctx.check_hostname = False      # sahte ad gönderilir, sertifika elle kontrol edilir
    best = None
    for _ in range(tries):
        t = time.monotonic()
        try:
            if net.tor:
                s = socks5_connect(net.tor_addr, ip, 443, timeout=15)
            else:
                s = socket.create_connection((ip, 443), timeout=3)
            with s, ctx.wrap_socket(s, server_hostname=net.sni or net.real_host) as tls:
                if net.sni and not _cert_matches(tls.getpeercert(), net.real_host):
                    raise ssl.SSLError("sertifika adı uyuşmuyor")
                ms = (time.monotonic() - t) * 1000
                best = ms if best is None else min(best, ms)
        except (OSError, ssl.SSLError):
            pass
    return best


API_HOST = "api2.sec-tunnel.com"


def resolve_private(host, net):
    """Sistem DNS'ine (internet sağlayıcısına) sormadan ad çözümler."""
    try:
        if net.tor:
            return {socks5_resolve(net.tor_addr, host)} if tor_reachable(net.tor_addr) else set()
        return doh_resolve(host)
    except (OSError, ValueError):
        return set()


OPERA_NET = "77.111."        # Opera VPN sunucularının adres aralığı


def current_endpoint(pid, exclude=()):
    """opera-proxy'nin şu an bağlı olduğu Opera sunucusunun IP'si (bağlantılardan).

    opera-proxy açılışta DNS sunucularına (8.8.8.8 vb.) ve Opera'nın giriş sunucusuna
    (api2.sec-tunnel.com) da bağlanır; onları saymamak için sadece Opera'nın adres
    aralığına bakılır ve giriş sunucusu (exclude) atlanır.
    """
    r = subprocess.run(["ss", "-tnpH", "state", "established"],
                       capture_output=True, text=True)
    counts = {}
    for line in r.stdout.splitlines():
        if f"pid={pid}," not in line:
            continue
        parts = line.split()
        if len(parts) >= 4:
            ip, _, port = parts[3].rpartition(":")
            if port == "443" and ip.startswith(OPERA_NET) and ip not in exclude:
                counts[ip] = counts.get(ip, 0) + 1
    return max(counts, key=counts.get) if counts else None


def load_pixmaps():
    """Simge görselinden (bağlı=yeşil, bağlı değil=kırmızı) ARGB32 simgeler üretir."""
    if not ICON_FILE:
        return [], []
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    on, off = [], []
    for size in (22, 32, 48, 64):
        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(ICON_FILE, size, size)
        if not pb.get_has_alpha():
            pb = pb.add_alpha(False, 0, 0, 0)
        w, h, stride = pb.get_width(), pb.get_height(), pb.get_rowstride()
        raw = pb.get_pixels()
        green, red = bytearray(), bytearray()
        for y in range(h):
            row = raw[y * stride: y * stride + w * 4]
            for x in range(0, w * 4, 4):
                r, g, b, a = row[x:x + 4]
                ink = (255 - min(r, g, b)) / 255          # beyazdan ne kadar uzak
                for target, out in ((COLOR_ON, green), (COLOR_OFF, red)):
                    out += bytes((a, *(int(255 + (c - 255) * ink) for c in target)))
        on.append((w, h, bytes(green)))
        off.append((w, h, bytes(red)))
    return on, off


# ---------------------------------------------------------------- simge

class Tray:
    def __init__(self, autostart=False):
        self.conf = load_conf()
        self.pid = proxy_pid()
        self.on = self.pid is not None
        self.ip = "?"
        self.busy = False
        self.busy_token = 0
        self.revision = 1
        self.endpoint = None          # şu an kullanılan Opera sunucusu (IP)
        self.servers = {}             # ip -> {"host": "eu1", "ping": ms|None}
        self.servers_time = 0
        self.fetching = False
        self.health_fails = 0
        self.health_running = False
        self.last_switch = 0
        self.server_ids = {}          # menü id -> ip
        # Opera giriş sunucusu: VPN sunucusu değil, listede ve "şu an"da sayılmaz
        self.api_ips = set()
        net = NetOpts(self.conf)
        threading.Thread(target=lambda: self.api_ips.update(resolve_private(API_HOST, net)),
                         daemon=True).start()
        self.tor_ok = tor_available(NetOpts(self.conf))
        self.tor_mode, self.tor_mtime = None, 0

        try:
            self.pix_on, self.pix_off = load_pixmaps()
        except Exception as e:
            print("Simge yüklenemedi:", e, file=sys.stderr)
            self.pix_on, self.pix_off = [], []

        self.loop = GLib.MainLoop()
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        sni = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        self.bus.register_object(SNI_PATH, sni, self.on_sni_call, self.on_sni_get, None)
        menu = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        self.bus.register_object(MENU_PATH, menu, self.on_menu_call, self.on_menu_get, None)

        self.name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self.name_owned = False
        # Önce DBus adını al, kaydı ancak ad alındıktan sonra yap
        Gio.bus_own_name_on_connection(self.bus, self.name, Gio.BusNameOwnerFlags.NONE,
                                       self.on_name_acquired, None)
        # Tepsi servisi yeniden başlarsa (ör. GNOME Shell yenilenirse) tekrar kaydol
        Gio.bus_watch_name_on_connection(self.bus, "org.kde.StatusNotifierWatcher",
                                         Gio.BusNameWatcherFlags.NONE,
                                         self.on_watcher_appeared, None)

        GLib.timeout_add_seconds(2, self.check)
        GLib.timeout_add_seconds(300, self.refresh_ip)
        GLib.timeout_add_seconds(HEALTH_INTERVAL, self.health_check)
        # Otomatik güvenlik kontrolü: korumalar güncellemelerden sonra da çalışıyor mu?
        self.check_proc = None
        self.check_state, self.check_mtime = None, 0
        self.read_check_state()
        GLib.timeout_add_seconds(SILENT_CHECK_FIRST, lambda: self.silent_check() and False)
        GLib.timeout_add_seconds(SILENT_CHECK_EVERY, self.silent_check)
        GLib.timeout_add_seconds(3, lambda: self.fetch_servers() and False)
        if self.on:
            GLib.timeout_add_seconds(2, lambda: self.refresh_ip() and False)
        elif autostart and self.conf.get("START_VPN_AT_LOGIN") == "1":
            GLib.timeout_add_seconds(2, lambda: self.start_vpn() and False)

    # ---- tepsiye kayıt ----
    def on_name_acquired(self, *_):
        self.name_owned = True
        self.register()

    def on_watcher_appeared(self, *_):
        if self.name_owned:
            self.register()

    def register(self):
        try:
            self.bus.call_sync("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher",
                               "org.kde.StatusNotifierWatcher", "RegisterStatusNotifierItem",
                               GLib.Variant("(s)", (self.name,)),
                               None, Gio.DBusCallFlags.NONE, -1, None)
        except GLib.Error as e:
            print("Tepsiye kaydolunamadı:", e.message, file=sys.stderr)

    # ---- durum ----
    def server_name(self, ip):
        if not ip:
            return "?"
        info = self.servers.get(ip)
        return f"{info['host']} ({ip})" if info and info["host"] else ip

    def status_text(self):
        if self.busy:
            return "Opera VPN: bağlanıyor…"
        if self.on:
            tor = "  ·  Tor" if self.conf.get("USE_TOR") == "1" else ""
            return f"Opera VPN: açık  ·  IP {self.ip}{tor}"
        return "Opera VPN: kapalı"

    def update_ui(self, icon=False):
        self.revision += 1
        if icon:
            self.bus.emit_signal(None, SNI_PATH, "org.kde.StatusNotifierItem", "NewIcon", None)
        self.bus.emit_signal(None, SNI_PATH, "org.kde.StatusNotifierItem", "NewToolTip", None)
        self.bus.emit_signal(None, MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated",
                             GLib.Variant("(ui)", (self.revision, 0)))

    def check(self):
        pid = proxy_pid()
        running = pid is not None
        changed = False
        if running != self.on or pid != self.pid:
            self.on, self.pid = running, pid
            self.ip, self.endpoint = "?", None
            self.health_fails = 0
            if running:
                self.busy = False
                GLib.timeout_add_seconds(1, lambda: self.refresh_ip() and False)
            self.update_ui(icon=True)
        if running:
            ep = current_endpoint(pid, self.api_ips)
            if not ep and self.conf.get("USE_TOR") != "1":   # Tor'da sabit sunucu yok sayılır
                ep = self.conf.get("SERVER") or None
            if ep and ep != self.endpoint:
                self.endpoint = ep
                changed = True
                if ep not in self.servers:      # listede yoksa ekle ve ölç
                    self.servers[ep] = {"host": "", "ping": None}
                    net = NetOpts(self.conf)
                    threading.Thread(target=lambda: GLib.idle_add(
                        self.set_ping, ep, server_ping(ep, net)), daemon=True).start()
        if self.read_check_state() or self.read_tor_status():
            changed = True
        if changed:
            self.update_ui()
        return True

    # ---- güvenlik kontrolü ----
    def read_check_state(self):
        """Son otomatik kontrolün sonucunu okur; değiştiyse True."""
        try:
            mtime = os.stat(CHECK_STATE).st_mtime
        except OSError:
            return False
        if mtime == self.check_mtime:
            return False
        try:
            with open(CHECK_STATE) as f:
                self.check_state = json.load(f)
        except (OSError, ValueError):
            return False
        self.check_mtime = mtime
        return True

    def read_tor_status(self):
        try:
            mtime = os.stat(TOR_STATUS).st_mtime
            if mtime == self.tor_mtime:
                return False
            with open(TOR_STATUS) as f:
                st = json.load(f)
        except (OSError, ValueError):
            return False
        self.tor_mtime = mtime
        names = {"doğrudan": "doğrudan", "obfs4": "köprü: obfs4", "snowflake": "köprü: Snowflake"}
        self.tor_mode = names.get(st.get("mode")) if st.get("running") else None
        return True

    def silent_check(self):
        if self.check_proc is None or self.check_proc.poll() is not None:
            self.check_proc = subprocess.Popen(
                ["python3", "-I", CHECK_SCRIPT, "--sessiz"], start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True

    def last_check_text(self):
        st = self.check_state
        if not st:
            return "Son kontrol: henüz yapılmadı"
        t = st.get("time", "")
        when = f"{t[8:10]}.{t[5:7]} {t[11:16]}" if len(t) >= 16 else t
        if st.get("ok"):
            return f"Son kontrol: ✅ sorun yok ({when})"
        return f"Son kontrol: ❌ {len(st.get('problems', []))} sorun ({when})"

    def set_busy(self):
        self.busy = True
        self.busy_token += 1
        token = self.busy_token
        self.update_ui()

        def clear():
            if self.busy and self.busy_token == token:
                self.busy = False
                self.update_ui()
            return False
        GLib.timeout_add_seconds(BUSY_TIMEOUT, clear)

    # ---- eylemler ----
    def start_vpn(self, server=None):
        self.set_busy()
        arg = f' start "{server}"' if server else ""
        run_detached(f'"{START_SCRIPT}"{arg}')
        return False

    def restart_vpn(self, server=None):
        self.set_busy()
        arg = f' start "{server}"' if server else ""
        run_detached(f'"{STOP_SCRIPT}" >/dev/null; sleep 1; "{START_SCRIPT}"{arg}')

    def stop_vpn(self):
        run_detached(f'"{STOP_SCRIPT}"')

    def choose_server(self, ip):
        """ip boşsa 'otomatik (en hızlı)'. Seçim kaydedilir; VPN açıksa hemen geçilir."""
        self.conf["SERVER"] = ip
        save_conf(self.conf)
        if self.on:
            self.restart_vpn()
        else:
            self.update_ui()

    def toggle_conf(self, key):
        self.conf[key] = "0" if self.conf.get(key) == "1" else "1"
        save_conf(self.conf)
        self.update_ui()

    def toggle_connection_opt(self, key):
        """Tor / sahte alan adı: değiştir, VPN açıksa yeni ayarla yeniden bağlan."""
        if key == "USE_TOR" and self.conf.get(key) != "1":
            self.tor_ok = tor_available(NetOpts(self.conf))
            if not self.tor_ok:
                notify("Tor çalışmıyor. Kurmak için: sudo apt install tor")
                self.update_ui()
                return
        self.toggle_conf(key)
        self.servers_time = 0          # pingler yeni bağlantı yoluyla yeniden ölçülsün
        self.fetch_servers()
        if self.on:
            self.restart_vpn()

    # ---- sunucu listesi ----
    def fetch_servers(self):
        if self.fetching or self.conf.get("USE_TOR") == "1":
            return True
        self.fetching = True
        net = NetOpts(self.conf)
        known = dict(self.servers)

        def worker():
            found = {ip: info["host"] for ip, info in known.items()}
            # Adı bilinmeyenler (bağlantıdan bulunanlar) listede çıkarsa adlarını al
            for _ in range(2):            # liste her sorguda biraz değişiyor
                try:
                    found.update(list_servers(net))
                except Exception as e:
                    print("Sunucu listesi alınamadı:", e, file=sys.stderr)
            result = {ip: {"host": host, "ping": server_ping(ip, net)}
                      for ip, host in found.items()}
            GLib.idle_add(self.set_servers, result)
        threading.Thread(target=worker, daemon=True).start()
        return True

    def set_servers(self, servers):
        self.fetching = False
        servers = {ip: v for ip, v in servers.items() if ip not in self.api_ips}
        # Şu an bağlı olunan sunucu yeni listede yoksa kaybolmasın
        if self.endpoint in self.servers and self.endpoint not in servers:
            servers[self.endpoint] = self.servers[self.endpoint]
        if servers:
            self.servers = servers
            self.servers_time = time.monotonic()
        self.update_ui()
        return False

    def set_ping(self, ip, ms):
        if ip in self.servers:
            self.servers[ip]["ping"] = ms
            self.update_ui()
        return False

    def sorted_servers(self):
        def key(item):
            ip, info = item
            return (info["ping"] is None, info["ping"] or 0, info["host"])
        return sorted(self.servers.items(), key=key)

    # ---- otomatik değiştirme ----
    def health_check(self):
        if (not self.on or self.busy or self.health_running
                or self.conf.get("AUTO_SWITCH") != "1"):
            return True
        self.health_running = True
        slow = HEALTH_SLOW_TOR if self.conf.get("USE_TOR") == "1" else HEALTH_SLOW

        def worker():
            ok = False
            try:
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"https": PROXY, "http": PROXY}))
                t = time.monotonic()
                opener.open(HEALTH_URL, timeout=slow + 6).read()
                ok = (time.monotonic() - t) <= slow
            except Exception:
                ok = False
            GLib.idle_add(self.health_result, ok)
        threading.Thread(target=worker, daemon=True).start()
        return True

    def health_result(self, ok):
        self.health_running = False
        if not self.on or self.busy:
            return False
        self.health_fails = 0 if ok else self.health_fails + 1
        if (self.health_fails >= HEALTH_FAILS
                and time.monotonic() - self.last_switch > SWITCH_COOLDOWN):
            self.auto_switch()
        return False

    def auto_switch(self):
        """Şu ankinden farklı, en düşük pingli sunucuya geçer."""
        self.last_switch = time.monotonic()
        self.health_fails = 0
        current = self.endpoint
        candidates = list(self.servers.keys())
        net = NetOpts(self.conf)
        self.set_busy()
        if net.tor:      # Tor'da sabit sunucu çalışmıyor: yeniden bağlan, Opera yeni seçsin
            GLib.idle_add(self.do_auto_switch, None, current)
            return

        def worker():
            # Sadece sertifikası geçerli, çalışan sunucular aday olur
            pings = {ip: server_ping(ip, net) for ip in candidates if ip != current}
            pings = {ip: ms for ip, ms in pings.items() if ms is not None}
            best = min(pings, key=pings.get) if pings else None
            GLib.idle_add(self.do_auto_switch, best, current)
        threading.Thread(target=worker, daemon=True).start()

    def do_auto_switch(self, best, old):
        if best:
            notify(f"Bağlantı bozuldu/yavaşladı: {self.server_name(old)} → "
                   f"{self.server_name(best)} sunucusuna geçiliyor")
        else:
            notify("Bağlantı bozuldu/yavaşladı: yeniden bağlanılıyor")
        run_detached(f'"{STOP_SCRIPT}" >/dev/null; sleep 1; "{START_SCRIPT}"'
                     + (f' start "{best}"' if best else ""))
        return False

    # ---- IP ----
    def refresh_ip(self):
        if not self.on:
            return True

        def worker():
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"https": PROXY, "http": PROXY}))
            ip = "?"
            for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
                try:
                    ip = opener.open(url, timeout=10).read().decode().strip()
                    break
                except Exception:
                    continue
            GLib.idle_add(self.set_ip, ip)
        threading.Thread(target=worker, daemon=True).start()
        return True

    def set_ip(self, ip):
        self.ip = ip
        self.update_ui()
        return False

    # ---- StatusNotifierItem ----
    def on_sni_get(self, conn, sender, path, iface, prop):
        pix = self.pix_on if self.on else self.pix_off
        fallback = FALLBACK_ON if self.on else FALLBACK_OFF
        tip = self.status_text()
        if self.on and self.endpoint:
            tip += f"\nSunucu: {self.server_name(self.endpoint)}"
        return {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "opera-vpn"),
            "Title": GLib.Variant("s", "Opera VPN"),
            "Status": GLib.Variant("s", "Active"),
            "IconName": GLib.Variant("s", "" if pix else fallback),
            "ToolTip": GLib.Variant("(sa(iiay)ss)", ("", [], "Opera VPN", tip)),
            "ItemIsMenu": GLib.Variant("b", True),
            "Menu": GLib.Variant("o", MENU_PATH),
            "WindowId": GLib.Variant("i", 0),
            "IconThemePath": GLib.Variant("s", ""),
            "IconPixmap": GLib.Variant("a(iiay)", pix),
            "OverlayIconName": GLib.Variant("s", ""),
            "OverlayIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionIconName": GLib.Variant("s", ""),
            "AttentionIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionMovieName": GLib.Variant("s", ""),
        }.get(prop)

    def on_sni_call(self, conn, sender, path, iface, method, params, invocation):
        invocation.return_value(None)

    # ---- menü yapısı ----
    def main_ids(self):
        ids = [ID_STATUS, ID_SEP1]
        ids += [ID_RECONNECT, ID_STOP] if self.on else [ID_START]
        ids += [ID_SEP2, ID_SERVER_MENU, ID_AUTO_SWITCH, ID_LOGIN,
                ID_SEP4, ID_TOR, ID_BRIDGE, ID_SNI, ID_SEP5, ID_CHECK, ID_LASTCHECK, ID_SEP3, ID_QUIT]
        return ids

    def server_menu_ids(self):
        self.server_ids = {ID_SERVER_BASE + i: ip
                           for i, (ip, _) in enumerate(self.sorted_servers())}
        return [ID_SERVER_AUTO, *self.server_ids, ID_SERVER_SEP, ID_SERVER_REFRESH]

    def children(self, item_id):
        if item_id == 0:
            return self.main_ids()
        if item_id == ID_SERVER_MENU:
            return self.server_menu_ids()
        return []

    def item_props(self, item_id):
        S = lambda v: GLib.Variant("s", v)
        B = lambda v: GLib.Variant("b", v)
        I = lambda v: GLib.Variant("i", v)
        enabled = B(not self.busy)
        pinned = self.conf.get("SERVER", "")
        tor = self.conf.get("USE_TOR") == "1"

        if item_id == 0:
            return {"children-display": S("submenu")}
        if item_id == ID_STATUS:
            return {"label": S(self.status_text()), "enabled": B(False)}
        if item_id in (ID_SEP1, ID_SEP2, ID_SEP3, ID_SEP4, ID_SEP5, ID_SERVER_SEP):
            return {"type": S("separator")}
        if item_id == ID_START:
            return {"label": S("VPN'i başlat"), "enabled": enabled}
        if item_id == ID_RECONNECT:
            return {"label": S("Yeniden bağlan"), "enabled": enabled}
        if item_id == ID_STOP:
            return {"label": S("VPN'i durdur"), "enabled": enabled}
        if item_id == ID_QUIT:
            return {"label": S("Simgeyi kapat")}
        if item_id == ID_SERVER_MENU:
            mode = f"sabit: {self.server_name(pinned)}" if pinned else "otomatik"
            if self.conf.get("USE_TOR") == "1":
                mode = "otomatik (Tor açıkken sunucu seçilemez)"
            now = f"{self.server_name(self.endpoint)} · " if self.on and self.endpoint else ""
            if self.on and not self.endpoint and self.conf.get("USE_TOR") == "1":
                now = "Tor üzerinden · "
            return {"label": S(f"Sunucu: {now}{mode}"), "children-display": S("submenu")}
        if item_id == ID_SERVER_AUTO:
            return {"label": S("Otomatik (en hızlıyı seç)"), "toggle-type": S("radio"),
                    "toggle-state": I(0 if pinned and not tor else 1),
                    "enabled": B(not self.busy and not tor)}
        if item_id == ID_SERVER_REFRESH:
            text = "Liste yenileniyor…" if self.fetching else "Listeyi ve pingleri yenile"
            return {"label": S(text), "enabled": B(not self.fetching)}
        if item_id == ID_AUTO_SWITCH:
            return {"label": S("Bozulunca otomatik sunucu değiştir"),
                    "toggle-type": S("checkmark"),
                    "toggle-state": I(1 if self.conf.get("AUTO_SWITCH") == "1" else 0)}
        if item_id == ID_LOGIN:
            return {"label": S("Açılışta VPN'i başlat"), "toggle-type": S("checkmark"),
                    "toggle-state": I(1 if self.conf.get("START_VPN_AT_LOGIN") == "1" else 0)}
        if item_id == ID_TOR:
            on = self.conf.get("USE_TOR") == "1"
            text = "Opera'dan IP'mi gizle (Tor · yavaş)"
            if on and self.on and self.tor_mode and self.conf.get("OWN_TOR", "1") == "1":
                text = f"Opera'dan IP'mi gizle (Tor · {self.tor_mode})"
            if not on and not self.tor_ok:
                text += "  —  Tor çalışmıyor"
            return {"label": S(text), "toggle-type": S("checkmark"),
                    "toggle-state": I(1 if on else 0),
                    "enabled": B(not self.busy and (on or self.tor_ok))}
        if item_id == ID_BRIDGE:
            always = self.conf.get("TOR_BRIDGE") == "always"
            text = "Tor için hep köprü kullan (Tor kullandığını gizler)"
            if not transports_available():
                text += "  —  obfs4proxy kurulu değil"
            return {"label": S(text), "toggle-type": S("checkmark"),
                    "toggle-state": I(1 if always else 0),
                    "enabled": B(not self.busy and (always or transports_available())
                                 and self.conf.get("OWN_TOR", "1") == "1")}
        if item_id == ID_CHECK:
            return {"label": S("Güvenliğimi kontrol et (rapor Firefox'ta açılır)")}
        if item_id == ID_LASTCHECK:
            return {"label": S(self.last_check_text()), "enabled": B(False)}
        if item_id == ID_SNI:
            return {"label": S("Bağlantıyı gizle (sahte alan adı)"),
                    "toggle-type": S("checkmark"),
                    "toggle-state": I(1 if self.conf.get("HIDE_SNI") == "1" else 0),
                    "enabled": enabled}
        if item_id in self.server_ids:
            ip = self.server_ids[item_id]
            info = self.servers.get(ip, {"host": "", "ping": None})
            works = info["ping"] is not None
            ping = f"{info['ping']:.0f} ms" if works else "çalışmıyor"
            here = "   ← şu an" if self.on and ip == self.endpoint else ""
            return {"label": S(f"{self.server_name(ip)}  ·  {ping}{here}"), "toggle-type": S("radio"),
                    "toggle-state": I(1 if ip == pinned and not tor else 0),
                    "enabled": B(works and not self.busy and not tor)}
        return {}

    def layout(self, item_id, depth):
        kids = []
        if depth != 0:
            kids = [GLib.Variant("(ia{sv}av)", self.layout(c, depth - 1))
                    for c in self.children(item_id)]
        return (item_id, self.item_props(item_id), kids)

    def on_menu_get(self, conn, sender, path, iface, prop):
        return {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }.get(prop)

    def on_menu_call(self, conn, sender, path, iface, method, params, invocation):
        args = params.unpack()
        if method == "GetLayout":
            invocation.return_value(GLib.Variant("(u(ia{sv}av))",
                                                 (self.revision, self.layout(args[0], args[1]))))
        elif method == "GetGroupProperties":
            ids = args[0] or [0, *self.main_ids(), *self.server_menu_ids()]
            invocation.return_value(GLib.Variant("(a(ia{sv}))",
                                                 ([(i, self.item_props(i)) for i in ids],)))
        elif method == "GetProperty":
            value = self.item_props(args[0]).get(args[1], GLib.Variant("s", ""))
            invocation.return_value(GLib.Variant("(v)", (value,)))
        elif method == "Event":
            invocation.return_value(None)
            self.on_event(args[0], args[1])
        elif method == "EventGroup":
            invocation.return_value(GLib.Variant("(ai)", ([],)))
            for item_id, event_id, _data, _ts in args[0]:
                self.on_event(item_id, event_id)
        elif method == "AboutToShow":
            self.on_about_to_show(args[0])
            invocation.return_value(GLib.Variant("(b)", (False,)))
        elif method == "AboutToShowGroup":
            for i in args[0]:
                self.on_about_to_show(i)
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
        else:
            invocation.return_value(None)

    def on_about_to_show(self, item_id):
        if item_id == 0:
            ok = tor_available(NetOpts(self.conf))
            if ok != self.tor_ok:
                self.tor_ok = ok
                self.update_ui()
        # Sunucu menüsü açılınca liste eskiyse arka planda yenile
        if item_id in (0, ID_SERVER_MENU):
            if time.monotonic() - self.servers_time > SERVER_LIST_MAX_AGE:
                self.fetch_servers()

    def on_event(self, item_id, event_id):
        if event_id == "opened":
            self.on_about_to_show(item_id)
        elif event_id == "clicked":
            GLib.idle_add(self.on_clicked, item_id)

    def on_clicked(self, item_id):
        if item_id == ID_QUIT:
            self.loop.quit()
        elif item_id == ID_AUTO_SWITCH:
            self.toggle_conf("AUTO_SWITCH")
        elif item_id == ID_LOGIN:
            self.toggle_conf("START_VPN_AT_LOGIN")
        elif item_id == ID_BRIDGE and not self.busy:
            self.conf["TOR_BRIDGE"] = "auto" if self.conf.get("TOR_BRIDGE") == "always" else "always"
            save_conf(self.conf)
            if self.on and self.conf.get("USE_TOR") == "1":
                self.restart_vpn()
            else:
                self.update_ui()
        elif item_id == ID_TOR and not self.busy:
            self.toggle_connection_opt("USE_TOR")
        elif item_id == ID_CHECK:
            run_detached(f'python3 -I "{CHECK_SCRIPT}"')
        elif item_id == ID_SNI and not self.busy:
            self.toggle_connection_opt("HIDE_SNI")
        elif item_id == ID_SERVER_REFRESH:
            self.fetch_servers()
            self.update_ui()
        elif self.busy:
            pass
        elif item_id == ID_START:
            self.start_vpn()
        elif item_id == ID_STOP:
            self.stop_vpn()
        elif item_id == ID_RECONNECT:
            self.restart_vpn()
        elif self.conf.get("USE_TOR") == "1" and (
                item_id == ID_SERVER_AUTO or item_id in self.server_ids):
            pass                         # Tor açıkken sunucu seçilemez
        elif item_id == ID_SERVER_AUTO:
            self.choose_server("")
        elif item_id in self.server_ids:
            self.choose_server(self.server_ids[item_id])
        return False

    def run(self):
        # kill (SIGTERM) / Ctrl+C ile düzgün kapan, PID dosyası temizlensin
        for sig in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: self.loop.quit() or False)
        self.loop.run()


def already_running():
    try:
        with open(PID_FILE) as f:
            pid = int(f.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return pid != os.getpid() and b"opera-vpn-tray" in f.read()
    except (OSError, ValueError):
        return False


if __name__ == "__main__":
    # opera-vpn.sh'nin kullandığı yardımcı: Opera giriş sunucusunun IP'sini Tor üzerinden bul
    #   python3 -I opera-vpn-tray.py --tor-resolve-api socks5h://127.0.0.1:9050
    if len(sys.argv) == 3 and sys.argv[1] == "--tor-resolve-api":
        net = NetOpts({"USE_TOR": "1", "TOR_PROXY": sys.argv[2]})
        try:
            print(socks5_resolve(net.tor_addr, API_HOST))
        except OSError as e:
            print(e, file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
    if already_running():
        sys.exit(0)
    with open(PID_FILE, "w") as f:
        f.write(str(os.getpid()))
    try:
        Tray(autostart="--autostart" in sys.argv).run()
    finally:
        try:
            with open(PID_FILE) as f:
                if f.read().strip() == str(os.getpid()):
                    os.remove(PID_FILE)
        except OSError:
            pass
