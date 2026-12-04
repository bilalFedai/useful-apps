#!/usr/bin/env python3
"""Opera VPN güvenlik kontrolü.

    python3 guvenlik-kontrolu.py           Etkileşimli: test sayfasını varsayılan tarayıcıda ve
                                           Firefox'ta açar, sonuçları karşılaştıran rapor gösterir
    python3 guvenlik-kontrolu.py --sessiz  Otomatik (simge çalıştırır): görünmez Firefox ile
                                           korumaların hâlâ çalıştığını test eder, silinmiş
                                           Firefox ayarlarını yeniden uygular, yalnızca sorun
                                           varsa bildirim gönderir

Test sayfası yalnızca bu bilgisayara açık (127.0.0.1) geçici bir sunucudan verilir; adresinde
rastgele bir anahtar vardır ve 10 dakika sonra kapanır. Sonuçlar hiçbir yere gönderilmez.
Son otomatik kontrolün sonucu: ~/.local/state/opera-vpn/son-kontrol.json
"""
import html
import importlib.util
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.realpath(__file__))
PROXY = "http://127.0.0.1:18080"
CONF_FILE = os.path.join(HERE, "opera-vpn.conf")
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                         "opera-vpn")
STATE_FILE = os.path.join(STATE_DIR, "son-kontrol.json")
IP_APIS = ("https://ipwho.is/", "https://get.geojs.io/v1/ip/geo.json",
           "https://api.ipify.org?format=json")
UTC_ZONES = {"UTC", "Etc/UTC", "Etc/GMT", "GMT", "Atlantic/Reykjavik", "Africa/Abidjan"}
WAIT_BROWSERS = 60          # sn: tarayıcılardan sonuç bekleme süresi
SERVER_LIFETIME = 600       # sn: rapor sayfası bu kadar açık kalır


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ff = load_module("firefox_gizlilik", "firefox-gizlilik.py")


def load_conf():
    conf = {"USE_TOR": "0", "HIDE_SNI": "1"}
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


