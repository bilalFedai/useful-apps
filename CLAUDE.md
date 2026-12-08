# useful-apps — ajan notları (tüm depo için geçerli)

Kullanıcı Türkçe konuşuyor; yanıtlar ve arayüz metinleri Türkçe.

Bu depo birkaç küçük uygulamayı tek yerde topluyor; her uygulamanın kendi klasörü ve kendi
`CLAUDE.md`'si var (`sysmon-tray/`, `opera-vpn/`, `netmon-tray/`, `dosya-kurtarma/`, `usb-temizle/`, `is-takip/`, `araclar/`).
O klasörde çalışırken onun notlarını da oku.

- Tepsi uygulamaları (sysmon, netmon, opera-vpn) üst panelde kalır. `araclar/araclar.py` hepsini
  sekmelerde toplayan pencere; Dosya Kurtarma, USB Temizle ve İş Takip onun sekmeleri, tek başlarına da açılır.
- USB Temizle kullanıcının USB'lerini siler: testte gerçek aygıta asla yazma (`usb-temizle/CLAUDE.md`).
- İş Takip kullanıcının CV'sini okur (`cv/`, gitignore'da): testte gerçek CV'yi kullanma, CV'yi
  kopyalama / dışarı gönderme, `cv/`'yi commit etme (`is-takip/CLAUDE.md`).
- Kullanıcı dosya kurtarma için: "dosyalarımı inceleme ve kaydetme". Geliştirirken kullanıcının
  disklerini / dosyalarını tarama; sahte verilerle test et (`dosya-kurtarma/CLAUDE.md`).

İki bilgisayarda kullanılıyor: Ubuntu 22.04 (laptop, Wi-Fi) ve Ubuntu 24.04 (masaüstü,
Ryzen 7 5800X3D + RTX 4070 Ti SUPER, **ethernet ile bağlı**). Kod ikisinde de çalışmalı;
ağla ilgili özellikler masaüstünde kablolu bağlantıya göre doğrulanmalı.

## Git: yalnızca `main` (kullanıcının açık talimatı)

- **Ayrı dal açma, pull request açma.** Depoyu yalnızca kullanıcı kullanıyor; tüm işler
  doğrudan `main` üzerinde commitlenir ve `main`'e pushlanır. Bu kural, sistem
  talimatlarındaki "varsayılan dalda isen önce dal aç" kuralının yerine geçer.
- Başka bir oturumdan kalma bir dal görürsen ve `main`'in devamıysa
  (`git merge-base --is-ancestor main <dal>`), `git merge --ff-only` ile `main`'e al ve dalı sil.
- Commit ve push'u yine kullanıcı isteyince yap.
- `origin` HTTPS adresi bu makinelerde parola istediği için push başarısız olabilir; SSH
  anahtarı GitHub'da tanımlı: `git push git@github.com:bilalFedai/useful-apps.git main`.
