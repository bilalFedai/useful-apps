#!/usr/bin/env python3
"""Firefox'a gizlilik ayarları uygular / geri alır (user.js ile).

    python3 firefox-gizlilik.py            Uygula (önce profil ayarları yedeklenir)
    python3 firefox-gizlilik.py --geri-al  Eski haline döndür (Firefox kapalı olmalı)
    python3 firefox-gizlilik.py --durum    Hangi profillerde uygulandığını göster

Ne yapar: VPN açıkken siteler IP'ni Opera'nın (Avrupa) adresi olarak görür ama
JavaScript saat dilimini (Europe/Istanbul) ve dilini gösterir; bu hem nereden
bağlandığını hem de VPN kullandığını ele verir. Bu ayarlar sitelere saat dilimini
UTC, dili İngilizce (ABD) gösterir, konum izni sorulmasını kapatır ve gerçek IP'yi
sızdırabilen WebRTC'yi kapatır. Tarayıcı kimliğini (User-Agent) Windows 11 Firefox'u
olarak gösterir.

Ayrıca Firefox'u bölgesel biçimleri en_US olacak şekilde başlatan kişisel bir başlatıcı
kurar; yoksa sistem bölge ayarı (ör. nadir görülen en-BW) sitelere sızar.

Bedeli: sitelerde saatler UTC ve ABD biçiminde görünebilir, siteler İngilizce açılabilir,
indirme sayfaları Linux yerine Windows sürümünü önerebilir.
Snap, deb ve yeni (~/.config/mozilla) Firefox kurulumlarındaki tüm profillere uygulanır.
"""
import configparser
import os
import re
import shutil
import subprocess
import sys
import time

BEGIN = "// --- opera-vpn gizlilik ayarları: başlangıç ---"
END = "// --- opera-vpn gizlilik ayarları: bitiş ---"
BACKUP_PREFIX = "opera-vpn-yedek-"

PREFS = {
    # Parmak izi koruması + saat dilimini UTC, tarih/sayı biçimini en-US göster
    "privacy.fingerprintingProtection": True,
    "privacy.fingerprintingProtection.overrides": "+JSDateTimeUTC,+JSLocale",
    "javascript.use_us_english_locale": True,
    # Sitelere gönderilen dil başlığı (Accept-Language)
    "intl.accept_languages": "en-US, en",
    # Konum API'si kapalı
    "geo.enabled": False,
    # WebRTC gerçek IP'yi sızdırabilir
    "media.peerconnection.enabled": False,
    "media.peerconnection.ice.proxy_only_if_behind_proxy": True,
    # Şifresiz bağlantı yok
    "dom.security.https_only_mode": True,
}

# Tarayıcı kimliği (User-Agent) Windows 11 gibi görünsün: Linux kullananlar azınlıkta,
# Windows'ta daha kalabalığın içinde kalınır. Windows 11 de kendini "Windows NT 10.0"
# diye tanıtır (Firefox ve Chrome bu sürüm numarasını dondurdu). Satırdaki Firefox sürümü
# kurulu Firefox'tan alınır; sürüm tutmazsa sitenin gördüğü özelliklerle çelişir, bu
# yüzden guvenlik-kontrolu.py --sessiz Firefox güncellenince satırı yeniler.
WINDOWS_OSCPU = "Windows NT 10.0; Win64; x64"
UA_KEYS = ("general.useragent.override", "general.platform.override",
           "general.oscpu.override", "general.appversion.override")
APPLICATION_INI = ("/snap/firefox/current/usr/lib/firefox/application.ini",
                   "/usr/lib/firefox/application.ini", "/usr/lib/firefox-esr/application.ini")


def firefox_version():
    for path in APPLICATION_INI:
        try:
            with open(path) as f:
                for line in f:
                    if line.startswith("Version="):
                        return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return None


def ua_prefs():
    """Kurulu Firefox sürümüyle Windows 11 tarayıcı kimliği; sürüm bulunamazsa boş."""
    major = (firefox_version() or "").split(".")[0]
    if not major.isdigit():
        return {}
    return {
        "general.useragent.override":
            f"Mozilla/5.0 ({WINDOWS_OSCPU}; rv:{major}.0) Gecko/20100101 Firefox/{major}.0",
        "general.platform.override": "Win32",
        "general.oscpu.override": WINDOWS_OSCPU,
        "general.appversion.override": "5.0 (Windows)",
    }


def prefs():
    """Uygulanacak tüm ayarlar (sabitler + o anki Firefox sürümüne göre kimlik)."""
    return {**PREFS, **ua_prefs()}


