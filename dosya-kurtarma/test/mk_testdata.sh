#!/bin/bash
# Sahte test dosyaları üretir (kullanıcı dosyası kullanılmaz). Çıktı: $1 klasörü.
set -e
OUT="$1"
mkdir -p "$OUT"
cd "$OUT"
q="-hide_banner -loglevel error -y"
ffmpeg $q -f lavfi -i testsrc=duration=3:size=640x360:rate=25 -f lavfi -i sine=frequency=440:duration=3 \
    -c:v libx264 -pix_fmt yuv420p -c:a aac -metadata creation_time=2025-07-14T10:20:30Z tatil_video.mp4
ffmpeg $q -f lavfi -i testsrc2=duration=2:size=320x240:rate=25 -c:v libx264 -pix_fmt yuv420p \
    -movflags +faststart -metadata creation_time=2024-03-01T08:00:00Z telefon_klip.mov
ffmpeg $q -f lavfi -i testsrc=duration=2:size=320x240 -c:v libvpx -b:v 300k film.webm
ffmpeg $q -f lavfi -i testsrc=duration=2:size=320x240 -c:v mpeg4 eski.avi
ffmpeg $q -f lavfi -i testsrc=duration=2:size=320x240 -c:v libx264 -pix_fmt yuv420p dizi.mkv
ffmpeg $q -f lavfi -i testsrc=duration=2:size=320x240 -c:v wmv2 klip.wmv
ffmpeg $q -f lavfi -i sine=frequency=330:duration=4 -c:a libmp3lame -b:a 128k -metadata title="Sarki" sarki.mp3
ffmpeg $q -f lavfi -i sine=frequency=550:duration=2 kayit.wav
ffmpeg $q -f lavfi -i sine=frequency=660:duration=2 -c:a flac muzik.flac
ffmpeg $q -f lavfi -i sine=frequency=770:duration=2 -c:a libvorbis ses.ogg
ffmpeg $q -f lavfi -i sine=frequency=880:duration=2 -c:a aac sesli_not.m4a
convert -size 800x600 plasma:fractal -quality 90 dogum_gunu.jpg
exiftool -q -overwrite_original -DateTimeOriginal="2023:11:05 19:45:10" -Model="Test Telefon" dogum_gunu.jpg
convert -size 400x300 gradient:blue-yellow ekran.png
convert -size 200x200 plasma: anim.gif
convert -size 300x200 xc:red -fill white -draw "circle 150,100 150,150" resim.bmp
convert -size 300x200 plasma: foto.tiff
convert -size 300x200 plasma: foto.webp
convert -size 600x800 xc:white -pointsize 30 -draw "text 50,100 'Kira sozlesmesi'" sozlesme.pdf
printf 'Merhaba dünya\nToplantı notları\n' > notlar.txt
printf 'Ad,Tutar\nKira,1000\nFatura,250\n' > butce.csv
soffice --headless --convert-to docx notlar.txt >/dev/null 2>&1
soffice --headless --convert-to odt notlar.txt >/dev/null 2>&1
soffice --headless --convert-to xlsx butce.csv >/dev/null 2>&1
soffice --headless --convert-to xls butce.csv >/dev/null 2>&1
soffice --headless --convert-to pptx sozlesme.pdf >/dev/null 2>&1 || true
mkdir -p d && soffice --headless --convert-to doc --outdir d notlar.txt >/dev/null 2>&1
mv d/notlar.doc eski_belge.doc && rmdir d
zip -q -9 yedek.zip notlar.txt butce.csv ekran.png
7z a -bd -bso0 arsiv.7z sarki.mp3 ekran.png
tar czf proje.tar.gz notlar.txt butce.csv
sqlite3 veri.db "create table t(a,b); insert into t values(1,'x');"
head -c 3000000 /dev/urandom > rastgele.bin
rm -f notlar.txt butce.csv
ls -la
