#!/usr/bin/env bash
# Opera VPN kurulum betiği — Ubuntu 22.04 / 24.04 ve türevleri
#
#   ./kur.sh                 Kur / güncelle (tekrar çalıştırmak güvenli, ayarlar korunur)
#   ./kur.sh --yeniden-derle opera-proxy'yi sıfırdan derle
#   ./kur.sh --kaldir        Otomatik başlatmayı kaldır, VPN'i ve simgeyi durdur
#
# Yaptıkları:
#   1. Eksik sistem paketlerini apt ile kurar (yalnızca gerekirse sudo şifresi sorar)
#   2. opera-proxy'yi derler. Go 1.24.1+ yoksa resmi Go'yu go.dev'den indirir, SHA256
#      ile doğrular ve yalnızca derleme için ~/.cache/opera-vpn altına koyar
#      (derlemeden sonra silinir; sisteme Go kurulmaz).
#   3. Ayar dosyası yoksa varsayılanını oluşturur
#   4. Simgenin oturum açılınca başlamasını ayarlar ve simgeyi başlatır
#
# Opera tarayıcısının kurulu olması GEREKMEZ.

set -euo pipefail

DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
OPERA_PROXY_MODULE="github.com/Snawoot/opera-proxy"
OPERA_PROXY_VERSION="v1.15.0"
GO_MIN="1.24.1"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/opera-vpn"
AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/opera-vpn-tray.desktop"
TRAY_PID="$DIR/.tray.pid"

info() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mHATA:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "sudo ile çalıştırmayın; gerektiğinde şifre sorulur."

stop_tray() {
    if [ -f "$TRAY_PID" ] && kill -0 "$(cat "$TRAY_PID")" 2>/dev/null; then
        kill "$(cat "$TRAY_PID")" 2>/dev/null || true
        sleep 1
    fi
    rm -f "$TRAY_PID"
}

tray_running() {
    [ -f "$TRAY_PID" ] && kill -0 "$(cat "$TRAY_PID")" 2>/dev/null
}

start_tray() {   # simge kendi PID'ini .tray.pid'e yazar; açılana kadar bekle
    setsid nohup python3 -I "$DIR/opera-vpn-tray.py" >/dev/null 2>&1 </dev/null &
    for _ in 1 2 3 4 5 6 7 8 9 10; do tray_running && return 0; sleep 0.5; done
    return 1
}

# ------------------------------------------------------------------ kaldırma
if [ "${1:-}" = "--kaldir" ]; then
    "$DIR/opera-vpn-durdur.sh" >/dev/null 2>&1 || true
    stop_tray
    rm -f "$AUTOSTART"
    info "Kaldırıldı: VPN ve simge durduruldu, otomatik başlatma silindi."
    info "Dosyalar ($DIR) duruyor; istersen klasörü elle silebilirsin."
    exit 0
fi

# ------------------------------------------------------------------ 1. sistem
. /etc/os-release
info "Sistem: ${PRETTY_NAME:-bilinmiyor}"
case " ${ID:-} ${ID_LIKE:-} " in
    *" ubuntu "*|*" debian "*) ;;
    *) warn "Ubuntu/Debian dışı sistem; apt paketleri kurulamayabilir." ;;
esac

desktop="$(printf '%s' "${XDG_CURRENT_DESKTOP:-}" | tr '[:upper:]' '[:lower:]')"
info "Masaüstü: ${desktop:-bilinmiyor}"

# tor: menüdeki "Opera'dan IP'mi gizle" seçeneği için (kurulunca arka planda çalışır)
pkgs=(curl ca-certificates tar libnotify-bin python3 python3-gi
      gir1.2-glib-2.0 gir1.2-gdkpixbuf-2.0 iproute2 procps tor)