def block():
    return "\n".join([BEGIN, *(pref_line(k, v) for k, v in prefs().items()), END]) + "\n"


def is_current(profile):
    """Profilde ayarlar var ve kurulu Firefox sürümüne göre güncel mi?"""
    return block() in read(os.path.join(profile, "user.js"))

# Firefox, JavaScript'in tarih/sayı biçimi (Intl) için sistemin bölge ayarını kullanır ve
# bunu hiçbir Firefox ayarı değiştiremez (resistFingerprinting bile). Sistem bölgesi ör.
# en_BW (Botsvana) ise siteler "en-BW" görür: nadir olduğu için seni ayırt ettirir.
# Çözüm: Firefox'u bölgesel biçimler en_US olacak şekilde başlatan kişisel bir başlatıcı
# (~/.local/share/applications altında; sistemdeki dosyaya dokunulmaz). Arayüz dili
# (LC_MESSAGES) değişmez.
LOCALE = "en_US.UTF-8"
LOCALE_ENV = " ".join(f"{v}={LOCALE}" for v in
                      ("LC_TIME", "LC_NUMERIC", "LC_MONETARY", "LC_MEASUREMENT", "LC_PAPER"))
DESKTOP_MARK = "# opera-vpn: Firefox'u en_US bölgesel biçimleriyle başlatır (firefox-gizlilik.py)"
DESKTOP_SOURCES = [
    "/var/lib/snapd/desktop/applications/firefox_firefox.desktop",   # snap
    "/usr/share/applications/firefox.desktop",                        # deb / PPA
    "/usr/share/applications/firefox-esr.desktop",
]
DESKTOP_DIR = os.path.expanduser("~/.local/share/applications")

# Korumanın açık olduğu bilgisi: otomatik kontrol (guvenlik-kontrolu.py --sessiz) yalnızca
# bu "1" iken silinmiş ayarları yeniden uygular; --geri-al bunu "0" yapar.
STATE_FILE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                          "opera-vpn", "firefox-koruma")


def set_protection(on):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        f.write("1\n" if on else "0\n")


def protection_enabled():
    try:
        with open(STATE_FILE) as f:
            return f.read().strip() == "1"
    except OSError:   # eski kurulum: işaret dosyası yok, profillere bak
        return any(BEGIN in read(os.path.join(p, "user.js")) for p in profiles())

ROOTS = [
    "~/snap/firefox/common/.mozilla/firefox",   # Ubuntu (snap)
    "~/.mozilla/firefox",                       # deb / Mozilla PPA
    "~/.config/mozilla/firefox",                # yeni Firefox sürümleri
]


def js_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def pref_line(key, value):
    return f'user_pref("{key}", {js_value(value)});'


def profiles():
    """Var olan tüm Firefox profil klasörleri."""
    found = []
    for root in ROOTS:
        root = os.path.expanduser(root)
        ini = os.path.join(root, "profiles.ini")
        if not os.path.exists(ini):
            continue
        cp = configparser.RawConfigParser()
        cp.read(ini)
        for sec in cp.sections():
            if not sec.startswith("Profile") or not cp.has_option(sec, "Path"):
                continue
            path = cp.get(sec, "Path")
            if cp.get(sec, "IsRelative", fallback="1") == "1":
                path = os.path.join(root, path)
            if os.path.isdir(path) and os.path.realpath(path) not in map(os.path.realpath, found):
                found.append(path)
    return found


