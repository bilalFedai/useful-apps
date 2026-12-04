# netmon-tray — ajan notları

Kök `CLAUDE.md`'deki kurallar geçerli (Türkçe, yalnızca `main`).

## Önemli: masaüstü bilgisayar ETHERNET ile bağlı

Kullanıcının Ubuntu 24.04 masaüstü bilgisayarı (Ryzen 7 5800X3D + RTX 4070 Ti SUPER) internete
**kablolu (ethernet)** bağlı. Uygulama 22.04 laptopta Wi-Fi ile geliştirildi ve test edildi;
**ethernet yolu gerçek kabloyla hiç test edilmedi** (laptopta kablo takılı değildi). Masaüstünde
ilk iş bunu doğrula:

```bash
timeout 10 python3 netmon_tray.py; echo $?   # 124 = hatasız çalıştı
cat /sys/class/net/<arayüz>/{speed,duplex,carrier,carrier_changes}
ls /sys/class/net/<arayüz>/statistics/
nmcli -t -f DEVICE,TYPE,STATE,CONNECTION dev
```

Beklenen: menüde `Kablolu (ethernet) · enpXsY · 1000 Mbit/s · tam çift yönlü`. Ethernet satırları
`/sys/class/net/<if>/` dosyalarından okunuyor (`eth_info()`); bazı sürücülerde `speed` -1 ya da
`duplex` "unknown" dönebilir, o zaman hız gösterilmez (hata değil). 2.5 GbE kartta speed 2500 olur;
`< 1000` uyarısı yalnızca 100/10 Mbit/s için çıkar. Ethernet'te modem gecikmesi 1–2 ms olmalı;
eşikler `GW_LIMITS["ethernet"]` (5 / 20 ms).

Wi-Fi kartı da varsa ve ethernet etkin bağlantıysa, varsayılan rota ethernet'ten geçer ve uygulama
onu gösterir. Wi-Fi'deyken ethernet kablosu takılıysa menüde "ethernet takılı ama kullanılmıyor" notu çıkar.

## Nasıl çalışıyor

- Ping: `Pinger`, yetkisiz ICMP datagram soketi (`SOCK_DGRAM, IPPROTO_ICMP`). Ubuntu'da
  `net.ipv4.ping_group_range = 0 2147483647` olduğu için root gerekmez. Bir ölçümde 1.1.1.1, 8.8.8.8
  ve ağ geçidine aynı anda ping atılır; internet gecikmesi ikisinin en hızlısı (biri ICMP'yi
  engellese bile yanlış "internet yok" alarmı olmasın diye).
- Bazı modemler ping'e yanıt vermez; o durumda modem satırı "ping'e yanıt vermiyor" der ve tanı
  internet ölçümüne göre yapılır.
- Kesinti = art arda 2 başarısız internet ölçümü.
- DNS: `dns_query_ms()` sunucuya doğrudan UDP A sorgusu gönderir (systemd-resolved önbelleğini
  atlar). Etkin DNS her 5 ölçümde bir ölçülür; sağlayıcı karşılaştırması 15 dk'da bir ve menüden.
- DNS değiştirme: `nmcli con mod <uuid> ipv4.ignore-auto-dns yes ipv4.dns ...` (+ ipv6, yöntem
  auto/dhcp/manual ise), sonra `nmcli dev reapply <if>`, olmazsa `nmcli con up`. Polkit kuralı
  (`/usr/share/polkit-1/rules.d/org.freedesktop.NetworkManager.rules`) sudo/netdev grubuna şifresiz
  izin veriyor. 22.04'te iki yönde (Cloudflare ↔ Otomatik) test edildi.
- Opera VPN / Tor durumu: `/proc/net/tcp*` içinde 18080 / 9050 portları dinleniyor mu.
- Simge: sysmon-tray'deki gibi her güncellemede yeni dosya adıyla PNG (GNOME yolu önbellekliyor).
- `_sanitize_snap_env()`: snap VS Code terminalinden başlatınca çökmeyi önler, kaldırma.

Menü ekran açmadan D-Bus'tan okunabilir: nesne yolu `/org/ayatana/NotificationItem/netmon_tray/Menu`,
`com.canonical.dbusmenu.GetLayout`; panel etiketi `org.kde.StatusNotifierItem` özelliği `XAyatanaLabel`.