case "$desktop" in
    *gnome*|*ubuntu*|*unity*) pkgs+=(gnome-shell-extension-appindicator) ;;
    *xfce*)                   pkgs+=(xfce4-statusnotifier-plugin) ;;
    *kde*|*plasma*|*lxqt*|*budgie*) ;;   # tepsi simgesi desteği yerleşik
    *) warn "Bu masaüstünde tepsi simgesi desteği kontrol edilemedi." ;;
esac

# Tor köprüleri (engel olursa): obfs4proxy her sürümde var; snowflake-client yalnızca
# depoda varsa (Ubuntu 22.04'te olmayabilir)
pkgs+=(obfs4proxy)
if apt-cache show snowflake-client >/dev/null 2>&1; then
    pkgs+=(snowflake-client)
fi

missing=()
for p in "${pkgs[@]}"; do
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "install ok installed" \
        || missing+=("$p")
done
new_extension=0
if [ "${#missing[@]}" -gt 0 ]; then
    info "Eksik paketler kuruluyor: ${missing[*]}"
    sudo apt-get update
    sudo apt-get install -y "${missing[@]}"
    [[ " ${missing[*]} " == *" gnome-shell-extension-appindicator "* ]] && new_extension=1
else
    info "Gerekli sistem paketleri zaten kurulu."
fi

# ------------------------------------------------------------------ 2. opera-proxy
go_ok() {   # $1 = go programı; sürümü GO_MIN veya daha yeni mi?
    local v
    v="$("$1" env GOVERSION 2>/dev/null)" || return 1
    v="${v#go}"
    [ "$(printf '%s\n%s\n' "$GO_MIN" "$v" | sort -V | head -1)" = "$GO_MIN" ]
}

find_go() {
    local g
    for g in "$(command -v go 2>/dev/null || true)" /usr/local/go/bin/go \
             /usr/lib/go/bin/go "$CACHE/go/bin/go"; do
        [ -n "$g" ] && [ -x "$g" ] && go_ok "$g" && { echo "$g"; return 0; }
    done
    return 1
}

download_go() {
    local arch file sha
    case "$(uname -m)" in
        x86_64)        arch=amd64 ;;
        aarch64|arm64) arch=arm64 ;;
        *) die "Desteklenmeyen işlemci: $(uname -m)" ;;
    esac
    mkdir -p "$CACHE"
    info "Go $GO_MIN+ bulunamadı; resmi Go indiriliyor (yalnızca derleme için)…" >&2
    read -r file sha < <(curl -fsSL "https://go.dev/dl/?mode=json" | python3 -I -c '
import json, sys
arch = sys.argv[1]
for rel in json.load(sys.stdin):
    if not rel.get("stable"):
        continue
    for f in rel["files"]:
        if f["os"] == "linux" and f["arch"] == arch and f["kind"] == "archive":
            print(f["filename"], f["sha256"])
            sys.exit(0)
sys.exit(1)' "$arch") || die "Go indirme bilgisi alınamadı."
    curl -fL --progress-bar -o "$CACHE/$file" "https://go.dev/dl/$file"
    echo "$sha  $CACHE/$file" | sha256sum -c --quiet - || die "Go arşivinin SHA256'sı tutmadı!"
    rm -rf "$CACHE/go"
    tar -C "$CACHE" -xzf "$CACHE/$file"
    rm -f "$CACHE/$file"
    echo "$CACHE/go/bin/go"
}

if [ "${1:-}" != "--yeniden-derle" ] && [ -x "$DIR/opera-proxy" ] \
        && "$DIR/opera-proxy" -version >/dev/null 2>&1; then
    info "opera-proxy zaten var ($("$DIR/opera-proxy" -version 2>&1))."
