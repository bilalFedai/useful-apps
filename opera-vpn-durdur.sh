#!/usr/bin/env bash
# Opera VPN proxy'sini durdurur. Üst çubuktaki simge kalır, gri olur.
# Çift tıklayıp "Run as program" ile çalıştır.

notify() {
    echo "$1"
    command -v notify-send >/dev/null && notify-send -i network-vpn "Opera VPN" "$1" 2>/dev/null
}

if ! pgrep -x opera-proxy >/dev/null; then
    notify "Zaten kapalı"
    exit 0
fi

pkill -x opera-proxy
sleep 1
pgrep -x opera-proxy >/dev/null && pkill -9 -x opera-proxy

if pgrep -x opera-proxy >/dev/null; then
    notify "Durdurulamadı!"
    exit 1
fi
notify "Durduruldu ✖"
