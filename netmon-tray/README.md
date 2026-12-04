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
- **Wi-Fi:** ağ adı, bant (2.4/5/6 GHz), bağlantı hızı, sinyal
- Opera VPN ve Tor proxy'lerinin açık/kapalı durumu
- Kesinti geçmişi (başlangıç, süre, tür) ve kesinti/geri gelme bildirimleri
- **DNS sunucusu:** Otomatik (ev modemi) / Cloudflare / Google / Quad9 / AdGuard; her birinin ölçülen yanıt süresi, en hızlısı ★ ile işaretli
- Grafik süresi (1 dk – 1 sa), ölçüm aralığı, oturum açılışında başlatma

## Kurulum (Ubuntu 22.04 / 24.04)

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 libnotify-bin
./netmon_tray.py
```

Menüden **Oturum açılışında başlat** işaretlenince `~/.config/autostart/netmon-tray.desktop` oluşturulur.

DNS değişikliği NetworkManager üzerinden yapılır (`nmcli con mod` + `nmcli dev reapply`); bağlantı kopmaz.
Kullanıcı `sudo` grubundaysa Ubuntu şifre sormaz. "Otomatik" seçeneği modemin verdiği DNS'e geri döner.

Ayarlar: `~/.config/netmon-tray/config.json`.
