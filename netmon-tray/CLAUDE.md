# netmon-tray — ajan notları

Kök `CLAUDE.md`'deki kurallar geçerli (Türkçe, yalnızca `main`).

## Masaüstünde doğrulandı (05.12.2026)

- Ethernet yolu gerçek kabloyla çalışıyor: `enp42s0`, Realtek RTL8125B 2.5GbE (`r8169`). Menüde
  `Kablolu (ethernet) · enp42s0 · 100 Mbit/s · tam çift yönlü` ve 100 Mbit/s uyarısı doğru çıktı.
  Modem gecikmesi 0.4–0.5 ms, internet ~3 ms.
- **Yetkisiz ping kapalıydı:** bu makinede `net.ipv4.ping_group_range = 1 0` idi
  (`/usr/lib/sysctl.d/50-default.conf` yok). Soket `PermissionError` veriyordu. Çözüm:
  `/etc/sysctl.d/60-netmon-ping.conf` → `net.ipv4.ping_group_range = 0 2147483647`. Yeni bir makinede
  önce bunu kontrol et.
- **Bağlantı 100 Mbit/s idi.** `ethtool enp42s0`: kart 10/100/1000/2500 teklif ediyordu, karşı
  taraf yalnızca 10/100. İndirme testi ~78 Mbit/s. Sonradan anlaşıldı (12.12.2026): abonelik o
  zaman 100 Mbit/s'ti ve araya takılı eski TP-Link switch 10/100'dü; karşı taraf o switch'ti.

## Masaüstü ağı (İstanbul) — 12.12.2026

