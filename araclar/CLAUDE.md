# araclar — ajan notları

Kök `CLAUDE.md`'deki kurallar geçerli (Türkçe, yalnızca `main`).

`araclar.py`: depodaki uygulamaları sekmelerde toplayan GTK3 penceresi ("Araçlar"). Kullanıcının
isteği (05.12.2026): tepsi uygulamaları tepside kalsın, ama hepsi tek bir arayüzde de toplansın;
sekmelerin içini kullanıcı ileride geliştirecek.

- Sekmeler: Sistem Monitörü, Ağ Monitörü, Opera VPN (`TrayTab`: tepsi sürecini başlat / durdur /
  yeniden başlat, "oturum açılışında başlat"), Dosya Kurtarma (`KurtarmaTab`: panelin tamamı),
  USB Temizle (`UsbTab`; silme sürerken pencere kapatılırsa `confirm_close` sorar), iPhone
  Fotoğrafları (`FotoTab`; aktarım sürerken kapatılırsa sorar) ve İş Takip
  (`IsTakipTab`; açılışta ilanları arka planda çeker).
- Yeni sekme: `Tab` alt sınıfı yaz, `TABS`'a ekle. `refresh()` görünür sekmede 3 sn'de bir çağrılır.
- Tepsi süreci tespiti `find_pids`: `/proc/*/cmdline`'ın 1.–2. argümanı betik yolu (göreli yol
  sürecin `cwd`'sine göre çözülür; `python3 -I betik` için 2. argüman).
- Autostart dosyaları uygulamaların kendi yazdığı biçimde (`~/.config/autostart/<ad>.desktop`).
  opera-vpn için `kur.sh` de aynı dosyayı yazar.
- VPN sekmesi `opera-vpn.sh start` / `opera-vpn-durdur.sh`'ı çalıştırır; durum 18080 (VPN) ve 9050
  (Tor) portlarının dinlenmesinden.
- `kisayollari-kur.sh`: Araçlar, Dosya Kurtarma, USB Temizle, iPhone Fotoğrafları ve İş Takip'i uygulama menüsüne ekler ve simgelerini
  (`araclar/simge.svg`, `dosya-kurtarma/simge.svg`) `~/.local/share/icons/hicolor/scalable/apps/`
  altına kurar. Masaüstü dosyası **uygulama kimliğiyle aynı adlı** olmalı
  (`io.github.bilalfedai.Araclar.desktop`, `…DosyaKurtarma.desktop`, `StartupWMClass` aynı),
  uygulamalar da `GLib.set_prgname(APP_ID)` çağırır: yoksa GNOME pencereyi girdiyle eşleştiremez
  ve panelde / Alt-Tab'da simge görünmez (eski `useful-apps-*.desktop` adlarıyla olan buydu;
  betik onları siler). Pencere simgesi `set_app_icon`: temada yoksa depodaki SVG.
- Aynı `APP_ID` ile ikinci kez açmak yeni süreç başlatmaz, açık pencereyi öne getirir
  (GtkApplication). Donmuş bir pencere varsa yeni açılış da onu gösterir.

Test: `Gtk.OffscreenWindow` içinde sekmeler oluşturulup ekran görüntüsü alındı (düğmelere
basılmadan). Ağ sekmesinin görüntüsü alınmadı (kullanıcının kesinti kaydı görünür).