def notify(text):
    subprocess.Popen(["notify-send", "-i", "network-vpn", "Opera VPN güvenlik", text],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ ağ bilgileri

def ip_info(via_proxy):
    """IP, ülke, şehir, internet sağlayıcısı, IP'ye göre saat dilimi."""
    handlers = [urllib.request.ProxyHandler({"https": PROXY, "http": PROXY} if via_proxy else {})]
    opener = urllib.request.build_opener(*handlers)
    for url in IP_APIS:
        try:
            with opener.open(url, timeout=20) as r:
                j = json.load(r)
            if not j.get("ip"):          # ör. {"success": false, "message": "Rate limit exceeded"}
                continue
            tz = j.get("timezone")
            return {
                "ip": j.get("ip"), "country": j.get("country"), "city": j.get("city"),
                "isp": (j.get("connection") or {}).get("isp") or j.get("organization_name") or "",
                "tz": tz.get("id") if isinstance(tz, dict) else (tz or ""),
            }
        except Exception:
            continue
    return None


def proxy_pid():
    r = subprocess.run(["pgrep", "-x", "opera-proxy"], capture_output=True, text=True)
    return int(r.stdout.split()[0]) if r.stdout.strip() else None


def proxy_connections(pid):
    """opera-proxy'nin dışarıya açtığı bağlantılar: {'yerel': n, 'opera': n, 'diğer': [ip…]}"""
    r = subprocess.run(["ss", "-tnpH", "state", "established"], capture_output=True, text=True)
    out = {"yerel": 0, "opera": 0, "diğer": []}
    for line in r.stdout.splitlines():
        if f"pid={pid}," not in line:
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        local_port = parts[2].rpartition(":")[2]
        peer = parts[3].rpartition(":")[0].strip("[]")
        if local_port == "18080":           # tarayıcıların proxy'ye bağlantısı, dışarı değil
            continue
        if peer.startswith("127.") or peer == "::1":
            out["yerel"] += 1
        elif peer.startswith("77.111."):
            out["opera"] += 1
        else:
            out["diğer"].append(peer)
    return out


def running_firefox_locale():
    """Çalışan Firefox'un LC_TIME değeri (yoksa None)."""
    r = subprocess.run(["pgrep", "-x", "firefox"], capture_output=True, text=True)
    for pid in r.stdout.split():
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                for item in f.read().split(b"\0"):
                    if item.startswith(b"LC_TIME="):
                        return item.split(b"=", 1)[1].decode()
            return os.environ.get("LANG", "")
        except OSError:
            continue
    return None


def default_browser():
    r = subprocess.run(["xdg-settings", "get", "default-web-browser"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def firefox_desktop_id():
    for d in (ff.DESKTOP_DIR, "/var/lib/snapd/desktop/applications", "/usr/share/applications"):
        for name in ("firefox_firefox.desktop", "firefox.desktop", "firefox-esr.desktop"):
            if os.path.exists(os.path.join(d, name)):
                return name
    return None


def browser_name(desktop_id):
    n = desktop_id.lower()
    for key, name in (("brave", "Brave"), ("firefox", "Firefox"), ("chrom", "Chrome/Chromium"),
                      ("opera", "Opera"), ("vivaldi", "Vivaldi"), ("edge", "Edge")):
        if key in n:
            return name
    return desktop_id.replace(".desktop", "") or "Varsayılan tarayıcı"


# ------------------------------------------------------------------ test sayfası

TEST_PAGE = """<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Güvenlik testi</title>
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:640px;margin:4rem auto;padding:0 1rem;
color:#1b1b1b;background:#fafafa}@media(prefers-color-scheme:dark){body{color:#eee;background:#1b1b1b}}
#s{font-size:1.25rem}</style></head><body>
<h1>Opera VPN güvenlik testi</h1><p id="s">Bu tarayıcının sitelere gösterdikleri toplanıyor…</p>
<script>
const B = new URLSearchParams(location.search).get("b");
async function netInfo() {
  const errors = [];
  for (const u of %(apis)s) {
    try {
      const ctl = new AbortController(); setTimeout(() => ctl.abort(), 25000);
      const j = await (await fetch(u, {cache: "no-store", signal: ctl.signal})).json();
      if (!j.ip) throw new Error(j.message || "cevapta IP yok");   // ör. istek sınırı
      const tz = j.timezone;
      return {ip: j.ip, country: j.country, city: j.city,
              isp: (j.connection && j.connection.isp) || j.organization_name || "",
              tz: (tz && tz.id) || (typeof tz === "string" ? tz : "")};
    } catch (e) { errors.push(new URL(u).host + ": " + e); }
  }
  return {error: errors.join(" · ")};
}
function webrtc() {
  if (typeof RTCPeerConnection === "undefined") return Promise.resolve({available: false});
  return new Promise(res => {
    const ips = new Set(); let pc;
    try { pc = new RTCPeerConnection({iceServers: [{urls: "stun:stun.l.google.com:19302"}]}); }
    catch (e) { return res({available: false}); }
    pc.createDataChannel("t");
    pc.onicecandidate = e => {
      if (!e.candidate) return;
      const m = / ([0-9a-fA-F.:]+) \\d+ typ srflx/.exec(e.candidate.candidate);
      if (m) ips.add(m[1]);
    };
    pc.createOffer().then(o => pc.setLocalDescription(o)).catch(() => {});
    setTimeout(() => { try { pc.close(); } catch (e) {} res({available: true, ips: [...ips]}); }, 5000);
  });
}
(async () => {
  const ro = Intl.DateTimeFormat().resolvedOptions();
  const [net, rtc] = await Promise.all([netInfo(), webrtc()]);
  const data = {
    ua: navigator.userAgent, tz: ro.timeZone, offset: new Date().getTimezoneOffset(),
    locale: ro.locale, languages: navigator.languages, screen: screen.width + "x" + screen.height,
    cores: navigator.hardwareConcurrency, memory: navigator.deviceMemory ?? null,
    geo: "geolocation" in navigator, battery: typeof navigator.getBattery === "function",
    net: net, webrtc: rtc
  };
  await fetch("sonuc?b=" + encodeURIComponent(B), {method: "POST", body: JSON.stringify(data)});
  if (B !== "firefox") {     // rapor yalnızca Firefox'ta açılır
    document.getElementById("s").textContent =
      "Gönderildi ✓  Rapor Firefox'ta açılacak, bu sekmeyi kapatabilirsin.";
    return;
  }
  document.getElementById("s").textContent = "Gönderildi ✓  Rapor hazırlanıyor…";
  for (;;) {
    await new Promise(r => setTimeout(r, 1500));
    try { if ((await (await fetch("durum")).json()).ready) { location.href = "rapor"; return; } }
    catch (e) {}
  }
})();
</script></body></html>
""" % {"apis": json.dumps(list(IP_APIS))}


class Session:
    def __init__(self):
        self.token = secrets.token_urlsafe(16)
        self.results = {}
        self.expected = []
        self.report_html = None
        self.lock = threading.Lock()
        self.got = threading.Event()

    def handler(self):
        session = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="text/html; charset=utf-8"):
                data = body.encode() if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _route(self):
                u = urlparse(self.path)
                prefix = f"/t/{session.token}/"
                if not u.path.startswith(prefix):
                    return None, None
                return u.path[len(prefix):], parse_qs(u.query)

            def do_GET(self):
                route, _ = self._route()
                if route == "test":
                    self._send(200, TEST_PAGE)
                elif route == "durum":
                    self._send(200, json.dumps({"ready": session.report_html is not None}),
                               "application/json")
                elif route == "rapor":
                    body = session.report_html or "<meta http-equiv=refresh content=2>Hazırlanıyor…"
                    self._send(200, body)
                else:
                    self._send(404, "yok")

            def do_POST(self):
                route, q = self._route()
                length = int(self.headers.get("Content-Length") or 0)
                if route != "sonuc" or not 0 < length <= 65536:
                    return self._send(400, "hatalı")
                try:
                    data = json.loads(self.rfile.read(length))
                except ValueError:
                    return self._send(400, "hatalı")
                name = (q.get("b") or ["?"])[0]
                with session.lock:
                    session.results[name] = data
                    if all(b in session.results for b in session.expected):
                        session.got.set()
                self._send(200, "{}", "application/json")
        return H


def start_server(session):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), session.handler())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/t/{session.token}/"


