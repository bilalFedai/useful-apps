#!/bin/bash
# ext4 silme denemesi için görüntü: küçük dosyalar (blok listesi inode'un içinde), parçalı büyük dosya
# (blok listesi ayrı blokta), alt klasörüyle silinen klasör, çok dosyalı klasörde silinen dosyalar.
# Root gerekmez (udisks). Silinenlerin kopyaları <görüntü>.asil/ klasörüne konur (karşılaştırma için).
# Kullanım: mk_ext4_sil.sh <görüntü> <test verisi klasörü> [blok boyutu: 1024|4096]
set -e
IMG="$1"; DATA="$2"; BS="${3:-4096}"
KEEP="$IMG.asil"
rm -rf "$IMG" "$KEEP"
mkdir -p "$KEEP"
truncate -s 128M "$IMG"
mkfs.ext4 -q -F -b "$BS" -L TEST_EXT4 -E root_owner=$(id -u):$(id -g) "$IMG"
LOOP=$(udisksctl loop-setup --no-user-interaction -f "$IMG" | grep -o '/dev/loop[0-9]*')
MNT=""
for i in $(seq 1 20); do
    MNT=$(findmnt -n -o TARGET "$LOOP" || true)
    [ -n "$MNT" ] && break
    sleep 0.5
done
[ -n "$MNT" ] || MNT=$(udisksctl mount --no-user-interaction -b "$LOOP" | sed -n 's/.* at //p')
[ -n "$MNT" ] && [ -d "$MNT" ] || { echo "HATA: bağlanamadı"; exit 1; }
gdbus call --system -d org.freedesktop.UDisks2 -o "/org/freedesktop/UDisks2/block_devices/${LOOP#/dev/}" \
    -m org.freedesktop.UDisks2.Loop.SetAutoclear true "{'auth.no_user_interaction': <true>}" >/dev/null

mkdir -p "$MNT/DCIM/Kamera" "$MNT/Belgeler/Is" "$MNT/Eski Klasor/Alt" "$MNT/Dolgu" "$MNT/Kalabalik"
cp "$DATA"/dogum_gunu.jpg "$DATA"/tatil_video.mp4 "$MNT/DCIM/Kamera/"
cp "$DATA"/sozlesme.pdf "$DATA"/notlar.docx "$MNT/Belgeler/"
cp "$DATA"/yedek.zip "$MNT/Belgeler/Is/"
cp "$DATA"/ekran.png "$MNT/Eski Klasor/"
cp "$DATA"/sarki.mp3 "$MNT/Eski Klasor/Alt/"
cp "$DATA"/ekran.png "$MNT/Belgeler/kalici_ekran.png"
for i in $(seq -w 1 60); do echo "dosya $i" > "$MNT/Kalabalik/kayit_$i.txt"; done
cp "$DATA"/anim.gif "$MNT/Kalabalik/"
# parçalanma: 64 KB'lık dolgu dosyaları, tek tek silinip aralara büyük dosya yazılır
# disk dolana kadar yazılır (en çok 4000), sonra tek numaralılar silinir: boş yer 64 KB'lık delikler
n=0
while [ $n -lt 4000 ] && head -c 65536 /dev/urandom > "$MNT/Dolgu/d$n" 2>/dev/null; do n=$((n+1)); done
rm -f "$MNT/Dolgu/d$n"
sync
for i in $(seq 1 2 $n); do rm -f "$MNT/Dolgu/d$i"; done
sync
head -c 9000000 /dev/urandom > "$KEEP/buyuk.bin"
cp "$KEEP/buyuk.bin" "$MNT/DCIM/buyuk.bin"
# parçalı büyük video: kayıt defteri olmadan boyutu içerikten (MP4 kutuları) bulunmalı
ffmpeg -v error -f lavfi -i testsrc2=duration=12:size=1280x720:rate=30 -c:v libx264 -b:v 4M \
    -pix_fmt yuv420p "$KEEP/uzun_video.mp4"
cp "$KEEP/uzun_video.mp4" "$MNT/DCIM/Kamera/uzun_video.mp4"
sync
filefrag "$MNT/DCIM/buyuk.bin" "$MNT/DCIM/Kamera/uzun_video.mp4" || true

cp "$MNT/DCIM/Kamera/dogum_gunu.jpg" "$MNT/DCIM/Kamera/tatil_video.mp4" "$MNT/Belgeler/sozlesme.pdf" \
   "$MNT/Belgeler/notlar.docx" "$MNT/Belgeler/Is/yedek.zip" "$MNT/Eski Klasor/ekran.png" \
   "$MNT/Eski Klasor/Alt/sarki.mp3" "$MNT/Kalabalik/anim.gif" "$MNT/Kalabalik/kayit_17.txt" "$KEEP/"
rm "$MNT/DCIM/Kamera/dogum_gunu.jpg" "$MNT/DCIM/Kamera/tatil_video.mp4" "$MNT/DCIM/buyuk.bin" \
   "$MNT/DCIM/Kamera/uzun_video.mp4"
rm "$MNT/Belgeler/sozlesme.pdf" "$MNT/Belgeler/notlar.docx" "$MNT/Belgeler/Is/yedek.zip"
rm -r "$MNT/Eski Klasor"
rm "$MNT/Kalabalik/anim.gif" "$MNT/Kalabalik/kayit_17.txt"
sync
for i in $(seq 1 20); do
    udisksctl unmount --no-user-interaction -b "$LOOP" >/dev/null 2>&1 && break
    sleep 0.5
done
for i in $(seq 1 20); do
    losetup -a | grep -q "$IMG" || break
    sleep 0.3
done
losetup -a | grep -q "$IMG" && { echo "HATA: $LOOP hâlâ bağlı"; exit 1; }
echo "hazır: $IMG"
