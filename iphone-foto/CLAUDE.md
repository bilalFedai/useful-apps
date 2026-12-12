# iphone-foto — ajan notları

Kök `CLAUDE.md`'deki kurallar geçerli (Türkçe, yalnızca `main`). Kullanıcının isteği (08.12.2026):
"iPhone'daki fotoğraflarımı albüm şeklinde almak için bir uygulama … ekran kapanınca bağlantı
kopuyor gibi, bu da olmayacak." ("Ekran" telefonun mu bilgisayarın mı belli değildi: ikisi de ele alındı.)

## Kişisel veri

- Kullanıcının telefonuna / fotoğraflarına testte dokunma: `idevice_id`, `ifuse` gerçek cihazla
  çalıştırılmaz. Testler `test/sahte_iphone.py` klasörüyle (`--kaynak`); arayüz testinde
  `cihaz_lister` sahte, Araçlar sekmesi denemesinde `PATH` boş verildi (idevice_id bulunmasın).
- Testte ekranda pencere açma (`gui_test.py` diyalogları göstermez; bkz. is-takip notu).

## Mimari

- `foto_motoru.py` ayrı süreç (FUSE bağlantısı kopunca okuma takılabilir; pencere donmasın). JSON
  satırları: bagli, okunuyor, kutuphane, plan, ilerleme, bekliyor, baglandi, bitti, durdu, hata.
  SIGTERM → `.part` silinir, telefon ayrılır.
- Bağlama: `ifuse -u UDID $XDG_RUNTIME_DIR/iphone-foto/UDID` (AFC, /var/mobile/Media), ayırma
  `fusermount -uz`. Eşleştirme `idevicepair pair` (telefonda "Güven" + parola).
- Albümler `PhotoData/Photos.sqlite` (+ `-wal`, `-shm` birlikte kopyalanır; son değişiklikler -wal'da):
  - varlık tablosu `ZASSET` (iOS 14+) ya da `ZGENERICASSET`; `ZTRASHEDSTATE` = Son Silinenler,
    `ZHIDDEN` = Gizli (alınmaz), `ZKIND` 1 = video, `ZKINDSUBTYPE` 2 = canlı fotoğraf.
  - `ZGENERICALBUM.ZKIND`: 2 kullanıcı albümü, 4000 klasör (`ZPARENTFOLDER` zinciri → alt klasör),
    1505 paylaşılan (alınmaz), 3999 kök; ötekiler akıllı / sistem albümü.
  - albüm ↔ varlık tablosunun adı sürüme göre değişir (`Z_28ASSETS(Z_28ALBUMS, Z_3ASSETS, Z_FOK_3ASSETS)`,
    eski `Z_26ASSETS(Z_26ALBUMS, Z_34ASSETS)`): sütun adlarından bulunur.
  - Düzenlenmiş hal: `PhotoData/Mutations/<ZDIRECTORY>/<ad>/Adjustments/FullSizeRender.*`.
  - Veritabanı yoksa / okunamazsa DCIM taranır (albümsüz; canlı fotoğrafın MOV'u ayrı sayılmaz).
- Tarih: `ZDATECREATED` + 978307200 (2001 başlangıçlı). Ay klasörü yerel saatle.
- Plan sırası ve adları her seferinde aynı (ad çakışması "ad (2).uz", büyük / küçük harf duyarsız):
  yarıda kalınca hedefte boyutu tutan dosya atlanır. Aynı kaynak dosya: aynı aktarımda `self.ilk`,
  önceki aktarımlarda hedefteki `.iphone-foto-dizin.json` → `os.link` (olmazsa yerel kopya).
- Kopma: `ENOTCONN/EIO/ENODEV…` ya da cihaz listede yoksa `Koptu` → ayır, `idevice_id -l`'de görünene
  ve bağlanana dek 2 sn'de bir dene, aynı dosyadan sür. Cihaz yerindeyken tek dosyada EIO → 3 deneme,
  sonra o dosya "okunamayan" sayılır.
- Pencere aktarımda `Gtk.Application.inhibit(SUSPEND | IDLE)`; Araçlar sekmesinde de pencerenin
  uygulaması üzerinden.
- HEIC → JPG: `heif-convert -q 92` (EXIF korunuyor, denendi). Geçici ad `.jpg` ile bitmeli
  (biçimi uzantıdan anlıyor). Bu makinede HEVC **kodlayıcı** yok: sahte HEIC'ler AV1 ile (`heif-enc -A`).

**Gerçek iPhone ile denenmedi** (08.12.2026): AFC'den `PhotoData/Photos.sqlite` okunması, ifuse'un
iOS 17/18 ile çalışması (Ubuntu'nun libimobiledevice 1.3.0'ı), kilitlenince gerçekte ne olduğu,
hız. Kullanıcı denedikten sonra buraya yaz.
