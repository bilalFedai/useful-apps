# Sistem Monitörü (sysmon-tray)

Ubuntu GNOME üst paneline canlı sistem bilgisi koyan tray uygulaması. Tek Python dosyası, ek pip paketi gerektirmez.

**Panelde:** her metrik ayrı bir gösterge; solunda son birkaç dakikanın renkli geçmiş grafiği var:

| Gösterge | Grafik | Etiket |
|---|---|---|
| CPU | yeşil, yük % | `CPU %15 50°` |
| GPU | mor, yük % | `GPU %11 41°` (+ isteğe bağlı VRAM) |
| RAM | mavi, kullanım % | `RAM %32` |
| Ağ | camgöbeği = indirme, turuncu = yükleme | `↓ 1.2 MB/s  ↑ 30 KB/s` |
| Disk (varsayılan kapalı) | sarı = okuma, pembe = yazma | `Oku 0 KB/s  Yaz 80 KB/s` |

Grafik süresi menüden seçilir (30 sn – 30 dk). Uygulama yeni açıldığında grafik sağdan sola doğru dolar.
Ağ/disk grafiklerinin ölçeği otomatik: tepe noktası = seçili süredeki en yüksek hız (menüde "üst sınır" olarak yazar).
Herhangi bir göstergeye tıklayınca aynı menü açılır.

**Menüde:**
- CPU: model, frekans, yük ortalaması, çekirdek bazında kullanım
- GPU (NVIDIA / AMD): yük, sıcaklık, saat, güç/limit, VRAM, fan, P-state; Intel iGPU frekansı
- RAM: kullanılan, kullanılabilir, önbellek, swap
- Ağ: arayüz, IP, Wi-Fi sinyali, bu oturumda ve açılıştan beri toplam trafik
- Disk: okuma/yazma hızı, bölüm doluluğu, NVMe/SATA sıcaklıkları
- Pil: yüzde, durum, güç çekişi, kalan süre, pil sağlığı (masaüstünde gizlenir)
- Fanlar (hwmon), çalışma süresi, süreç sayısı
- En çok CPU / RAM kullanan uygulamalar (aynı isimli süreçler toplanır)
- Her bölümde seçili grafik süresindeki ortalama / en yüksek değer (CPU/GPU için en sıcak an)
- Ağ: Wi-Fi adı, bant (2.4/5/6 GHz), bağlantı hızı, sinyal; kablolu bağlantı hızı
- Ayarlar: grafik süresi, ağ hız birimi (MB/s ↔ Mbps), panelde hangi göstergelerin olacağı, yenileme aralığı, sıcaklık/RAM uyarıları, oturum açılışında başlatma
- Özeti panoya kopyala, GNOME Sistem Monitörü'nü aç

## Kurulum (Ubuntu 22.04 / 24.04)

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 libnotify-bin
# Wayland'de "panoya kopyala" için (24.04 varsayılan oturumu):
sudo apt install wl-clipboard
```

GNOME'da `ubuntu-appindicators@ubuntu.com` eklentisinin açık olması gerekir (Ubuntu'da varsayılan olarak açık):

```bash
gnome-extensions list --enabled | grep appindicator
```

NVIDIA bilgileri için `nvidia-smi` (sürücüyle gelir). Anakart fanları görünmüyorsa: `sudo apt install lm-sensors && sudo sensors-detect`.

## Çalıştırma

```bash
./sysmon_tray.py
```

Menüden **Oturum açılışında başlat** işaretlenirse `~/.config/autostart/sysmon-tray.desktop` oluşturulur (betiğin mutlak yolunu içerir — klasörü taşırsanız işareti kaldırıp yeniden koyun).

Panelde yer dar gelirse (GNOME etiketleri `…` ile keser) "Panelde göster"den bazı göstergeleri ya da sıcaklıkları kapatın.

Ayarlar: `~/.config/sysmon-tray/config.json` (uyarı eşikleri `alert_cpu_temp`, `alert_gpu_temp`, `alert_ram`, `alert_cooldown` buradan değiştirilebilir).
