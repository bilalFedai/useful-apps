# Ağ Monitörü (netmon-tray)

Ubuntu GNOME paneline ağ kalitesi göstergesi ve hızlı DNS değiştirici. Tek Python dosyası, ek paket gerektirmez.

"İnternet mi yavaş, ağ mı?" sorusunu cevaplar: sürekli olarak modeme (ağ geçidi) ve internete
(1.1.1.1 ve 8.8.8.8) ping atar, DNS yanıt süresini ölçer ve sorunun nerede olduğunu yazar.

**Panelde:** `Ping 12 ms` (kayıp varsa `· %3 kayıp`) ve gecikme geçmişi çubuk grafiği
(yeşil < 50 ms, sarı < 120 ms, kırmızı = yavaş ya da paket kaybı).

**Menüde:**
- Durum ve yorum: "Bağlantı iyi", "Modeme ulaşılamıyor → kablo/modem", "Modem çalışıyor ama internet yok → servis sağlayıcı", paket kaybı, yavaşlık, dalgalı gecikme, yavaş DNS
- İnternet: anlık gecikme, titreşim (jitter), paket kaybı; seçili sürenin ortalaması ve en kötüsü
- Modem ve DNS yanıt süreleri
- **Ethernet:** bağlantı hızı (Mbit/s), tam/yarım çift yönlü, uygulama açıkken kablo kopmaları, hatalı / bozuk (CRC) / düşen paketler; 1000 Mbit/s altı hızda kablo uyarısı
- **Wi-Fi:** ağ adı, bant (2.4/5/6 GHz), bağlantı hızı, sinyal; **bağlı olunan cihaz** (modem mi,
  genişletici / mesh noktası mı) ve diğer cihazın sinyali
- **Kanal kalabalığı** (15 dakikada bir Wi-Fi taraması): `Kanal 2 (2.4 GHz) · orta: 5 komşu ağ
  çakışıyor, 1 tanesi güçlü`. Kanal güçlü komşularla kalabalıklaşınca ve modem ile genişletici
  yan yana kanallara düşünce (örn. 1 ve 2; birbirine parazit yapar) bildirim verir (6 saatte en fazla bir)
- Opera VPN ve Tor proxy'lerinin açık/kapalı durumu
- **Kesinti geçmişi** (başlangıç, süre, tür) ve kesinti/geri gelme bildirimleri. Kesintiler kalıcı
  olarak `kayit/kesintiler.log` dosyasına yazılır (menüden "Kayıt dosyasını aç").
  Her kesintiye nedeni eklenir:
  - Wi-Fi: sistem günlüğünden kopma olayları, örn. `genişletici 2.4 GHz bağlantıyı kesti (neden
    belirtilmedi) → bağlandı: genişletici 5 GHz → …`, ve yorum: "Bağlantı, Wi-Fi kopmadan 4 sn önce
    gitti: genişleticinin modemle bağlantısı kopmuş olabilir" / "Wi-Fi bağlı kaldı ama modem yanıt
    vermedi" / "Wi-Fi sinyali kayboldu"
  - Ethernet: "ethernet bağlantısı koptu: kablo çıktı ya da modem yeniden başladı"
  - Uygulama açılırken ve bilgisayar uykudan uyanırken bağlantının kurulması kesinti sayılmaz
  - **Sessiz kopmalar:** Wi-Fi koptuğu halde bilgisayar bir saniyede başka erişim noktasına geçtiği
    için internetin kesilmediği durumlar da (örn. genişleticinin iki bandı birden gidince modeme
    geçmek) dakikada bir sistem günlüğünden okunup `sessiz kopma (internet kesilmedi)` türüyle
    kaydedilir. Genişletici sorunlarının erken işaretidir; uygulama kapalıyken olanlar açılışta
    (en fazla 2 gün geriye) eklenir
- **DNS sunucusu:** Otomatik (ev modemi) / Cloudflare / Google / Quad9 / AdGuard; her birinin ölçülen yanıt süresi, en hızlısı ★ ile işaretli
- **Şifreli DNS (DNS-over-TLS):** DNS sorguları şifreli gider; servis sağlayıcı okuyamaz ve değiştiremez (DNS ile yapılan erişim engellerini de aşar). Ev modemi desteklemediği için Otomatik'teyken açılırsa Cloudflare'e geçer. Ağ şifreli DNS'i (port 853) engelliyorsa otomatik olarak şifresize döner ve bildirir
- Grafik süresi (1 dk – 1 sa), ölçüm aralığı, oturum açılışında başlatma

