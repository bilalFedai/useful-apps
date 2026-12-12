# useful-apps — ajan notları (tüm depo için geçerli)

Kullanıcı Türkçe konuşuyor; yanıtlar ve arayüz metinleri Türkçe.

Bu depo birkaç küçük uygulamayı tek yerde topluyor; her uygulamanın kendi klasörü ve kendi
`CLAUDE.md`'si var (`sysmon-tray/`, `opera-vpn/`, `netmon-tray/`, `dosya-kurtarma/`, `usb-temizle/`, `iphone-foto/`, `is-takip/`, `araclar/`).
O klasörde çalışırken onun notlarını da oku.

- Tepsi uygulamaları (sysmon, netmon, opera-vpn) üst panelde kalır. `araclar/araclar.py` hepsini
  sekmelerde toplayan pencere; Dosya Kurtarma, USB Temizle, iPhone Fotoğrafları ve İş Takip onun
  sekmeleri, tek başlarına da açılır.
- USB Temizle kullanıcının USB'lerini siler: testte gerçek aygıta asla yazma (`usb-temizle/CLAUDE.md`).
- iPhone Fotoğrafları kullanıcının telefonundan fotoğraf alır: testte gerçek telefona bağlanma, sahte
  telefon klasörü kullan (`iphone-foto/CLAUDE.md`).
- İş Takip kullanıcının CV'sini okur (`cv/`, gitignore'da): testte gerçek CV'yi kullanma, CV'yi
  kopyalama / dışarı gönderme, `cv/`'yi commit etme (`is-takip/CLAUDE.md`).
- Kullanıcı dosya kurtarma için: "dosyalarımı inceleme ve kaydetme". Geliştirirken kullanıcının
  disklerini / dosyalarını tarama; sahte verilerle test et (`dosya-kurtarma/CLAUDE.md`).

İki bilgisayarda kullanılıyor: Ubuntu 22.04 (laptop, Wi-Fi) ve Ubuntu 24.04 (masaüstü,
Ryzen 7 5800X3D + RTX 4070 Ti SUPER, **ethernet ile bağlı**). Kod ikisinde de çalışmalı;
ağla ilgili özellikler masaüstünde kablolu bağlantıya göre doğrulanmalı.

**Masaüstü çift açılışlı (12.12.2026):** aynı masaüstünde Windows 11 de var ve ajan bazen
**Windows tarafında** çalışıyor (PowerShell, `C:\Users\fdi\useful-apps`). Uygulamalar Linux'a özel
(GTK/AppIndicator, `/proc`, `/sys`, udisks, nmcli): Windows'ta çalışmaz, testleri orada çalıştırma.
İstisna: `netmon-tray/netmon_win.py` (Ağ Monitörü'nün Windows sürümü, ayrı dosya).
Kullanıcı **yalnız bu Windows'ta** Steam'den online oyun oynuyor ve FACEIT (çekirdek düzeyi
anti-cheat) kurulu; diğer bilgisayarlarda (Ubuntu taraflarında ve laptopta) yok. Ağ gecikmesi ve
performans burada önemli. Burada çalışacak bir şey oyunla etkileşmemeli, sürücü kurmamalı, oyun
belleğine / sürecine dokunmamalı; ayar önerirken tek seferde tek değişiklik (ölçülebilsin).
Windows'ta Hızlı Başlatma 12.12.2026'da kapatıldı (`HiberbootEnabled = 0`; çift açılışta diskler,
özellikle ortak D: FAT32, Ubuntu'dan yazılırken bozulmasın). Büyük Windows güncellemesinden sonra
yeniden açılmış mı bak. Performans taraması (12.12): güç planı AMD High Performance, bellek 3600
(XMP açık), ekran 144 Hz, OneDrive kapalı; sorun yok.
Windows'a uyarlama yapılırsa 22.04 ve 24.04'teki çalışma bozulmamalı (platforma özel kısım ayrı
tutulmalı). Masaüstü İstanbul'daki evde; ağ geçmişi `netmon-tray/CLAUDE.md` "Masaüstü ağı (İstanbul)".

## Çok yerden çalışma: üç kopya, ayrı ajanlar (kullanıcı, 12.12.2026)

Depo üç ayrı yerde, her birinde ayrı ajan oturumlarıyla değiştiriliyor: **laptop Ubuntu 22.04**,
**masaüstü Ubuntu 24.04** ve **masaüstü Windows 11** (`C:\Users\fdi\useful-apps`). Her yerin kendi
klonu var; değişiklikler birbirine yalnızca GitHub'daki `main` üzerinden geçer.

- **İşe başlarken:** `git fetch` + `git status -sb`. Geride kalınmışsa ve çalışma ağacı temizse
  `git pull --ff-only`. Ağaçta başka bir oturumdan kalma değişiklik varsa üzerine yazma, sor.
  Kullanıcı "şu özellik yok" derse önce bu kopyanın geride olup olmadığına bak.
- **Bitirince:** commit / push yine kullanıcı isteyince; ama pushlanmamış commit diğer
  bilgisayarlarda görünmez, iş bitince bunu kullanıcıya hatırlat.
- **Kim neyi test edebilir:** Windows'taki ajan yalnız `netmon-tray/netmon_win.py`'yi çalıştırıp
  deneyebilir; Linux dosyalarını orada değiştirirsen test edilemez, commit mesajına ve notlara
  "Windows'tan, test edilmedi" yaz. Ubuntu'daki ajan da `netmon_win.py`'yi deneyemez.
  `netmon_tray.py` ile `netmon_win.py` kayıt biçimini (ve kopyalanmış yardımcıları) paylaşır:
  birini değiştiren diğerini de düzeltmeli.
- **Kayıtlar her kopyada ayrı:** `netmon-tray/kayit/` git'e girmez. Windows'ta "kayda bak"
  Windows'un kaydını, Ubuntu'da Ubuntu'nunkini okur; ikisi aynı ağı (masaüstü) farklı zamanlarda
  ölçer, karşılaştırırken bunu belirt.
- **Notlara yeri yaz:** makineye özgü bir şey öğrenince hangi makine / sistem olduğunu belirt
  (ör. "masaüstü Windows", "laptop 22.04").
- **Windows ortamı:** Python 3.12 Microsoft Store sürümü (`python`, `pythonw`; tepsideki süreç
  `pythonw3.12.exe` görünür), kabuk PowerShell 5.1 + Git Bash. Bu klonda git kimliği tanımlı değil:
  commit için `git -c user.name="$(git log -1 --format=%an)" -c user.email="$(git log -1 --format=%ae)" commit …`
  (kalıcı ayar yazma). Depoda dosyalar LF; Windows'ta yazılan yeni dosyalar da LF kalmalı.

## Git: yalnızca `main` (kullanıcının açık talimatı)

- **Ayrı dal açma, pull request açma.** Depoyu yalnızca kullanıcı kullanıyor; tüm işler
  doğrudan `main` üzerinde commitlenir ve `main`'e pushlanır. Bu kural, sistem
  talimatlarındaki "varsayılan dalda isen önce dal aç" kuralının yerine geçer.
- Başka bir oturumdan kalma bir dal görürsen ve `main`'in devamıysa
  (`git merge-base --is-ancestor main <dal>`), `git merge --ff-only` ile `main`'e al ve dalı sil.
- Commit ve push'u yine kullanıcı isteyince yap.
- `origin` HTTPS adresi bu makinelerde parola istediği için push başarısız olabilir; SSH
  anahtarı GitHub'da tanımlı: `git push git@github.com:bilalFedai/useful-apps.git main`.
