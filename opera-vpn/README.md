# Opera VPN — tarayıcı dışında kullanım (Linux)

Opera tarayıcısının ücretsiz VPN'i aslında yalnızca tarayıcının içinde çalışan bir proxy'dir.
Bu repo, onu [opera-proxy](https://pkg.go.dev/github.com/Snawoot/opera-proxy) ile bilgisayarda
yerel bir HTTP proxy olarak (`127.0.0.1:18080`) açar. Böylece JDownloader, Firefox gibi
programlar da bu VPN'i kullanabilir. Üst çubuktaki simgeden VPN açılıp kapatılır.

> **Uyarı:** Opera'nın VPN'ini tarayıcı dışında kullanmak büyük ihtimalle Opera'nın kullanım
> şartlarına aykırıdır. opera-proxy'nin GitHub sayfası kaldırılmıştır ve güncelleme almaz.
> Kullanım sorumluluğu sizindir.

## Özellikler

- Üst çubukta sürekli duran simge: **yeşil** = VPN açık, **kırmızı** = kapalı
- Menüden başlat / durdur / yeniden bağlan
- Sunucu listesi: ping süreleriyle, birini seçip sabitleme ya da "otomatik (en hızlı)"
- Bağlantı bozulur ya da yavaşlarsa çalışan başka bir sunucuya **otomatik geçiş**
- İsteğe bağlı: oturum açılınca VPN'i de başlatma
- **Gizlilik:** Opera'dan gerçek IP'yi gizleme (Tor), internet sağlayıcısından
  "Opera VPN kullanıyor" bilgisini gizleme (sahte alan adı), Firefox'ta saat dilimi
  ve konum gizleme
- Log tutmaz, gidilen siteler diske yazılmaz

## Desteklenen sistemler

- **Ubuntu 22.04 ve 24.04** (GNOME), Debian tabanlı türevler
- Kubuntu / KDE Plasma, Xubuntu / XFCE da desteklenir (kurulum betiği gerekeni kurar)
- **Opera tarayıcısının kurulu olması gerekmez**

## Kurulum

```bash
git clone https://github.com/bilalFedai/useful-apps.git ~/useful-apps
cd ~/useful-apps/opera-vpn
./kur.sh
```

`kur.sh` şunları yapar. Tekrar çalıştırmak güvenlidir, ayarlarınız korunur:

1. Eksik sistem paketlerini `apt` ile kurar. Yalnızca gerekirse `sudo` şifresi sorar.
2. `opera-proxy`'yi derler. Gereken Go sürümü (1.24.1+) sistemde yoksa resmi Go'yu
   go.dev'den indirir, SHA256 ile doğrular, derledikten sonra siler. Sisteme Go kurulmaz.
3. Ayar dosyası yoksa varsayılanını oluşturur.
4. Simgenin oturum açılınca kendiliğinden başlamasını ayarlar ve simgeyi başlatır.

| Komut | Ne yapar |
|---|---|
| `./kur.sh` | Kur / güncelle |
| `./kur.sh --yeniden-derle` | `opera-proxy`'yi sıfırdan derle |
| `./kur.sh --kaldir` | VPN'i ve simgeyi durdur, otomatik başlatmayı kaldır |

Tepsi eklentisi yeni kurulduysa (çoğunlukla Ubuntu 22.04'te), simgenin görünmesi için
oturumu kapatıp açın.

**Güncelleme:** `git pull && ./kur.sh`

## Kullanım

| Ne | Nasıl |
|---|---|
| VPN'i aç / kapat | Simgeye tıkla → **VPN'i başlat** / **VPN'i durdur** |
| Hız düştü | **Yeniden bağlan** (en hızlı sunucuyu yeniden seçer) |
| Belirli sunucu | **Sunucu ▸** altından seç, geri almak için **Otomatik** |
| Terminalden | `./opera-vpn.sh start`, `./opera-vpn-durdur.sh`, `./opera-vpn.sh status` |

Ayarlar `opera-vpn.conf` dosyasında tutulur, menü bu dosyayı kendisi oluşturur ve günceller:

```ini
COUNTRY=EU              # EU, AM veya AS
SERVER=                 # boş = otomatik, IP = o sunucuya sabitle
AUTO_SWITCH=1           # bozulunca otomatik sunucu değiştir
START_VPN_AT_LOGIN=0    # oturum açılınca VPN'i başlat
USE_TOR=0               # Opera'ya bağlantıyı Tor üzerinden geçir
OWN_TOR=1               # uygulamanın kendi Tor'u (0 = TOR_PROXY'deki hazır Tor)
TOR_PROXY=socks5h://127.0.0.1:9050
TOR_BRIDGE=auto         # auto = engelde köprüye geç · always = hep köprü
HIDE_SNI=1              # Opera'ya bağlanırken sahte alan adı göster
FAKE_SNI=www.wikipedia.org
```

## Programları VPN'e bağlama

Proxy adresi: **HTTP `127.0.0.1` port `18080`** (kullanıcı adı / şifre yok).

**JDownloader 2:** Ayarlar → Bağlantı Yöneticisi → Ekle → HTTP, `127.0.0.1`, `18080`.
Listedeki **"Proxy yok"** satırının işaretini kaldırın. Böylece VPN kapalıyken indirme
gerçek IP ile devam etmez, durur.

**Firefox:** [FoxyProxy Standard](https://addons.mozilla.org/firefox/addon/foxyproxy-standard/)
eklentisini kurun → Options → Proxies → Add: Type `HTTP`, Hostname `127.0.0.1`, Port `18080`.
Araç çubuğundaki FoxyProxy düğmesinden bu proxy'yi seçerek açın, **Disable** ile kapatın.

VPN açıkken kontrol için: `curl -x http://127.0.0.1:18080 https://ifconfig.me`

### Opera VPN'in açamadığı siteler (ör. gofile.io)

Bazı siteler Opera VPN üzerinden açılmaz: Opera'nın sunucusu bağlantıyı kurmaz (`502` / `500`).
**gofile.io** böyle (Aralık 2026'da EU, AS ve AM bölgelerinin üçünde de denendi; bölge değiştirmek
işe yaramıyor). Bu siteleri VPN dışında bırakın; diğer her şey VPN'den geçmeye devam eder:

- **Firefox / FoxyProxy:** Options → Proxies → Opera VPN proxy'si → **Patterns**:
  Include `*` (Wildcard), Exclude `*gofile.io*` (Wildcard) → Kaydet. Araç çubuğundaki
  FoxyProxy düğmesinden **Proxy by Patterns** seçin.
- **JDownloader 2:** Ayarlar → Bağlantı Yöneticisi. Opera VPN satırında **Filtre** →
  Kara liste → `gofile.io`. **"Proxy yok"** satırını işaretleyin ve onun Filtre'sini
  Beyaz liste → `gofile.io` yapın. Böylece yalnızca gofile doğrudan bağlanır; VPN kapalıyken
  diğer indirmeler yine gerçek IP ile başlamaz.

Siteyi illa gizli IP ile açmak gerekiyorsa Tor (menüden) çalışıyor ama çok yavaş
(gofile ana sayfası 40 sn'de açılmadı).

## Gizlilik

### Kim neyi görür?

| Kim | Normal | Tor açıkken |
|---|---|---|
| **Opera** | Gerçek IP'niz ve bağlandığınız siteler (içerik değil, HTTPS) | Yalnızca Tor çıkışı ve bağlandığınız siteler. **Gerçek IP'nizi görmez.** |
| **İnternet sağlayıcınız** | Opera'nın IP'sine bağlandığınız. Alan adı olarak sahte ad (`www.wikipedia.org`) görünür. | Yalnızca Tor'a bağlandığınız |
| **Ziyaret ettiğiniz siteler** | Opera'nın IP'si | Opera'nın IP'si |

Hesabınıza giriş yaptığınız siteler sizi her durumda tanır. Bazı siteler Opera VPN IP'lerini
engeller ya da doğrulama ister.

### Menüdeki gizlilik seçenekleri

- **Opera'dan IP'mi gizle (Tor · yavaş):** Opera'ya giden bağlantı Tor üzerinden geçer.
  `tor` paketi gerekir (`kur.sh` kurar). Opera'nın giriş sunucusunun adresi de Tor
  üzerinden bulunur. Böylece Tor dışına hiçbir bağlantı çıkmaz, DNS sorgusu da sızmaz.
  Tor açıkken sunucu seçilemez, çünkü Opera Tor'dan gelen bağlantıya kendi sunucusunu atar.
  Belirli bir sunucuya sabitlemek 502 hatası verir.
- **Tor için hep köprü kullan:** Uygulama kendi Tor'unu çalıştırır (`tor-yonetici.py`,
  port 9250). Sistem Tor servisine dokunmaz, sudo gerekmez. Varsayılan olarak önce doğrudan
  bağlanır, Tor engelliyse kendiliğinden köprüye geçer ve bildirim gösterir: önce obfs4,
  o da olmazsa Snowflake. Bu seçenek açıkken doğrudan hiç denenmez, hep köprü kullanılır.
  Böylece internet sağlayıcınız Tor kullandığınızı da göremez. Son çalışan yol hatırlanır.
  Köprüler Tor Browser'ın hazır köprüleridir (`tor-kopruler.json`), Tor bağlandıktan sonra
  Tor üzerinden güncellenir. `obfs4proxy` ve `snowflake-client` paketleri gerekir
  (`kur.sh` kurar; Ubuntu 22.04'te Snowflake paketi olmayabilir).
- **Bağlantıyı gizle (sahte alan adı):** Opera'ya bağlanırken şifreli bağlantının başında
  görünen ad `sec-tunnel.com` yerine `FAKE_SNI` olur. Hıza etkisi yoktur. IP adresi yine
  Opera'nındır, dikkatli bir inceleme yine anlayabilir.

Simge sunucu hızlarını ölçerken de bu seçeneklere uyar: Tor açıkken ölçüm Tor üzerinden,
sahte ad açıkken sahte adla yapılır. Ad çözümlemesi internet sağlayıcısının DNS'ine değil,
şifreli DNS'e (ya da Tor'a) sorulur.

### Firefox: saat dilimi ve konum gizleme

VPN açıkken IP Avrupa'yı gösterse bile JavaScript gerçek saat diliminizi (ör.
`Europe/Istanbul`) siteye söyler. Bu hem nereden bağlandığınızı hem VPN kullandığınızı
ele verir.

```bash
python3 firefox-gizlilik.py            # uygula (önce ayarlar yedeklenir), Firefox'u yeniden başlatın
python3 firefox-gizlilik.py --durum    # hangi profillerde uygulandı
python3 firefox-gizlilik.py --geri-al  # eski haline döndür (Firefox kapalıyken)
```

Uygulanınca sitelere saat dilimi UTC, dil İngilizce (ABD) görünür. Konum API'si ve gerçek
IP'yi sızdırabilen WebRTC kapanır, yalnızca HTTPS açılır. Tarayıcı kimliği (User-Agent)
Windows 11'deki Firefox olarak görünür; Linux kullananlar azınlıkta olduğu için Windows daha
kalabalık bir grup. Kimlikteki Firefox sürümü kurulu Firefox'tan alınır. Firefox güncellenince
simgenin otomatik güvenlik kontrolü bu satırı yeniler (`--durum` arada `ESKİ` gösterebilir).
İndirme sayfaları Linux yerine Windows sürümünü önerebilir.

Kimlik bilerek sabit tutulur, her açılışta değiştirilmez. Kimlik değişse de yazı tipleri,
ekran kartı (WebGL) ve canvas parmak izi aynı kalır, siteler sizi yine eşleştirir. Üstelik
"kimliği sürekli değişen ama parmak izi aynı kalan ziyaretçi" daha nadir ve daha kolay ayırt
edilir. Tor Browser da aynı mantıkla herkesi aynı gösterir.

Firefox tarih ve sayı biçimini (JavaScript `Intl` locale) sistemin bölge ayarından alır.
Bu hiçbir Firefox ayarıyla değiştirilemez. Sistem bölgesi nadir bir değerse (ör.
Ubuntu kurulumunda seçilen `en_BW`, Botsvana), siteler bunu görür ve sizi ayırt edebilir.
Bu yüzden betik, `~/.local/share/applications` altına Firefox'u bölgesel biçimleri
`en_US` olacak şekilde başlatan kişisel bir başlatıcı da koyar. Sistem dosyalarına
dokunulmaz, arayüz dili değişmez. Etkili olması için Firefox'u tamamen kapatıp
dock ya da menüden açın. Bedeli: sitelerde saatler UTC
görünebilir, siteler İngilizce açılabilir. Snap, deb ve yeni Firefox kurulumlarındaki tüm
profillere uygulanır.

### Güvenlik kontrolü

Menüdeki **Güvenliğimi kontrol et**, test sayfasını varsayılan tarayıcıda ve Firefox'ta açar.
Her tarayıcının sitelere gösterdiklerini toplar: IP, ülke, WebRTC sızıntısı, saat dilimi,
bölge biçimi, dil, ekran, konum. Bunları VPN tarafının durumuyla (çıkış IP'si, Tor sızıntısı,
sahte alan adı) birlikte ✅/⚠️/❌ işaretli bir raporda gösterir. Rapor yalnızca Firefox'ta açılır.
Test sayfası yalnızca bu bilgisayara açık geçici bir sunucudan verilir ve sonuçlar hiçbir yere
gönderilmez.

**Otomatik kontrol (güncellemelere karşı):** Simge açılıştan 3 dakika sonra ve her 24 saatte
bir sessiz kontrol yapar. Görünmez bir Firefox'u aynı ayarlarla çalıştırıp korumaların hâlâ
çalıştığını test eder. Firefox güncellemesinden sonra bir ayar etkisiz kaldıysa bildirim
gönderir. Firefox ayarları silindiyse (yeni profil, yeniden kurulum) bunları kendiliğinden
yeniden uygular. Son sonuç menüde "Son kontrol" satırında görünür.

```bash
python3 guvenlik-kontrolu.py           # raporu elle açmak için
python3 guvenlik-kontrolu.py --sessiz  # otomatik kontrolü elle çalıştırmak için
```

### Önerilenler

- **Güvenlik duvarı:** `sudo ufw enable`. Özellikle laptopta, ortak Wi-Fi'de önemlidir.
- **Firefox Multi-Account Containers:** VPN'li gezinmeyi kişisel hesaplarınızdan ayırmak
  için ayrı bir container kullanın.

## Dosyalar

| Dosya | Görev |
|---|---|
| `kur.sh` | Kurulum / güncelleme / kaldırma |
| `opera-vpn-tray.py` | Üst çubuk simgesi ve menüsü (ek paket gerektirmez, DBus üzerinden çalışır) |
| `opera-vpn.conf.example` | Varsayılan ayarlar (kurulumda `opera-vpn.conf` olarak kopyalanır) |
| `opera-vpn.sh` | opera-proxy'yi başlatır |
| `opera-vpn-durdur.sh` | opera-proxy'yi durdurur |
| `tor-yonetici.py` | Uygulamanın kendi Tor'u: başlatma, engelde otomatik köprü (obfs4 / Snowflake) |
| `tor-kopruler.json` | Tor Browser'ın hazır köprüleri (yedek kopya) |
| `guvenlik-kontrolu.py` | Güvenlik raporu ve otomatik (sessiz) kontrol |
| `firefox-gizlilik.py` | Firefox'a saat dilimi / konum / WebRTC gizlilik ayarlarını uygular, geri alır |
| `icons/opera-vpn-default.png` | Varsayılan simge. Kendi simgenizi `icons/opera-vpn.png` olarak koyarsanız o kullanılır (kare, saydam zeminli PNG). |
