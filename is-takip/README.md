# İş Takip

İş ilanlarını toplar, CV'nize ne kadar uyduğunu ATS gibi ölçer, başvurularınızı takip eder.

```bash
./is_takip.py
```

Araçlar penceresinde de "İş Takip" sekmesi olarak var. Uygulama menüsüne eklemek için:
`../araclar/kisayollari-kur.sh`.

## Ne yapar

1. **İlanları toplar** (herkese açık, izinli arayüzlerden; açılışta 6 saatte bir kendiliğinden,
   "İlanları yenile" ile istendiğinde):
   - Himalayas: Türkiye'den çalışılabilen uzaktan işler (en verimli kaynak)
   - Remotive, Remote OK, Arbeitnow (uzaktan işler; Türkiye / Avrupa / dünya geneli olanlar)
   - Şirketlerin kariyer sayfaları: Lever, Greenhouse, Ashby, SmartRecruiters. Varsayılan liste:
     Trendyol, Insider One, Commencis, Picus, iyzico, Dream Games, Codeway, Delivery Hero.
     Ayarlar'dan şirket eklenebilir (kariyer sayfası adresindeki ad: `lever:sirketadi`), "Şirketleri
     denetle" kaç ilanı olduğunu gösterir. Yalnız Türkiye'deki ya da Türkiye'den uzaktan yapılabilen
     ilanlar alınır.
2. **Süzer:** başlıkta "java, backend, architect, mimar…" geçenler kalır; "junior, frontend, mobile,
   sales, php…" geçenler elenir (Ayarlar'dan değişir). Aynı ilan iki kaynakta varsa bir kez görünür.
3. **CV uyumunu ölçer** (%0–100): ilanın istediği becerilerden CV'nizde geçenler. İlanın "Requirements /
   Aranan nitelikler" bölümü "Nice to have / Tercih sebebi"nden ağır basar. Yıl şartı, ilanın ana
   programlama dili (Java yerine Rust / Python…), yabancı dil (Almanca…) ve junior başlık puanı düşürür.
   Ayrıntıda: CV'nizde olanlar, **ilanın isteyip CV'nizde geçmeyenler**.
4. **Takip:** Yeni → Kaydedildi → Başvuruldu → Mülakat → Teklif / Olumsuz, ya da Gizle. Her ilana
   not. Başvurudan 10 gün geçip durum değişmediyse "Yanıt bekleyen" listesinde görünür. İlan
   kaynaktan kalkarsa "(kalktı)" yazar ama sizin kaydınız silinmez.
5. **İlan ekle…:** LinkedIn, Kariyer.net ya da bir şirket sitesindeki ilanı başlığı ve metniyle
   yapıştırın; uyumu hemen ölçülür.
6. **CV denetimi:** CV'nizi (PDF) bir ATS'nin okuyacağı gibi metne çevirip denetler: metin
   okunabiliyor mu, iletişim bilgileri, standart bölüm başlıkları, tarih biçimi tutarlı mı, 2
   sayfadan uzun mu, gömülmemiş yazı tipi, fotoğraf, "Worked on / Responsible for" gibi zayıf fiiller,
   rakamla gösterilen sonuç var mı. CV'de tanınan becerileri ve deneyim yılını gösterir.

## Neden LinkedIn'den kendiliğinden çekmiyor

LinkedIn ve Kariyer.net otomatik ilan toplamayı kullanım şartlarıyla yasaklıyor; hesabınız
kapatılabilir. Bu yüzden oradaki ilanlar "İlan ekle…" ile yapıştırılır. İpucu: LinkedIn'de
"Java" + "Türkiye" + "Uzaktan" aramasını kaydedip iş uyarısı açın, beğendiklerinizi buraya ekleyin.

## Gizlilik

- CV'niz yalnızca bu bilgisayarda okunur (`pdftotext`); hiçbir yere gönderilmez. İlan kaynaklarına
  giden istekler yalnızca ilan listesini ister, sizinle ilgili bilgi içermez.
- İlanlar, durumlar ve notlar: `~/.local/share/useful-apps/is-takip/ilanlar.db` (yalnız size açık).
  Ayarlar: `~/.config/useful-apps/is-takip.json`.
- CV ilk açılışta deponun `cv/` klasöründeki en yeni `*_EN.pdf` ve `*_TR.pdf`'ten seçilir (bu klasör
  `.gitignore`'da, depoya girmez); "CV denetimi → CV seç…" ile değiştirilir.

## Kaynakların kuralları

Remotive en çok 6 saatte bir yenilenir (günde 4 istekten fazlasını istemiyor), öteki kaynaklar
saatte bir. Ayrıntıda her ilanın kaynağına bağlantı vardır (Remotive ve Remote OK bunu şart koşuyor).

## Sınırı

Uyum puanı bir beceri sözlüğüne (`ats.py`, ~80 beceri) dayanır; gerçek ATS'ler de büyük ölçüde
anahtar kelimeye bakar ama her şirketinki farklıdır. Puan ilanları sıralamak için bir ipucudur:
düşük puanlı ama size uygun bir ilan varsa eksik görünen becerileri (gerçekten biliyorsanız) CV'ye
ilanın kullandığı adla ekleyin.

## Test

```bash
python3 test/birim_test.py                 # uyum puanı, beceri tanıma, konum süzgeci
python3 test/gui_test.py /tmp/is-takip-test  # sahte CV + sahte kaynaklarla arayüz
```

Testler uydurma bir CV (`test/sahte_cv.py`), geçici veritabanı ve sahte kaynaklar kullanır; ağa
çıkmaz, gerçek CV'yi ve ayarları okumaz.
