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
- Log tutmaz, gidilen siteler diske yazılmaz

## Desteklenen sistemler

- **Ubuntu 22.04 ve 24.04** (GNOME), Debian tabanlı türevler
- Kubuntu / KDE Plasma, Xubuntu / XFCE da desteklenir (kurulum betiği gerekeni kurar)
- **Opera tarayıcısının kurulu olması gerekmez**

## Kurulum

```bash
git clone https://github.com/bilalFedai/vpn.git ~/vpn
cd ~/vpn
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

## Gizlilik notları

- **Opera** gerçek IP'nizi ve hangi sitelere bağlandığınızı görebilir. HTTPS sayesinde
  sayfa içeriklerini göremez.
- **İnternet sağlayıcınız** yalnızca Opera'ya bağlandığınızı görür.
- **Ziyaret ettiğiniz siteler** Opera'nın IP'sini görür. Ama hesabınıza giriş yaparsanız sizi
  yine tanır.
- Bazı siteler Opera VPN IP'lerini engeller ya da doğrulama ister.

## Dosyalar

| Dosya | Görev |
|---|---|
| `kur.sh` | Kurulum / güncelleme / kaldırma |
| `opera-vpn-tray.py` | Üst çubuk simgesi ve menüsü (ek paket gerektirmez, DBus üzerinden çalışır) |
| `opera-vpn.conf.example` | Varsayılan ayarlar (kurulumda `opera-vpn.conf` olarak kopyalanır) |
| `opera-vpn.sh` | opera-proxy'yi başlatır |
| `opera-vpn-durdur.sh` | opera-proxy'yi durdurur |
| `icons/opera-vpn-default.png` | Varsayılan simge. Kendi simgenizi `icons/opera-vpn.png` olarak koyarsanız o kullanılır (kare, saydam zeminli PNG). |
