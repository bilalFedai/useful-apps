#!/usr/bin/env bash
# Opera VPN proxy'sini (opera-proxy) başlatır ve üst çubukta simge gösterir.
# Çift tıklayıp "Run as program" ile çalıştır. Zaten çalışıyorsa bir şey yapmaz.
# Durdurmak için: opera-vpn-durdur.sh (veya simgenin menüsünden "VPN'i durdur")
# Terminalden: ./opera-vpn.sh [start|stop|status]
#
# Log tutulmaz (gidilen siteler diske yazılmaz). Bir sorun olursa hatayı görmek için
# proxy'yi terminalde elle çalıştır:  ./opera-proxy -country EU

DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
BIN="$DIR/opera-proxy"
TRAY_PID="$DIR/.tray.pid"
ADDR="127.0.0.1:18080"

# Ayarlar (bölge, sabit sunucu): opera-vpn.conf
COUNTRY="EU"; SERVER=""
[ -f "$DIR/opera-vpn.conf" ] && . "$DIR/opera-vpn.conf"
# "./opera-vpn.sh start <IP>" ile o seferlik belirli bir sunucu seçilebilir
[ -n "$2" ] && SERVER="$2"

notify() {
    echo "$1"
    command -v notify-send >/dev/null && notify-send -i network-vpn "Opera VPN" "$1" 2>/dev/null
}

is_running() { pgrep -x opera-proxy >/dev/null; }

tray_running() {
    [ -f "$TRAY_PID" ] && kill -0 "$(cat "$TRAY_PID")" 2>/dev/null
}

# Üst çubuktaki simge (sürekli açık kalır; VPN kapalıyken gri görünür)
start_tray() {
    tray_running && return
    # Simge programı kendi PID'ini .tray.pid dosyasına yazar
    setsid nohup python3 -I "$DIR/opera-vpn-tray.py" >/dev/null 2>&1 </dev/null &
    for _ in 1 2 3 4 5; do tray_running && return; sleep 1; done
}

start() {
    if is_running; then
        start_tray
        notify "Zaten çalışıyor ✔ ($ADDR)"
        return
    fi
    if [ ! -x "$BIN" ]; then notify "opera-proxy bulunamadı: $BIN"; exit 1; fi

    EXTRA=()
    [ -n "$SERVER" ] && EXTRA=(-override-proxy-address "$SERVER")
    setsid nohup "$BIN" -country "$COUNTRY" -bind-address "$ADDR" "${EXTRA[@]}" >/dev/null 2>&1 </dev/null &

    # Proxy hazır olana kadar en fazla ~20 sn bekle
    for _ in $(seq 1 20); do
        sleep 1
        is_running || { notify "Başlatılamadı. Hatayı görmek için terminalde: $BIN -country $COUNTRY"; exit 1; }
        ip=$(curl -sf -4 -m 5 -x "http://$ADDR" https://api.ipify.org ||
             curl -sf -4 -m 5 -x "http://$ADDR" https://ifconfig.me/ip) && [ -n "$ip" ] && {
            start_tray
            notify "Başladı ✔  Çıkış IP: $ip${SERVER:+  ·  sunucu $SERVER}"
            return; }
    done
    start_tray
    notify "Süreç çalışıyor ama bağlantı doğrulanamadı."
}

status() {
    if is_running; then notify "Çalışıyor ($ADDR)"; else notify "Kapalı"; fi
}

case "${1:-start}" in
    start)  start ;;
    stop)   exec "$DIR/opera-vpn-durdur.sh" ;;
    status) status ;;
    *) echo "Kullanım: $0 [start|stop|status]"; exit 1 ;;
esac
