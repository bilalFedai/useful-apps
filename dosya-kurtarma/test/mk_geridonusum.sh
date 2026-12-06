#!/bin/bash
# NTFS görüntüsünde Windows Geri Dönüşüm Kutusu taklidi (sahte veriyle; root gerekmez):
#  - kutuda duran bir dosya ($R…/$I… çifti) ve bir klasör ($R… klasörü, içinde alt klasör)
#  - "kutuyu boşalt" taklidi: bir çift Windows tarzı silinir (win_delete.py, ad kaydı kalır)
#  - Linux'ta silinen birkaç dosya (ntfs3 MFT kaydındaki adı da siler → ad klasör dizininden aranır)
# Kullanım: mk_geridonusum.sh <motor.py> <görüntü> <test verisi klasörü>
set -e
MOTOR="$1"; IMG="$2"; DATA="$3"
HERE="$(cd "$(dirname "$0")" && pwd)"
rm -f "$IMG"
truncate -s 96M "$IMG"
mkfs.ntfs -q -F -f -L TEST_GDK "$IMG" >/dev/null 2>&1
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
echo "bağlandı: $LOOP → $MNT ($(findmnt -n -o FSTYPE "$LOOP"))"

SID="$MNT/\$Recycle.Bin/S-1-5-21-1111-2222-3333-1001"
mkdir -p "$SID" "$MNT/Belgeler" "$MNT/Linux silinen"
# $I dosyası: sürüm 2 (Windows 10/11): sürüm, boyut, silinme zamanı (FILETIME), ad uzunluğu, yol
mk_i() {  # <hedef> <boyut> <yol> <sürüm>
    python3 - "$1" "$2" "$3" "$4" <<'PY'
import struct, sys
dst, size, path, ver = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
ft = 133500000000000000  # 2024-01
p = (path + "\0").encode("utf-16-le")
if ver == 2:
    b = struct.pack("<QQQI", 2, size, ft, len(p) // 2) + p
else:
    b = struct.pack("<QQQ", 1, size, ft) + p.ljust(520, b"\0")
open(dst, "wb").write(b)
PY
}
# kutuda duran dosya
cp "$DATA/dogum_gunu.jpg" "$SID/\$RAB12CD.jpg"
mk_i "$SID/\$IAB12CD.jpg" "$(stat -c %s "$DATA/dogum_gunu.jpg")" 'C:\Users\Deneme\Pictures\dogum_gunu.jpg' 2
# kutuda duran klasör (Windows 7 biçimli $I)
mkdir -p "$SID/\$RKL0001/Kamera"
cp "$DATA/tatil_video.mp4" "$SID/\$RKL0001/"
cp "$DATA/ekran.png" "$SID/\$RKL0001/Kamera/"
mk_i "$SID/\$IKL0001" 0 'D:\Fotograflar\Tatil 2024' 1
# kutu boşaltılacak çift
cp "$DATA/sozlesme.pdf" "$SID/\$RZZ9999.pdf"
mk_i "$SID/\$IZZ9999.pdf" "$(stat -c %s "$DATA/sozlesme.pdf")" 'C:\Users\Deneme\Documents\kira sozlesmesi.pdf' 2
# Linux'ta silinecekler: ad yalnızca klasör dizininde iz bırakabilir
for f in sarki.mp3 notlar.docx anim.gif foto.webp yedek.zip; do cp "$DATA/$f" "$MNT/Linux silinen/"; done
# klasör dizini MFT kaydına sığmasın (INDX blokları oluşsun)
for i in $(seq -w 1 40); do echo "not $i" > "$MNT/Linux silinen/kisa_not_$i.txt"; done
cp "$DATA/ekran.png" "$MNT/Belgeler/kalici.png"
sync
rm "$MNT/Linux silinen/notlar.docx" "$MNT/Linux silinen/yedek.zip"
sync
for i in $(seq 1 20); do
    udisksctl unmount --no-user-interaction -b "$LOOP" >/dev/null 2>&1 && break
    sleep 0.5
done
for i in $(seq 1 20); do
    losetup -a | grep -q "$IMG" || break
    sleep 0.3
done
python3 "$HERE/win_delete.py" "$MOTOR" "$IMG" '$RZZ9999.pdf' '$IZZ9999.pdf'
echo "hazır: $IMG"