# ------------------------------------------------------------------ değerlendirme

OK, WARN, BAD, INFO = "ok", "warn", "bad", "info"
ICON = {OK: "✅", WARN: "⚠️", BAD: "❌", INFO: "ℹ️"}


def judge_browser(r, real, vpn_expected):
    """Bir tarayıcının sonuçlarını [(başlık, durum, açıklama)] olarak değerlendirir."""
    rows = []
    net = r.get("net") or {}
    real_ip = (real or {}).get("ip")
    ip = net.get("ip")
    where = ", ".join(x for x in (net.get("city"), net.get("country")) if x)
    if not ip:
        rows.append(("IP adresi", WARN, "IP öğrenilemedi"
                     + (f" ({net['error']})" if net.get("error") else "")))
        uses_vpn = False
    elif real_ip and ip == real_ip:
        uses_vpn = False
        rows.append(("IP adresi", BAD if vpn_expected else WARN,
                     f"{ip} · {where} · {net.get('isp', '')} — gerçek IP'n görünüyor, VPN kullanılmıyor"
                     + (" (FoxyProxy kapalı olabilir)" if vpn_expected else "")))
    else:
        uses_vpn = True
        rows.append(("IP adresi", OK, f"{ip} · {where} · {net.get('isp', '')} — VPN üzerinden"))

    w = r.get("webrtc") or {}
    leaked = [x for x in w.get("ips", []) if real_ip and x == real_ip]
    if not w.get("available"):
        rows.append(("WebRTC", OK, "kapalı — gerçek IP sızamaz"))
    elif leaked:
        rows.append(("WebRTC", BAD if uses_vpn or vpn_expected else WARN,
                     f"gerçek IP'n ({leaked[0]}) WebRTC ile görünüyor"))
    else:
        rows.append(("WebRTC", WARN, "açık; bu testte gerçek IP sızmadı ama kapatmak daha güvenli"))

    tz = r.get("tz", "")
    real_tz = (real or {}).get("tz", "")
    if tz in UTC_ZONES or r.get("offset") == 0 and tz not in (real_tz,):
        rows.append(("Saat dilimi (JavaScript)", OK, f"{tz} — UTC, gerçek konumu göstermiyor"))
    elif real_tz and tz == real_tz:
        rows.append(("Saat dilimi (JavaScript)", BAD if uses_vpn or vpn_expected else WARN,
                     f"{tz} — gerçek konumunu gösteriyor"
                     + (", IP'nin ülkesiyle uyuşmadığı için VPN kullandığın da anlaşılır"
                        if uses_vpn else "")))
    else:
        rows.append(("Saat dilimi (JavaScript)", WARN, tz))

    loc = r.get("locale", "")
    rows.append(("Bölge biçimi (locale)", OK if loc == "en-US" else WARN,
                 loc + ("" if loc == "en-US" else " — en-US değil; nadir değerler seni ayırt ettirir")))
    langs = ", ".join(r.get("languages") or [])
    rows.append(("Dil", OK if langs.startswith("en-US") and "tr" not in langs else WARN, langs))
    scr = r.get("screen", "")
    rows.append(("Ekran", OK if scr == "1920x1080" else WARN,
                 scr + (" — yaygın değer" if scr == "1920x1080" else " — gerçek ekran boyutun")))
    rows.append(("Konum API'si", WARN if r.get("geo") else OK,
                 "açık (izin sorar)" if r.get("geo") else "kapalı"))
    rows.append(("Pil bilgisi", WARN if r.get("battery") else OK,
                 "açık" if r.get("battery") else "kapalı"))
    mem = r.get("memory")
    rows.append(("Donanım", INFO, f"{r.get('cores')} çekirdek" + (f", {mem} GB bellek" if mem else "")))
    ua = r.get("ua", "")
    if vpn_expected and "Firefox/" in ua:   # firefox-gizlilik.py kimliği Windows 11 yapar
        win = "Windows NT" in ua
        rows.append(("Tarayıcı kimliği", OK if win else WARN,
                     ua + ("" if win else " — Linux görünüyor; firefox-gizlilik.py uygulandıysa "
                                          "Firefox'u tamamen kapatıp yeniden aç")))
    else:
        rows.append(("Tarayıcı kimliği", INFO, ua))
    return rows


