# is-takip — ajan notları

Kök `CLAUDE.md`'deki kurallar geçerli (Türkçe, yalnızca `main`). Kullanıcının isteği (06.12.2026):
iş arıyor (yazılım mimarı / kıdemli backend, Java; Türkiye'den uzaktan, olmazsa İstanbul hibrit);
"takip uygulaması … ATS diye bir uygulama var, bunlara uygun bir uygulama".

## Kişisel veri

- Kullanıcının CV'si `../cv/` (gitignore'da). **Testte gerçek CV'yi kullanma**: `test/sahte_cv.py`
  uydurma bir kişinin ("Deniz Örnek") CV'sini üretir. CV'yi / içeriğini kopyalama, dış servise
  (yapay zekâ API'si dahil) gönderme; gerekirse kullanıcıya sor.
- Test geçici `XDG_DATA_HOME` / `XDG_CONFIG_HOME` kullanır; gerçek `ilanlar.db` ve ayarlara dokunma.
- **Testte ekranda pencere açma.** Ana pencere `Gtk.OffscreenWindow`'da; `Gtk.Dialog`'lar ise gerçek
  pencere olur ve kullanıcının ekranında bir an görünür (kullanıcı "Deniz CV ekranda çıkıp
  kayboluyor" diye sordu). `gui_test.py` bu yüzden `Gtk.Dialog.show_all`'ı yalnız içeriği
  gösterecek biçimde değiştirir ve hiçbir pencerenin eşlenmediğini denetler.

## Mimari

- `kaynaklar.py`: herkese açık arayüzler → ortak ilan sözlüğü (id, source, title, company,
  location, work Uzaktan/Hibrit/Ofis, url, posted, description, salary). Kimliğin öneki kaynak
  (`himalayas:`, `lever:<şirket>:`): `Store.mark_gone` bu önekle son taramada görünmeyenleri işaretler.
  - LinkedIn / Kariyer.net / Indeed kazınmaz (kullanım şartları): elle "İlan ekle…".
  - Workable'ın `widget` / `v3` uçları 0 ilan döndürdü, kullanılmıyor.
  - Şirket sayfaları her ülkenin ilanını verir → `in_reach` (Türkiye şehri ya da TR'den uzaktan).
  - Remotive: günde en çok ~4 istek, kaynağa bağlantı şart (`MIN_INTERVAL`).
- `ats.py`: `SKILLS` (ad → ağırlık, regex; Türkçe adlar da). `match()` ilanı "zorunlu / tercih"
  bölümlerine başlıklardan ayırır; cezalar: yıl ×0.85, ana programlama dili CV'de yok ×0.6,
  yabancı dil ×0.8, junior ×0.6. `check_cv()` pdftotext / pdffonts / pdfimages ile denetler.
  Deneyim yılı yalnız CV'nin deneyim bölümünden (eğitim tarihleri sayılmaz).
- `is_takip.py`: `TakipPaneli` (Araçlar'da `IsTakipTab`), `Store` (SQLite, upsert durum / notu korur),
  arka plan iş parçacığında çekme. Aynı ilan iki kaynaktaysa (`dup_key`) dokunulmamış kopya gizlenir.

Canlı deneme (06.12.2026, sahte CV): Himalayas 139 ilan / 80 ilgili; Insider One 4, Picus 4,
Dream Games 4, Commencis 1, Codeway 1; Trendyol'un Lever'ında o gün ilgili ilan yoktu; Delivery Hero
SmartRecruiters TR ilanları teknik değildi.
