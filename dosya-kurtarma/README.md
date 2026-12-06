# Dosya Kurtarma

Silinen dosyaları bulur, önizletir ve **yalnızca seçtiklerinizi** kurtarır. Video (MP4, MOV, MKV,
AVI…), fotoğraf (JPG, PNG, HEIC, RAW…), ses, belge (PDF, Word, Excel…) ve arşivler dahil.

```bash
./dosya_kurtarma.py
```

Uygulama menüsüne eklemek için: `../araclar/kisayollari-kur.sh` (Araçlar penceresinde de bir sekme
olarak var). Ek paket gerekmez; video önizlemesi için `ffmpeg` kullanılır (varsa).

## Kullanım

1. **Konum seçin:** çöp kutusu, bir klasör (örn. Resimler ya da USB bellekteki DCIM), bir disk /
   bölüm ya da disk görüntüsü (.img). Disk okumak için yönetici şifresi sorulur.
2. **Neleri arayacağınızı seçin.** "Taramayı başlat"tan sonra bir pencere sorar:
   - **Dosya türleri:** fotoğraf, video, ses, belge, arşiv, diğer (ör. yalnız fotoğraf ve video).
   - **Simgeler ve küçük görseller:** en uzun kenarı 128 / 256 / 512 / 1024 pikselden küçük
     görseller (program simgeleri, web küçük resimleri) listelenmez.
   - **Hızlı / derin tarama.** Klasör seçtiyseniz yalnızca o klasördeki silinen dosyalar (ve oradan
     çöpe atılanlar) listelenir. Derin tarama klasörle sınırlanamaz (bulduklarının adı ve klasörü
     bilinmez, bölümün bütün boş alanını okur); bu yüzden klasörde kapalı gelir.
   Seçimler bir dahaki tarama için hatırlanır; tarama bitince kaç dosyanın atlandığı yazar.
