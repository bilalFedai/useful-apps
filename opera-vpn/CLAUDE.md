# Ajan notları

Bu uygulama iki bilgisayarda kullanılıyor: ana bilgisayar (Ubuntu 24.04) ve ikinci bilgisayar
(Ubuntu 22.04). Kurulum ve kullanım için README.md'ye bak. Bu dosyada yalnızca README'den
çıkmayan, kurulum sırasında yaşanmış sorunlar var.

## Konum

Uygulama önce ayrı bir depodaydı (`github.com/bilalFedai/vpn`, `~/vpn`). Artık
`useful-apps` deposunun `opera-vpn/` klasöründe (`~/useful-apps/opera-vpn`); eski depo
geçmişiyle birlikte `git subtree` ile buraya alındı. Bir bilgisayarda hâlâ `~/vpn` varsa
taşınmamış demektir. Taşırken git'te olmayan `opera-proxy` ve `opera-vpn.conf` dosyalarını
da kopyala, sonra `./kur.sh` çalıştır (autostart dosyasını yeni yolla yeniden yazar).
Kodda sabit yol yok, her betik kendi klasörünü bulur.

## Dallar

Artık yalnızca `main` kullanılıyor, ayrı dal ve PR açılmıyor (kök `CLAUDE.md`'ye bak).

Eski `vpn` deposunda dallar kullanılmıştı ve bu sorun çıkarmıştı: Tor, köprü
(obfs4/Snowflake), `kur.sh` ve güvenlik kontrolü bir süre yalnızca `opera-vpn-tepsi`
dalındaydı. İkinci bilgisayar `main`'den kurulduğu için "Tor yok, köprü yok" sorunu çıktı.
Kullanıcı bir özelliğin eksik olduğunu söylerse önce `git pull` ile yerel kopyanın geride
olup olmadığını kontrol et.

## Kurulum: `./kur.sh`

Eksik bir şey varsa (opera-proxy, apt paketleri, autostart) önce `./kur.sh` çalıştır.
apt için sudo şifresi ister; ajan şifre giremediği için kullanıcıdan çalıştırmasını iste.
Tekrar çalıştırmak güvenli, `opera-vpn.conf` korunur. Kurulan apt paketleri arasında `tor` ve
`obfs4proxy` var; `snowflake-client` yalnızca depoda varsa kurulur (22.04'te olmayabilir).

Git'te olmayan, her makinede ayrı oluşan dosyalar: `opera-proxy`, `opera-vpn.conf`,
`.tray.pid`, `~/.config/autostart/opera-vpn-tray.desktop`.

## Bilinen tuzaklar

**Go sürümü.** opera-proxy v1.15.0 `go 1.24.1` istiyor. Eski Go şu hatayla durur:
`go.mod:3: invalid go version '1.24.1': must match format 1.23`. Ubuntu 22.04'ün apt Go'su
1.18, 24.04'ünkü 1.22; ikisi de yetersiz. `kur.sh` uygun Go bulamazsa resmi Go'yu geçici
olarak indirir, elle Go kurmaya gerek yok. Elle derlenecekse `which -a go` ile hangi Go'nun
önce geldiğine bak: apt'deki `/usr/bin/go`, PATH'te `/usr/local/go/bin`'i gölgeleyebilir.

**Autostart dosyasında `$PWD`.** İkinci bilgisayarda autostart dosyası elle yazılmış ve
`Exec=` satırında `$PWD` düz metin kalmıştı; simge oturum açılınca başlamıyordu. `kur.sh`
dosyayı mutlak yolla yeniden yazar. Elle düzeltiyorsan `Exec=` satırında mutlak yol olsun.

**Opera VPN'in açmadığı siteler (gofile.io).** Kullanıcı "VPN ile X sitesine giremiyorum"
derse önce doğrudan ve proxy üzerinden karşılaştır:
`curl -sS -m 20 -x http://127.0.0.1:18080 -o /dev/null -w '%{http_code}\n' https://X` → `000` +
"502 from proxy after CONNECT" ve `opera-proxy` logunda "bad response from upstream proxy
server: 500" ise engel Opera tarafında. gofile.io (ve `api.gofile.io`) Aralık 2026'da EU/AS/AM
üç bölgede de böyleydi, doğrudan erişim çalışıyordu. Yerel DNS ile çözülen IP'ye CONNECT
(`curl --connect-to gofile.io:443:<IP>:443 -x ...`) de 502 verdi: engel alan adında değil, Opera
sunucusu gofile IP'lerine ulaşamıyor; yerel DNS çözüm değil. opera-proxy SOCKS desteklemiyor. Çözüm: siteyi FoxyProxy'de Exclude
pattern'e, JDownloader'da proxy filtresine almak (README "Opera VPN'in açamadığı siteler").
Başka bölgeyi denemek için çalışan VPN'e dokunmadan ikinci bir örnek aç:
`./opera-proxy -country AS -bind-address 127.0.0.1:18091` (test bitince kapat).

## Doğrulama

```bash
./opera-vpn.sh start                                   # "Başladı ✔  Çıkış IP: ..." yazmalı
curl -s -m 10 -x http://127.0.0.1:18080 https://ifconfig.me   # Opera IP'si
curl -s -m 10 https://ifconfig.me                             # gerçek IP, farklı olmalı
pgrep -af opera-vpn-tray                                      # simge çalışıyor mu
```

VPN'i test için başlattıysan kullanıcıya söyle. Kapatmak için `./opera-vpn-durdur.sh`.
