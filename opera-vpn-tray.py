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
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request

import gi
from gi.repository import Gio, GLib

HERE = os.path.dirname(os.path.realpath(__file__))
BIN = os.path.join(HERE, "opera-proxy")
STOP_SCRIPT = os.path.join(HERE, "opera-vpn-durdur.sh")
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

BUSY_TIMEOUT = 40            # sn: "bağlanıyor…" en fazla bu kadar gösterilir
HEALTH_INTERVAL = 120        # sn: otomatik değiştirme için bağlantı testi aralığı
HEALTH_URL = "https://www.gstatic.com/generate_204"
HEALTH_SLOW = 4.0            # sn: bundan yavaş cevap "yavaş" sayılır
HEALTH_FAILS = 2             # üst üste bu kadar kötü test → sunucu değiştir
SWITCH_COOLDOWN = 300        # sn: iki otomatik değişim arası en az bekleme
SERVER_LIST_MAX_AGE = 600    # sn: sunucu listesi bundan eskiyse menü açılınca yenilenir

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

# Menü öğeleri
ID_STATUS, ID_SEP1, ID_RECONNECT, ID_STOP, ID_START, ID_SEP2, ID_QUIT = 1, 2, 3, 4, 5, 6, 7
ID_SERVER_MENU, ID_SERVER_AUTO, ID_SERVER_SEP, ID_SERVER_REFRESH = 10, 11, 12, 13
ID_AUTO_SWITCH, ID_LOGIN, ID_SEP3 = 14, 15, 16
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
    conf = {"COUNTRY": "EU", "SERVER": "", "AUTO_SWITCH": "1", "START_VPN_AT_LOGIN": "0"}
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


def list_servers(country):
    """opera-proxy -list-proxies çıktısından {ip: host} döndürür (giriş bilgileri atılır)."""
    out = {}
    r = subprocess.run([BIN, "-country", country, "-list-proxies"],
                       capture_output=True, text=True, timeout=40)
    in_csv = False
    for line in r.stdout.splitlines():
        if line.startswith("host,ip_address,port"):
            in_csv = True
            continue
        if in_csv and line.count(",") == 2:
            host, ip, _port = line.split(",")
            out[ip] = host.split(".")[0]
    return out


_TLS_CTX = ssl.create_default_context()


def server_ping(ip, country="EU", tries=2):
    """Sunucuyla güvenli (TLS) bağlantı kurma süresi (ms), en iyisi.

    Sadece ping yetmiyor: Opera'nın listesinde sertifikası süresi dolmuş, çalışmayan
    sunucular da var. Sertifika doğrulanamazsa ya da ulaşılamazsa None döner.
    """
    best = None
    for _ in range(tries):
        t = time.monotonic()
        try:
            with socket.create_connection((ip, 443), timeout=3) as s:
                with _TLS_CTX.wrap_socket(s, server_hostname=f"{country.lower()}0.sec-tunnel.com"):
                    ms = (time.monotonic() - t) * 1000
                    best = ms if best is None else min(best, ms)
        except (OSError, ssl.SSLError):
            pass
    return best


def resolve(host):
    try:
        return {a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET)}
    except OSError:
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
        self.api_ips = resolve("api2.sec-tunnel.com")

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
            return f"Opera VPN: açık  ·  IP {self.ip}"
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
            ep = current_endpoint(pid, self.api_ips) or self.conf.get("SERVER")
            if ep and ep != self.endpoint:
                self.endpoint = ep
                changed = True
                if ep not in self.servers:      # listede yoksa ekle ve ölç
                    self.servers[ep] = {"host": "", "ping": None}
                    country = self.conf.get("COUNTRY", "EU")
                    threading.Thread(target=lambda: GLib.idle_add(
                        self.set_ping, ep, server_ping(ep, country)), daemon=True).start()
        if changed:
            self.update_ui()
        return True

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

    # ---- sunucu listesi ----
    def fetch_servers(self):
        if self.fetching:
            return True
        self.fetching = True
        country = self.conf.get("COUNTRY", "EU")
        known = dict(self.servers)

        def worker():
            found = {ip: info["host"] for ip, info in known.items()}
            # Adı bilinmeyenler (bağlantıdan bulunanlar) listede çıkarsa adlarını al
            for _ in range(2):            # liste her sorguda biraz değişiyor
                try:
                    found.update(list_servers(country))
                except Exception as e:
                    print("Sunucu listesi alınamadı:", e, file=sys.stderr)
            result = {ip: {"host": host, "ping": server_ping(ip, country)}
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

        def worker():
            ok = False
            try:
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({"https": PROXY, "http": PROXY}))
                t = time.monotonic()
                opener.open(HEALTH_URL, timeout=10).read()
                ok = (time.monotonic() - t) <= HEALTH_SLOW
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
        country = self.conf.get("COUNTRY", "EU")
        self.set_busy()

        def worker():
            # Sadece sertifikası geçerli, çalışan sunucular aday olur
            pings = {ip: server_ping(ip, country) for ip in candidates if ip != current}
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
        ids += [ID_SEP2, ID_SERVER_MENU, ID_AUTO_SWITCH, ID_LOGIN, ID_SEP3, ID_QUIT]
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

        if item_id == 0:
            return {"children-display": S("submenu")}
        if item_id == ID_STATUS:
            return {"label": S(self.status_text()), "enabled": B(False)}
        if item_id in (ID_SEP1, ID_SEP2, ID_SEP3, ID_SERVER_SEP):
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
            now = f"{self.server_name(self.endpoint)} · " if self.on and self.endpoint else ""
            return {"label": S(f"Sunucu: {now}{mode}"), "children-display": S("submenu")}
        if item_id == ID_SERVER_AUTO:
            return {"label": S("Otomatik (en hızlıyı seç)"), "toggle-type": S("radio"),
                    "toggle-state": I(0 if pinned else 1), "enabled": enabled}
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
        if item_id in self.server_ids:
            ip = self.server_ids[item_id]
            info = self.servers.get(ip, {"host": "", "ping": None})
            works = info["ping"] is not None
            ping = f"{info['ping']:.0f} ms" if works else "çalışmıyor"
            here = "   ← şu an" if self.on and ip == self.endpoint else ""
            return {"label": S(f"{self.server_name(ip)}  ·  {ping}{here}"), "toggle-type": S("radio"),
                    "toggle-state": I(1 if ip == pinned else 0),
                    "enabled": B(works and not self.busy)}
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