3. **Tarayın.** Bulunan dosyalar tarama sürerken listelenir.
   - Sonuç ekranındaki **Küçük görselleri gizle** eski taramalarda da çalışır (ölçüsü kayıtlı
     olmayanlarda 16 KB'tan küçük görseller gizlenir).
   - Solda **Dosya konumu** (bulunan klasörler) ve **Dosya türü** (Video → MP4 …) ağacı.
   - Dosyaya tıklayınca sağda önizleme (fotoğraf, videodan bir kare) ve bilgiler; çift tıklayınca
     varsayılan uygulamayla açılır.
   - **Galeri:** sağ üstteki "Galeri" düğmesi fotoğrafları küçük resimler olarak gösterir; sayfa yok,
     aşağı kaydırdıkça devam eder (tarama sürerken yeni bulunanlar sona eklenir). Diskteki gerçek
     klasörler (ör. telefonun `DCIM`'i) klasör kutucuğu olarak görünür: tıklayınca içine girilir,
     "Üst klasör" kutucuğu ya da Geri tuşu ile çıkılır. Derin taramanın adsız dosyaları klasörsüz, düz
     listelenir. Tür süzgecinde (Dosya türü → Fotoğraf) ya da aramada her şey düz gösterilir.
     Köşedeki kutucukla (ya da Ctrl+tık) işaretlenir; tıklayınca sağda bilgisi, çift tıklayınca açılır.
   - **Videolar:** galeride videolar da var (sağ altta ▶ ve süre). Fareyi kutucuğun üzerinde soldan sağa
     gezdirince videonun farklı yerlerinden kareler görünür (kısa videoda 3, uzunda 6). Videoya
     tıklayınca sağda büyük bir kare ve altında tüm kareler; küçük kareye tıklayınca o büyür. Video
     bunun için kopyalanmaz, yalnızca gereken parçaları okunur (`ffmpeg` gerekir:
     `sudo apt install ffmpeg`).
   - Sütun başlığına tıklayarak sıralayın (Boyut / Tarih büyükten küçüğe başlar).
   - **Durum** sütunu: "Sağlam görünüyor", "Boyut tahmini", "Üzerine yazılmış olabilir",
     "İçerik silinmiş (TRIM)", doğrulamadan sonra "Doğrulandı: sağlam" ya da "Bozuk (doğrulandı)".
   - **Doğrulama:** açtığınız dosya kendiliğinden, **Görünenleri doğrula** ile listedekilerin hepsi
     baştan sona denetlenir: JPEG'in sıkıştırılmış verisi, PNG / ZIP / gzip sağlama toplamları, GIF
     blokları, MP3 çerçeveleri, PDF nesne tablosu, MP4 / MOV'da her karenin diskteki yeri ve
     görüntü verisinin yapısı. Kurtarılan dosyalar da yazıldıktan sonra denetlenir. Sınır: bir
     görüntü karesinin içine başka (rastgele) veri karışmışsa yapı bozulmadığı için fark edilmez.
4. **İstediklerinizi işaretleyin** → **Seçilenleri kurtar…** → kaydedilecek yeri seçin. Takılı USB
   bellekler başta önerilir. Dosyalar `Kurtarılan dosyalar <tarih>` klasörüne, bulunan klasör
   yapısıyla yazılır.

5. **Tarama kendiliğinden kaydedilir ve kaldığı yerden sürer.** Sonuçlar (bulunan dosyaların adı,
   klasörü ve diskteki yeri; içerikleri değil) tarama sürerken dakikada bir, bitince ve pencere
   kapanınca `<kayıt yeri>/Dosya Kurtarma taramaları/` klasörüne yazılır. Kayıt yeri bir kez seçilir
   (varsayılan: takılı USB bellek; kaynak sayfasında **Kayıt yerini değiştir…**); taranan diskteyse
   sıradaki (USB, ev klasörü) kullanılır. Pencereyi istediğiniz an kapatabilirsiniz: yeniden
   açınca derin tarama kaldığı yerden sürer, bitmiş tarama sonuçlarıyla açılır. **Durdur** ile
   kesilen tarama açılınca sonuçlarıyla gelir; **Taramaya devam et** ile sürdürülür. Eski kayıtlar
   kaynak sayfasında **Son tarama** ve **Kayıtlı taramayı aç…** ile açılır.

### Bozuk videolar

- **Parçalı videolar** (derin tarama): dosya iki parçaya bölünmüşse (başı ve dizini, `moov`, ayrı
  yerlerde) parçalar karelerin diskteki düzeninden bulunup birleştirilir; adında "birleştirildi"
  yazar. Birleşim yeri kare kare çözülerek seçilir; emin olunamazsa durum "Boyut tahmini".
- **Videoyu onar…** (bozuk ya da dizini olmayan videoda sağ panelde): aynı telefon / kamerayla
  çekilmiş sağlam bir **örnek video** seçilir; görüntü yeniden kurulur, ses kurtarılmaz. Örnek
  video yanlış ayarlıysa uyarır. HEVC (H.265) videolarda baştaki / sondaki birkaç kare
  kaybolabilir.
- **Karelerini kurtar…** (aynı yerde): video kurtarılamasa bile içindeki anahtar kareler JPEG
  olarak `<video adı> - kareler` klasörüne çıkarılır (telefon videolarında genelde 1–2 saniyede
  bir kare; en çok 400). Kareleri çözmek için gereken ayarlar videonun kendisinden, aynı taramada
  bulunan sağlam videolardan ya da sizin seçeceğiniz bir örnek videodan alınır. Aradaki kareler
  öncekilere dayandığı için kurtarılamaz.

**Taranan diske kaydetmeyin.** Yazılan her dosya, henüz kurtarılmamış silinmiş dosyaların üzerine
yazılabilir. Uygulama aynı bölüme kaydetmeye izin vermez.

## Ne zaman ne bulunur

| Dosya sistemi | Silinen dosyanın adı ve klasörü | Derin tarama (adsız) |
|---|---|---|
| FAT32, exFAT (USB bellek, hafıza kartı) | bulunur | boş alanda |
| NTFS (Windows) | Windows'ta silindiyse bulunur; Linux'ta silindiyse ad klasör dizinindeki artıklardan ya da değişiklik günlüğünden (USN) bulunabilir, yoksa "Adı bulunamayanlar" | boş alanda |
| ext4 (Ubuntu) | kayıt defterinde (journal) kopyası duruyorsa bulunur; yoksa yalnızca parçalı büyük dosyalar adsız bulunur | boş alanda |
| btrfs, xfs ve diğerleri | bulunamaz | tüm alan (mevcut dosyalar da çıkabilir) |
| Bölümlenmemiş alan (silinmiş bölüm) | — | tüm alan |

- **Hızlı tarama:** dosya sisteminin kayıtlarından silinen dosyalar, adı, klasörü ve tarihiyle.
- **Derin tarama:** boş alanda dosya imzaları aranır; dosyanın sonu biçimine göre hesaplanır.
  Ad ve klasör bulunamaz; fotoğraf ve videolarda tarih, belgelerde başlık okunabiliyorsa ad
  olarak kullanılır.
- **Windows'ta ek kaynaklar:** Geri Dönüşüm Kutusu'ndakiler (boşaltılmış olsa da) asıl adı ve
  klasörüyle "Geri Dönüşüm Kutusu (Windows)" altında. Gölge kopyalar (geri yükleme noktaları)
  yalnızca **fark edilir**: varsa uyarı çıkar ve `vshadowmount` ile nasıl açılacağı yazılır; içleri
  taranmaz.
- **ext4:** Ubuntu'nun dosya sistemi silinen dosyanın boyutunu ve blok listesini siler. İki şey
  kalır: (1) kayıt defterindeki (journal) eski kopyalar: son silinenler adı, klasörü ve tam
  boyutuyla bulunur; defter döngüseldir, silmeden sonra çok yazıldıysa kopyalar gider. (2) 4'ten çok
  parçaya bölünmüş büyük dosyaların blok listesi ayrı bir blokta durur: bunlar adsız, boyutu
  içerikten bulunarak çıkar. Yeni Linux çekirdekleri (denendi: 7.0) klasördeki silinen girişin
  adını da sıfırlıyor; ad yalnızca kayıt defterinden gelir.
- **SSD'ler:** Ubuntu haftada bir TRIM çalıştırır (`fstrim.timer`); TRIM'lenen alan sıfırlanır ve
  kurtarılamaz. USB bellek ve hafıza kartlarında şans çok daha yüksektir.
- Parçalı (fragmanlı) dosyalar derin taramada bozuk çıkabilir (iki parçalı videolar birleştirilir,
  yukarıya bakın). Hızlı tarama NTFS'te ve ext4'te parçaları doğru birleştirir.

## Tarama sırasında bilgisayar

Tarama arka planda düşük öncelikle çalışır: işlemci önceliği düşük (nice 10), disk önceliği "idle"
(diski başka bir program kullanırken tarama bekler) ve okunan veri disk önbelleğinde tutulmaz.
Taranan disk sistem diskiyse yine de yavaşlık olabilir; tarama o zaman daha uzun sürer.

## Gizlilik

Hiçbir şey ağa gönderilmez; tarama sonuçları yalnızca siz "Sonuçları kaydet…" deyip yer
seçerseniz kaydedilir (dosya izni 600). Taranan diske hiçbir şey yazılmaz (aygıt
salt okunur açılır). Önizlemeler bellekteki geçici klasöre (`$XDG_RUNTIME_DIR`) yazılır, pencere
kapanınca silinir.

## Dosyalar

- Her "Seçilenleri kurtar…" seçilen yerde yeni bir `Kurtarılan dosyalar <tarih saat>` klasörü açar
  (aynı dakikada ikincisi `(2)` alır).
- `dosya_kurtarma.py`: arayüz (GTK3). `KurtarmaPaneli` başka bir pencereye gömülebilir.
- `kurtarma_motoru.py`: tarama / kurtarma motoru; ayrı süreç, disk için `pkexec` ile root.
  Geliştirme için: `python3 -I kurtarma_motoru.py --test [--deep-only] <görüntü> [hedef]`.
- `test/`: sahte verilerle uçtan uca test (`test/hepsini_dene.sh <çalışma klasörü>`).