def firefox_running():
    return subprocess.run(["pgrep", "-x", "firefox|firefox-bin"],
                          stdout=subprocess.DEVNULL).returncode == 0


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def strip_block(text):
    return re.sub(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", "", text, flags=re.S)


def apply(profile):
    user_js = os.path.join(profile, "user.js")
    current = read(user_js)
    if BEGIN not in current:   # yalnızca ilk uygulamada yedekle (geri alma bu yedeğe döner)
        backup = os.path.join(profile, BACKUP_PREFIX + time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(backup)
        for name in ("prefs.js", "user.js"):
            src = os.path.join(profile, name)
            if os.path.exists(src):
                shutil.copy2(src, backup)
        print(f"  yedek: {backup}")
    text = strip_block(current)
    if text and not text.endswith("\n"):
        text += "\n"
    with open(user_js, "w", encoding="utf-8") as f:
        f.write(text + block())


def locale_available():
    out = subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.lower()
    return LOCALE.lower().replace("utf-8", "utf8") in out.split()


def apply_launchers():
    """Firefox başlatıcısının en_US bölgeli kişisel kopyasını oluşturur."""
    if not locale_available():
        print(f"  ! {LOCALE} bölge ayarı sistemde yok; önce: sudo locale-gen {LOCALE}")
        return
    os.makedirs(DESKTOP_DIR, exist_ok=True)
    made = 0
    for src in DESKTOP_SOURCES:
        if not os.path.exists(src):
            continue
        out = []
        for line in read(src).splitlines():
            if line.startswith("Exec=") and LOCALE_ENV not in line:
                line = f"Exec=env {LOCALE_ENV} " + line[len("Exec="):]
            out.append(line)
        dst = os.path.join(DESKTOP_DIR, os.path.basename(src))
        with open(dst, "w", encoding="utf-8") as f:
            f.write(DESKTOP_MARK + "\n" + "\n".join(out) + "\n")
        print(f"  başlatıcı: {dst}")
        made += 1
    if not made:
        print("  ! Firefox başlatıcısı bulunamadı; bölge ayarı için Firefox'u şöyle açın:")
        print(f"    env {LOCALE_ENV} firefox")
    subprocess.run(["update-desktop-database", DESKTOP_DIR],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def our_launchers():
    if not os.path.isdir(DESKTOP_DIR):
        return []
    return [os.path.join(DESKTOP_DIR, n) for n in os.listdir(DESKTOP_DIR)
            if n.endswith(".desktop") and DESKTOP_MARK in read(os.path.join(DESKTOP_DIR, n))]


def revert_launchers():
    for path in our_launchers():
        os.remove(path)
        print(f"  başlatıcı silindi: {path}")
    subprocess.run(["update-desktop-database", DESKTOP_DIR],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def latest_backup(profile):
    dirs = sorted(d for d in os.listdir(profile) if d.startswith(BACKUP_PREFIX))
    return os.path.join(profile, dirs[-1]) if dirs else None


def revert(profile):
    """user.js'ten bloğu siler; prefs.js'teki bu ayarları yedekteki haline döndürür."""
    user_js = os.path.join(profile, "user.js")
    if BEGIN not in read(user_js):
        print("  uygulanmamış, atlandı")
        return
    text = strip_block(read(user_js))
    if text.strip():
        with open(user_js, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        os.remove(user_js)

    backup = latest_backup(profile)
    old = read(os.path.join(backup, "prefs.js")) if backup else ""
    prefs_js = os.path.join(profile, "prefs.js")
    lines = read(prefs_js).splitlines()
    pat = re.compile(r'^user_pref\("([^"]+)"')
    ours = set(PREFS) | set(UA_KEYS)
    keep = [l for l in lines if not (pat.match(l) and pat.match(l).group(1) in ours)]
    restored = [l for l in old.splitlines() if pat.match(l) and pat.match(l).group(1) in ours]
    with open(prefs_js, "w", encoding="utf-8") as f:
        f.write("\n".join(keep + restored) + "\n")
    print(f"  geri alındı ({len(restored)} ayar yedekteki değerine döndü"
          f"{', yedek: ' + backup if backup else ''})")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "--uygula"
    profs = profiles()
    if not profs:
        print("Firefox profili bulunamadı. Firefox'u bir kez açıp kapatın, sonra tekrar deneyin.")
        return 1

    if mode == "--durum":
        for p in profs:
            if is_current(p):
                state = "UYGULANDI  "
            elif BEGIN in read(os.path.join(p, "user.js")):
                state = "ESKİ       "   # Firefox güncellenmiş ya da yeni ayar eklenmiş
            else:
                state = "yok        "
            print(state + p)
        for l in our_launchers():
            print("UYGULANDI  " + l)
        return 0

    if mode == "--geri-al":
        if firefox_running():
            print("Önce Firefox'u kapatın (açıkken kapanışta ayarları yeniden yazar).")
            return 1
        for p in profs:
            print(p)
            revert(p)
        print("Başlatıcı")
        revert_launchers()
        set_protection(False)
        return 0

    if mode != "--uygula":
        print(__doc__)
        return 1
    for p in profs:
        print(p)
        apply(p)
    print("Başlatıcı (bölge ayarı)")
    apply_launchers()
    set_protection(True)
    print("\nUygulandı. Etkili olması için Firefox'u tamamen kapatıp dock/menüden yeniden açın.")
    print("Geri almak için (Firefox kapalıyken): python3 firefox-gizlilik.py --geri-al")
    return 0


if __name__ == "__main__":
    sys.exit(main())
