# iPhone Fotoğrafları

iPhone'daki fotoğraf ve videoları **albüm albüm** bilgisayara alır.

```bash
./iphone_foto.py
```

Araçlar penceresinde de "iPhone Fotoğrafları" sekmesi olarak var. Uygulama menüsüne eklemek için:
`../araclar/kisayollari-kur.sh`.

Gerekenler (Ubuntu 22.04 / 24.04): `sudo apt install ifuse libimobiledevice-utils libheif-examples`
(son paket yalnız HEIC → JPG çevirmek için). Eksikse uygulama hangi komutu çalıştıracağınızı söyler.

## Kullanım

1. iPhone'u kabloyla takın, kilidini açın. İlk kez takıyorsanız telefonda "Bu Bilgisayara Güvenilsin
   mi?" sorusuna **Güven** deyip parolanızı girin (uygulamadaki "Eşleştir" de bunu başlatır).
2. **Albümleri oku**: telefonun albümleri, her birinde kaç fotoğraf / video olduğu ve boyutu listelenir.
3. İstediğiniz albümleri işaretleyin, hedef klasörü seçin (varsayılan `~/Pictures/iPhone`), **Aktar**.

Hedefte:

```
iPhone/
  Albümler/<albüm>/…            klasör içindeki albümler alt klasör olur (Albümler/Aile/Okul)
  Albümde olmayanlar/2025-03/…   hiçbir albümde olmayanlar, ay ay
  Tüm fotoğraflar/2025-03/…      (isteğe bağlı) hepsi, ay ay
```

- Aynı fotoğraf birden çok albümdeyse (ya da "Tüm fotoğraflar" da seçiliyse) diskte **bir kez** yer
  kaplar: öteki klasörlerdeki kopyalar aynı dosyaya bağlantıdır (exFAT / FAT32 disklerde bağlantı
  olmadığı için kopyalanır, ama telefondan yeniden okunmaz).
- Dosyalar asıl halleriyle alınır (HEIC, MOV…); dosya tarihi çekim tarihidir.
- Seçenekler: düzenlenmiş fotoğrafın son hali (`IMG_0005 (düzenlenmiş).jpg`), canlı fotoğrafın kısa
  videosu (`.mov`), HEIC → JPG (çekim tarihi ve öteki EXIF bilgileri korunur).

## Ekran kapanınca / telefon kilitlenince bağlantı kopması

- **Bilgisayar tarafı:** aktarım sürerken uygulama ekranın kapanmasını ve uyku moduna geçmeyi
  engeller (GNOME oturum yöneticisi); aktarım bitince engel kalkar.
- **Telefon tarafı:** bağlantı koparsa (kilit, kablo, telefonun USB'yi kısıtlaması) uygulama hata
  verip durmaz: "bağlantı koptu" yazar, telefon yeniden görününce (gerekirse kilidi açın) kendiliğinden
  bağlanıp **kaldığı dosyadan** sürer. Yarım kalan dosya hedefe hiç yazılmaz (`.part` olarak iner,
  bitince adı verilir).
- iPhone 1 saatten uzun kilitli kalırsa USB veri bağlantısını kendisi kapatır (USB Kısıtlı Modu); kilidi
  açmanız yeter. En sorunsuzu: aktarım sırasında telefon şarjda ve kilidi açık kalsın (Ayarlar →
  Ekran ve Parlaklık → Otomatik Kilit → Hiçbir Zaman; bitince geri alın).
- Durdurup ya da pencereyi kapatıp sonra yeniden **Aktar**'a basarsanız alınmış dosyalar atlanır.

## Alınamayanlar

- **Yalnız iCloud'da olanlar:** iPhone'da "iPhone Saklama Alanını Optimize Et" açıksa bazı fotoğrafların
  telefonda yalnız küçük kopyası vardır; uygulama bunları sayar ve alamadığını söyler. Almak için
  iPhone'da Ayarlar → [adınız] → iCloud → Fotoğraflar → "İndir ve Orijinalleri Sakla" (telefonda yer
  gerekir), indikten sonra yeniden aktarın.
- **Paylaşılan albümler** (içerikleri iCloud'da), **Gizli** albüm ve **Son Silinenler** alınmaz.
- Albümler telefonun Fotoğraflar veritabanından okunur; okunamazsa (çok eski / farklı iOS) bütün
  fotoğraflar albümsüz, ay ay alınabilir.

## Gizlilik

Her şey bu bilgisayarda olur; fotoğraflar hiçbir yere gönderilmez. Telefonun veritabanının kopyası
okunduktan sonra silinir. Hedefte yalnız fotoğraflar ve `.iphone-foto-dizin.json` (hangi telefon
dosyasının nereye alındığı; tekrar aktarımda yeniden okumamak için) bulunur.

## Test

```bash
python3 test/motor_test.py                  # sahte iPhone klasörleriyle motor
python3 test/gui_test.py /tmp/iphone-test   # arayüz (ekranda pencere açmaz)
```

Testler `test/sahte_iphone.py` ile üretilen sahte bir telefon klasörü kullanır; gerçek telefona
bağlanmaz.
