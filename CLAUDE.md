# Ajan notları

Bu repo iki bilgisayarda kullanılıyor: ana bilgisayar (Ubuntu 24.04) ve ikinci bilgisayar
(Ubuntu 22.04). Kurulum ve kullanım için README.md'ye bak. Bu dosyada yalnızca README'den
çıkmayan, kurulum sırasında yaşanmış sorunlar var.

## Her bilgisayarda ayrıca kurulması gerekenler

Aşağıdakiler git'te yok (`.gitignore`), her makinede ayrı kurulur. Kullanıcı "eksikleri kur"
derse önce bunlara bak:

- `opera-proxy` ikilisi: README'deki `go install ... opera-proxy@v1.15.0` komutu repo
  klasörüne derler. Yoksa `./opera-vpn.sh start` "opera-proxy bulunamadı" der.
- `~/.config/autostart/opera-vpn-tray.desktop`: oturum açılınca simgeyi başlatır.
- `opera-vpn.conf`, `.tray.pid`: simge kendisi oluşturur, elle oluşturma.

## Bilinen tuzaklar

**Go sürümü.** opera-proxy v1.15.0'ın `go.mod` dosyası `go 1.24.1` istiyor. Eski Go şu hatayla
durur: `go.mod:3: invalid go version '1.24.1': must match format 1.23`. Ubuntu 22.04'ün
apt'deki Go'su 1.18 ve yetersiz. 24.04'ün varsayılan `golang-go` paketi de 1.24'ten eski.
Çözüm: go.dev/dl'den resmi arşivi `/usr/local/go`'ya kur (sudo ister, adımları kullanıcıya
ver) ya da sudo olmadan `~/.local/opt/go`'ya aç ve o yolla çağır. `which -a go` ile hangi
Go'nun önce geldiğini kontrol et: apt'deki `/usr/bin/go` PATH'te `/usr/local/go/bin`'den
önce gelir ve onu gölgeler.

**Autostart dosyasında `$PWD`.** İkinci bilgisayarda `Exec=` satırında `$PWD` açılmamış,
düz metin olarak kalmıştı. Bu yüzden simge oturum açılınca başlamıyordu. `Exec=` satırında
mutlak yol olduğunu kontrol et:
`Exec=python3 -I /home/<kullanıcı>/vpn/opera-vpn-tray.py --autostart`

## Doğrulama

```bash
./opera-vpn.sh start                                   # "Başladı ✔  Çıkış IP: ..." yazmalı
curl -s -m 10 -x http://127.0.0.1:18080 https://ifconfig.me   # Opera IP'si
curl -s -m 10 https://ifconfig.me                             # gerçek IP, farklı olmalı
pgrep -af opera-vpn-tray                                      # simge çalışıyor mu
```

VPN'i test için başlattıysan kullanıcıya söyle. Kapatmak için `./opera-vpn-durdur.sh`.
