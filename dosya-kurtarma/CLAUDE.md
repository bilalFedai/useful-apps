# dosya-kurtarma — ajan notları

Kök `CLAUDE.md`'deki kurallar geçerli (Türkçe, yalnızca `main`).

## Kullanıcının açık talimatı: dosyalarına bakma

Kullanıcı (05.12.2026) "bunu yaparken dosyalarımı inceleme ve kaydetme" dedi. Geliştirirken ve test
ederken **kullanıcının gerçek disklerini / bölümlerini / çöp kutusunu tarama, dosyalarını okuma**.
Testler yalnızca `test/` betikleriyle üretilen sahte verilerle ve disk görüntüleriyle yapılır.
Çöp kutusu testi sahte bir ev klasörüyle yapıldı (`scan_trash` + `trash_dirs` yerine yalnızca o
klasör). Takılı USB belleğe test sırasında yazma; arayüz testi kaydetme penceresini yalnızca
oluşturup kapattı.

## Test

```bash
test/hepsini_dene.sh <çalışma klasörü>   # ~1-2 dk; sonuç: her görüntü için "26 / 26"
```

- `mk_testdata.sh`: ffmpeg / ImageMagick / LibreOffice / 7z ile 30 türde sahte dosya.
- `mk_image.sh`: 96 MB FAT32/exFAT/NTFS/ext4 görüntüsü; klasörlere dosya koyar, 26'sını siler
  (bir klasörü tamamen), 2 dosya kalır (derin taramada ÇIKMAMALI). Root gerekmez: `udisksctl
  loop-setup` (polkit, oturum kullanıcısına şifresiz) + otomatik bağlama. **autoclear bağlandıktan
  sonra** açılmalı (önce açılırsa udisks yoklayıp kapatınca loop hemen ayrılıyor, betik `/`'e yazmaya
  kalkıyordu). `loop-delete` şifre istiyor, kullanılmıyor.
- `win_delete.py`: NTFS'te Windows tarzı silme taklidi (kayıt "kullanımda değil", $Bitmap boşaltılır,
  $FILE_NAME kalır). `NODELETE=1 mk_image.sh ntfs …` ile üretilen görüntüye uygulanır.
- `verify.py`: kurtarılanları sha256 ile orijinallerle eşleştirir.
- `gui_test.py`: arayüzü `Gtk.OffscreenWindow`'da çalıştırıp ekran görüntüsü alır (yalnızca
  uygulamanın kendi penceresi; ekranın görüntüsü alınmaz). snap VS Code terminalinden çalıştırırken
  ortamı temizle (`env -u GTK_PATH -u GIO_MODULE_DIR … XDG_DATA_DIRS=$XDG_DATA_DIRS_VSCODE_SNAP_ORIG`),
  yoksa `/snap/core20` glibc hatasıyla çöker.
- Bölümlü disk testi elle yapıldı: `sfdisk` ile GPT görüntü, bölümlere `dd` ile FAT32 ve ext4
  görüntüleri, bölümlenmemiş alana bir JPG ve MOV → hepsi bulundu.
- Derin tarama hızı (önbellekteki 1 GB rastgele veri): 0,6 sn. Gerçek diskte disk hızı belirler.

- **Çöp kutusu testi gerçek çöpe dokunur:** `trash_dirs(home, uid)` ev klasörünün yanında takılı her
  bölümün (`/media/…/.Trash-<uid>`) çöpünü de döndürür; sahte `home` vermek yetmez (05.12.2026'da test
  bu yüzden kullanıcının USB çöpündeki bir kaydı okudu). `scan_trash` / klasör modu denerken
  `motor.trash_dirs = lambda home, uid: [sahte_çöp]` ile değiştir.
