#!/bin/bash
# Test disk görüntüsü: dosyaları klasörlere koyar, bir kısmını siler. Root gerekmez: görüntü
# udisks ile bağlanır (oturum açmış kullanıcıya şifresiz izinli).
# Kullanım: mk_image.sh <fs: fat32|exfat|ntfs|ext4> <görüntü> <test verisi klasörü>
set -e
FS="$1"; IMG="$2"; DATA="$3"
rm -f "$IMG"
truncate -s 96M "$IMG"
case "$FS" in
    fat32) mkfs.vfat -F 32 -n TEST_$FS "$IMG" >/dev/null ;;
    exfat) mkfs.exfat -L TEST_$FS "$IMG" >/dev/null ;;
    ntfs)  mkfs.ntfs -q -F -f -L TEST_$FS "$IMG" >/dev/null ;;
    ext4)  mkfs.ext4 -q -F -L TEST_$FS -E root_owner=$(id -u):$(id -g) "$IMG" ;;
esac
LOOP=$(udisksctl loop-setup --no-user-interaction -f "$IMG" | grep -o '/dev/loop[0-9]*')
MNT=""
for i in $(seq 1 20); do
    MNT=$(findmnt -n -o TARGET "$LOOP" || true)
    [ -n "$MNT" ] && break
    sleep 0.5
done
if [ -z "$MNT" ]; then
    MNT=$(udisksctl mount --no-user-interaction -b "$LOOP" | sed -n 's/.* at //p')
fi
[ -n "$MNT" ] && [ -d "$MNT" ] || { echo "HATA: bağlanamadı"; exit 1; }
gdbus call --system -d org.freedesktop.UDisks2 -o "/org/freedesktop/UDisks2/block_devices/${LOOP#/dev/}" \
    -m org.freedesktop.UDisks2.Loop.SetAutoclear true "{'auth.no_user_interaction': <true>}" >/dev/null
echo "bağlandı: $LOOP → $MNT"

mkdir -p "$MNT/DCIM/Kamera" "$MNT/Belgeler/Is" "$MNT/Muzik" "$MNT/Videolar" "$MNT/Eski Klasor"
cp "$DATA"/tatil_video.mp4 "$DATA"/telefon_klip.mov "$DATA"/dogum_gunu.jpg "$MNT/DCIM/Kamera/"
cp "$DATA"/film.webm "$DATA"/eski.avi "$DATA"/dizi.mkv "$DATA"/klip.wmv "$MNT/Videolar/"
cp "$DATA"/sarki.mp3 "$DATA"/kayit.wav "$DATA"/muzik.flac "$DATA"/ses.ogg "$DATA"/sesli_not.m4a "$MNT/Muzik/"
cp "$DATA"/sozlesme.pdf "$DATA"/notlar.docx "$DATA"/notlar.odt "$DATA"/butce.xlsx "$DATA"/butce.xls \
   "$DATA"/eski_belge.doc "$MNT/Belgeler/"
cp "$DATA"/veri.db "$DATA"/yedek.zip "$MNT/Belgeler/Is/"
cp "$DATA"/ekran.png "$DATA"/anim.gif "$DATA"/resim.bmp "$DATA"/foto.tiff "$DATA"/foto.webp \
   "$DATA"/arsiv.7z "$DATA"/proje.tar.gz "$MNT/Eski Klasor/"
# Silinmeyecek (mevcut) dosyalar: derin taramada ÇIKMAMALI
cp "$DATA"/rastgele.bin "$MNT/kalici_rastgele.bin"
cp "$DATA"/ekran.png "$MNT/Belgeler/kalici_ekran.png"
sync

# Silme: Kamera'daki iki dosya, Videolar'ın hepsi, Müzik'in hepsi, Belgeler'in hepsi, Eski Klasör tamamen.
# NODELETE=1 ise silinmez (win_delete.py ile Windows tarzı silme taklidi için).
if [ -z "$NODELETE" ]; then
    rm "$MNT/DCIM/Kamera/tatil_video.mp4" "$MNT/DCIM/Kamera/dogum_gunu.jpg"
    rm "$MNT"/Videolar/* "$MNT"/Muzik/*
    rm "$MNT"/Belgeler/*.pdf "$MNT"/Belgeler/*.docx "$MNT"/Belgeler/*.odt "$MNT"/Belgeler/*.xls* "$MNT"/Belgeler/*.doc
    rm "$MNT"/Belgeler/Is/*
    rm -r "$MNT/Eski Klasor"
fi
sync
for i in $(seq 1 20); do
    udisksctl unmount --no-user-interaction -b "$LOOP" >/dev/null 2>&1 && break
    sleep 0.5
done
# udisks loop aygıtını "autoclear" ile kurar: ayrılınca kendiliğinden kalkar
for i in $(seq 1 20); do
    losetup -a | grep -q "$IMG" || break
    sleep 0.3
done
losetup -a | grep -q "$IMG" && { echo "HATA: $LOOP hâlâ bağlı"; exit 1; }
echo "hazır: $IMG"
