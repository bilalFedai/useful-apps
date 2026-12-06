# USB Temizle

USB belleği ya da USB diski, içindekiler bir daha hiçbir programla görülemeyecek biçimde siler ve
kullanıma hazırlar (biçimlendirir).

```bash
./usb_temizle.py
```

Araçlar penceresinde de "USB Temizle" sekmesi olarak var. Uygulama menüsüne eklemek için:
`../araclar/kisayollari-kur.sh`.

## Ne yapar

1. Yalnızca **USB ile takılı** aygıtları listeler; bilgisayarın kendi diskleri hiç görünmez.
   Sistemin kullandığı bir USB disk (ör. `/home` ya da `/` onun üzerindeyse) seçilemez.
2. Seçtiğiniz aygıtın bağlı bölümlerinin bağlantısını keser.
3. Aygıtın **her baytının** üzerine yazar: sıfırla (1 geçiş, önerilen) ya da önce rastgele
   veri, sonra sıfırla (2 geçiş).
4. **Doğrular:** aygıtın tamamını geri okur, her baytın sıfır olduğunu denetler. Silinmemiş tek
   bayt bile varsa söyler ve biçimlendirmez (arızalı ya da sahte kapasiteli USB).
5. Biçimlendirir: exFAT (önerilen; Windows, Mac, Linux, telefon), FAT32 (eski cihazlar; 4 GB'tan
   büyük dosya olmaz), NTFS ya da ext4.

Başlarken bir kez yönetici parolası sorulur (aygıtın tamamına yazmak için). Silme işini ayrı küçük
bir süreç (`temizle_motoru.py`) root olarak yapar; pencere root olmaz. Biçimlendirme, Diskler
uygulamasının da kullandığı udisks ile yapılır.

Son onayda aygıtın adı, boyutu ve içindeki bölümler gösterilir; "anladım" işaretlenmeden silme
başlamaz. Silme sürerken pencere kapatılırsa sorulur.

## Ne kadar sürer

Aygıtın hızına bağlı. Yavaş bir USB 2.0 bellekte GB başına 1–3 dakika (32 GB ≈ 30–90 dk),
hızlı bir USB 3 bellekte birkaç saniye. Doğrulama okuma olduğu için genelde yazmadan hızlıdır.
2 geçiş yazma süresini ikiye katlar.

## Sınırı (dürüstçe)

Silmeden sonra USB'yi hangi programla okursanız okuyun (Dosya Kurtarma, PhotoRec, TestDisk…)
yalnızca sıfır görürsünüz. Ama USB bellekler (flash) yıpranan hücreleri yedek hücrelerle
değiştirir; yedeğe alınmış eski hücrelere normal yolla yazılamaz. Bunlara da normal yolla
erişilemez; yalnızca bellek yongası sökülüp özel cihazla okunabilir. Çok gizli veri taşımış bir
USB için tek kesin yol fiziksel olarak yok etmektir.

## Dosyalar

- `usb_temizle.py`: arayüz (GTK3). `TemizlePaneli` başka pencereye gömülebilir.
- `temizle_motoru.py`: silme + doğrulama (root, pkexec).
- `test/motor_test.py <klasör>`: motorun güvenlik denetimleri ve hata yolları (sahte dosyalarla).
- `test/gui_test.py <sahte USB .img> <klasör> [kurtarma motoru]`: uçtan uca, sahte görüntüyle.
