#!/usr/bin/env python3
"""Opera VPN'in kendi Tor'u: başlatır, engel varsa otomatik köprüye geçer.

    python3 tor-yonetici.py baslat   Tor'u başlat (zaten bağlıysa dokunma); bağlanınca SOCKS
                                     adresini yazdırır. Bağlanamazsa çıkış kodu 1.
    python3 tor-yonetici.py durdur   Tor'u durdur
    python3 tor-yonetici.py durum    Durumu JSON olarak yazdır

Sistemdeki Tor servisinden ayrı, bu kullanıcıyla ve ayrı portta çalışır (sudo gerekmez,
sistem Tor'una dokunmaz). Ayarlar opera-vpn.conf'tan:
    TOR_BRIDGE=auto    önce doğrudan bağlan; bağlanamazsa (engel) köprüye geç: obfs4, snowflake
    TOR_BRIDGE=always  hep köprü kullan: internet sağlayıcın Tor kullandığını da göremez
Son başarılı yol hatırlanır ve bir sonraki sefer önce o denenir.

Köprüler Tor Browser'ın hazır (built-in) köprüleridir (tor-kopruler.json); Tor bağlandıktan
sonra liste Tor üzerinden güncellenir. Tor günlük (log) dosyası tutulmaz.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
CONF_FILE = os.path.join(HERE, "opera-vpn.conf")
BUILTIN_FILE = os.path.join(HERE, "tor-kopruler.json")
STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                     "opera-vpn", "tor")
DATA = os.path.join(STATE, "data")
TORRC = os.path.join(STATE, "torrc")
PID_FILE = os.path.join(STATE, "tor.pid")
STATUS_FILE = os.path.join(STATE, "durum.json")
BRIDGE_CACHE = os.path.join(STATE, "kopruler.json")

SOCKS_PORT = 9250       # sistem Tor'u 9050, Tor Browser 9150 kullanır
CONTROL_PORT = 9251
SOCKS_URL = f"socks5h://127.0.0.1:{SOCKS_PORT}"
MOAT_URL = "https://bridges.torproject.org/moat/circumvention/builtin"

# Her yol için en fazla bekleme (sn) ve "hiç ilerleme yoksa engel say" süresi
TIMEOUTS = {"doğrudan": (60, 25), "obfs4": (90, 45), "snowflake": (150, 90)}
TRANSPORT_BIN = {"obfs4": ("obfs4proxy", "lyrebird"), "snowflake": ("snowflake-client",)}
MODE_NAMES = {"doğrudan": "doğrudan", "obfs4": "köprü: obfs4", "snowflake": "köprü: Snowflake"}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def notify(text):
    subprocess.Popen(["notify-send", "-i", "network-vpn", "Opera VPN · Tor", text],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def load_conf():
    conf = {"TOR_BRIDGE": "auto"}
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


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ------------------------------------------------------------------ köprüler

def transport_bin(kind):
    for name in TRANSPORT_BIN[kind]:
        path = shutil.which(name) or (f"/usr/bin/{name}" if os.path.exists(f"/usr/bin/{name}") else None)
        if path:
            return path
    return None


def bridges(kind):
    for path in (BRIDGE_CACHE, BUILTIN_FILE):
        lines = (read_json(path) or {}).get(kind)
        if lines:
            return lines
    return []


def refresh_bridges_via_tor():
    """Köprü listesini Tor üzerinden günceller (sağlayıcı torproject.org'u görmez)."""
    cache = read_json(BRIDGE_CACHE) or {}
    if time.time() - cache.get("_zaman", 0) < 7 * 86400:
        return
    try:
        out = subprocess.run(["curl", "-sf", "-m", "60", "--socks5-hostname",
                              f"127.0.0.1:{SOCKS_PORT}", MOAT_URL],
                             capture_output=True, text=True, timeout=70).stdout
        d = json.loads(out)
        if d.get("obfs4"):
            write_json(BRIDGE_CACHE, {"_zaman": time.time(), "obfs4": d["obfs4"],
                                      "snowflake": d.get("snowflake", [])})
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


# ------------------------------------------------------------------ Tor süreci

def torrc_for(mode):
    lines = [
        f"SocksPort 127.0.0.1:{SOCKS_PORT}",
        f"ControlPort 127.0.0.1:{CONTROL_PORT}",
        "CookieAuthentication 1",
        f"DataDirectory {DATA}",
        f"PidFile {PID_FILE}",
        "ClientOnly 1",
        "AvoidDiskWrites 1",
        "Log notice stderr",
    ]
    if mode == "doğrudan":
        lines.append("UseBridges 0")
    else:
        lines += ["UseBridges 1",
                  f"ClientTransportPlugin {mode} exec {transport_bin(mode)}"]
        lines += [f"Bridge {b}" for b in bridges(mode)]
    return "\n".join(lines) + "\n"


def tor_pid():
    try:
        with open(PID_FILE) as f:
            pid = int(f.read().strip())
        with open(f"/proc/{pid}/comm") as f:
            return pid if f.read().strip() == "tor" else None
    except (OSError, ValueError):
        return None


def control(*commands):
    """Tor kontrol portuna komut gönderir, cevap satırlarını döndürür."""
    with open(os.path.join(DATA, "control_auth_cookie"), "rb") as f:
        cookie = f.read().hex()
    with socket.create_connection(("127.0.0.1", CONTROL_PORT), timeout=5) as s:
        f = s.makefile("rwb")
        out = []
        for cmd in (f"AUTHENTICATE {cookie}", *commands):
            f.write((cmd + "\r\n").encode())
            f.flush()
            while True:
                line = f.readline().decode(errors="replace").rstrip("\r\n")
                if not line:
                    raise OSError("kontrol bağlantısı kapandı")
                out.append(line)
                if len(line) >= 4 and line[3] == " ":
                    break
        f.write(b"QUIT\r\n")
        f.flush()
        return out


def bootstrap_progress():
    try:
        for line in control("GETINFO status/bootstrap-phase"):
            if "PROGRESS=" in line:
                return int(line.split("PROGRESS=", 1)[1].split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return None


def stop():
    pid = tor_pid()
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        for _ in range(50):
            if not tor_pid():
                break
            time.sleep(0.1)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    st = read_json(STATUS_FILE) or {}
    st.update({"running": False})
    write_json(STATUS_FILE, st)


def try_mode(mode, torrc_text=None):
    """Tor'u bu yolla başlatır; bağlanırsa True."""
    stop()
    os.makedirs(DATA, mode=0o700, exist_ok=True)
    with open(TORRC, "w") as f:
        f.write(torrc_text or torrc_for(mode))
    subprocess.Popen(["tor", "-f", TORRC], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    limit, stall = TIMEOUTS[mode]
    start = time.monotonic()
    best, best_at = 0, start
    while time.monotonic() - start < limit:
        time.sleep(1)
        if not tor_pid() and time.monotonic() - start > 5:
            log(f"  {MODE_NAMES[mode]}: Tor başlamadı")
            return False
        p = bootstrap_progress()
        if p is None:
            continue
        if p > best:
            best, best_at = p, time.monotonic()
        if p >= 100:
            return True
        if time.monotonic() - best_at > stall:     # ilerleme durdu: büyük ihtimalle engel
            break
    log(f"  {MODE_NAMES[mode]}: bağlanamadı (ilerleme %{best})")
    stop()
    return False


def plan(conf, status):
    """Denenecek yollar, sırayla."""
    always = conf.get("TOR_BRIDGE") == "always"
    order = ["obfs4", "snowflake"] if always else ["doğrudan", "obfs4", "snowflake"]
    last = status.get("last_ok")
    if last in order:                    # son çalışan yolu önce dene
        order.remove(last)
        order.insert(0, last)
    usable = []
    for m in order:
        if m != "doğrudan" and (not transport_bin(m) or not bridges(m)):
            log(f"  {MODE_NAMES[m]}: {TRANSPORT_BIN[m][0]} kurulu değil, atlanıyor")
            continue
        usable.append(m)
    return usable


def start(test_torrc=None):
    """test_torrc: {yol: torrc metni} — yalnızca testler için (engel taklidi)."""
    if not shutil.which("tor"):
        log("Tor kurulu değil: sudo apt install tor")
        return 1
    conf = load_conf()
    status = read_json(STATUS_FILE) or {}
    always = conf.get("TOR_BRIDGE") == "always"
    # Zaten bağlı ve istenen ayara uygunsa dokunma
    if tor_pid() and bootstrap_progress() == 100 and not (always and status.get("mode") == "doğrudan"):
        print(SOCKS_URL)
        return 0

    tried = []
    for mode in plan(conf, status):
        if tried and mode != "doğrudan":
            nxt = MODE_NAMES[mode]
            notify(f"Tor {MODE_NAMES[tried[-1]]} bağlanamadı (engel olabilir). "
                   f"{nxt[0].upper() + nxt[1:]} deneniyor…")
        log(f"Tor: {MODE_NAMES[mode]} deneniyor…")
        ok = try_mode(mode, (test_torrc or {}).get(mode))
        tried.append(mode)
        if ok:
            write_json(STATUS_FILE, {"running": True, "mode": mode, "last_ok": mode,
                                     "time": time.strftime("%Y-%m-%d %H:%M"),
                                     "socks": SOCKS_URL})
            if mode != "doğrudan" and tried[0] == "doğrudan":
                notify(f"Tor engelli görünüyor; {MODE_NAMES[mode]} ile bağlandı ✔")
            log(f"Tor bağlandı ({MODE_NAMES[mode]})")
            subprocess.Popen([sys.executable, "-I", os.path.realpath(__file__), "_kopru_guncelle"],
                             start_new_session=True, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            print(SOCKS_URL)
            return 0
    write_json(STATUS_FILE, {**status, "running": False, "mode": None,
                             "time": time.strftime("%Y-%m-%d %H:%M"), "error": "bağlanılamadı"})
    notify("Tor'a hiçbir yolla bağlanılamadı"
           + ("" if transport_bin("obfs4") else " (köprü için: sudo apt install obfs4proxy)"))
    return 1


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "baslat":
        return start()
    if cmd == "durdur":
        stop()
        return 0
    if cmd == "durum":
        st = read_json(STATUS_FILE) or {}
        st["running"] = bool(tor_pid())
        st["progress"] = bootstrap_progress() if st["running"] else None
        st["transports"] = {k: bool(transport_bin(k)) for k in TRANSPORT_BIN}
        print(json.dumps(st, ensure_ascii=False, indent=1))
        return 0
    if cmd == "_kopru_guncelle":
        refresh_bridges_via_tor()
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