else
    GO="$(find_go || download_go)"
    info "opera-proxy $OPERA_PROXY_VERSION derleniyor ($("$GO" env GOVERSION))…"
    for pid in $(pgrep -x opera-proxy || true); do   # yalnızca bu klasördeki
        if [ "$(readlink "/proc/$pid/exe" 2>/dev/null)" = "$DIR/opera-proxy" ]; then
            warn "Çalışan VPN durduruluyor (derlenen dosya üzerine yazılacak)."
            "$DIR/opera-vpn-durdur.sh" >/dev/null || true
            break
        fi
    done
    # -trimpath: derlenen programa ev dizini yolları gömülmez
    # GOSUMDB (varsayılan açık) indirilen kaynağın yayınlanan haliyle aynı olduğunu doğrular
    GOPATH="$CACHE/gopath" GOBIN="$DIR" GOTOOLCHAIN=local \
    GOFLAGS="-trimpath -modcacherw" GOPROXY="https://proxy.golang.org" \
        "$GO" install "$OPERA_PROXY_MODULE@$OPERA_PROXY_VERSION"
    "$DIR/opera-proxy" -version >/dev/null 2>&1 || die "opera-proxy derlenemedi."
    rm -rf "$CACHE"   # indirilen Go ve kaynak kodlar (~400 MB) artık gerekmiyor
    info "opera-proxy hazır (derleme dosyaları temizlendi)."
fi

# ------------------------------------------------------------------ 3. ayarlar
chmod +x "$DIR/opera-vpn.sh" "$DIR/opera-vpn-durdur.sh" "$DIR/opera-vpn-tray.py" \
         "$DIR/firefox-gizlilik.py" "$DIR/guvenlik-kontrolu.py" "$DIR/tor-yonetici.py"
if [ -f "$DIR/opera-vpn.conf" ]; then
    info "Mevcut ayarlar korunuyor (opera-vpn.conf)."
else
    cp "$DIR/opera-vpn.conf.example" "$DIR/opera-vpn.conf"
    info "Varsayılan ayarlar oluşturuldu (opera-vpn.conf)."
fi

# ------------------------------------------------------------------ 4. simge
mkdir -p "$(dirname "$AUTOSTART")"
cat > "$AUTOSTART" <<EOF
[Desktop Entry]
Type=Application
Name=Opera VPN simgesi
Comment=Üst çubukta Opera VPN aç/kapa simgesi
Exec=python3 -I "$DIR/opera-vpn-tray.py" --autostart
Icon=$DIR/icons/opera-vpn-default.png
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=5
EOF
info "Oturum açılınca otomatik başlama ayarlandı."

if command -v gnome-extensions >/dev/null; then
    for ext in ubuntu-appindicators@ubuntu.com appindicatorsupport@rgcjonas.gmail.com; do
        if gnome-extensions info "$ext" >/dev/null 2>&1; then
            gnome-extensions enable "$ext" 2>/dev/null || true
            info "GNOME tepsi simgesi eklentisi açık ($ext)."
            break
        fi
    done
fi

stop_tray
if start_tray; then
    info "Simge başlatıldı (sağ üstte; VPN açıkken yeşil, kapalıyken kırmızı)."
else
    warn "Simge başlatılamadı. Hatayı görmek için: python3 -I \"$DIR/opera-vpn-tray.py\""
fi

# ------------------------------------------------------------------ özet
echo
if [ "$new_extension" = 1 ]; then
    warn "Tepsi eklentisi yeni kuruldu: simgenin görünmesi için oturumu kapatıp açın."
fi
cat <<EOF
Kurulum tamam. VPN'i sağ üstteki simgeden açıp kapatabilirsiniz.

Programları bağlamak için proxy: HTTP 127.0.0.1 port 18080
  JDownloader: Ayarlar → Bağlantı Yöneticisi → Ekle → HTTP 127.0.0.1:18080
               ve "Proxy yok" satırının işaretini kaldırın.
  Firefox:     FoxyProxy eklentisi → HTTP 127.0.0.1:18080
Firefox'un saat dilimini/konumunu gizlemek için (isteğe bağlı, geri alınabilir):
  python3 "$DIR/firefox-gizlilik.py"
Ayrıntılar: README.md
EOF
