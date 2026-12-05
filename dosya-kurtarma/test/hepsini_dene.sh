#!/bin/bash
# Motorun uçtan uca testi: sahte dosyalar → FAT32/exFAT/NTFS/ext4 görüntüleri (bir kısmı silinmiş) →
# hızlı + derin tarama ve yalnız derin tarama → kurtarılanlar orijinalle bayt bayt karşılaştırılır.
# Kullanıcının disklerine dokunmaz; her şey verilen çalışma klasöründe.
# Kullanım: test/hepsini_dene.sh <çalışma klasörü>
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
MOTOR="$HERE/../kurtarma_motoru.py"
W="$1"
[ -n "$W" ] || { echo "Kullanım: $0 <çalışma klasörü>"; exit 1; }
mkdir -p "$W/img" "$W/out"
[ -f "$W/testdata/tatil_video.mp4" ] || bash "$HERE/mk_testdata.sh" "$W/testdata" >/dev/null
for fs in fat32 exfat ntfs ext4; do
    [ -f "$W/img/$fs.img" ] || bash "$HERE/mk_image.sh" "$fs" "$W/img/$fs.img" "$W/testdata" >/dev/null
done
if [ ! -f "$W/img/ntfs_win.img" ]; then
    NODELETE=1 bash "$HERE/mk_image.sh" ntfs "$W/img/ntfs_win.img" "$W/testdata" >/dev/null 2>&1
    python3 "$HERE/win_delete.py" "$MOTOR" "$W/img/ntfs_win.img" >/dev/null
fi
for img in fat32 exfat ntfs ntfs_win ext4; do
    for mode in "" --deep-only; do
        out="$W/out/$img$mode"
        rm -rf "$out"
        mkdir -p "$out"
        python3 -I "$MOTOR" --test $mode "$W/img/$img.img" "$out" >/dev/null 2>"$out.log"
        printf "%-9s %-12s " "$img" "${mode:-hızlı+derin}"
        python3 "$HERE/verify.py" "$W/testdata" "$out" | tr '\n' ' '
        echo
    done
done
