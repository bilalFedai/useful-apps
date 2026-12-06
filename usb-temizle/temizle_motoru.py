#!/usr/bin/env python3
"""USB Temizle — silme motoru. Arayüz bunu `pkexec /usr/bin/python3 -I temizle_motoru.py` ile root
olarak başlatır (aygıtın tamamına yazmak için). Tek iş yapar: verilen USB aygıtının her baytının
üzerine yazar (sıfır, istenirse önce rastgele veri) ve geri okuyarak her baytın sıfır olduğunu
doğrular. Biçimlendirmeyi arayüz udisks ile yapar (USB'de parola gerekmez).

Protokol: stdin'den tek satır JSON komut, stdout'a JSON satırları (olaylar).
  {"cmd": "wipe", "dev": "/dev/sdX", "size": <bayt>, "serial": "...", "passes": ["random", "zero"],
   "verify": true}
  {"cmd": "cancel"}   ya da stdin'in kapanması: işi durdurur.
Olaylar: ready · phase {name: write|verify, pass, passes, kind} · progress {done, total, speed} ·
  done {verified, nonzero, seconds} · error {message}

Güvenlik: aygıt yeniden denetlenir (arayüzün gösterdiği aygıt mı, USB mi, bölüm değil bütün disk
mi, bağlı / kullanımda mı); biri tutmazsa tek bayt yazılmaz. --test: hedef sıradan bir dosya
olabilir (yalnızca root'a ait olmayan .img dosyası; blok aygıtta USB denetimleri yine yapılır)."""
import errno
import json
import mmap
import os
import re
import stat
import sys
import threading
import time

CH = 4 << 20  # 4 MB'lık parçalar
TEST = "--test" in sys.argv[1:]
_out_lock = threading.Lock()


def emit(ev, **kw):
    kw["ev"] = ev
    with _out_lock:
        try:
            sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        except (OSError, ValueError):
            pass


class Refused(Exception):
    pass


