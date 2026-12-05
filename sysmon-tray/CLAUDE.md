# sysmon-tray — Claude agent'ı için notlar

Kullanıcı Türkçe konuşuyor; arayüz metinleri ve yanıtlar Türkçe.

## Proje

`sysmon_tray.py`: GNOME üst paneli için AppIndicator tabanlı sistem monitörü. Bağımlılık bilinçli olarak sıfır tutuldu
(psutil/pynvml yok): veriler `/proc`, `/sys/class/hwmon`, `/sys/class/drm`, `/sys/class/power_supply` ve `nvidia-smi`'den okunuyor.

- Veri toplama arka plan thread'inde (`TrayApp._worker` → `_collect`), arayüz güncellemesi `GLib.idle_add` ile ana thread'de (`_apply`).
- Panelde her metrik (cpu, gpu, ram, net, disk) ayrı bir AppIndicator; hepsi **aynı Gtk.Menu'yü** paylaşıyor (test edildi, çalışıyor).
  Panelde en son ACTIVE olan gösterge en sola konuyor → `_apply_visibility()` hepsini PASSIVE yapıp `IND_ORDER`'ı ters sırayla ACTIVE yapıyor.
- GNOME eklentisi geniş simgeleri kareye sıkıştırır; bu yüzden grafik başına ayrı gösterge var. Panel metni tek renk (beyaz), renk yalnızca simgede.
- Geçmiş: `Series` (zaman damgalı deque, en fazla 30 dk). Simge grafiği `GRAPH_COLUMNS` (24) sütuna bölünür; ağ/disk sütunlarında `max`, diğerlerinde ortalama.
- Simge PNG'leri her güncellemede **yeni dosya adıyla** yazılıyor (`{key}-{seq}.png`) ve eskiler siliniyor: eklenti yolu önbellekliyor, a/b dönüşümlü ad YETMEDİ (simge donuk kalıyordu).
- Sağ panel alanı sınırlı (saat ortada). Etiketler uzarsa GNOME `…` ile keser; 1920 px ekranda 4 gösterge + sistem simgeleri sınırda. Etiketleri kısa tut.
- Wi-Fi bilgisi (SSID, bant, hız) `nmcli` ile, 10 sn önbellekli; `iw` kurulu olmayabilir.
- Menü satırları `Lines` sınıfıyla sabit havuzdan gösterilip gizleniyor (AppIndicator/dbusmenu'de dinamik ekleme yerine).
- `_sanitize_snap_env()`: snap VS Code terminalinden başlatılınca sızan `GTK_PATH`/`GIO_MODULE_DIR` vb. değişkenleri temizleyip yeniden exec ediyor. Kaldırma — yoksa glibc sembol hatasıyla çöküyor.
- Tek örnek kilidi: `$XDG_RUNTIME_DIR/sysmon-tray/lock`.

## Hedef makineler

1. **Geliştirildiği makine:** Ubuntu 22.04, GNOME X11, laptop — i7-4710HQ (coretemp), GTX 970M + Intel iGPU (Optimus, prime-select nvidia), pil var. Burada test edildi, çalışıyor.
2. **Masaüstü:** Ubuntu 24.04, **Ryzen 7 5800X3D + RTX 4070 Ti SUPER**, masaüstü (pil yok), anakart MSI MAG B550M
   MORTAR WIFI (MS-7C94). 05.12.2026'da kuruldu ve test edildi, çalışıyor. Oturum Wayland değil **X11**.
   `gir1.2-ayatanaappindicator3-0.1` kurulu değildi, kuruldu. CPU adı "AMD Ryzen 7 5800X3D 8" diye kesik çıkıyordu
   (`short_cpu_name` yalnızca "-Core" siliyordu), düzeltildi.
   **Fanlar görünmüyor:** hwmon'da yalnızca nvme, k10temp, r8169, iwlwifi var. `modprobe nct6775` → "No such device".
   MSI B550 kartlarında Super I/O çoğunlukla NCT6687D'dir (doğrulanmadı) ve çekirdekte sürücüsü yok. Ağaç dışı
   `nct6687d` DKMS modülü gerekir; Secure Boot açık olduğu için modülün MOK ile imzalanması gerekir (yeniden
   başlatmada MOK ekranı). Kullanıcı karar vermedi. GPU fanı `nvidia-smi`'den geliyor, o görünüyor.

## 24.04 / bu makinede ilk yapılacak kontroller

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 libnotify-bin wl-clipboard
gnome-extensions list --enabled | grep appindicator   # ubuntu-appindicators açık olmalı
echo $XDG_SESSION_TYPE                                 # 24.04'te genelde wayland
for h in /sys/class/hwmon/hwmon*; do echo "$h $(cat $h/name)"; done
nvidia-smi --query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,power.limit,fan.speed --format=csv
```

Beklenen / dikkat edilecekler:
- **CPU sıcaklığı:** Ryzen'de `k10temp` sürücüsü; `Sensors` sınıfı `Tctl` etiketini önceliklendiriyor (5800X3D'de Tctl ofsetsiz, doğru). `Tccd1` de var, istenirse menüye eklenebilir.
- **Fanlar:** Anakart Super I/O çipi (çoğunlukla `nct6775`/`nct6798` veya `it87`) modülü yüklü değilse fan görünmez → `sudo apt install lm-sensors && sudo sensors-detect`. Fan etiketleri `nct6798 fan2` gibi ham gelir; 0 RPM olanlar gizleniyor. Kullanıcı isterse config'e fan etiketi eşlemesi eklenebilir.
- **GPU:** RTX 4070 Ti SUPER için `fan.speed`, `power.limit` destekleniyor olmalı; ad "RTX 4070 Ti SUPER" olarak kısaltılıyor. Ryzen 5800X3D'de iGPU yok, Intel satırı görünmeyecek.
- **Pil:** yok → menüdeki pil satırları otomatik gizlenir.
- **Wayland:** AppIndicator etiketi ve menü Wayland'de de çalışır. "Panoya kopyala" önce `wl-copy`'yi dener.
- `gir1.2-appindicator3-0.1` 24.04'te yok; kod önce Ayatana'yı deniyor, sorun değil.
- 16 iş parçacığı → menüde çekirdek kullanımı 8'erli 2 satır.

Test için: `timeout 8 python3 sysmon_tray.py; echo $?` (124 = hatasız çalıştı, zaman aşımıyla kapandı).
Menü içeriği ekran açmadan D-Bus'tan okunabilir: `com.canonical.dbusmenu.GetLayout`, nesne yolu
`/org/ayatana/NotificationItem/sysmon_tray_cpu/Menu`; panel etiketleri `org.kde.StatusNotifierItem` özelliği `XAyatanaLabel`.
Menü öğesine tıklama: aynı arayüzde `Event(id, "clicked", <i 0>, zaman)`.

## Kullanıcı tercihleri (geçmiş kararlar)
- Panel tasarımı: her metrik için ayrı gösterge + renkli geçmiş grafiği (kullanıcı 7 öneri arasından bunu seçti).
- Grafik süresi menüden seçilebilir olmalı; ağ bilgisi anlaşılır olmalı (birimli hız, indirme/yükleme ayrı renk, menüde ölçek ve en yüksek değerler).
- Oturum açılışında otomatik başlama istendi (`~/.config/autostart/sysmon-tray.desktop`; yeni makinede menüden bir kez işaretlenmeli).