## Kurulum (Ubuntu 22.04 / 24.04)

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 libnotify-bin
./netmon_tray.py
```

Ping root olmadan atılır. Bunun için `sysctl net.ipv4.ping_group_range` değeri `0 2147483647`
olmalı. Bazı kurulumlarda `1 0` geliyor (kapalı); o zaman bütün ölçümler başarısız olur:

```bash
echo 'net.ipv4.ping_group_range = 0 2147483647' | sudo tee /etc/sysctl.d/60-netmon-ping.conf
sudo sysctl --system
```

Menüden **Oturum açılışında başlat** işaretlenince `~/.config/autostart/netmon-tray.desktop` oluşturulur.

DNS değişikliği NetworkManager üzerinden yapılır (`nmcli con mod` + `nmcli dev reapply`); bağlantı kopmaz.
Kullanıcı `sudo` grubundaysa Ubuntu şifre sormaz. "Otomatik" seçeneği modemin verdiği DNS'e geri döner.
Şifreli DNS, bağlantının `connection.dns-over-tls` ayarıyla systemd-resolved'a uygulanır; kontrol için:
`resolvectl status` → `Protocols:` satırında `+DNSOverTLS`.

Ayarlar: `~/.config/netmon-tray/config.json`.

Kayıtlar uygulama klasöründeki `kayit/` altında; git'e girmez (`.gitignore`), her bilgisayarda ayrı
tutulur. Klasöre yazılamıyorsa `~/.local/state/netmon-tray/` kullanılır. Üç dosya var, hepsi
sekmeyle ayrılmış:
- `kesintiler.log`: her kesinti ve sessiz kopma, olduğu anda (başlangıç, süre, tür, bağlantı, olaylar, yorum)
- `durum.log`: her saatin :00, :15, :30 ve :45'inde bir satır. Satırda bağlantı (cihaz, bant,
  kanal, sinyal; ethernet'te hız, kablo kopması, hatalı paket), son 15 dakikanın internet ve modem
  gecikmesi / kaybı, o aradaki kesinti sayısı, kanal durumu (en sakin 2.4 GHz kanalı dahil), modem
  ile genişleticinin kanalları ve çakışan komşu ağlar yer alır. Dosyalar 1 GB'ı geçince (günde ~200 KB, yani pratikte hiç) eski yarısı silinir.

- `taramalar.log`: her Wi-Fi taramasında görülen **bütün** ağlar (iki bant, tüm kanallar; ağ başına
  bir satır: zaman, bant, kanal, sinyal, modem / genişletici / komşu, ağ adı, BSSID). En az
  kullanılan kanalı seçmek için.

Wi-Fi taraması 15 dakikada bir birkaç saniye sürer; bu sırada gecikmede kısa bir sıçrama
görülebilir.

Wi-Fi kopma nedenleri sistem günlüğünden (`journalctl`) okunur; kullanıcının `adm` grubunda olması
gerekir (Ubuntu'da kurulumda oluşturulan kullanıcı zaten bu gruptadır). Değilse kesintiler yine
kaydedilir, yalnızca Wi-Fi olayları eklenmez.

## Windows sürümü (`netmon_win.py`)

Linux sürümü Windows'ta çalışmaz; `netmon_win.py` aynı ölçümleri Windows'un kendi arayüzleriyle
yapar. Ek paket ve yönetici yetkisi gerekmez (yalnızca Python 3).

```powershell
pythonw netmon_win.py              # bildirim alanında (saatin yanı) simge
python netmon_win.py --konsol 60   # simgesiz, 60 sn ölçümleri yazar
```

- **Simge:** gecikme çubuk grafiği; üzerine gelince ping ve bugünkü kesinti sayısı. Windows 11
  yeni simgeleri `^` taşma alanına koyar: Ayarlar → Kişiselleştirme → Görev çubuğu → Diğer sistem
  tepsisi simgeleri → "Ağ Monitörü"nü açın.
- **Menü (sol ya da sağ tık):** durum yorumu, internet / modem / DNS gecikmesi, bağlantı (kart,
  hız, IP, uygulama açıkken kablo kopması, hatalı / düşen paket), kesinti geçmişi; grafik süresi,
  ölçüm aralığı, kayıt dosyası, bildirimler, oturum açılışında başlatma
  (`HKCU\…\CurrentVersion\Run` → `netmon-tray`).
- **Ethernet kopmaları:** kartın bağlantısı yarım saniyede bir yoklanır. Bağlantı düşünce kesinti
  `ethernet bağlantısı koptu` türüyle başlar; adımlarda düşüş, kaç saniye sonra ve hangi hızla
  geri geldiği ve internetin ne zaman döndüğü yazılır. Bu tür kopma servis sağlayıcıdan değil, kablo
  / switch / kart / modem portu tarafındandır. Bağlantı ayaktayken modem yanıt vermiyorsa
  `modeme ulaşılamadı`, modem yanıt verip internet yoksa `internet yok`.
- **Uygulama kapalıyken olanlar:** açılışta Windows olay günlüğünden
  (`Microsoft-Windows-NetworkProfile/Operational`, olay 10001 / 10000) kablolu ağın kopup yeniden
  bağlandığı anlar kesinti kaydına eklenir (ilk açılışta 14 gün geriye). 15 dakikadan uzun aralar
  (kapanma, uyku) sayılmaz.
- Kayıtlar Linux sürümüyle aynı biçimde `kayit/kesintiler.log` ve `kayit/durum.log`'a yazılır
  (bağlantı sütununda `Windows · …`). Ayarlar: `%APPDATA%\netmon-tray\config.json`.
- Linux'taki DNS değiştirme, Wi-Fi kanal taraması ve Opera VPN durumu Windows sürümünde yok.