def vpn_checks(conf, real, vpn):
    rows = []
    pid = proxy_pid()
    tor = conf.get("USE_TOR") == "1"
    if not pid:
        rows.append(("VPN", WARN, "kapalı"))
        return rows
    if vpn and vpn.get("ip"):
        rows.append(("VPN çıkışı", OK if not real or vpn["ip"] != real.get("ip") else BAD,
                     f"{vpn['ip']} · {vpn.get('city') or ''} {vpn.get('country') or ''} · {vpn.get('isp', '')}"))
    else:
        rows.append(("VPN çıkışı", BAD, "VPN üzerinden internete çıkılamadı"))
    c = proxy_connections(pid)
    if tor:
        if c["opera"] or c["diğer"]:
            rows.append(("Tor sızıntısı", BAD,
                         f"opera-proxy Tor dışına bağlanıyor: {c['opera']} Opera, "
                         f"{', '.join(c['diğer']) or '-'} — Opera gerçek IP'ni görebilir"))
        else:
            rows.append(("Tor", OK, f"açık — opera-proxy'nin {c['yerel']} bağlantısının hepsi Tor'a, "
                                    "Opera gerçek IP'ni görmüyor"))
        if conf.get("OWN_TOR", "1") == "1":
            st_path = os.path.join(STATE_DIR, "tor", "durum.json")
            try:
                with open(st_path) as f:
                    mode = json.load(f).get("mode")
            except (OSError, ValueError):
                mode = None
            if mode in ("obfs4", "snowflake"):
                rows.append(("Tor bağlantı yolu", OK, f"köprü ({mode}) — internet sağlayıcın "
                                                      "Tor kullandığını göremez"))
            elif mode == "doğrudan":
                rows.append(("Tor bağlantı yolu", INFO, "doğrudan — internet sağlayıcın Tor "
                             "kullandığını görebilir (menüden 'hep köprü kullan' açılabilir)"))
    else:
        rows.append(("Tor", INFO, "kapalı — Opera gerçek IP'ni görüyor (menüden açılabilir)"))
    rows.append(("Sahte alan adı", OK if conf.get("HIDE_SNI", "1") == "1" else INFO,
                 "açık — internet sağlayıcın 'Opera VPN' adını görmüyor"
                 if conf.get("HIDE_SNI", "1") == "1" else "kapalı"))
    return rows