def udev_props(major, minor):
    """udev veritabanındaki aygıt özellikleri (E:ANAHTAR=değer satırları)."""
    out = {}
    try:
        with open("/run/udev/data/b%d:%d" % (major, minor), encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("E:") and "=" in line:
                    k, v = line[2:].rstrip("\n").split("=", 1)
                    out[k] = v
    except OSError:
        pass
    return out


def mounted_sources():
    """Bağlı (mount) ve takas (swap) olarak kullanılan aygıtların gerçek yolları."""
    out = set()
    for path, col in (("/proc/self/mounts", 0), ("/proc/swaps", 0)):
        try:
            with open(path) as f:
                for i, line in enumerate(f):
                    parts = line.split()
                    if not parts or (path == "/proc/swaps" and i == 0):
                        continue
                    src = parts[col].replace("\\040", " ")
                    if src.startswith("/"):
                        out.add(os.path.realpath(src))
        except OSError:
            pass
    return out


def check_target(dev, size, serial):
    """Yazmadan önceki son denetim. Sorun varsa Refused; yoksa açılacak yol."""
    real = os.path.realpath(dev)
    try:
        st = os.stat(real)
    except OSError as e:
        raise Refused("Aygıt bulunamadı (%s): çıkarılmış olabilir." % e.strerror)
    if TEST and stat.S_ISREG(st.st_mode):
        if not real.endswith(".img") or st.st_uid == 0:
            raise Refused("Test kipinde yalnızca kullanıcının .img dosyaları silinebilir.")
        if st.st_size != size:
            raise Refused("Boyut beklenenden farklı.")
        return real
    if not stat.S_ISBLK(st.st_mode):
        raise Refused("Bu bir disk aygıtı değil.")
    name = os.path.basename(real)
    if not re.fullmatch(r"sd[a-z]+", name):
        raise Refused("Yalnızca USB diskler (/dev/sdX) silinebilir: %s" % real)
    sysdir = "/sys/class/block/" + name
    if os.path.exists(sysdir + "/partition"):
        raise Refused("Bir bölüm değil, diskin tamamı seçilmeli.")
    if "/usb" not in os.path.realpath(sysdir):
        raise Refused("Bu aygıt USB üzerinden bağlı değil; yalnızca USB aygıtlar silinebilir.")
    props = udev_props(os.major(st.st_rdev), os.minor(st.st_rdev))
    if props.get("ID_BUS", "usb") != "usb":
        raise Refused("Bu aygıt USB değil (ID_BUS=%s)." % props.get("ID_BUS"))
    if serial and props.get("ID_SERIAL_SHORT", serial) != serial:
        raise Refused("Takılı aygıt seçilen aygıt değil (seri numarası farklı). Listeyi yenileyip tekrar seçin.")
    try:
        with open(sysdir + "/size") as f:
            cur = int(f.read()) * 512
    except (OSError, ValueError):
        raise Refused("Aygıtın boyutu okunamadı.")
    if cur != size:
        raise Refused("Aygıtın boyutu seçilenden farklı (%d ≠ %d). Listeyi yenileyip tekrar seçin." % (cur, size))
    if cur == 0:
        raise Refused("Aygıtta ortam yok (kart takılı değil).")
    used = mounted_sources()
    parts = [name] + [p for p in os.listdir(sysdir) if p.startswith(name)]
    for p in parts:
        if "/dev/" + p in used:
            raise Refused("/dev/%s hâlâ bağlı (mount). Önce bağlantısını kesin." % p)
        try:
            if os.listdir("/sys/class/block/%s/holders" % p):
                raise Refused("/dev/%s başka bir aygıt (LVM / şifreli birim / RAID) tarafından kullanılıyor." % p)
        except FileNotFoundError:
            pass
    return real


def open_target(path):
    """O_EXCL: başka biri (bağlı dosya sistemi) kullanıyorsa açılmaz. O_DIRECT: yazılan / okunan veri
    önbellekte durmaz, doğrulama gerçekten aygıttan okur. Desteklenmiyorsa (tmpfs'teki test dosyası)
    önbellekli açılır, doğrulamadan önce önbellek boşaltılır."""
    base = os.O_RDWR | os.O_CLOEXEC | (os.O_EXCL if not os.path.isfile(path) else 0)
    try:
        return os.open(path, base | os.O_DIRECT), True
    except OSError as e:
        if e.errno == errno.EBUSY:
            raise Refused("Aygıt kullanımda (bağlı bir bölümü olabilir).")
        if e.errno != errno.EINVAL:
            raise
    return os.open(path, base), False


class Wiper:
    def __init__(self, req, cancel):
        self.req, self.cancel = req, cancel
        self.size = int(req["size"])
        self.passes = [p for p in req.get("passes") or ["zero"] if p in ("zero", "random")]
        if not self.passes or self.passes[-1] != "zero":
            self.passes.append("zero")  # son geçiş hep sıfır: doğrulama sıfırları arar
        self.buf = mmap.mmap(-1, CH)  # sayfa hizalı (O_DIRECT için)
        self.t0 = time.monotonic()

    def _progress(self, done, total, t_start, last):
        now = time.monotonic()
        if now - last[0] >= 0.5 or done == total:
            last[0] = now
            emit("progress", done=done, total=total, speed=done / max(now - t_start, 1e-3))

    def write_pass(self, fd, kind, direct):
        zero = kind == "zero"
        if zero:
            self.buf[:] = bytes(CH)
        off, t_start, last, since_sync = 0, time.monotonic(), [0.0], 0
        while off < self.size:
            if self.cancel.is_set():
                return False
            n = min(CH, self.size - off)
            if not zero:
                self.buf[:] = os.urandom(CH)
            mv = memoryview(self.buf)[:n]
            try:
                w = os.pwrite(fd, mv, off)
            except OSError as e:
                raise Refused("Yazma hatası, %d. MB'ta: %s (USB bozuk ya da çıkarılmış olabilir)."
                              % (off >> 20, e.strerror))
            finally:
                mv.release()
            if w <= 0:
                raise Refused("Aygıt %d. MB'tan sonrasına yazmıyor." % (off >> 20))
            off += w
            since_sync += w
            if not direct and since_sync >= 256 << 20:  # önbellekli yazmada ilerleme gerçek olsun
                os.fdatasync(fd)
                since_sync = 0
            self._progress(off, self.size, t_start, last)
        os.fsync(fd)
        return True

    def verify(self, fd, direct):
        if not direct:
            os.fsync(fd)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        zero = bytes(CH)
        off, t_start, last, nonzero, first_bad = 0, time.monotonic(), [0.0], 0, None
        while off < self.size:
            if self.cancel.is_set():
                return None
            n = min(CH, self.size - off)
            mv = memoryview(self.buf)[:n]
            try:
                r = os.preadv(fd, [mv], off)
                if r <= 0:
                    raise Refused("Aygıt %d. MB'tan sonrası okunamıyor." % (off >> 20))
                if mv[:r] != zero[:r]:
                    chunk = bytes(mv[:r])
                    nonzero += r - chunk.count(0)
                    if first_bad is None:
                        first_bad = off + next(i for i, b in enumerate(chunk) if b)
            except OSError as e:
                raise Refused("Okuma hatası, %d. MB'ta: %s." % (off >> 20, e.strerror))
            finally:
                mv.release()
            off += r
            self._progress(off, self.size, t_start, last)
        return nonzero, first_bad

    def run(self):
        path = check_target(self.req["dev"], self.size, self.req.get("serial"))
        fd, direct = open_target(path)
        try:
            real = os.lseek(fd, 0, os.SEEK_END)
            if real != self.size:
                raise Refused("Aygıtın boyutu seçilenden farklı.")
            for i, kind in enumerate(self.passes):
                emit("phase", name="write", kind=kind, n=i + 1, passes=len(self.passes))
                if not self.write_pass(fd, kind, direct):
                    return emit("done", cancelled=True, seconds=time.monotonic() - self.t0)
            res = None
            if self.req.get("verify", True):
                emit("phase", name="verify")
                res = self.verify(fd, direct)
                if res is None:
                    return emit("done", cancelled=True, seconds=time.monotonic() - self.t0)
            emit("done", cancelled=False, verified=res is not None, nonzero=res[0] if res else None,
                 first_bad=res[1] if res else None, seconds=time.monotonic() - self.t0)
        finally:
            os.close(fd)


def main():
    cancel = threading.Event()
    work = []

    def reader():
        for line in sys.stdin:
            try:
                req = json.loads(line)
            except ValueError:
                continue
            if req.get("cmd") == "cancel":
                cancel.set()
            elif req.get("cmd") == "wipe" and not work:
                work.append(req)
                started.set()
        cancel.set()  # stdin kapandı: arayüz gitti
        started.set()

    started = threading.Event()
    threading.Thread(target=reader, daemon=True).start()
    emit("ready", root=os.geteuid() == 0, test=TEST)
    started.wait()
    if not work or cancel.is_set():
        return
    try:
        Wiper(work[0], cancel).run()
    except Refused as e:
        emit("error", message=str(e))
    except (OSError, ValueError, KeyError) as e:
        emit("error", message="Beklenmeyen hata: %s" % e)


if __name__ == "__main__":
    main()