- Servis sağlayıcı Superonline (100 Mbit/s) → **TürkNet (1000 Mbit/s)**. Eski 10/100 TP-Link switch
  yeni hızı taşımadığı için **TP-Link TL-SG105** (5 port, gigabit, yönetilemez) alındı.
  Bağlantı artık 1 Gbps (Windows'ta okundu).
- **Sorun: switch takılıyken ara ara kopma; kablo doğrudan modemdeyken olmuyor** (kullanıcının
  gözlemi). Windows tarafında kanıt: `Microsoft-Windows-NetworkProfile/Operational` olay 10001
  (ağ koptu) / 10000 (bağlandı), ağ adı "Ağ" = `Ethernet 2`. 12.12'de 09:59–10:00 arası 3 kez,
  13:01–13:07 arası 5 kez (her biri ~7–20 sn); 10.12 ve 11.12'de de birer ikişer. Her kopmada
  Windows Wi-Fi'ye geçmeye çalışıyor (WLAN-AutoConfig 8000/8002). Realtek sürücüsü Windows'ta
  bağlantı düşmesini ayrıca günlüğe yazmıyor (`Realtek` günlüğü ses kartınınki).
- **Baş şüpheli: Enerji Tasarruflu Ethernet (EEE, 802.3az).** RTL8125 + EEE destekli switch
  (TL-SG105 destekler) ikilisinde bağlantının ara ara düşmesi bilinen bir sorun. Windows'ta
  sürücü ayarları: `*EEE` açık, `EnableGreenEthernet` açık, `GigaLite` açık, `PowerSavingMode`
  açık, `AdvancedEEE` kapalı. Önerilen deneme: bunları kapatmak (Windows'ta yönetici:
  `Set-NetAdapterAdvancedProperty -Name 'Ethernet 2' -RegistryKeyword '*EEE' -RegistryValue 0`;
  Ubuntu'da `sudo ethtool --set-eee enp42s0 eee off`), sonra kopmaları saymak. Olmazsa kablo /
  switch portu / switch'in adaptörü değiştirilerek A/B denemesi. Sonucu buraya yaz.
- **Zaman çizelgesi (Windows olay günlüğü + kullanıcı):** Windows 31.05–28.11 Wi-Fi "Ceng_5G"
  ile bağlıydı (1596 sa açık, 4 kopma). Kablolu ağ ("Ağ") ilk 28.11 17:24 (TürkNet'e geçiş).
  05.12 Ubuntu'da hâlâ eski 10/100 switch (100 Mbit/s). **TL-SG105 ~08.12'de takıldı** (kullanıcı).
  Kablo 28.11–07.12: 5,4 sa açık, 0 kopma; 08.12–12.12 13:23: 8,9 sa açık, 12 kopma (10 saatte
  13,5), süreler 4–34 sn, ortanca 10 sn → kopmalar yeni switch'le başladı. Windows o günlerde az
  açıktı (diğer günler Ubuntu), karşılaştırma kısa süreye dayanıyor. Hız testi 12.12: 988,8 /
  998,0 Mbps, ping 4 ms, titreşim 1 ms; hatalı paket 0.
- **12.12.2026 13:23'te kullanıcı EEE, Yeşil Ethernet, Gigabit Lite ve Power Saving Mode'u
  Windows'ta kapattı** (doğrulandı: hepsi "Devre Dışı"). 13:22:55, 13:23:03, 13:23:11 kopmaları bu
  ayar değişikliğinden (kart yeniden başladı): sayma. Önce/sonra karşılaştırmasını bu saatten yap.
  Ubuntu tarafında EEE hâlâ açık (yapılmadı).
- **Sırada (EEE sonucu gelince):** Windows'ta ağ kartının "güç tasarrufu için bilgisayar bu aygıtı
  kapatabilir" ayarı açık (`MSPower_DeviceEnable` Enable=True). Ölçüm karışmasın diye
  değiştirilmedi; EEE'nin etkisi netleşince kapatılması önerilecek.
- Masaüstünün **Windows tarafında** Steam'de online oyun ve FACEIT (çekirdek düzeyi anti-cheat)
  var (kök `CLAUDE.md`); gecikme ve kararlılık bu yüzden önemli.

## Windows sürümü: `netmon_win.py` (12.12.2026)

Linux dosyasına dokunmadan ayrı dosya (kullanıcı: eski uygulamalar 22.04 / 24.04'te çalışmaya devam
etmeli). Yalnız ctypes: `IcmpSendEcho` (ping, yetkisiz), `GetBestRoute` (ağ geçidi), `GetIfEntry2` /
`GetIfTable2` (bağlantı durumu, hız, hata sayaçları; `MIB_IF_ROW2` 1352 bayt, `assert` var),
`GetNetworkParams` (DNS), `Shell_NotifyIconW` + `TrackPopupMenu` (tepsi), simge piksel piksel çizilir
(`render_icon`, 16 px'te 8 sütun). Linux sürümüyle ortak yardımcılar (summarize, Series, kayıt
biçimi) kopyalandı: biçimi değiştirirsen ikisinde birden değiştir.
- `Monitor` arayüzden bağımsız: `--konsol N` tepsisiz çalıştırır. Test için `NETMON_KAYIT_DIR` /
  `NETMON_AYAR_DIR` ile kayıt ve ayarı geçici klasöre yönlendir (gerçek `kayit/`'e test verisi yazma).
- `LinkWatch`: fiziksel ethernet kartları (`HardwareInterface`, süzgeç değil, tür 6) 0,5 sn'de bir;
  düşüş → `ETH_KIND` kesintisi hemen başlar (ping'i beklemez), bağlantı geri gelip internet dönünce
  biter. Ethernet kopuk ama internet 30 sn başka yoldan sürüyorsa kapanır ("Wi-Fi?").
- Uyku: Windows'ta `monotonic` uykuda da ilerleyebiliyor; bunun yerine iki ölçüm arası
  `SLEEP_GAP` (15 sn) aşılırsa uyanılmış sayılır.
- Açılışta olay günlüğü (`windows_history`, PowerShell → JSON, UTF-8): NetworkProfile 10001 → aynı
  ağ GUID'li ilk 10000 çifti. Kablolu ağın GUID'i `Get-NetConnectionProfile` (ethernet takma adı →
  ağ adı "Ağ") ile öğrenilip ayarda `eth_networks`'te tutulur (HKLM NetworkList kullanıcıya kapalı).
  `winlog_until`: sonraki açılış oradan devam eder. Realtek sürücüsü Windows'ta bağlantı düşüşünü
  ayrıca günlüğe yazmıyor (`Realtek` günlüğü ses kartınınki).
- Test edildi (12.12.2026, bu makine, Win 11, %100 ölçek): konsol kipi gerçek ölçüm (internet ~3 ms,
  modem ~0,7 ms, 1000 Mbit/s), olay günlüğünden 15 kopma; kesinti mantığı sahte olaylarla 7 senaryo
  (kablo kopması, internet yok, modeme ulaşılamadı, tek kayıp, Wi-Fi devralması, uyku, eşleştirme);
  tepsi simgesi eklendi, menü (33 öğe) kuruldu. **Test edilmedi:** gerçek kablo çıkarma (canlı
  `LinkWatch` düşüşü), Wi-Fi'deyken çalışma, yüksek DPI, Explorer yeniden başlayınca simgenin
  geri gelmesi.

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

## "Kayda bak" — ağ kayıtlarını inceleme

Kullanıcı birkaç günde bir "kayda bak" diyecek; ajanın bu kayıtları okuyup yorumlaması bekleniyor.
Kayıtlar `netmon-tray/kayit/` klasöründe; git'te yok, yalnızca o bilgisayarda var:
- `kesintiler.log`: her kesinti, olduğu anda yazılır.
- `durum.log`: 15 dakikada bir özet satırı.
- `taramalar.log`: her taramada görülen tüm ağlar, ağ başına bir satır. Kullanıcı bundan "en az
  kullanılan kanal" seçimi isteyecek: kanal başına komşu sayısı / sinyal toplamı, gün içi
  saatlere göre. 2.4'te 1/6/11 ve çakışma (±3) hesaba katılmalı. Not: tarama laptoptan yapılıyor;
  modemin / genişleticinin bulunduğu yerde komşu sinyalleri farklı olabilir. Ayrıca genişleticinin
  2.4 kanalı modemi izlemiyor (genişletici arayüz şifresi unutulmuş), bu yüzden 2.4 kanalını
  değiştirmek ikisinde birden ayar gerektirir. 5 GHz'te genişletici modemi izliyor.
  Sayarken ağları değil cihazları say (`same_device` ile grupla): "(gizli)" satırları görünür bir
  ağın aynı radyodaki ikinci BSS'i (komşu FiberHGW'lerde 20:23:51:… → 22:23:51:…, kendi mesh
  ağlarımız 1E:69:45:… ve C2:2E:5F:9D:…); aynı kanalda, ek yük getirmez.

Bakılacaklar:
- Yeni "genişletici … bağlantıyı kesti" ya da "Bağlantı, Wi-Fi kopmadan N sn önce gitti" kesintileri.
  Bunlar genişleticinin modemle bağlantısının koptuğunu gösterir.
- `sessiz kopma (internet kesilmedi)` satırları: özellikle "genişleticinin iki bandı birden gitti"
  yorumu, genişleticinin kendisinin ya da modemle bağlantısının gittiğini gösterir; laptop o an
  modemin 2.4'üne geçtiği için ping kaybı olmaz. Kopma sıklığını bunlarla birlikte say. Laptopun
  açık olduğu süreyi de hesaba kat (durum.log satırlarının olmadığı saatler kapalıdır): örn. 05.12'de
  laptop gece 01:26–11:16 kapalıydı.
- `durum.log`'da kesinti sütunu, kayıp ve titreşim artışı.
- Kanal durumunun "kalabalık" olduğu saatler.
- "yan yana kanal" uyarısı.
- Kendi cihazların kanallarının değişip değişmediği.

Kullanıcı kaynaklı satırların yorum sütununda "kopma kullanıcıdan" yazar; bunları sayma. Uyku moduna
geçiş zaten kesinti sayılmıyor.

05.12.2026 01:00 sonrası temiz dönem: 5 GHz 160 → 80 MHz yapıldı, 2.4 GHz modem ve genişletici
kanal 2. O tarihten sonra genişletici kopması çıkmazsa sorun 160 MHz / DFS idi. Çıkarsa sıradaki
adımlar:
1. Genişleticide EasyMesh'i kapatmak.
2. Genişleticiye kablo çekmek (~10 m, yassı Cat6 kablo) ya da powerline adaptör kullanmak.

## Nasıl çalışıyor

- Ping: `Pinger`, yetkisiz ICMP datagram soketi (`SOCK_DGRAM, IPPROTO_ICMP`). Ubuntu'da
  `net.ipv4.ping_group_range = 0 2147483647` olduğu için root gerekmez. Bir ölçümde 1.1.1.1, 8.8.8.8
  ve ağ geçidine aynı anda ping atılır; internet gecikmesi ikisinin en hızlısı (biri ICMP'yi
  engellese bile yanlış "internet yok" alarmı olmasın diye).
- Bazı modemler ping'e yanıt vermez; o durumda modem satırı "ping'e yanıt vermiyor" der ve tanı
  internet ölçümüne göre yapılır.
- Kesinti = art arda 2 başarısız internet ölçümü. İlk başarılı ölçümden önce (oturum açılışı) ve
  uykudan uyandıktan sonra (duvar saati monotonic saatten >10 sn fazla ilerlemişse) ilk başarılı
  ölçüme kadar kesinti sayılmaz.
- Kayıt klasörü `LOG_DIR` = uygulama klasöründeki `kayit/`. Kökteki `.gitignore` bunu dışarıda
  tutuyor. Klasöre yazılamazsa `~/.local/state/netmon-tray` kullanılır. Eski konumdaki
  `kesintiler.log` açılışta buraya taşınır (`migrate_old_log`).
- Kesinti kaydı: `kayit/kesintiler.log`, sekmeyle ayrılmış (`append_outage` / `load_outages`).
  Açılışta son 50'si yüklenir, menüde 10'u gösterilir. Dosya hiç budanmıyor (satır başına ~300 bayt).
- Tarama kaydı `kayit/taramalar.log` (`append_scan`, `_survey_done` içinde; açılış taraması dahil her
  taramada). "kim": modem = `same_device(b, gw_mac)`, genişletici = aynı SSID ya da kendi MAC'lere
  benziyor, gerisi komşu. Durum ve tarama kaydı `append_tsv` ile yazılır (sınır `LOG_MAX` 1 GB).
- Durum kaydı `kayit/durum.log` (`_periodic` → `_write_status`): her çeyrek saat dilimi değişince
  bir satır yazılır, ayrı bir zamanlayıcı ya da cron yok, ölçüm döngüsü tetikliyor. Wi-Fi'de satır
  taramadan sonra yazılır. Tarama: `NetworkManagerInfo.scan()` arka planda `--rescan yes`, ardından
  5 sn sonra `--rescan no` ile ikinci okuma yapar ve sonuçları birleştirir; ilk okuma bazen yarım
  dönüyor (8/19 ağ görüldü). Tarama 15 dakikada bir, açılışta da bir kez (kayda yazmadan) yapılır.
- Kanal analizi `wifi_survey()`:
  - Çakışma: 2.4 GHz'te |fark| ≤ 3; 5 GHz'te aynı 80 MHz blok, `(ch-36)//16`.
  - Kendi cihaz: aynı SSID ya da `same_device()`. Bu eşleşme gevşektir (2-3. ve 5. bayt), modemin
    gizli mesh ağı c2:2e:5f:9d:15:39'u yakalamak için.
  - Güçlü komşu: sinyal ≥ %40. Seviye: 0 güçlü komşu sakin, 1–2 orta, ≥ 3 kalabalık.
  - `clash`: kendi 2.4 GHz cihazlarımız farklı ama çakışan kanallarda.
  - `best`: 1–11 arasında ağırlıklı skoru en düşük kanal; yalnızca kayda yazılır, menüde gösterilmez.
  - Bildirimler (`_may_notify`) türe göre en fazla 6 saatte bir gelir.
- Modem MAC'i (`gw_mac`, ayarlarda `modem_mac`) yalnızca internet çalışırken güncellenir. Nedeni:
  genişletici modemle bağlantısını kaybedince kendi DHCP'siyle kendini ağ geçidi yapıyor. Bu durumda
  modem "genişletici" diye yazılıyordu (05.12 00:32 kaydında görüldü, elle düzeltildi).
- Kopma nedeni: Wi-Fi'de kesinti bitince `wifi_events()` arka planda `journalctl -o json -t
  wpa_supplicant -t kernel` ile kesinti aralığını okur (`CTRL-EVENT-DISCONNECTED bssid= reason=`,
  `CTRL-EVENT-CONNECTED`, `Trying to associate with … freq=`, `BEACON-LOSS`, kernel `Connection to AP
  … lost`); `describe_wifi()` adımlara çevirir. Wi-Fi kopmadan >1.5 sn önce modem ping'i gittiyse
  "arkadaki bağlantı koptu" yorumu yapılır. Ethernet'te `carrier_changes` farkı (son başarılı
  ölçümden bitişe). Günlük okunamazsa (`adm` grubu yok) yalnızca olaylar eksik kalır.
- `wifi_events()` günlüğü önce sondan okur (`-n limit`), zaman penceresini Python'da süzer; son
  kayıtlar pencereyi kapsamıyorsa `--since/--until` ile tamamlar. Nedeni: 05.12 açılışında saat
  3 saat ileri başladı (14:16, sonra 11:16'ya düzeldi; donanım saati yerel saatte yazılmış, büyük
  olasılıkla Windows'la çift açılış). journalctl'ın `--since/--until`'ı zamana göre ikili arama
  yaptığı için o açılışın olaylarını hiç döndürmedi (11:32 kopması bu yüzden ilk bakışta görünmedi).
- Sessiz kopmalar (`_start_wifi_check` → `_wifi_checked` → `_record_silent`): Wi-Fi'deyken ve
  kesinti yokken dakikada bir son olaylar okunur, `wifi_clusters()` ile 30 sn'lik gruplara bölünür.
  `is_drop()`: grupta sinyal kaybı (`lost`/`beacon`) ya da erişim noktasının attığı kopma varsa
  sayılır; bilgisayarın kendi kestiği (uyku, kapanma, normal dolaşma) sayılmaz. Bir kesintiyle (±30
  sn) çakışan gruplar atlanır, onlar kesinti satırında zaten anlatılıyor. Son 30 sn'deki grup
  bitmemiş olabileceği için bir sonraki bakışa bırakılır. Açılışta okuma son kaydın bitişinden
  (en fazla 2 gün geriye) başlar; böylece uygulama kapalıyken olanlar da eklenir, tekrar yazılmaz.
- Modem / genişletici ayrımı (`_ap_role`, `device_key`): ağ geçidinin MAC'i (`/proc/net/arp`) ile
  BSSID'nin 2–5. baytları aynıysa (ilk baytın yerel-yönetilen bitleri yok sayılır) "modem"; modem
  aynı Wi-Fi adını yayınlıyorsa diğer cihazlar "genişletici", değilse "erişim noktası". Laptopta
  doğrulandı: modem `c0:2e:5f:fd:15:38` (LAN) / `:39` / `:3a`, TP-Link RE715X genişletici (EasyMesh)
  `18:69:45:8f:7d:f8/f9` + gizli mesh ağı `1e:69:45:…`. Görülen BSSID'ler ayarlarda `known_aps`
  olarak saklanır, çünkü NetworkManager'ın tarama önbelleği bir süre sonra yalnızca bağlı olunan
  erişim noktasını tutuyor; ayrıca 15 dakikalık kanal taraması (`scan()`) listeyi tazeliyor.
  Kullanıcının evinde Wi-Fi mesh: laptop genelde genişleticiye bağlı. 04.12.2026 23:37'deki kesinti
  genişleticinin modemle bağlantısının kopmasıydı (önce ping gitti, 4 sn sonra genişletici iki bantta
  da attı). Modemin (Zyxel EX3501-T1, Türk Telekom; arayüz http://192.168.1.1) günlüğü doğruladı: 23:37:17'de laptop ile aynı anda iPhone da
  yeniden IP almış, 23:37:27'de genişletici (RE715X, 18:69:45:8f:7d:fa) modemden yeniden IP almış.
  Laptopun arada aldığı 192.168.1.200 modemin DHCP kaydında yok, büyük olasılıkla genişleticinin
  kendisi vermiş. Modem günlüğündeki "BandSteering … 11v Reject(7)" satırları telefonlar için,
  laptopla ilgisi yok. Modemde 5 GHz "Oto" kanal 44 / 160 MHz idi: 160 MHz 36–64'ü kaplar, 52–64
  radar (DFS) kanalı → radar algılanınca radyo yeniden başlar, mesh bağlantısı kopabilir. Kullanıcıya
  5 GHz 36–48 sabit + 80 MHz, 2.4 GHz 1/6/11 sabit + 20 MHz önerildi (05.12.2026).
  Modemin EasyMesh sayfası: genişletici modemin gizli 5 GHz mesh ağına (C2:2E:5F:9D:15:39) -48 dBm,
  2401 Mbit/s (160 MHz) ile bağlı → sinyal sorun değil; "Acente Tablosu" boş (genişletici mesh
  üyesi olarak görünmüyor, farklı marka). 00:12'deki kopma kullanıcının modem ayarı kaydetmesindendi (aynı desen: genişletici attı,
  00:12:30 modemden yeniden IP aldı); modem günlüğünde "DHCPNAK 192.168.1.201 … wrong server-ID" → genişletici
  bağlantı yokken kendi DHCP'siyle .200/.201 dağıtıyor (doğrulandı).
  Modemde 2.4 GHz 20 MHz yapılınca genişletici 40 MHz'te kaldı → ayarlar mesh ile genişleticiye
  aktarılmıyor, genişleticinin kendi ayarından değiştirilmeli.
  05.12.2026 ekran görüntüsüyle doğrulandı: modem 5 GHz kanal 44 / 80 MHz (DFS'den çıktı), 2.4 GHz
  kanal 2 / 20 MHz. Kullanıcı genişleticinin web arayüzü şifresini unuttu. Laptop taramasında 2.4
  GHz'te kanal 1 boş; kanal 2'de bir komşu ağ, 3 ve 5'te ise birer komşu ağ var. Modem 2.4'ü kanal 1
  yapınca genişletici 2'de kaldı, yeniden başlatınca da 2'yi seçti (5 GHz'i açılışta önce 36, modeme
  bağlanınca 44) → genişleticinin 2.4 kanalı modemi izlemiyor; kullanıcıya modemi 2'ye geri alması
  önerildi (aynı kanal > komşu kanal).
  Modemin "security.log"u (Güvenlik → saldırı kaydı) yanlış alarm dolu, kopmalarla ilgisi yok:
  - "PING OF DEATH": 192.168.1.113 (C0:A8:10:6F:EB:8B, modeme Wi-Fi ile bağlı bir telefon/cihaz)
    artan TTL'li küçük ICMP ile yol yoklaması yapıyor.
  - "UDP PORT SCAN" / "UDP_FLOODING": Meta (57.144.x, 157.240.x) ve Google QUIC'in geç gelen
    paketleri, ayrıca UDP 4500 IPsec NAT-T.
  - WAN adresi 100.111.91.58 → servis sağlayıcıda CGNAT var, genel IP yok (dışarıdan port
    yönlendirme çalışmaz).
- DNS: `dns_query_ms()` sunucuya doğrudan UDP A sorgusu gönderir (systemd-resolved önbelleğini
  atlar). Etkin DNS her 5 ölçümde bir ölçülür; sağlayıcı karşılaştırması 15 dk'da bir ve menüden.
- DNS değiştirme: `nmcli con mod <uuid> ipv4.ignore-auto-dns yes ipv4.dns ...` (+ ipv6, yöntem
  auto/dhcp/manual ise), sonra `nmcli dev reapply <if>`, olmazsa `nmcli con up`. Polkit kuralı
  (`/usr/share/polkit-1/rules.d/org.freedesktop.NetworkManager.rules`) sudo/netdev grubuna şifresiz
  izin veriyor. 22.04'te iki yönde (Cloudflare ↔ Otomatik) test edildi.
- Şifreli DNS: `connection.dns-over-tls yes` (zorunlu) + `-1` (varsayılan, kapalı). NM 1.36
  sunucu adı (`1.1.1.1#cloudflare-dns.com`) iletemiyor; systemd-resolved sertifikayı IP'ye göre
  doğruluyor; dört sağlayıcının sertifikasında IP SAN var (`openssl s_client -verify_ip` ile
  doğrulandı). Modem (Otomatik) DoT desteklemez → Otomatik'te kapalı, o sırada açılırsa Cloudflare'e
  geçilir. Uyguladıktan sonra `resolvectl query --cache=no example.com` çalışmazsa (853 engelli)
  şifresize dönülür — bu geri dönüş yolu gerçek engelle TEST EDİLMEDİ. 22.04'te Otomatik → şifreli
  Cloudflare → şifreli Google → Otomatik zinciri test edildi. Türkiye'de servis sağlayıcı DNS ile
  engelliyor (modem DNS'i engelli sitelere `195.175.254.2` döndürüyor); şifreli DNS bunu aşıyor.
- Opera VPN / Tor durumu: `/proc/net/tcp*` içinde 18080 / 9050 portları dinleniyor mu.
- Simge: sysmon-tray'deki gibi her güncellemede yeni dosya adıyla PNG (GNOME yolu önbellekliyor).
- `_sanitize_snap_env()`: snap VS Code terminalinden başlatınca çökmeyi önler, kaldırma.

Menü ekran açmadan D-Bus'tan okunabilir: nesne yolu `/org/ayatana/NotificationItem/netmon_tray/Menu`,
`com.canonical.dbusmenu.GetLayout`; panel etiketi `org.kde.StatusNotifierItem` özelliği `XAyatanaLabel`.
