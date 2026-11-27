#!/usr/bin/env bash
# Opera VPN proxy'sini (opera-proxy) başlatır ve üst çubukta simge gösterir.
# Zaten çalışıyorsa bir şey yapmaz.
# Durdurmak için: opera-vpn-durdur.sh (veya simgenin menüsünden "VPN'i durdur")
# Terminalden: ./opera-vpn.sh [start|stop|status]  ·  ./opera-vpn.sh start <IP>
#
# Log tutulmaz (gidilen siteler diske yazılmaz). Bir sorun olursa hatayı görmek için
# proxy'yi terminalde elle çalıştır:  ./opera-proxy -country EU

DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
BIN="$DIR/opera-proxy"
TRAY_PID="$DIR/.tray.pid"
ADDR="127.0.0.1:18080"

# Ayarlar: opera-vpn.conf (yoksa bu varsayılanlar)
COUNTRY="EU"; SERVER=""
USE_TOR=0; OWN_TOR=1; TOR_PROXY="socks5h://127.0.0.1:9050"
HIDE_SNI=1; FAKE_SNI="www.wikipedia.org"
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

# Üst çubuktaki simge (sürekli açık kalır; VPN kapalıyken kırmızı görünür)
start_tray() {
    tray_running && return
    # Simge programı kendi PID'ini .tray.pid dosyasına yazar
    setsid nohup python3 -I "$DIR/opera-vpn-tray.py" >/dev/null 2>&1 </dev/null &
    for _ in 1 2 3 4 5; do tray_running && return; sleep 1; done
}

tor_reachable() {   # TOR_PROXY'deki adres:port'a bağlanılabiliyor mu?
    local hp="${TOR_PROXY#*://}"
    hp="${hp##*@}"
    (exec 3<>"/dev/tcp/${hp%:*}/${hp##*:}") 2>/dev/null
}

start() {
    if is_running; then
        start_tray
        notify "Zaten çalışıyor ✔ ($ADDR)"
        return
    fi
    if [ ! -x "$BIN" ]; then notify "opera-proxy bulunamadı: $BIN"; exit 1; fi

    EXTRA=()
    # Tor açıkken sabit sunucu çalışmıyor (Opera 502 veriyor): her zaman otomatik seç
    [ "$USE_TOR" = 1 ] && SERVER=""
    [ -n "$SERVER" ] && EXTRA+=(-override-proxy-address "$SERVER")
    [ "$HIDE_SNI" = 1 ] && [ -n "$FAKE_SNI" ] && EXTRA+=(-fake-SNI "$FAKE_SNI")
    wait_secs=20
    if [ "$USE_TOR" = 1 ]; then
        # Gerçek IP Opera'ya hiç gitmesin: Tor yoksa VPN'siz başlamak yerine dur
        if [ "$OWN_TOR" = 1 ]; then
            # Uygulamanın kendi Tor'u: engel varsa kendiliğinden köprüye (obfs4/Snowflake) geçer
            TOR_PROXY="$(python3 -I "$DIR/tor-yonetici.py" baslat)" \
                || { notify "Tor'a bağlanılamadı (köprüler dahil). Menüden Tor'u kapatabilirsin."; exit 1; }
        else
            tor_reachable || { notify "Tor çalışmıyor ($TOR_PROXY). Tor'u başlatın ya da menüden Tor'u kapatın."; exit 1; }
        fi
        # Opera giriş sunucusunun adresini Tor üzerinden bul ve ver: yoksa opera-proxy bunu
        # Tor'u kullanmadan, doğrudan DNS sunucularına (Cloudflare, Google…) sorar
        API_IP="$(python3 -I "$DIR/opera-vpn-tray.py" --tor-resolve-api "$TOR_PROXY")" \
            || { notify "Opera adresi Tor üzerinden bulunamadı; Tor bağlantısını kontrol edin."; exit 1; }
        EXTRA+=(-proxy "$TOR_PROXY" -api-address "$API_IP")
        wait_secs=90   # Tor üzerinden kayıt ve sunucu seçimi daha uzun sürer
    fi
    setsid nohup "$BIN" -country "$COUNTRY" -bind-address "$ADDR" "${EXTRA[@]}" >/dev/null 2>&1 </dev/null &

    # Proxy hazır olana kadar bekle
    end=$((SECONDS + wait_secs))
    while [ "$SECONDS" -lt "$end" ]; do
        sleep 1
        is_running || { notify "Başlatılamadı. Hatayı görmek için terminalde: $BIN -country $COUNTRY"; exit 1; }
        ip=$(curl -sf -4 -m 8 -x "http://$ADDR" https://api.ipify.org ||
             curl -sf -4 -m 8 -x "http://$ADDR" https://ifconfig.me/ip) && [ -n "$ip" ] && {
            start_tray
            extra_info="${SERVER:+  ·  sunucu $SERVER}"
            [ "$USE_TOR" = 1 ] && extra_info="$extra_info  ·  Tor"
            notify "Başladı ✔  Çıkış IP: $ip$extra_info"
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