def firefox_protection_checks(repair):
    """Firefox ayarları yerinde mi? repair=True ise eksikleri yeniden uygular."""
    rows, repaired = [], False
    profiles = ff.profiles()
    if not profiles:
        return rows, repaired
    enabled = ff.protection_enabled()
    missing = [p for p in profiles if not ff.is_current(p)]   # yok ya da eski (Firefox güncellendi)
    launcher = bool(ff.our_launchers())
    if enabled and repair and (missing or not launcher):
        with open(os.devnull, "w") as devnull:
            old = sys.stdout
            sys.stdout = devnull
            try:
                for p in missing:
                    ff.apply(p)
                if not launcher:
                    ff.apply_launchers()
            finally:
                sys.stdout = old
        repaired = True
        missing, launcher = [], bool(ff.our_launchers())
    if not enabled:
        rows.append(("Firefox ayarları", INFO, "uygulanmamış (python3 firefox-gizlilik.py)"))
        return rows, repaired
    rows.append(("Firefox ayarları", BAD if missing else OK,
                 f"{len(profiles) - len(missing)}/{len(profiles)} profilde"
                 + (" — yeniden uygulandı" if repaired else "")))
    rows.append(("Firefox başlatıcısı (en_US)", OK if launcher else BAD,
                 "yerinde" if launcher else "eksik"))
    lc = running_firefox_locale()
    if lc is not None:
        good = lc.lower().startswith("en_us")
        rows.append(("Çalışan Firefox", OK if good else WARN,
                     f"bölge {lc}" + ("" if good else " — eski başlatıcıyla açılmış, Firefox'u "
                                      "tamamen kapatıp (Ctrl+Q) dock'tan aç")))
    return rows, repaired


# ------------------------------------------------------------------ rapor

