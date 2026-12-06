#!/bin/bash
# "Araçlar", "Dosya Kurtarma" ve "USB Temizle"yi uygulama menüsüne ekler (~/.local/share/applications) ve
# simgelerini kurar (~/.local/share/icons/hicolor). Tekrar çalıştırmak güvenli.
# Kaldırmak için: ./kisayollari-kur.sh --kaldir
#
# Masaüstü dosyasının adı uygulama kimliğiyle (APP_ID) aynı olmalı: GNOME açık pencereyi
# menüdeki girdiyle bu adla eşleştirir; eşleşmezse panelde / Alt-Tab'da simge görünmez.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS="$DATA/applications"
ICONS="$DATA/icons/hicolor"
ARACLAR=io.github.bilalfedai.Araclar
KURTARMA=io.github.bilalfedai.DosyaKurtarma
USB=io.github.bilalfedai.UsbTemizle

# eski adlarla yazılmış kısayollar (simgesi görünmüyordu)
rm -f "$APPS/useful-apps-araclar.desktop" "$APPS/useful-apps-dosya-kurtarma.desktop"

if [ "${1:-}" = "--kaldir" ]; then
    rm -f "$APPS/$ARACLAR.desktop" "$APPS/$KURTARMA.desktop" "$APPS/$USB.desktop" \
          "$ICONS/scalable/apps/$ARACLAR.svg" "$ICONS/scalable/apps/$KURTARMA.svg" "$ICONS/scalable/apps/$USB.svg"
    update-desktop-database "$APPS" 2>/dev/null || true
    gtk-update-icon-cache -q -t "$ICONS" 2>/dev/null || true
    echo "Kısayollar kaldırıldı."
    exit 0
fi

mkdir -p "$APPS" "$ICONS/scalable/apps"
install -m 644 "$ROOT/araclar/simge.svg" "$ICONS/scalable/apps/$ARACLAR.svg"
install -m 644 "$ROOT/dosya-kurtarma/simge.svg" "$ICONS/scalable/apps/$KURTARMA.svg"
install -m 644 "$ROOT/usb-temizle/simge.svg" "$ICONS/scalable/apps/$USB.svg"

cat > "$APPS/$ARACLAR.desktop" <<EOD
[Desktop Entry]
Type=Application
Name=Araçlar
Comment=Sistem, ağ, VPN, dosya kurtarma ve USB temizleme tek pencerede
Exec=/usr/bin/python3 "$ROOT/araclar/araclar.py"
Icon=$ARACLAR
StartupWMClass=$ARACLAR
Categories=Utility;
Terminal=false
EOD
cat > "$APPS/$KURTARMA.desktop" <<EOD
[Desktop Entry]
Type=Application
Name=Dosya Kurtarma
Comment=Silinen dosyaları bul, önizle, seçerek kurtar
Exec=/usr/bin/python3 "$ROOT/dosya-kurtarma/dosya_kurtarma.py"
Icon=$KURTARMA
StartupWMClass=$KURTARMA
Categories=Utility;
Keywords=recover;undelete;kurtar;silinen;
Terminal=false
EOD
cat > "$APPS/$USB.desktop" <<EOD
[Desktop Entry]
Type=Application
Name=USB Temizle
Comment=USB belleği geri getirilemeyecek biçimde sil ve biçimlendir
Exec=/usr/bin/python3 "$ROOT/usb-temizle/usb_temizle.py"
Icon=$USB
StartupWMClass=$USB
Categories=Utility;
Keywords=usb;wipe;format;sil;biçimlendir;temizle;
Terminal=false
EOD
update-desktop-database "$APPS" 2>/dev/null || true
gtk-update-icon-cache -q -t "$ICONS" 2>/dev/null || true
echo "Uygulama menüsüne eklendi: Araçlar, Dosya Kurtarma, USB Temizle"