- **Süreçlere dokunma:** testte motoru kendin `Popen` ile başlat, yalnızca o PID'i durdur. `pgrep -f
  kurtarma_motoru` kullanıcının çalışan motorunu da bulur (05.12.2026'da böyle bir süreç yanlışlıkla
  durduruldu).
- `gui_test.py` artık sıralama, galeri (küçük resimler, galeriden işaretleme), tarama kaydetme ve
  kayıttan açmayı da dener.

**Test edilmedi:** `pkexec` ile root yolu (şifre gerekir) ve gerçek blok aygıt (ffmpeg'in
kullanıcıya düşürülmesi dahil); gerçek Windows'ta USN ve VSS içeriği; gerçek telefon videolarıyla
onarım / kare kurtarma; büyük gerçek ext4 diskte kayıt defteri taramasının süresi; `dest_conflict`'in
blok aygıt dalı; RAR (rar aracı yok), PSD, FLV, MPEG-PS, OLE dışı Office sürümleri.

## Mimari

- Arayüz root olmaz. Motor ayrı süreç: disk için `pkexec /usr/bin/python3 -I kurtarma_motoru.py`,
  görüntü dosyası / çöp kutusu için doğrudan. Protokol: stdin'e JSON komut (`scan`, `stop`, `reset`,
  `preview`, `recover`, `cancel`, `quit`, `verify`, `repair`, `salvage` …), stdout'tan JSON olay
  (`ready`, `volume`, `phase`, `file`, `warning`, `done`, `rec_progress`, `rec_done`, `verified`,
  `verify_done`, `repair_done`, `salvage_progress`, `salvage_done` …). Sonuçlar (`FOUND`) yalnızca motorun belleğinde.
- `-I` yüzünden motor tek dosya; arayüz motoru modül olarak da içe aktarır (`dest_conflict`,
  `fmt_size`, sabitler).
- Root süreç sinyalle durdurulamaz: arayüz stdin'i kapatır, motor çıkar.
- Önizleme `$XDG_RUNTIME_DIR` (tmpfs) altına yazılır: taranan diske yazmamak için. `/tmp` kullanma
  (kök bölümdeyse `dest_conflict` reddeder ve silinmiş veriyi ezebilir).
- **Önizleme taşması (05.12.2026, kullanıcının gerçek taraması):** 1 saatlik taramada aynı JPG'nin
  önizlemesi ~6300 kez istendi, `/run/user/1000` (3,2 GB) doldu; sonra önizleme ve "Önizle" sessizce
  çalışmadı. Sinyal fırtınasının kaynağı sahte veriyle yeniden üretilemedi (satır ekleme / sıralama /
  süzgeç denendi). Önlemler: arayüzde `preview_pending` (aynı id için tek istek) ve `_on_row_changed`'de
  aynı satır kontrolü; motorda `PREVIEWS` (id → yol, ikinci kez yazılmaz), yazmadan önce `statvfs`
  ile yer kontrolü, yazma hatasında yarım dosya silinir; arayüz önizleme klasörünü `PREVIEW_LIMIT`
  (512 MB) altında tutar, hatayı gösterir. Klasörde `.pid` var; `clean_stale_tmp` sahibi kapanmış
  klasörleri (eski sürümden `.pid`'siz olanları 1 sa dokunulmadıysa) siler.
- Kurtarmada `fchown`/`chown` hataları yok sayılır: FAT32/exFAT USB bellek sahipliği desteklemez.
- Hedef kontrolü (`dest_conflict`): hedefin `st_dev`'i kaynak bölümle aynıysa ya da kaynak bütün
  diskse ve hedef onun bölümündeyse (LVM/LUKS `slaves` zinciri dahil) reddedilir.

### Hızlı tarama (dosya sistemi)
- FAT12/16/32: silinmiş girişler (0xE5), LFN parçaları sağlama toplamıyla (silinmişte ilk harf
  0x20–0x7E denenerek) birleştirilir. Silinen dosya ardışık kümelerde varsayılır; FAT'ta kümelerden
  biri doluysa "üzerine yazılmış". Silinmiş klasörler `.`/`..` girişi varsa okunur.
- exFAT: 0x05/0x40/0x41 girişleri; NoFatChain yoksa ve FAT zinciri duruyorsa zincir kullanılır.
  Ayırma bit eşlemi kökteki 0x81 girişinden.
- NTFS: $MFT çalıştırma listesiyle okunur, düzeltme dizisi (fixup) uygulanır; uzantı kayıtlarındaki
  $DATA'lar temel kayda eklenir; kayıt içi (resident) küçük dosyalar da kurtarılır. **Linux ntfs3
  sürücüsü silerken $FILE_NAME'i siliyor** (Windows silmiyor): bu kayıtlar `Adı bulunamayanlar`
  altında, türü içerikten (`identify`) bulunarak `kayit_<no>.<uzantı>` adıyla listelenir. Ad yine de
  iki yerden gelebilir (`deleted_files`): önce `$UsnJrnl:$J` (V2/V3 kayıtları, sıra S ya da S−1),
  sonra klasörlerin INDX bloklarındaki boşluk (`index_entries(slack=True)`: bu klasörün 6 baytlık
  kayıt no'su "üst klasör" olarak aranır, giriş başlığı 16 bayt önce, 8'e hizalı). Küçük klasörde
  (INDEX_ROOT, MFT kaydının içinde) ad kalmaz. (Eski not "adlar diskte başka yerde kalmıyor" küçük
  klasörlü görüntü içindi.)
- NTFS Geri Dönüşüm Kutusu: `$Recycle.Bin/<SID>/$Rxxxx` içerik, `$Ixxxx` asıl yol (v1 520 bayt
  sabit, v2 karakter sayılı). Silinmiş `$I` kayıtları da okunur (boşaltılmış kutu); `$R` klasörleri
  içleriyle. `RB_DIR` altında listelenir, klasör süzgeci `orig_dir`'e göre. Test: `mk_geridonusum.sh`.
- VSS (gölge kopya): yalnızca algılama (`vss_snapshots`: 0x1E00'deki GUID + katalog blokları);
  uyarıda `vshadowmount` tarifi. Gerçek VSS içeriği hiç denenmedi (yalnız sentetik başlık).
  USN yalnızca sentetik günlükle (`mk_usn.py`) denendi.
- ext2/3/4 (`ExtFS.deleted_files`, 06.12.2026): silinen inode = links 0, dtime ≠ 0 (inode tablosunun
  yalnızca kullanılmış kısmı okunur: GDT_CSUM/METADATA_CSUM varsa `itable_unused`, INODE_UNINIT
  atlanır). **Sahte görüntüde ölçüldü:** ext4 silmede inode'daki extent başlığının sayı ve
  derinliğini, boyutu ve inode içi extent'leri sıfırlar; derinlik ≥ 1 ise inode'daki indeks girişi
  (`ei_leaf`) ve dışarıdaki yaprak blok **kalır** → 4'ten çok parçalı dosyalar defter olmadan bulunur
  (boyut `identify` ya da `trim_zeros`, durum "Boyut tahmini"). Kayıt defteri (jbd2, inode 8;
  csum v2/v3, 64bit, ESCAPE/SAME_UUID/LAST bayrakları; döngüsel, tüm bloklar taranır): inode tablosu
  bloklarının kopyalarından silinmeden önceki son inode (links > 0, aynı i_generation) → tam boyut ve
  blok listesi; klasör bloğu kopyalarından adlar (sahibi canlı klasörün blok haritasından ya da `.`
  girişinden). Silinen klasörler defterdeki inode kopyasıyla okunur (`..` → yol). Klasör bloğu
  boşluğundaki silinmiş girişler de okunur ama **bu çekirdek (7.0) silinen girişi sıfırlıyor**;
  ad pratikte yalnızca defterden. ext2'de blok göstergeleri silinmez (`_indirect`). meta_bg ve
  inline_data desteklenmiyor. Test: `test/mk_ext4_sil.sh` + `test/ext4_dene.py` (`deftersiz`
  seçeneği defteri sıfırlanmış kopyayla dener); 4K ve 1K blokta hepsi birebir.
- Hızlı taramada bulunan dosyaların ilk 4 KB'ı uzantısıyla karşılaştırılır (`content_status`):
  tamamen sıfırsa "TRIM", imza uyuşmuyorsa "üzerine yazılmış".

### Doğrulama (yapı denetimi)
- `VERIFIERS` (saf Python; motor root çalıştığı için C çözücüsü güvenilmeyen veriyle çalışmaz):
  JPEG entropi verisi (FF xx geçerliliği, 4 KB sıfır), PNG CRC + zlib, GIF blokları, ZIP merkez
  dizini + inflate + CRC (ZIP64), gzip, MP3 çerçeve zinciri, PDF xref, MP4 örnek tabloları + NAL
  yürüyüşü (H.264/HEVC içeriğinde `00 00 0[0-2]` olamaz: `NAL_FORBIDDEN`). `Verifier` iş parçacığı:
  ön (açılan dosya) ve toplu kuyruk. Test: `test/dogrula_dene.py` (sağlam / kesik / rastgele /
  sıfır; rastgele veri kare içindeyse yakalanmaz, `EXPECTED_MISS`).

### Video onarımı ve kare kurtarma
- İki parçalı MP4 (`rebuild_bifragment`): derin taramada hizasız `moov....mvhd` araması
  (`ORPHAN_MOOV`, devamda saklanmıyor); chunk ofsetleri başlıktaki mdat'a sığan moov eşlenir; bölme
  noktası her iki parçada küme hizalı, NAL yürüyüşüyle daraltılır, adaylar ffmpeg'le (kullanıcı
  olarak, borudan) anahtar kareden çözülüp gizleme (concealment) mesajı + AAC + kare sıçramasıyla
  puanlanır. Test: `mk_parcali_video.py` (30/30 birebir).
- Örnekle onarım (`repair_with_reference`, untrunc benzeri): örneğin avcC/hvcC'si, kare başı imzaları
  (`nal_start_key`) ve en büyük örnek ×4 ile yeniden eşzamanlama; H.264 `dts2pts` ile remux
  (ffmpeg ≥ 6). HEVC'de ~3 kare kayıp. Test: `onar_dene.py`, `gui_onar_test.py`.
- Kare kurtarma (`salvage_frames`): dizin okunabiliyorsa anahtar kareler örnek tablosundan (`stss`,
  0 tabanlı), yoksa NAL yürüyüşü (`nal_iter`). Ayarlar (`video_param_candidates`): kendi moov'u,
  örnek, FOUND'daki dizinli videolar; birkaç anahtar kareyi hatasız çözen seçilir. NAL'lerin
  baytları değil yerleri tutulur (uzun videoda bellek). **Tuzak:** ses verisinde yakalanan sahte
  uzun "NAL"ler gerçek kareleri yutuyordu (`00 00 xx yy` uzunluk önekleri yasak desen değil);
  `_nal_cap` (SPS/PPS ≤ 4 KB, SEI ≤ 256 KB) ve adayların imza / en büyük örnek sınırlarıyla
  çözüldü. Test: `test/kare_dene.py` (H.264 ve HEVC, 6 durum).

### Derin tarama
- Yalnızca boş alan taranır (FAT/exFAT/NTFS/ext bit eşlemleri); dosya sistemi bilinmiyorsa tüm alan.
- Adaylar yalnızca küme/blok sınırlarında aranır: `memoryview.cast("I")[ofset::adım]` ile hizalı
  4 baytlık kelimeler alınıp imza kümesiyle kesiştirilir (C hızında). BMP gibi kısa imzalar regex.
- Her biçimin işleyicisi dosyanın sonunu yapısından hesaplar (MP4 kutuları, JPEG işaretçileri, ZIP
  merkez dizini, OLE FAT'ı, RIFF/ASF/EBML boyutları, gzip/xz/bz2 akışı sonuna kadar açılarak…).
  Sonu bilinmeyenler (FLAC, boyutu 0 olan mdat…) bir sonraki adaya / boş alanın sonuna kadar alınır,
  sondaki sıfırlar kırpılır, durum "Boyut tahmini".
- Hızlı taramada bulunan dosyaların başlangıçları (`known`) derin taramada atlanır: aynı dosya iki
  kez listelenmez.
- Adlandırma: tarih varsa (EXIF, mvhd, ASF, PDF CreationDate, docProps) `YYYY-AA-GG SS.DD.ss.uzantı`,
  başlık varsa (ID3, PDF /Title, dc:title) başlık, yoksa `video_00001.mp4`.

### Arayüz performansı (05.12.2026)
- Kullanıcının 1 saatlik taraması 83 bin dosya buldu; bilgisayar kullanılamaz hale geldi. Ölçüm:
  `GtkTreeModelFilter` ve `GtkTreeModelSort` her satır eklemesinde tüm satırları dolaşıyor (karesel:
  80 bin satır 120 sn CPU, 8,5 sn donma). Bu yüzden ikisi de kaldırıldı: `self.rows` (id → satır
  listesi) tüm sonuçlar; süzme (`_passes`) ve sıralama (`_rebuild`, sütun başlığı tıklaması) Python'da;
  görünüm düz bir `ListStore` (`insert_with_valuesv`, toplu kurulum görünüme bağlı değilken).
  Tarama sırasında yeni satırlar sona eklenir, sıralı görünüm en çok 8 sn'de bir yeniden kurulur.
  Sonuç: 80 bin satır 1,6 sn CPU, en uzun donma 0,08 sn; süzgeç değişimi ~0,3 sn.
- Motor `lower_priority()`: nice 10 + `ioprio_set` IDLE (sonradan açılan iş parçacıkları devralır;
  doğrulandı). Derin tarama okuduğu her parçayı `posix_fadvise(DONTNEED)` ile önbellekten bırakır
  (önceden 10 GB+ "buff" birikiyordu).

- **`insert_with_valuesv` tuzağı (05.12.2026, gerçek tarama):** değerler sütun tipine göre değil Python
  tipine göre dönüştürülür; Python int → 32 bit gint. 2 GB'tan büyük dosyada `OverflowError` çıktı,
  `_drain` zamanlayıcısı öldü, pencere tarama sürerken hiçbir şey göstermedi. Boyut ve tarih sütunları
  bu yüzden `float` (double). `_drain` artık her olayı try/except içinde işler. Yük testlerinde
  2^31'den büyük boyut ve 2038 sonrası tarih kullan.

### Tarama kaydı
- `save` komutu (motor, worker iş parçacığı): gzip'li JSON satırları: `header` (kaynak, boyut, ilk 1 MB
  sha256, `/dev/disk/by-id` adları, arayüz bilgisi), `volume`'lar, `file`'lar (`Found` alanları; `data`
  base64). İzin 600, kullanıcıya `fchown`; `dest_conflict` ile taranan diske yazmaz. Yeri kullanıcı
  seçer (USB kısayol ve başlangıç klasörü).
- `load` komutu tarama iş parçacığında: boyut farklıysa reddeder, ilk 1 MB farklıysa uyarır; id'ler
  korunur. Arayüz başlığı kendisi okur (`read_scan_header`), diski by-id ile bulur.
- **Oturum kaydı (kullanıcı isteği, 05.12.2026: "sonra soracağına çalışırken buraya yazsın,
  kapatılıp açılınca kaldığı yerden devam etsin").** Önceki sürümde kayıt pencereye bağlıydı;
  pencere donunca (OverflowError) hiç kayıt yapılamadı. Şimdi **motor** yazar: `Session`
  (`scan` isteğindeki `autosave={path, meta}`), `AUTOSAVE_SEC` (60 sn) aralıkla değişiklik varsa,
  hızlı tarama bitince, tarama bitince / durunca ve stdin kapanınca (`serve` tarama iş parçacığını
  bekler) yazar. Başlıkta `progress`: `phase` (quick/deep/done), `deep_done`/`deep_total` (bayt),
  `complete`, `stopped_by_user`, `params`. `Emitter` pencere kapandıktan sonraki yazma hatalarını yutar.
- Devam: `scan` + `resume=<kayıt>`: kayıttaki dosyalar yüklenir, hızlı tarama atlanır, derin tarama
  `drop_prefix` ile `deep_done` bayttan sürer; yüklenenlerin başlangıçları `known`'a eklenir (tekrar
  yok), `carve_counters` ad sayaçlarını sürdürür. Kesip devam = kesintisiz tarama (aynı küme ve adlar;
  disk/ext4/NTFS görüntülerinde denendi).
- Arayüz: kayıt yeri `~/.config/useful-apps/dosya-kurtarma.json` `save_dir` (yoksa ilk USB, sonra ev);
  taranan diskteyse sıradaki. Dosya: `<yer>/Dosya Kurtarma taramaları/Tarama <disk> <tarih>.dktarama`.
  Ayar dosyası taranan diskteyse yazılmaz (`save_config(cfg, source)`); son kayıt o zaman kayıt
  klasörlerinde en yeni dosya aranarak bulunur (`find_last_session`). Açılışta (`map`) yarıda kalan
  (`session_state == "yarida"`) sürer, `auto_resume` ise bitmiş sonuçlar açılır; "← Yeni tarama"
  `auto_resume`'u kapatır. "Durdur"la kesilen: sonuçlar + "Taramaya devam et". Oturum kaydı varken
  kapatma sorusuz. Araçlar penceresi yarıda kalan tarama varsa Dosya Kurtarma sekmesiyle açılır.
- Test: `DOSYA_KURTARMA_TEST_YAVAS=<sn>` derin taramayı yavaşlatır (pkexec ortamı temizler, gerçek
  taramada etkisiz). Testlerde `dk.CONFIG_PATH` ve `dk.session_dirs` test klasörüne yönlendirilir
  (kullanıcının USB'sine / ayarına yazılmasın).

### Galeri
- `GalleryGrid`: kendi çizdiği ızgara (DrawingArea + kendi kaydırma çubuğu); yalnızca görünen
  kutucuklar çizilir (80 bin öğede kare başına ~4 ms). GtkFlowBox kullanma: binlerce çocuk widget'ta
  bellek ve yerleşim çöker, eski sürüm bu yüzden 120'lik sayfalıydı. Görünen + bir ekran ilerisinin
  küçük resimleri istenir.
- Klasör kutucukları (`_gal_fill`): "Tüm dosyalar" ya da `dir:` süzgecinde gerçek klasörler kutucuk
  (`("dir", anahtar, ad, sayı, örnek id)`), tıklayınca kenar çubuğunda o düğüm seçilir. Tek alt
  klasörlü ara katlar atlanır (DCIM › Kamera). Derin tarama (`origin == "carve"`) klasörlenmez, düz
  akar (kullanıcının isteği 05.12.2026: "isimsizleri klasörleme"). Tür / uzantı süzgecinde ve
  aramada düz.
- `Thumbs` (motor): istenen id'leri sırayla geçici klasöre `kucuk-<id>.<uzantı>` olarak yazar; yeni
  istek kuyruğu değiştirir (kaydırınca eskiler okunmaz).
- Video kareleri (`video_frames`, motor): video kopyalanmaz. `RangeServer` dosyayı yalnızca
  127.0.0.1'de rastgele bir adreste (token) HTTP aralık istekleriyle sunar (`read_range`: parçalı /
  boşluklu dosyalar dahil); ffprobe süreyi, ffmpeg süreye yayılmış 3 ya da 6 kareyi (`-ss`, 480×360
  JPEG) alır; `kare-<id>-<i>.jpg`. ffmpeg/ffprobe **root olarak çalışmaz** (`run_as_user`: kullanıcı
  uid/gid, ek grup yok) ve `FF_SAFE` ile yalnızca http/tcp ve video biçimlerine izin verilir (oynatma
  listesi kılığındaki bir dosya diskten başka şey okutamasın). Kaydırınca gelen yeni istekte de
  varsa yarım kalan video bırakılmaz. Arayüz JPEG baytlarını tutar (`video_frames`, en çok 400
  video), kapak ikinci kare; galeride fare konumuna göre kare (`_motion`), sağ panelde şerit.
  Root (pkexec) yolunda ayrıcalık düşürme sahte veriyle denenemedi (test motoru kullanıcı olarak
  çalışıyor).
- Açılışta yalnızca **yarıda kalmış** tarama kendiliğinden sürer; bitmiş tarama `AUTO_OPEN_MAX`
  (50 bin) dosyadan büyükse yüklenmez (05.12.2026: sistem NVMe'sinin taraması 492 bin dosya; her
  açılışta 1 dk %100 işlemci, 2,3 GB bellek; kullanıcı "durdur" dedi). Devam için yükleme
  durdurulursa motor oturum kaydını **yazmaz** (`SESSION.path = None`): yoksa yarım liste tam kaydın
  üzerine yazılırdı (`test`: sahte 200 bin dosyalık oturum, 0,3 sn'de durdur, kayıt aynı kalmalı).
- Tarama öncesi penceresi (`ScanOptionsDialog`, kullanıcının isteği 05.12.2026): türler, simgeler /
  küçük görseller (en uzun kenar < 128/256/512/1024 px), hızlı / derin; seçimler ayarlarda
  (`scan_types`, `min_image_px`, `scan_quick`, `scan_deep`). Motorda `ScanFilter` (`FILTER`):
  atlananlar listelenmez, sayıları `done` olayında `skipped`. Süzgeç `progress.params`'a yazılır, devam
  eden tarama aynı seçimlerle sürer. Görsel ölçüsü (`w`, `h`, `image_dims`) her zaman okunur ve
  kayda girer; sonuç ekranındaki "Küçük görselleri gizle" bunu, ölçüsüz eski kayıtlarda 16 KB'ı
  kullanır.
- **Klasör seçilince yalnızca o klasör** (kullanıcı: "tüm diski taramaya başlıyor"): hızlı taramada
  `folder_rel` dışındaki kayıtlar, çöpte `trash_folder` dışındakiler atlanır (büyük-küçük harf
  duyarsız, `DCIMX` ≠ `DCIM`). Derin tarama klasörle sınırlanamaz (adsız, bütün boş alan); klasörde
  varsayılan kapalı, pencerede açıklamasıyla isteğe bağlı.
- Küçük resim hızı (05.12.2026): `exif_thumbnail` — 256 KB'tan büyük JPEG'lerde yalnızca ilk 128 KB
  okunur, EXIF'e gömülü küçük resim (≥120 px) kullanılır (4 MB'lık fotoğrafta 29 ms → 1,2 ms,
  4 MB → 0,13 MB okuma). Yön ana resmin EXIF'inden (`orient`), kameranın 160×120'ye eklediği siyah
  bantlar ana resmin oranıyla (`aspect`) kesilir (`exif_thumb_pixbuf`). `Thumbs` iki iş parçacığı
  (`busy` kümesi aynı dosyayı ikisi birden yapmasın), disk önceliği best-effort
  (`thumb_io_priority`; tarama "idle"da kalır). Arayüzde üç çözücü iş parçacığı.
- Video: `-skip_frame nokey -threads 1` ile yalnızca anahtar kareler; 4K HEVC 30 sn'de 6 kare
  2,7 sn / 12,8 sn işlemci → 1,3 sn / 1,5 sn. Son anahtar kareden sonraki saniyede kare çıkmaz, eksikler
  tam konumla tek tek alınır. **CUDA denendi ve kullanılmadı** (kullanıcı sordu): tam konumda işlemciyi
  4,6 sn'ye indiriyor ama daha yavaş (3,5 sn), anahtar kare yolunda kazanç yok. Laptopta NVIDIA yok.
- Arka plan iş parçacığından arayüze `GLib.idle_add(..., priority=GLib.PRIORITY_DEFAULT)`: varsayılan
  boşta önceliğinde, dönen gösterge (spinner) sürekli yeniden çizim isterken çağrı hiç çalışmıyordu
  (sağ paneldeki video kareleri gelmiyordu). Arayüz ayrı iş parçacığında çözüp
  (`GdkPixbuf`, EXIF yönü) dosyayı hemen siler; bellekte en çok 1500 küçük resim.
- Geçici alan koruması `room_problem`: tmpfs'te en az 1 GB ya da yarısı boş kalmalı (önizleme ve
  küçük resim).
- Kaynak listesinde tek tıklama hem `row-selected` hem `row-activated` gönderiyor: seçim penceresi
  yalnızca etkinleşmede açılır (önceden iki kez açılıyordu), `_choosing` ile tekrar açılmaz.

## Araçlar penceresi

`../araclar/araclar.py` bu paneli `KurtarmaTab` olarak gömer (`importlib` ile yükler). Panelin
kendi araç çubuğu var; pencerenin başlık çubuğuna bağımlı değil.
