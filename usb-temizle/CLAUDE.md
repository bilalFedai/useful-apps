# usb-temizle — ajan notları

Kök `CLAUDE.md`'deki kurallar geçerli (Türkçe, yalnızca `main`). Kullanıcının isteği (06.12.2026):
"USB format uygulaması … bir daha içine baktığında hiçbir şey göremeyeceksin. Ama sadece USB'leri
yapacak."

## Test: gerçek aygıta asla yazma

- Kullanıcının takılı USB'lerine (ve hiçbir diskine) test için yazma, onları silme / biçimlendirme.
  Aygıt listesini de testte okuma (etiketler kişisel): `TemizlePaneli.lister`, `releaser`,
  `formatter`, `motor_cmd` testte sahteyle değiştirilir.
- `test/motor_test.py`: USB olmayan adlar (`/dev/nvme0n1`, `/dev/loop0`…) yalnızca `stat` ile
  reddedilir, hiçbiri açılmaz. Doğrulamanın silinmemiş baytı yakaladığı, son geçişin hep sıfır
  olduğu, durdurma ve stdin kapanınca çıkma denenir.
- `test/gui_test.py`: sahte udisks verisiyle süzgeç; sonra `dosya-kurtarma/test/mk_image.sh fat32`
  görüntüsü (26 silinmiş dosya) silinir + doğrulanır + `mkfs.exfat`; Dosya Kurtarma'nın derin
  taraması sonra 0 dosya bulmalı (önce 26).
- snap VS Code terminalinde GTK testi için ortam temizlenmeli (dosya-kurtarma notlarına bak);
  `XDG_DATA_DIRS_VSCODE_SNAP_ORIG` yoksa `XDG_DATA_DIRS` boş kalır ve GTK simge yüklerken çöker.

## Mimari

- Liste: udisks `GetManagedObjects`, `Drive.ConnectionBus == "usb"`; bütün disk = `Partition` ve
  `Loop` arayüzü olmayan blok. `/media`, `/run/media`, `/mnt` dışında bağlı bölümü olan aygıt
  seçilemez. udisks sinyalleriyle (InterfacesAdded/Removed, PropertiesChanged) kendiliğinden yenilenir.
- **Neden pkexec:** udisks `Block.OpenDevice` (ham yazma / okuma) USB için de parola istiyor
  (`open-device` = auth_admin_keep); `Block.Format` ve bağlantı kesme USB'de parolasız
  (`modify-device` = yes, USB'nin `HintSystem`'i false). Bu yüzden: bağlantı kesme ve biçimlendirme
  arayüzde udisks ile, yalnız silme + doğrulama root motorda.
- Motor yazmadan önce yeniden denetler: `/dev/sd[a-z]+`, bölüm değil, sysfs yolunda `/usb`,
  udev `ID_BUS=usb`, seri numarası ve boyut arayüzün gösterdiğiyle aynı, kendisi ya da bölümleri
  bağlı / takas / holder (LVM, LUKS, RAID) değil; `O_EXCL | O_DIRECT` ile açar (O_DIRECT:
  doğrulama önbellekten değil aygıttan okusun). `--test` kipinde yalnızca root'a ait olmayan `.img`
  dosyası kabul edilir; gerçek kipte dosya hiç kabul edilmez.
- Son geçiş hep sıfır (doğrulama sıfır arar). Doğrulamada sıfır olmayan bayt varsa biçimlendirilmez.
- Biçimlendirme: `Block.Format("dos")` (2 TiB'tan büyükse `gpt`) + `PartitionTable.
  CreatePartitionAndFormat` (exFAT/NTFS 0x07, FAT32 0x0c, ext4 0x83; ext4'te `take-ownership`).
  Etiket sınırları: FAT32 11 (ASCII, büyük harf), exFAT 15, ext4 16, NTFS 32.

**Test edilmedi:** pkexec ile gerçek USB'de silme, udisks ile bağlantı kesme ve biçimlendirme
(loop aygıtı udisks'te "sistem" sayıldığı için parolasız denenemiyor), gerçek hız / süre.