def render_report(sections, title_note):
    def table(rows):
        out = []
        for name, state, text in rows:
            out.append(f"<tr class={state}><td class=i>{ICON[state]}</td><th>{html.escape(name)}</th>"
                       f"<td>{html.escape(str(text))}</td></tr>")
        return "<table>" + "".join(out) + "</table>"

    body = []
    for heading, rows in sections:
        bad = sum(1 for r in rows if r[1] == BAD)
        warn = sum(1 for r in rows if r[1] == WARN)
        summary = ("✅ sorun yok" if not bad and not warn
                   else f"{'❌ ' + str(bad) + ' sorun' if bad else ''} {'⚠️ ' + str(warn) + ' uyarı' if warn else ''}")
        body.append(f"<section><h2>{html.escape(heading)} <small>{summary}</small></h2>{table(rows)}</section>")
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Güvenlik raporu</title>
<style>
:root{{--bg:#f7f7f5;--card:#fff;--fg:#1d1d1b;--mute:#6b6b66;--line:#e6e6e1;
--ok:#1f7a3a;--warn:#9a6700;--bad:#b3261e}}
@media(prefers-color-scheme:dark){{:root{{--bg:#161615;--card:#1f1f1d;--fg:#ececea;--mute:#a3a39d;
--line:#2f2f2c;--ok:#5cc27a;--warn:#e0b341;--bad:#ff7b72}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:980px;margin:0 auto;padding:2rem 1.25rem 4rem}}
h1{{font-size:1.6rem;margin:0 0 .25rem}} .note{{color:var(--mute);margin:0 0 1.5rem}}
section{{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:1rem 1.25rem;margin:0 0 1rem}}
h2{{font-size:1.1rem;margin:.25rem 0 .75rem}} h2 small{{font-weight:400;color:var(--mute);margin-left:.5rem}}
table{{width:100%;border-collapse:collapse}} th,td{{text-align:left;padding:.45rem .5rem;
border-top:1px solid var(--line);vertical-align:top}} tr:first-child th,tr:first-child td{{border-top:0}}
th{{width:13rem;font-weight:600}} td.i{{width:1.6rem}} td{{overflow-wrap:anywhere}}
tr.bad th,tr.bad td:last-child{{color:var(--bad)}} tr.warn td:last-child{{color:var(--warn)}}
</style></head><body><main><h1>Opera VPN güvenlik raporu</h1>
<p class=note>{html.escape(title_note)}</p>{''.join(body)}</main></body></html>"""


def save_state(ok, problems, extra=None):
    os.makedirs(STATE_DIR, exist_ok=True)
    state = {"time": time.strftime("%Y-%m-%d %H:%M"), "ok": ok, "problems": problems,
             "firefox_version": ff.firefox_version(), **(extra or {})}
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


def problems_of(sections):
    return [f"{h}: {n}" for h, rows in sections for n, s, _ in rows if s == BAD]


# ------------------------------------------------------------------ etkileşimli

# Başka bir snap uygulamasının (ör. VS Code) içinden başlatılınca devralınan ortam
# değişkenleri tarayıcıları açan araçları (gtk-launch, xdg-open) bozabiliyor: temizle.
_SNAP_VARS = ("LD_LIBRARY_PATH", "LOCPATH", "GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE",
              "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "GIO_MODULE_DIR",
              "GSETTINGS_SCHEMA_DIR", "GIO_LAUNCHED_DESKTOP_FILE", "GIO_LAUNCHED_DESKTOP_FILE_PID")


def clean_env(extra=None):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("SNAP") and k not in _SNAP_VARS}
    for var in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        for k, v in os.environ.items():
            if k.startswith(var + "_") and k.endswith("_SNAP_ORIG"):
                env[var] = v
                env.pop(k, None)
    env.update(extra or {})
    return env


def locale_env():
    return dict(part.split("=", 1) for part in ff.LOCALE_ENV.split())


def launch(cmd, env=None):
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env=env or clean_env())


def open_in_firefox(url):
    """Firefox açıksa yeni sekmede, kapalıysa en_US bölge ayarıyla açar."""
    launch(["firefox", "--new-tab", url], env=clean_env(locale_env()))


def interactive():
    conf = load_conf()
    session = Session()
    srv, base = start_server(session)

    default = default_browser()
    default_is_ff = "firefox" in default.lower()
    ff_id = firefox_desktop_id()
    if default_is_ff or not default:
        session.expected = ["firefox"] if ff_id or default_is_ff else []
    else:
        session.expected = ["varsayılan"] + (["firefox"] if ff_id else [])

    if "varsayılan" in session.expected:
        launch(["xdg-open", base + "test?b=varsayılan"])
    if "firefox" in session.expected:
        open_in_firefox(base + "test?b=firefox")
    notify("Güvenlik kontrolü başladı: tarayıcılarda test sekmesi açılıyor…")

    real = ip_info(False)
    vpn = ip_info(True) if proxy_pid() else None
    session.got.wait(WAIT_BROWSERS)

    sections = [("VPN", vpn_checks(conf, real, vpn))]
    fp_rows, _ = firefox_protection_checks(repair=False)
    if fp_rows:
        sections.append(("Firefox korumaları", fp_rows))
    names = {"firefox": "Firefox (VPN'li olması beklenen)",
             "varsayılan": f"{browser_name(default)} (varsayılan tarayıcı)"}
    for key in session.expected:
        r = session.results.get(key)
        if r is None:
            sections.append((names[key], [("Sonuç", WARN, f"{WAIT_BROWSERS} sn içinde cevap gelmedi")]))
        else:
            sections.append((names[key], judge_browser(r, real, vpn_expected=(key == "firefox"))))

    note = (f"{time.strftime('%d.%m.%Y %H:%M')} · Gerçek IP: "
            f"{(real or {}).get('ip', '?')} ({(real or {}).get('city', '')}, {(real or {}).get('isp', '')})")
    session.report_html = render_report(sections, note)
    bad = problems_of(sections)
    notify("Güvenlik raporu hazır: " + ("sorun yok ✅" if not bad else f"{len(bad)} sorun ❌"))
    if "firefox" not in session.results:   # Firefox sekmesi rapora geçemiyorsa raporu ayrıca aç
        open_in_firefox(base + "rapor") if ff_id else launch(["xdg-open", base + "rapor"])
    time.sleep(SERVER_LIFETIME)
    srv.shutdown()


# ------------------------------------------------------------------ sessiz (otomatik)

def headless_firefox_test(session, base, vpn_on):
    """Kullanıcının ayarlarıyla aynı, geçici bir profille görünmez Firefox testi."""
    if not shutil.which("firefox"):
        return None
    snap = os.path.isdir(os.path.expanduser("~/snap/firefox"))
    root = (os.path.expanduser("~/snap/firefox/common") if snap
            else os.path.join(os.path.expanduser("~/.cache"), "opera-vpn"))
    prof = os.path.join(root, "opera-vpn-kontrol")
    shutil.rmtree(prof, ignore_errors=True)
    os.makedirs(prof)
    prefs = ff.prefs()
    prefs.update({
        "browser.shell.checkDefaultBrowser": False, "browser.aboutwelcome.enabled": False,
        "datareporting.policy.dataSubmissionEnabled": False,
        "toolkit.telemetry.reportingpolicy.firstRun": False,
    })
    if vpn_on:   # FoxyProxy yerine doğrudan proxy ayarı
        prefs.update({"network.proxy.type": 1, "network.proxy.http": "127.0.0.1",
                      "network.proxy.http_port": 18080, "network.proxy.ssl": "127.0.0.1",
                      "network.proxy.ssl_port": 18080})
    with open(os.path.join(prof, "user.js"), "w") as f:
        f.write("\n".join(ff.pref_line(k, v) for k, v in prefs.items()) + "\n")
    env = clean_env(locale_env())
    p = subprocess.Popen(["firefox", "--headless", "--no-remote", "--profile", prof,
                          base + "test?b=gorunmez"], env=env, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        session.got.wait(90)
    finally:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
        shutil.rmtree(prof, ignore_errors=True)
    return session.results.get("gorunmez")


def silent():
    conf = load_conf()
    real = ip_info(False)
    vpn_on = proxy_pid() is not None
    vpn = ip_info(True) if vpn_on else None
    sections = [("VPN", vpn_checks(conf, real, vpn))]
    fp_rows, repaired = firefox_protection_checks(repair=True)
    if fp_rows:
        sections.append(("Firefox korumaları", fp_rows))

    if ff.protection_enabled():
        session = Session()
        session.expected = ["gorunmez"]
        srv, base = start_server(session)
        r = headless_firefox_test(session, base, vpn_on)
        srv.shutdown()
        if r is None:
            sections.append(("Firefox testi", [("Sonuç", WARN, "görünmez Firefox testi yapılamadı")]))
        else:
            rows = [row for row in judge_browser(r, real, vpn_expected=vpn_on)
                    if row[0] in ("IP adresi", "WebRTC", "Saat dilimi (JavaScript)",
                                  "Bölge biçimi (locale)", "Konum API'si",
                                  "Tarayıcı kimliği")]
            # Bölge biçimi bu testte zorunlu: ayar etkisiz kaldıysa sorun say
            rows = [(n, BAD if n == "Bölge biçimi (locale)" and s == WARN else s, t)
                    for n, s, t in rows]
            sections.append((f"Firefox {ff.firefox_version() or ''} testi", rows))

    bad = problems_of(sections)
    save_state(not bad, bad, {"repaired": repaired})
    if repaired:
        notify("Firefox gizlilik ayarları eksik ya da eskiydi, yeniden uygulandı. "
               "Etkili olması için Firefox'u yeniden başlat.")
    if bad:
        notify("Güvenlik kontrolü sorun buldu ❌\n" + "\n".join(bad[:5])
               + "\nAyrıntı için menüden 'Güvenliğimi kontrol et'.")
    for h, rows in sections:
        print(f"== {h}")
        for n, s, t in rows:
            print(f"  {ICON[s]} {n}: {t}")
    return 0 if not bad else 1


if __name__ == "__main__":
    if "--sessiz" in sys.argv:
        sys.exit(silent())
    if len(sys.argv) > 1 and sys.argv[1] not in ("--sessiz",):
        print(__doc__)
        sys.exit(1)
    interactive()
