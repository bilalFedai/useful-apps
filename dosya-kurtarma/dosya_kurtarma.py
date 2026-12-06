#!/usr/bin/env python3
"""Dosya Kurtarma — silinen dosyaları bulup seçerek kurtarma (GTK3 arayüzü).

Akış: konum seç → tara → sonuçları klasöre / türe göre gez, önizle → istediklerini işaretle →
nereye kaydedileceğini seç (USB bellek önerilir; taranan diske kaydetme engellenir).

Tarama ve kurtarma `kurtarma_motoru.py` içinde, ayrı bir süreçte yapılır; disk aygıtları için o
süreç pkexec ile root olarak başlatılır (şifre sorulur). Arayüz root olmaz.

Gizlilik: hiçbir şey ağa gönderilmez; tarama sonuçları kaydedilmez. Önizlemeler bellekteki
geçici klasöre ($XDG_RUNTIME_DIR, tmpfs) yazılır ve pencere kapanınca silinir.

`KurtarmaPaneli` bir Gtk.Box'tır: tek başına pencerede ya da başka bir uygulamanın sekmesinde
kullanılabilir.
"""

import collections
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time


def _sanitize_snap_env():
    """Snap ile kurulu VS Code vb. terminalinden başlatılınca sızan GTK/GIO yollarını temizle
    (yoksa /snap altındaki kitaplıklar yüklenip süreç çöküyor)."""
    keys = ("GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE", "GIO_MODULE_DIR",
            "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "GSETTINGS_SCHEMA_DIR", "LOCPATH")
    bad = [k for k in keys if "/snap/" in os.environ.get(k, "")]
    if not bad or os.environ.get("DOSYA_KURTARMA_SANITIZED"):
        return
    env = dict(os.environ)
    for k in bad:
        env.pop(k, None)
    for k in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        orig = env.pop(f"{k}_VSCODE_SNAP_ORIG", None)
        if orig is not None:
            env[k] = orig
    env["DOSYA_KURTARMA_SANITIZED"] = "1"
    os.execve(sys.executable, [sys.executable] + sys.argv, env)


if __name__ == "__main__":
    _sanitize_snap_env()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango, PangoCairo  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MOTOR = os.path.join(HERE, "kurtarma_motoru.py")
sys.path.insert(0, HERE)
import kurtarma_motoru as motor  # noqa: E402

APP_NAME = "Dosya Kurtarma"
APP_ID = "io.github.bilalfedai.DosyaKurtarma"
TMP_PREFIX = "dosya-kurtarma-"
PREVIEW_LIMIT = 512 * motor.MB  # önizleme klasörü en çok bu kadar yer tutar ($XDG_RUNTIME_DIR küçük bir tmpfs)


def clean_stale_tmp(base):
    """Kapanmış (ya da çökmüş) pencerelerden kalan önizleme klasörlerini siler."""
    try:
        names = os.listdir(base)
    except OSError:
        return
    for name in names:
        d = os.path.join(base, name)
        if not name.startswith(TMP_PREFIX) or os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            if os.stat(d).st_uid != os.getuid():
                continue
            with open(os.path.join(d, ".pid")) as fp:
                pid = int(fp.read().strip())
            os.kill(pid, 0)
            continue  # sahibi hâlâ açık
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        except (OSError, ValueError):
            # .pid yok (eski sürüm): bir saattir dokunulmadıysa artık kullanılmıyor
            try:
                if time.time() - os.stat(d).st_mtime < 3600:
                    continue
            except OSError:
                continue
        shutil.rmtree(d, ignore_errors=True)

STATUS_TEXT = {
    motor.ST_OK: "Sağlam görünüyor",
    motor.ST_PARTIAL: "Boyut tahmini",
    motor.ST_OVERWRITTEN: "Üzerine yazılmış olabilir",
    motor.ST_ZEROED: "İçerik silinmiş (TRIM)",
    motor.ST_COMPRESSED: "Sıkıştırılmış (NTFS)",
    motor.ST_ENCRYPTED: "Şifreli (EFS)",
    motor.ST_VERIFIED: "Doğrulandı: sağlam",
    motor.ST_CORRUPT: "Bozuk (doğrulandı)",
}
STATUS_COLOR = {
    motor.ST_OK: "#2e9e4f", motor.ST_PARTIAL: "#c77c02", motor.ST_OVERWRITTEN: "#d33c3c",
    motor.ST_ZEROED: "#d33c3c", motor.ST_COMPRESSED: "#c77c02", motor.ST_ENCRYPTED: "#c77c02",
    motor.ST_VERIFIED: "#1f7a3a", motor.ST_CORRUPT: "#d33c3c",
}
CAT_ICON = {
    "Video": "video-x-generic", "Fotoğraf": "image-x-generic", "Ses": "audio-x-generic",
    "Belge": "x-office-document", "Arşiv": "package-x-generic", "Diğer": "text-x-generic",
}
CAT_ORDER = ["Video", "Fotoğraf", "Ses", "Belge", "Arşiv", "Diğer"]
SCAN_EXT = ".dktarama"
REPAIR_EXTS = ("mp4", "mov", "m4v", "3gp")
AUTO_OPEN_MAX = 50000  # bundan büyük bitmiş tarama açılışta kendiliğinden yüklenmez
THUMB_W, THUMB_H = 168, 126
CONFIG_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                           "useful-apps", "dosya-kurtarma.json")
SESSION_DIRNAME = "Dosya Kurtarma taramaları"


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return {}


def save_config(cfg, source=None):
    """Ayarları yaz; ayar klasörü taranan diskteyse yazma (taranan diske hiçbir şey yazılmaz)."""
    d = os.path.dirname(CONFIG_PATH)
    try:
        os.makedirs(d, exist_ok=True)
        if source and motor.dest_conflict(source, d):
            return False
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(cfg, fp, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG_PATH)
        return True
    except OSError:
        return False


def session_dirs(cfg):
    """Oturum kayıtlarının aranacağı / yazılacağı yerler: ayardaki, takılı USB bellekler, ev klasörü."""
    out = []
    for d in [cfg.get("save_dir")] + [m for _, m in removable_mounts()] + [os.path.expanduser("~")]:
        if d and d not in out and os.path.isdir(d):
            out.append(d)
    return out


def find_last_session(cfg):
    """Son oturum kaydı: ayardaki ya da kayıt klasörlerindeki en yeni .dktarama → (yol, başlık) / None."""
    paths = []
    last = cfg.get("last_session")
    if last and os.path.isfile(last):
        paths.append(last)
    for d in session_dirs(cfg):
        sd = os.path.join(d, SESSION_DIRNAME)
        try:
            paths += [os.path.join(sd, n) for n in os.listdir(sd) if n.endswith(SCAN_EXT)]
        except OSError:
            pass
    best = None
    for p in set(paths):
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if best is None or mt > best[0]:
            best = (mt, p)
    if not best:
        return None
    try:
        return best[1], motor.read_scan_header(best[1])
    except (OSError, ValueError, EOFError):
        return None


def resolve_scan_source(h):
    """Kaydın ait olduğu disk: by-id ile (sdb → sdc değişse de). Bulunamazsa None."""
    src = h.get("source")
    for n in h.get("by_id") or []:
        q = os.path.join("/dev/disk/by-id", n)
        if os.path.exists(q):
            return os.path.realpath(q)
    if src == "trash" or (src and os.path.exists(src)):
        return src
    return None


def session_state(h):
    """Kaydın durumu: 'tamam', 'durduruldu' (kullanıcı durdurdu) ya da 'yarida' (pencere kapandı)."""
    p = h.get("progress") or {"complete": True}
    if p.get("complete", True):
        return "tamam"
    return "durduruldu" if p.get("stopped_by_user") else "yarida"


def session_subtitle(path, h):
    p = h.get("progress") or {}
    st = session_state(h)
    if st == "tamam":
        what = "tamamlandı"
    else:
        pct = (" · derin tarama %%%d" % (100 * p["deep_done"] / p["deep_total"])) if p.get("deep_total") else ""
        what = ("durduruldu" if st == "durduruldu" else "yarıda kaldı") + pct
    return "%d dosya · %s · %s · %s" % (h.get("count", 0), what, fmt_date(h.get("saved")), path)
THUMB_CACHE = 1500  # bellekte tutulan küçük resim sayısı
PANE_W, PANE_H = 280, 210  # sağ paneldeki büyük resim
IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "ico"}
VIDEO_EXTS = {"mp4", "m4v", "mov", "3gp", "3g2", "mkv", "webm", "avi", "wmv", "flv", "mpg", "mpeg", "ogv",
              "vob", "mts", "m2ts"}
GAL_CATS = ("Fotoğraf", "Video")  # galeride gösterilenler
VIDEO_CACHE = 400  # karelerini (JPEG baytları) bellekte tuttuğumuz video sayısı
FS_NAMED = ("vfat", "exfat", "ntfs", "ntfs3")
CSS = b"""
.dk-title { font-size: 15pt; font-weight: bold; }
.dk-dim { opacity: 0.7; }
.dk-section { font-weight: bold; opacity: 0.8; margin-top: 8px; }
.dk-source-row { padding: 6px 4px; }
.dk-warn { color: #c77c02; }
.dk-error { color: #d33c3c; }
"""


def pixbuf_from_bytes(data, w, h):
    stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
    return GdkPixbuf.Pixbuf.new_from_stream_at_scale(stream, w, h, True, None)


def orient_pixbuf(pb, o):
    """EXIF yönü (1-8) uygulanmış pixbuf (gdk-pixbuf'ın apply_embedded_orientation'ıyla aynı)."""
    R = GdkPixbuf.PixbufRotation
    if o == 2:
        return pb.flip(True)
    if o == 3:
        return pb.rotate_simple(R.UPSIDEDOWN)
    if o == 4:
        return pb.flip(False)
    if o == 5:
        return pb.rotate_simple(R.COUNTERCLOCKWISE).flip(True)
    if o == 6:
        return pb.rotate_simple(R.CLOCKWISE)
    if o == 7:
        return pb.rotate_simple(R.CLOCKWISE).flip(True)
    if o == 8:
        return pb.rotate_simple(R.COUNTERCLOCKWISE)
    return pb


def exif_thumb_pixbuf(path, orient, aspect):
    """Gömülü küçük resim: kameralar 16:9 fotoğrafın küçüğünü 160×120'ye siyah bantla sığdırır;
    ana resmin oranına göre bantları kes, sonra yönü uygula, kutucuğa sığdır."""
    pb = GdkPixbuf.Pixbuf.new_from_file(path)
    w, h = pb.get_width(), pb.get_height()
    if aspect and w > 0 and h > 0 and abs(aspect - w / h) / (w / h) > 0.04:
        if aspect > w / h:
            nh = max(1, round(w / aspect))
            pb = pb.new_subpixbuf(0, (h - nh) // 2, w, nh)
        else:
            nw = max(1, round(h * aspect))
            pb = pb.new_subpixbuf((w - nw) // 2, 0, nw, h)
    pb = orient_pixbuf(pb, orient)
    w, h = pb.get_width(), pb.get_height()
    k = min(THUMB_W / w, THUMB_H / h)
    if k < 1:
        pb = pb.scale_simple(max(1, round(w * k)), max(1, round(h * k)), GdkPixbuf.InterpType.BILINEAR)
    return pb


def fmt_clock(sec):
    sec = int(sec or 0)
    return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60) if sec >= 3600 else "%d:%02d" % (sec // 60, sec % 60)


def fmt_size(n):
    return motor.fmt_size(n).replace(".", ",")


def fmt_date(t):
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(t)) if t else ""


def fmt_dur(s):
    s = int(s)
    if s < 60:
        return "%d sn" % s
    if s < 3600:
        return "%d dk %d sn" % (s // 60, s % 60)
    return "%d sa %d dk" % (s // 3600, s % 3600 // 60)


def truthy(v):
    return v in (True, 1, "1", "true")


def run_out(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# ───────────────────────────── kaynaklar ─────────────────────────────


class SourceItem:
    """Taranabilecek bir konum: disk, bölüm, çöp kutusu, klasör ya da disk görüntüsü."""

    def __init__(self, kind, title, subtitle="", path=None, icon="drive-harddisk", indent=0,
                 fstype="", removable=False):
        self.kind, self.title, self.subtitle, self.path = kind, title, subtitle, path
        self.icon, self.indent, self.fstype, self.removable = icon, indent, fstype, removable
        self.folder = None      # klasör modunda: seçilen klasör
        self.folder_rel = None  # klasörün dosya sistemi içindeki yolu
        self.mount = None


def fs_hint(fstype):
    if fstype in FS_NAMED:
        return "silinen dosyalar adı ve klasörüyle bulunabilir"
    if fstype in ("ext2", "ext3", "ext4"):
        return "adlar bulunamaz; derin taramayla türüne göre bulunur"
    if fstype == "crypto_LUKS":
        return "şifreli: kilidi açılmış aygıtı seçin"
    if fstype == "swap":
        return "takas alanı"
    if fstype:
        return "adlar bulunamaz; tüm alan taranır"
    return "dosya sistemi yok ya da tanınmıyor: derin tarama"


def list_block_devices():
    out = run_out(["lsblk", "-J", "-b", "-o",
                   "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MOUNTPOINTS,MODEL,VENDOR,TRAN,RM,HOTPLUG,ROTA,DISC-GRAN"])
    try:
        return json.loads(out).get("blockdevices", [])
    except ValueError:
        return []


def mountpoints(d):
    return [m for m in (d.get("mountpoints") or []) if m]


def device_items():
    items = []

    def walk(d, depth, disk):
        typ = d.get("type")
        size = int(d.get("size") or 0)
        if typ in ("loop", "rom", "zram") or size == 0:
            return
        fstype = d.get("fstype") or ""
        label = d.get("label") or ""
        mps = mountpoints(d)
        removable = truthy(disk.get("rm")) or truthy(disk.get("hotplug")) or disk.get("tran") == "usb"
        if typ == "disk":
            model = " ".join(x for x in ((d.get("vendor") or "").strip(), (d.get("model") or "").strip()) if x)
            kind = "USB / çıkarılabilir" if removable else ("SSD" if not truthy(d.get("rota")) else "HDD")
            title = model or d["name"]
            sub = "%s · %s · %s · tüm disk (bölümler ve bölümlenmemiş alan)" % (d["path"], fmt_size(size), kind)
            icon = "drive-removable-media" if removable else "drive-harddisk"
        else:
            title = label or (mps[0] if mps else "") or d["name"]
            parts = [d["path"], fmt_size(size), fstype or "biçimsiz"]
            if mps:
                parts.append(", ".join(mps))
            parts.append(fs_hint(fstype))
            if not removable and not truthy(disk.get("rota")) and int(disk.get("disc-gran") or 0) > 0 \
                    and fstype not in ("swap", "crypto_LUKS", ""):
                parts.append("SSD: silinen veriler TRIM ile kısa sürede kalıcı silinir")
            sub = " · ".join(parts)
            icon = "drive-removable-media" if removable else "drive-harddisk"
        it = SourceItem("device", title, sub, d["path"], icon, depth, fstype, removable)
        it.mount = mps[0] if mps else None
        if fstype != "swap":
            items.append(it)
        for c in d.get("children") or []:
            walk(c, depth + 1, disk)

    for d in list_block_devices():
        walk(d, 0, d)
    return items


def removable_mounts(exclude_source=None):
    """Kurtarılan dosyalar için önerilecek USB / çıkarılabilir diskler: [(etiket, bağlama noktası)]."""
    out = []

    def walk(d, disk):
        rm = truthy(disk.get("rm")) or truthy(disk.get("hotplug")) or disk.get("tran") == "usb"
        for m in mountpoints(d):
            if rm and m.startswith(("/media/", "/run/media/", "/mnt/")) and os.access(m, os.W_OK):
                out.append((d.get("label") or os.path.basename(m), m))
        for c in d.get("children") or []:
            walk(c, disk)

    for d in list_block_devices():
        walk(d, d)
    return out


def folder_source(folder):
    """Seçilen klasörün bulunduğu bölüm: (aygıt, bağlama noktası, fs türü) ya da None."""
    out = run_out(["findmnt", "-J", "-n", "-o", "SOURCE,TARGET,FSTYPE", "--target", folder])
    try:
        fs = json.loads(out)["filesystems"][0]
    except (ValueError, KeyError, IndexError):
        return None
    src = fs.get("source", "").split("[")[0]
    if not src.startswith("/dev/"):
        return None
    return src, fs.get("target"), fs.get("fstype")


# ───────────────────────────── motor ─────────────────────────────


class Engine:
    """kurtarma_motoru.py süreci. Olaylar kuyruğa düşer, arayüz zamanlayıcıyla boşaltır."""

    def __init__(self, as_root):
        self.as_root = as_root
        if as_root:
            cmd = ["pkexec", "/usr/bin/python3", "-I", MOTOR]
        else:
            cmd = [sys.executable, "-I", MOTOR]
        self.events = queue.Queue()
        self.err_tail = []
        self.ready = False
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                self.events.put(json.loads(line))
            except ValueError:
                pass
        self.events.put({"ev": "exit", "code": self.proc.wait()})

    def _read_err(self):
        for line in self.proc.stderr:
            self.err_tail = (self.err_tail + [line.rstrip()])[-30:]

    def send(self, **kw):
        try:
            self.proc.stdin.write(json.dumps(kw, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        # root süreç sinyalle durdurulamaz: stdin kapanınca kendisi çıkar
        try:
            self.send(cmd="quit")
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass


# ───────────────────────────── kaydetme yeri ─────────────────────────────


CAT_HELP = {"Fotoğraf": "jpg, png, heic, webp, raw…", "Video": "mp4, mov, avi, mkv…", "Ses": "mp3, wav, flac, m4a…",
            "Belge": "pdf, docx, xlsx, pptx, txt…", "Arşiv": "zip, rar, 7z, tar…", "Diğer": "veritabanı, psd ve ötekiler"}
SMALL_PX = (128, 256, 512, 1024)
SMALL_BYTES = 16 * 1024  # ölçüsü bilinmeyen (eski kayıttaki) görsel bundan küçükse "küçük" sayılır


class ScanOptionsDialog(Gtk.Dialog):
    """Taramadan önce: nerede, hangi türler, simgeler / küçük görseller atlansın mı, hızlı / derin."""

    def __init__(self, parent, it, cfg):
        super().__init__(title="Neleri arayalım?", transient_for=parent, modal=True)
        self.set_default_size(560, -1)
        self.it = it
        self.add_button("Vazgeç", Gtk.ResponseType.CANCEL)
        self.ok = self.add_button("Taramayı başlat", Gtk.ResponseType.OK)
        self.ok.get_style_context().add_class("suggested-action")
        self.set_default_response(Gtk.ResponseType.OK)
        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(14)

        def section(text):
            lab = Gtk.Label(xalign=0)
            lab.set_markup("<b>%s</b>" % text)
            lab.set_margin_top(6)
            box.pack_start(lab, False, False, 0)

        def note(text):
            lab = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=70)
            lab.get_style_context().add_class("dk-dim")
            box.pack_start(lab, False, False, 0)
            return lab

        where = Gtk.Label(xalign=0, wrap=True, max_width_chars=70)
        esc = GLib.markup_escape_text
        if it.kind == "folder":
            where.set_markup("<b>Yalnızca bu klasör:</b> %s\n<small>Bölüm: %s (%s)</small>" % (
                esc(it.folder), esc(it.path), esc(it.fstype or "")))
        elif it.kind == "trash":
            where.set_markup("<b>Çöp kutusu</b>")
        else:
            where.set_markup("<b>%s:</b> %s" % ("Disk görüntüsü" if it.kind == "image" else "Disk / bölüm",
                                                esc(it.title if it.kind != "image" else it.path)))
        box.pack_start(where, False, False, 0)

        section("Dosya türleri")
        want = set(cfg.get("scan_types") or motor.CATEGORIES.keys() | {"Diğer"})
        grid = Gtk.Grid(column_spacing=18, row_spacing=4)
        self.types = {}
        for i, cat in enumerate(["Fotoğraf", "Video"] + [c for c in CAT_ORDER if c not in ("Fotoğraf", "Video")]):
            b = Gtk.CheckButton()
            lab = Gtk.Label(xalign=0)
            lab.set_markup("%s  <span alpha='60%%'>%s</span>" % (cat, esc(CAT_HELP.get(cat, ""))))
            b.add(lab)
            b.set_active(cat in want)
            b.connect("toggled", self._update)
            self.types[cat] = b
            grid.attach(b, i % 2, i // 2, 1, 1)
        box.pack_start(grid, False, False, 0)
        quick_sel = Gtk.Box(spacing=6)
        for text, cats in (("Tümü", CAT_ORDER), ("Yalnız fotoğraf ve video", ("Fotoğraf", "Video")),
                           ("Hiçbiri", ())):
            b = Gtk.Button(label=text)
            b.get_style_context().add_class("flat")
            b.connect("clicked", lambda _b, c=cats: [t.set_active(k in c) for k, t in self.types.items()])
            quick_sel.pack_start(b, False, False, 0)
        box.pack_start(quick_sel, False, False, 0)

        section("Simgeler ve küçük görseller")
        row = Gtk.Box(spacing=6)
        self.chk_small = Gtk.CheckButton(label="Atla:")
        px = cfg.get("min_image_px", 256)
        self.chk_small.set_active(bool(px))
        self.cmb_small = Gtk.ComboBoxText()
        for v in SMALL_PX:
            self.cmb_small.append(str(v), "en uzun kenarı %d pikselden küçük olanlar" % v)
        self.cmb_small.set_active_id(str(px if px in SMALL_PX else 256))
        row.pack_start(self.chk_small, False, False, 0)
        row.pack_start(self.cmb_small, False, False, 0)
        self.chk_small.connect("toggled", self._update)
        box.pack_start(row, False, False, 0)
        note("Program simgeleri, web sayfası küçük resimleri, emojiler… Listelenmezler. Ölçüsü "
             "okunamayan görseller (HEIC, RAW, TIFF) her zaman listelenir.")

        self.chk_quick = Gtk.CheckButton(label="Hızlı tarama: silinen dosyalar adı ve klasörüyle (kısa sürer)")
        self.chk_deep = Gtk.CheckButton(label="Derin tarama: boş alandaki dosya imzaları, adsız (uzun sürer)")
        if it.kind != "trash":
            section("Tarama")
            box.pack_start(self.chk_quick, False, False, 0)
            box.pack_start(self.chk_deep, False, False, 0)
            self.chk_quick.set_active(cfg.get("scan_quick", True))
            if it.kind == "folder":
                self.chk_deep.set_active(False)
                note("Derin tarama klasörle sınırlanamaz: bulduğu dosyaların adı ve klasörü bilinmez, "
                     "bölümün bütün boş alanını okur. Klasördeki dosya hızlı taramada çıkmazsa açın.")
            else:
                self.chk_deep.set_active(cfg.get("scan_deep", True))
                note("Derin tarama diskin bütün boş alanını okur; tür seçimi süreyi pek kısaltmaz, "
                     "listeyi kısaltır.")
            self.chk_quick.connect("toggled", self._update)
            self.chk_deep.connect("toggled", self._update)
        self.warn = Gtk.Label(xalign=0, wrap=True)
        self.warn.get_style_context().add_class("dk-warn")
        box.pack_start(self.warn, False, False, 0)
        self._update()
        self.show_all()

    def _update(self, *_):
        any_type = any(b.get_active() for b in self.types.values())
        self.chk_small.set_sensitive(self.types["Fotoğraf"].get_active())
        self.cmb_small.set_sensitive(self.types["Fotoğraf"].get_active() and self.chk_small.get_active())
        kind_ok = self.it.kind == "trash" or self.chk_quick.get_active() or self.chk_deep.get_active()
        self.ok.set_sensitive(any_type and kind_ok)
        self.warn.set_text("" if any_type and kind_ok else
                           "En az bir dosya türü seçin." if not any_type else
                           "Hızlı ya da derin taramadan en az birini seçin.")

    def result(self):
        types = [c for c, b in self.types.items() if b.get_active()]
        px = int(self.cmb_small.get_active_id() or 256) if self.chk_small.get_active() else 0
        return dict(types=None if len(types) == len(self.types) else types,
                    min_image_px=px if "Fotoğraf" in types else 0,
                    quick=self.it.kind == "trash" or self.chk_quick.get_active(),
                    deep=self.it.kind != "trash" and self.chk_deep.get_active())


class DestDialog(Gtk.Dialog):
    """Kurtarılan dosyalar nereye kaydedilsin? USB bellekler başta önerilir."""

    def __init__(self, parent, total, count, source):
        super().__init__(title="Nereye kaydedilsin?", transient_for=parent, modal=True)
        self.set_default_size(560, -1)
        self.total, self.source = total, source
        self.add_button("Vazgeç", Gtk.ResponseType.CANCEL)
        self.ok = self.add_button("Kurtar", Gtk.ResponseType.OK)
        self.ok.get_style_context().add_class("suggested-action")
        box = self.get_content_area()
        box.set_spacing(8)
        box.set_border_width(14)
        head = Gtk.Label(xalign=0, wrap=True)
        head.set_markup("<b>%d dosya</b> (%s) kurtarılacak. Kaydedilecek yeri seçin:" % (count, fmt_size(total)))
        box.add(head)
        note = Gtk.Label(xalign=0, wrap=True,
                         label="Taranan diske kaydetmeyin: yazılan her dosya, henüz kurtarılmamış silinmiş "
                               "dosyaların üzerine yazılabilir. En güvenlisi bir USB bellek ya da başka bir disk.")
        note.get_style_context().add_class("dk-dim")
        box.add(note)
        self.choices = []
        group = None
        for label, mnt in removable_mounts():
            group = self._add_choice(box, group, "USB / çıkarılabilir: %s" % label, mnt)
        home = os.path.expanduser("~")
        group = self._add_choice(box, group, "Ev klasörü", home)
        other = Gtk.RadioButton.new_with_label_from_widget(group, "Başka bir klasör:")
        self.other_btn = Gtk.FileChooserButton(title="Klasör seçin", action=Gtk.FileChooserAction.SELECT_FOLDER)
        self.other_btn.set_current_folder(home)
        row = Gtk.Box(spacing=8)
        row.pack_start(other, False, False, 0)
        row.pack_start(self.other_btn, True, True, 0)
        box.add(row)
        self.choices.append((other, None))
        other.connect("toggled", self._update)
        self.other_btn.connect("file-set", lambda *_: (other.set_active(True), self._update()))
        self.keep = Gtk.CheckButton(label="Klasör yapısını koru (bulunan klasörleri yeniden oluştur)")
        self.keep.set_active(True)
        box.add(self.keep)
        self.sub = Gtk.Label(xalign=0, wrap=True, selectable=True)
        box.add(self.sub)
        self.warn = Gtk.Label(xalign=0, wrap=True)
        box.add(self.warn)
        self.show_all()
        self._update()

    def _add_choice(self, box, group, text, path):
        try:
            st = os.statvfs(path)
            free = st.f_bavail * st.f_frsize
            text += "  —  %s  (boş: %s)" % (path, fmt_size(free))
        except OSError:
            pass
        rb = Gtk.RadioButton.new_with_label_from_widget(group, text)
        rb.connect("toggled", self._update)
        box.add(rb)
        self.choices.append((rb, path))
        return rb

    def base_folder(self):
        for rb, path in self.choices:
            if rb.get_active():
                return path or self.other_btn.get_filename()
        return None

    def target(self):
        base = self.base_folder()
        if not base:
            return None
        # her kurtarma kendi klasörüne: aynı dakikada ikinci kurtarma "(2)" alır
        name = os.path.join(base, "Kurtarılan dosyalar %s" % time.strftime("%Y-%m-%d %H.%M"))
        path, i = name, 2
        while os.path.lexists(path):
            path, i = "%s (%d)" % (name, i), i + 1
        return path

    def _update(self, *_):
        base = self.base_folder()
        problem = None
        if not base or not os.path.isdir(base):
            problem = "Bir klasör seçin."
        else:
            problem = motor.dest_conflict(self.source, base)
            if not problem:
                try:
                    st = os.statvfs(base)
                    if st.f_bavail * st.f_frsize < self.total + 16 * motor.MB:
                        problem = "Bu konumda yeterli boş alan yok (%s gerekli)." % fmt_size(self.total)
                except OSError:
                    problem = "Bu konum okunamadı."
                if not problem and not os.access(base, os.W_OK):
                    problem = "Bu klasöre yazma izniniz yok."
        self.ok.set_sensitive(problem is None)
        if problem:
            self.warn.set_markup('<span foreground="#d33c3c">%s</span>' % GLib.markup_escape_text(problem))
            self.sub.set_text("")
        else:
            self.warn.set_text("")
            self.sub.set_markup('<span alpha="70%%">Dosyalar şu klasöre yazılacak:</span>\n%s'
                                % GLib.markup_escape_text(self.target()))


# ───────────────────────────── ana panel ─────────────────────────────

# Sonuç listesi sütunları
C_ID, C_CHECK, C_NAME, C_SIZE, C_SIZE_T, C_TYPE, C_MTIME, C_DATE, C_LOC, C_STATUS_T, C_STATUS, \
    C_CAT, C_EXT, C_FKEY, C_ICON, C_ORIGIN = range(16)
# Boyut ve tarih double: insert_with_valuesv Python int'i 32 bit gint sanıyor (2 GB'tan büyük
# dosyada OverflowError, 05.12.2026 gerçek taramada). double 2^53'e kadar tam sayıyı kesin tutar.
ROW_TYPES = (int, bool, str, float, str, str, float, str,
             str, str, str, str, str, str, str, str)
ALL_COLS = list(range(16))
TEXT_SORT = (C_NAME, C_TYPE, C_LOC, C_STATUS_T)
# Kenar çubuğu sütunları
S_LABEL, S_KEY, S_COUNT, S_ICON, S_WEIGHT = range(5)


class GalleryGrid(Gtk.Box):
    """Sonsuz kaydırmalı küçük resim ızgarası. Yalnızca ekranda görünen kutucuklar çizilir
    (GtkFlowBox binlerce öğede hem bellek hem yerleşim yüzünden çöküyordu), böylece 80 bin
    fotoğrafta da akıcı. Öğeler: ("up", anahtar, etiket) · ("dir", anahtar, etiket, sayı, örnek id)
    · ("file", id)."""
    PAD = 6
    LABEL_H = 38
    CHECK = 20

    def __init__(self, panel):
        super().__init__()
        self.p = panel
        self.items = []
        self.cols = 1
        self.cell_w = THUMB_W + 2 * self.PAD + 8
        self.cell_h = self.PAD + THUMB_H + 4 + self.LABEL_H + self.PAD
        self.x0 = 0
        self._icons = {}
        self._thumb_timer = 0
        self._last_req = None
        self._nav_t = 0
        self.hover = None  # (öğe sırası, kare sırası): videonun üzerinde gezinirken
        self._hover_pb = collections.OrderedDict()
        self.adj = Gtk.Adjustment(value=0, lower=0, upper=0, step_increment=60, page_increment=400, page_size=0)
        self.area = Gtk.DrawingArea(can_focus=True, has_tooltip=True, hexpand=True, vexpand=True)
        self.area.get_style_context().add_class("view")
        self.area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.SCROLL_MASK
                             | Gdk.EventMask.SMOOTH_SCROLL_MASK | Gdk.EventMask.KEY_PRESS_MASK
                             | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.area.connect("motion-notify-event", self._motion)
        self.area.connect("leave-notify-event", lambda *_: self._set_hover(None))
        self.area.connect("draw", self._draw)
        self.area.connect("size-allocate", self._allocated)
        self.area.connect("scroll-event", self._scroll)
        self.area.connect("button-press-event", self._press)
        self.area.connect("query-tooltip", self._tooltip)
        self.area.connect("key-press-event", self._key)
        bar = Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL, adjustment=self.adj)
        self.pack_start(self.area, True, True, 0)
        self.pack_start(bar, False, False, 0)
        self.adj.connect("value-changed", lambda *_: (self.area.queue_draw(), self._want_thumbs()))

    # ── yerleşim ──
    def set_items(self, items, keep_scroll=False):
        self.items = items
        self.hover = None
        self._layout(keep_scroll)
        self.area.queue_draw()
        self._want_thumbs()

    def _layout(self, keep_scroll):
        w = self.area.get_allocated_width()
        h = self.area.get_allocated_height()
        first = int(self.adj.get_value() // self.cell_h) * self.cols if keep_scroll else 0
        self.cols = max(1, (w - self.PAD) // self.cell_w)
        self.x0 = max(0, (w - self.cols * self.cell_w) // 2)
        rows = (len(self.items) + self.cols - 1) // self.cols
        total = rows * self.cell_h + 2 * self.PAD
        value = (first // self.cols) * self.cell_h
        self.adj.configure(min(value, max(0, total - h)), 0, max(total, h), max(40, self.cell_h // 3),
                           max(1, h - self.cell_h // 2), max(1, h))

    def _allocated(self, *_):
        self._layout(True)
        self._want_thumbs()

    def visible_range(self, extra=0):
        """Ekranda görünen öğelerin [baş, son) aralığı; extra: üstüne/altına eklenecek ekran sayısı."""
        v, h = self.adj.get_value(), self.adj.get_page_size()
        r0 = max(0, int((v - extra * h - self.PAD) // self.cell_h))
        r1 = int((v + (1 + extra) * h) // self.cell_h) + 1
        return r0 * self.cols, min(len(self.items), r1 * self.cols)

    def cell_rect(self, idx):
        r, c = divmod(idx, self.cols)
        return self.x0 + c * self.cell_w, self.PAD + r * self.cell_h - self.adj.get_value()

    def hit(self, x, y):
        """(öğe sırası, kutucuğa mı tıklandı) ya da (None, False)."""
        c = int((x - self.x0) // self.cell_w)
        r = int((y + self.adj.get_value() - self.PAD) // self.cell_h)
        if not 0 <= c < self.cols or r < 0:
            return None, False
        idx = r * self.cols + c
        if idx >= len(self.items):
            return None, False
        cx, cy = self.cell_rect(idx)
        tx, ty = cx + (self.cell_w - THUMB_W) / 2, cy + self.PAD
        in_check = tx <= x <= tx + self.CHECK + 10 and ty <= y <= ty + self.CHECK + 10
        return idx, in_check

    def scroll_to(self, idx):
        if not 0 <= idx < len(self.items):
            return
        y = (idx // self.cols) * self.cell_h
        v, h = self.adj.get_value(), self.adj.get_page_size()
        if y < v:
            self.adj.set_value(y)
        elif y + self.cell_h > v + h:
            self.adj.set_value(y + self.cell_h - h + 2 * self.PAD)

    # ── küçük resimler ──
    def _want_thumbs(self):
        if not self._thumb_timer:
            self._thumb_timer = GLib.timeout_add(120, self._send_thumbs)

    def _send_thumbs(self):
        self._thumb_timer = 0
        if not self.get_mapped():
            return False
        a, b = self.visible_range()
        pa, pb = self.visible_range(extra=1)
        want = []
        for idx in list(range(a, b)) + list(range(b, pb)) + list(range(pa, a)):  # önce görünenler
            it = self.items[idx]
            fid = it[1] if it[0] == "file" else it[4] if it[0] == "dir" else None
            if fid is not None and self.p.thumb_wanted(fid) and fid not in want:
                want.append(fid)
        if want != self._last_req:
            self._last_req = want
            self.p._request_thumbs(want)
        return False

    # ── çizim ──
    def _icon(self, name, size):
        k = (name, size)
        if k not in self._icons:
            try:
                self._icons[k] = Gtk.IconTheme.get_default().load_icon(name, size, Gtk.IconLookupFlags.FORCE_SIZE)
            except GLib.Error:
                self._icons[k] = None
        return self._icons[k]

    def _paint_pb(self, cr, pb, x, y, alpha=1.0):
        Gdk.cairo_set_source_pixbuf(cr, pb, x, y)
        if alpha < 1:
            cr.paint_with_alpha(alpha)
        else:
            cr.rectangle(x, y, pb.get_width(), pb.get_height())
            cr.fill()

    @staticmethod
    def _rrect(cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -1.5708, 0)
        cr.arc(x + w - r, y + h - r, r, 0, 1.5708)
        cr.arc(x + r, y + h - r, r, 1.5708, 3.1416)
        cr.arc(x + r, y + r, r, 3.1416, 4.7124)
        cr.close_path()

    def _draw(self, w, cr):
        W, H = w.get_allocated_width(), w.get_allocated_height()
        sc = w.get_style_context()
        Gtk.render_background(sc, cr, 0, 0, W, H)
        fg = sc.get_color(Gtk.StateFlags.NORMAL)
        ok, sel = sc.lookup_color("theme_selected_bg_color")
        if not ok:
            sel = Gdk.RGBA(0.21, 0.52, 0.89, 1)
        a, b = self.visible_range()
        cache, rows = self.p.thumb_cache, self.p.rows
        for idx in range(a, b):
            it = self.items[idx]
            x, y = self.cell_rect(idx)
            tx, ty = x + (self.cell_w - THUMB_W) / 2, y + self.PAD
            kind = it[0]
            fid = it[1] if kind == "file" else it[4] if kind == "dir" else None
            if kind == "file" and fid == self.p.current_id:
                cr.set_source_rgba(sel.red, sel.green, sel.blue, 0.35)
                self._rrect(cr, x + 2, y + 1, self.cell_w - 4, self.cell_h - 2, 8)
                cr.fill()
            pb = cache.get(fid) if fid is not None else None
            if pb is not None:
                cache.move_to_end(fid)
            if kind == "dir":
                # arkada iki kart: "içinde fotoğraflar var"
                for d, al in ((8, 0.10), (4, 0.18)):
                    cr.set_source_rgba(fg.red, fg.green, fg.blue, al)
                    self._rrect(cr, tx + d, ty + 2 - d / 2, THUMB_W - 2 * d, THUMB_H - 6, 6)
                    cr.fill()
                if pb is not None:
                    self._paint_pb(cr, pb, tx + (THUMB_W - pb.get_width()) / 2, ty + 4 + (THUMB_H - 4 - pb.get_height()) / 2)
                else:
                    cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.08)
                    self._rrect(cr, tx, ty + 4, THUMB_W, THUMB_H - 4, 6)
                    cr.fill()
                ic = self._icon("folder", 40)
                if ic is not None:
                    self._paint_pb(cr, ic, tx + 4, ty + THUMB_H - 44)
            elif kind == "up":
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.06)
                self._rrect(cr, tx, ty, THUMB_W, THUMB_H, 8)
                cr.fill()
                ic = self._icon("go-up", 64)
                if ic is not None:
                    self._paint_pb(cr, ic, tx + (THUMB_W - 64) / 2, ty + (THUMB_H - 64) / 2, 0.8)
            else:
                vf = self.p.video_frames.get(fid)
                if vf is not None and self.hover and self.hover[0] == idx:
                    hp = self._hover_frame(fid, self.hover[1])
                    pb = hp or pb
                if pb is not None:
                    self._paint_pb(cr, pb, tx + (THUMB_W - pb.get_width()) / 2, ty + (THUMB_H - pb.get_height()) / 2)
                else:
                    is_video = rows[fid][C_CAT] == "Video"
                    ic = self._icon("image-missing" if fid in self.p.thumb_failed
                                    else "video-x-generic" if is_video else "image-x-generic", 48)
                    if ic is not None:
                        self._paint_pb(cr, ic, tx + (THUMB_W - 48) / 2, ty + (THUMB_H - 48) / 2, 0.55)
                if rows[fid][C_CAT] == "Video":
                    self._video_badge(cr, w, fid, idx, tx, ty, vf, sel)
                # işaret kutusu
                checked = rows[fid][C_CHECK]
                cx, cy, s = tx + 5, ty + 5, self.CHECK
                self._rrect(cr, cx, cy, s, s, 4)
                if checked:
                    cr.set_source_rgba(sel.red, sel.green, sel.blue, 1)
                    cr.fill()
                    cr.set_source_rgb(1, 1, 1)
                    cr.set_line_width(2.4)
                    cr.move_to(cx + 4.5, cy + s / 2)
                    cr.line_to(cx + s / 2 - 1, cy + s - 5)
                    cr.line_to(cx + s - 4, cy + 5)
                    cr.stroke()
                else:
                    cr.set_source_rgba(1, 1, 1, 0.85)
                    cr.fill_preserve()
                    cr.set_source_rgba(0, 0, 0, 0.45)
                    cr.set_line_width(1.2)
                    cr.stroke()
            # etiket: ad + ikinci satır
            if kind == "file":
                r = rows[fid]
                l1, l2, bold = r[C_NAME], r[C_SIZE_T], False
            elif kind == "dir":
                l1, l2, bold = it[2], it[3], True
            else:
                l1, l2, bold = it[2], "", False
            lw = self.cell_w - 10
            for i, (txt, small) in enumerate(((l1, False), (l2, True))):
                if not txt:
                    continue
                lay = w.create_pango_layout(txt)
                lay.set_width(lw * Pango.SCALE)
                lay.set_alignment(Pango.Alignment.CENTER)
                lay.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                fd = sc.get_font(Gtk.StateFlags.NORMAL).copy()
                if bold:
                    fd.set_weight(Pango.Weight.BOLD if not small else Pango.Weight.NORMAL)
                if small:
                    fd.set_size(int(fd.get_size() * 0.85))
                lay.set_font_description(fd)
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.65 if small else 1)
                cr.move_to(x + 5, ty + THUMB_H + 4 + i * 19)
                PangoCairo.show_layout(cr, lay)
        return False

    def _video_badge(self, cr, w, fid, idx, tx, ty, vf, sel):
        """Sağ altta ▶ ve süre; üzerinde gezinirken altta hangi karede olunduğu."""
        txt = "▶ " + fmt_clock(vf[0]) if vf and vf[0] else "▶"
        lay = w.create_pango_layout(txt)
        fd = w.get_style_context().get_font(Gtk.StateFlags.NORMAL).copy()
        fd.set_size(int(fd.get_size() * 0.85))
        fd.set_weight(Pango.Weight.BOLD)
        lay.set_font_description(fd)
        lw, lh = lay.get_pixel_size()
        bx, by = tx + THUMB_W - lw - 14, ty + THUMB_H - lh - 10
        cr.set_source_rgba(0, 0, 0, 0.62)
        self._rrect(cr, bx, by, lw + 10, lh + 4, 4)
        cr.fill()
        cr.set_source_rgb(1, 1, 1)
        cr.move_to(bx + 5, by + 2)
        PangoCairo.show_layout(cr, lay)
        if vf and self.hover and self.hover[0] == idx and len(vf[1]) > 1:
            n = len(vf[1])
            seg = (THUMB_W - 8) / n
            for i in range(n):
                if i == self.hover[1]:
                    cr.set_source_rgba(sel.red, sel.green, sel.blue, 1)
                else:
                    cr.set_source_rgba(1, 1, 1, 0.55)
                cr.rectangle(tx + 4 + i * seg + 1, ty + THUMB_H - 5, seg - 2, 3)
                cr.fill()

    def _hover_frame(self, fid, i):
        k = (fid, i)
        pb = self._hover_pb.get(k)
        if pb is None:
            frames = self.p.video_frames[fid][1]
            try:
                pb = pixbuf_from_bytes(frames[min(i, len(frames) - 1)][1], THUMB_W, THUMB_H)
            except GLib.Error:
                return None
            self._hover_pb[k] = pb
            while len(self._hover_pb) > 60:
                self._hover_pb.popitem(last=False)
        return pb

    def _set_hover(self, h):
        if h != self.hover:
            self.hover = h
            self.area.queue_draw()
        return False

    def _motion(self, w, ev):
        """Videonun üzerinde fareyi soldan sağa gezdirince kareler sırayla görünür."""
        idx, _ = self.hit(ev.x, ev.y)
        h = None
        if idx is not None and self.items[idx][0] == "file":
            vf = self.p.video_frames.get(self.items[idx][1])
            if vf and vf[1]:
                x, _ = self.cell_rect(idx)
                tx = x + (self.cell_w - THUMB_W) / 2
                n = len(vf[1])
                h = (idx, min(n - 1, max(0, int((ev.x - tx) / THUMB_W * n))))
        return self._set_hover(h)

    # ── olaylar ──
    def _scroll(self, w, ev):
        step = max(40.0, self.adj.get_page_size() ** (2 / 3))
        ok, dx, dy = ev.get_scroll_deltas()
        if not ok:
            if ev.direction == Gdk.ScrollDirection.UP:
                dy = -1
            elif ev.direction == Gdk.ScrollDirection.DOWN:
                dy = 1
            else:
                return False
        top = self.adj.get_upper() - self.adj.get_page_size()
        self.adj.set_value(min(max(0, self.adj.get_value() + dy * step), max(0, top)))
        return True

    def _key(self, w, ev):
        k = ev.keyval
        v, h = self.adj.get_value(), self.adj.get_page_size()
        moves = {Gdk.KEY_Page_Down: v + h * 0.9, Gdk.KEY_Page_Up: v - h * 0.9, Gdk.KEY_Down: v + self.cell_h / 2,
                 Gdk.KEY_Up: v - self.cell_h / 2, Gdk.KEY_Home: 0, Gdk.KEY_End: self.adj.get_upper()}
        if k in moves:
            self.adj.set_value(min(max(0, moves[k]), max(0, self.adj.get_upper() - h)))
            return True
        if k == Gdk.KEY_BackSpace and self.items and self.items[0][0] == "up":
            self.activate(0)
            return True
        return False

    def _press(self, w, ev):
        if ev.button != 1:
            return False
        self.area.grab_focus()
        idx, in_check = self.hit(ev.x, ev.y)
        if idx is None:
            return True
        double = ev.type == Gdk.EventType._2BUTTON_PRESS
        if ev.type not in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType._2BUTTON_PRESS):
            return True
        # klasöre tek tıkla girilir; çift tıklamanın ikinci basışı yeni klasördeki öğeye gitmesin
        if ev.time - self._nav_t < Gtk.Settings.get_default().props.gtk_double_click_time:
            return True
        before = self.items
        self.activate(idx, check=in_check or bool(ev.state & Gdk.ModifierType.CONTROL_MASK), double=double)
        if self.items is not before:
            self._nav_t = ev.time
        return True

    def activate(self, idx, check=False, double=False):
        it = self.items[idx]
        if it[0] in ("dir", "up"):
            self.p._gal_open(it[1])
            return
        fid = it[1]
        if check:
            self.p._set_checked(fid, not self.p.rows[fid][C_CHECK])
            self.p._update_footer()
        elif double:
            self.p.open_current()
        else:
            self.p._gal_select(fid)
        self.area.queue_draw()

    def _tooltip(self, w, x, y, kb, tip):
        idx, _ = self.hit(x, y)
        if idx is None:
            return False
        it = self.items[idx]
        if it[0] == "file":
            r = self.p.rows[it[1]]
            extra = ""
            if r[C_CAT] == "Video":
                extra = "\nKareleri görmek için fareyi üzerinde soldan sağa gezdirin" \
                    if it[1] in self.p.video_frames else "\nKareler hazırlanıyor…" \
                    if it[1] not in self.p.thumb_failed else "\nVideodan kare alınamadı"
            tip.set_text("%s\n%s · %s%s" % (r[C_NAME], r[C_SIZE_T], r[C_STATUS_T], extra))
        elif it[0] == "dir":
            tip.set_text("%s\n%s · açmak için tıklayın" % (it[1][4:], it[3]))
        else:
            tip.set_text("Üst klasöre çık (Geri tuşu)")
        return True


class KurtarmaPaneli(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.engine = None
        self.tmpdir = None
        self.files = {}           # id → olay sözlüğü
        self.selected = {}        # id → boyut
        self.preview_paths = {}   # id → geçici dosya
        self.preview_pending = set()  # motora sorulmuş, yanıtı beklenen önizlemeler
        self.verify_asked = set()     # sağ panelde açılıp denetimi istenenler
        self.pending_open = set()
        self.source = None
        self.scanning = False
        self.recovering = False
        self.progress_dlg = None
        self.focus_done = False
        self.t_scan = 0
        self.scan_took = 0
        self.fs_roots = set()
        self.source_item = None
        self.rows = {}            # id → satır (liste); süzgeçten geçenler self.store'da
        self.iter_by_id = {}      # id → self.store satırı
        self.sort_col, self.sort_desc = None, False
        self.sort_columns = []
        self._dirty_sort = False
        self._last_rebuild, self._rebuild_cost = 0.0, 0.0
        self._flt = ("all", 2, "", 0)
        self.results_saved = False
        self.saving = False
        self.session_path = None   # süren / açık taramanın oturum kaydı (motor yazar)
        self.loaded_progress = {}
        self._resume_checked = False
        self.cfg = load_config()
        self.view_mode = "liste"
        self.gal_items, self.gal_all = [], []  # galeride: burada görünen / süzgeçteki tüm fotoğraflar
        self._gal_t, self._gal_n, self._photo_n = 0.0, 0, 0
        self.thumb_cache = collections.OrderedDict()  # id → GdkPixbuf
        self.thumb_failed = set()
        self.video_frames = collections.OrderedDict()  # id → (süre, [(saniye, JPEG baytları)])
        self._thumb_first = None  # sağ panelde açık videonun kareleri önce istensin
        self.thumb_q = queue.Queue()
        for _ in range(3):  # PyGObject kod çözerken GIL'i bırakır: üç çekirdek birden çalışır
            threading.Thread(target=self._thumb_decoder, daemon=True).start()
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.pack_start(self.stack, True, True, 0)
        self.stack.add_named(self._build_source_page(), "kaynak")
        self.stack.add_named(self._build_result_page(), "sonuc")
        GLib.timeout_add(150, self._drain)
        self.connect("destroy", self._on_destroy)
        self.connect("map", self._on_map)

    # ── kaynak sayfası ──
    def _build_source_page(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, border_width=16)
        t = Gtk.Label(label="Nereden kurtarmak istiyorsunuz?", xalign=0)
        t.get_style_context().add_class("dk-title")
        outer.pack_start(t, False, False, 0)
        d = Gtk.Label(xalign=0, wrap=True,
                      label="Bir konum seçin ve taramayı başlatın. Bulunan dosyaları önizleyip yalnızca "
                            "istediklerinizi kurtarabilirsiniz. Taranan diske hiçbir şey yazılmaz.")
        d.get_style_context().add_class("dk-dim")
        outer.pack_start(d, False, False, 0)
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.src_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.src_list.set_header_func(self._src_header)
        self.src_list.connect("row-selected", self._on_src_selected)
        self.src_list.connect("row-activated", self._on_src_activated)
        sw.add(self.src_list)
        outer.pack_start(sw, True, True, 0)
        bar = Gtk.Box(spacing=8)
        refresh = Gtk.Button(label="Listeyi yenile")
        refresh.connect("clicked", lambda *_: self.fill_sources())
        bar.pack_start(refresh, False, False, 0)
        self.src_hint = Gtk.Label(xalign=0, wrap=True)
        self.src_hint.get_style_context().add_class("dk-dim")
        bar.pack_start(self.src_hint, True, True, 0)
        self.lbl_savedir = Gtk.Label(xalign=1, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.lbl_savedir.get_style_context().add_class("dk-dim")
        bar.pack_start(self.lbl_savedir, False, False, 0)
        chg = Gtk.Button(label="Kayıt yerini değiştir…")
        chg.set_tooltip_text("Taramalar sürerken sonuçların (dosya adları ve diskteki yerleri) kendiliğinden "
                             "kaydedildiği klasör")
        chg.connect("clicked", lambda *_: self.choose_save_dir())
        bar.pack_start(chg, False, False, 0)
        self.btn_start = Gtk.Button(label="Taramayı başlat")
        self.btn_start.get_style_context().add_class("suggested-action")
        self.btn_start.set_sensitive(False)
        self.btn_start.connect("clicked", lambda *_: self.start_scan())
        bar.pack_end(self.btn_start, False, False, 0)
        outer.pack_start(bar, False, False, 0)
        self.fill_sources()
        return outer

    def fill_sources(self):
        for r in self.src_list.get_children():
            self.src_list.remove(r)
        items = [
            SourceItem("trash", "Çöp kutusu", "Silinip çöp kutusunda duran dosyalar (şifre gerekmez)",
                       "trash", "user-trash"),
            SourceItem("folder", "Bir klasör seç…", "Örn. Resimler, Masaüstü ya da bir USB bellekteki DCIM: "
                       "o klasörden silinenler öne çıkarılır", None, "folder"),
            SourceItem("image", "Disk görüntüsü aç…", ".img / .dd / .iso gibi bir disk görüntüsü dosyası",
                       None, "media-optical"),
            SourceItem("saved", "Kayıtlı taramayı aç…", "Daha önce kaydettiğiniz bir tarama (%s): yeniden "
                       "taramadan sonuçlara dönün" % SCAN_EXT, None, "document-open"),
        ]
        last = find_last_session(self.cfg)
        if last:
            path, h = last
            meta = h.get("gui") or {}
            it = SourceItem("saved", "Son tarama: %s" % (meta.get("title") or h.get("source")),
                            session_subtitle(path, h), path, "document-open-recent")
            it.header, it.scan_source = h, resolve_scan_source(h)
            if it.scan_source is None:
                it.subtitle += " · disk takılı değil"
            items.insert(0, it)
        items += device_items()
        self._update_savedir_label()
        for it in items:
            self.src_list.add(self._src_row(it))
        self.src_list.show_all()
        self.btn_start.set_sensitive(False)

    def _src_row(self, it):
        row = Gtk.ListBoxRow()
        row.item = it
        box = Gtk.Box(spacing=10, margin_start=8 + 24 * it.indent)
        box.get_style_context().add_class("dk-source-row")
        box.pack_start(Gtk.Image.new_from_icon_name(it.icon, Gtk.IconSize.DND), False, False, 0)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t = Gtk.Label(xalign=0)
        t.set_markup("<b>%s</b>" % GLib.markup_escape_text(it.title))
        s = Gtk.Label(label=it.subtitle, xalign=0, wrap=True)
        s.get_style_context().add_class("dk-dim")
        row.sub_label = s
        v.pack_start(t, False, False, 0)
        v.pack_start(s, False, False, 0)
        box.pack_start(v, True, True, 0)
        row.add(box)
        return row

    def _src_header(self, row, before):
        kind = row.item.kind
        if before is None or (kind == "device") != (before.item.kind == "device"):
            lab = Gtk.Label(label="Diskler ve bölümler" if kind == "device" else "Hızlı seçim", xalign=0,
                            margin_start=8, margin_top=6)
            lab.get_style_context().add_class("dk-section")
            row.set_header(lab)
        else:
            row.set_header(None)

    def _on_src_selected(self, lb, row):
        if not row:
            self.btn_start.set_sensitive(False)
            return
        it = row.item
        ok = it.kind in ("trash", "device") or (it.kind in ("folder", "image", "saved") and it.path)
        self.btn_start.set_sensitive(bool(ok))
        self.btn_start.set_label("Kaydı aç" if it.kind == "saved" else "Taramayı başlat")
        hint = ""
        if it.kind == "device" and it.fstype in ("ext2", "ext3", "ext4"):
            hint = "ext4'te silinen dosyaların adı bulunamaz; derin tarama türlerine göre listeler."
        elif it.kind == "device" and it.fstype == "crypto_LUKS":
            hint = "Şifreli bölüm: altındaki açılmış aygıtı seçin."
        self.src_hint.set_text(hint)

    def _on_src_activated(self, lb, row):
        if row.item.kind in ("folder", "image", "saved"):
            self._choose_for(row)

    def _choose_for(self, row):
        if getattr(self, "_choosing", False):  # bir seçim penceresi zaten açık
            return
        self._choosing = True
        try:
            self._choose_for_inner(row)
        finally:
            self._choosing = False

    def _choose_for_inner(self, row):
        it = row.item
        top = self.get_toplevel()
        if it.kind == "saved":
            return self._choose_saved(row)
        if it.kind == "folder":
            dlg = Gtk.FileChooserDialog(title="Silinen dosyaların bulunduğu klasörü seçin", transient_for=top,
                                        action=Gtk.FileChooserAction.SELECT_FOLDER)
        else:
            dlg = Gtk.FileChooserDialog(title="Disk görüntüsü seçin", transient_for=top,
                                        action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("Vazgeç", Gtk.ResponseType.CANCEL, "Seç", Gtk.ResponseType.OK)
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if not path:
            return
        if it.kind == "folder":
            fs = folder_source(path)
            if not fs:
                self._error("Bu klasör bir disk bölümünde değil (ağ ya da sanal dosya sistemi); taranamaz.")
                return
            dev, mnt, fstype = fs
            it.path, it.folder, it.mount, it.fstype = dev, path, mnt, fstype
            rel = os.path.relpath(path, mnt)
            it.folder_rel = "" if rel == "." else "/" + rel
            row.sub_label.set_text("%s  →  %s (%s) · %s" % (path, dev, fstype, fs_hint(fstype)))
        else:
            it.path = path
            row.sub_label.set_text(path)
        self.btn_start.set_sensitive(True)

    def _choose_saved(self, row):
        it = row.item
        dlg = Gtk.FileChooserDialog(title="Kayıtlı taramayı seçin", transient_for=self.get_toplevel(),
                                    action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("Vazgeç", Gtk.ResponseType.CANCEL, "Aç", Gtk.ResponseType.OK)
        flt = Gtk.FileFilter()
        flt.set_name("Tarama kaydı (*%s)" % SCAN_EXT)
        flt.add_pattern("*" + SCAN_EXT)
        dlg.add_filter(flt)
        allf = Gtk.FileFilter()
        allf.set_name("Tüm dosyalar")
        allf.add_pattern("*")
        dlg.add_filter(allf)
        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=90, label=(
            "Burada yalnızca 'Sonuçları kaydet…' ile kaydedilmiş taramalar (%s) görünür. Liste boşsa bu "
            "klasörde henüz kayıt yok: önce taramayı yapın, bitince sonuç sayfasının üstündeki "
            "'Sonuçları kaydet…' düğmesiyle kaydedin." % SCAN_EXT))
        note.show()
        dlg.set_extra_widget(note)
        mounts = removable_mounts()
        for _, m in mounts:
            dlg.add_shortcut_folder(m)
        dlg.set_current_folder(mounts[0][1] if mounts else os.path.expanduser("~"))
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if not path:
            return
        try:
            h = motor.read_scan_header(path)
        except (OSError, ValueError, EOFError) as e:
            self._error("Bu dosya açılamadı: %s" % (getattr(e, "strerror", None) or e))
            return
        src = h.get("source")
        for n in h.get("by_id") or []:  # aygıt adı değişmiş olabilir (sdb → sdc)
            q = os.path.join("/dev/disk/by-id", n)
            if os.path.exists(q):
                src = os.path.realpath(q)
                break
        meta = h.get("gui") or {}
        if src != "trash" and not os.path.exists(src):
            self._error("Kaydın ait olduğu disk bulunamadı: %s (%s). Diski takıp listeyi yenileyin."
                        % (meta.get("title") or "?", h.get("source")))
            return
        it.path, it.scan_source, it.header = path, src, h
        row.sub_label.set_text("%s\n→ %s (%s) · %d dosya · kaydedildi %s" % (
            path, meta.get("title") or src, src, h.get("count", 0), fmt_date(h.get("saved"))))
        self.btn_start.set_sensitive(True)

    # ── sonuç sayfası ──
    def _build_result_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        top = Gtk.Box(spacing=8, border_width=8)
        self.btn_back = Gtk.Button(label="← Yeni tarama")
        self.btn_back.connect("clicked", lambda *_: self.back_to_sources())
        top.pack_start(self.btn_back, False, False, 0)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self.lbl_status = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.progress = Gtk.ProgressBar()
        v.pack_start(self.lbl_status, False, False, 0)
        v.pack_start(self.progress, False, False, 0)
        self.lbl_autosave = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.lbl_autosave.get_style_context().add_class("dk-dim")
        self.lbl_autosave.set_no_show_all(True)
        v.pack_start(self.lbl_autosave, False, False, 0)
        top.pack_start(v, True, True, 0)
        self.btn_stop = Gtk.Button(label="Durdur")
        self.btn_stop.connect("clicked", lambda *_: self.stop_scan())
        top.pack_end(self.btn_stop, False, False, 0)
        self.btn_resume = Gtk.Button(label="Taramaya devam et")
        self.btn_resume.get_style_context().add_class("suggested-action")
        self.btn_resume.set_tooltip_text("Derin taramayı kaldığı yerden sürdür")
        self.btn_resume.connect("clicked", lambda *_: self.resume_scan())
        self.btn_resume.set_no_show_all(True)
        top.pack_end(self.btn_resume, False, False, 0)
        self.btn_save = Gtk.Button(label="Kopyasını kaydet…")
        self.btn_save.set_tooltip_text("Bulunan dosyaların listesinin (ad, klasör, diskteki yer; içerik değil) "
                                       "bir kopyasını istediğiniz yere kaydeder. Tarama zaten kendiliğinden "
                                       "kaydediliyor.")
        self.btn_save.connect("clicked", lambda *_: self.save_results())
        self.btn_save.set_sensitive(False)
        top.pack_end(self.btn_save, False, False, 0)
        page.pack_start(top, False, False, 0)
        self.lbl_warn = Gtk.Label(xalign=0, wrap=True, margin_start=10, margin_end=10)
        self.lbl_warn.get_style_context().add_class("dk-warn")
        page.pack_start(self.lbl_warn, False, False, 0)
        page.pack_start(Gtk.Separator(), False, False, 0)

        outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        # kenar çubuğu
        self.side = Gtk.TreeStore(str, str, int, str, int)
        self.side_view = Gtk.TreeView(model=self.side, headers_visible=False, enable_search=False)
        col = Gtk.TreeViewColumn()
        ri = Gtk.CellRendererPixbuf()
        rt = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
        rc = Gtk.CellRendererText(xalign=1.0)
        rc.set_property("foreground", "#888")
        col.pack_start(ri, False)
        col.pack_start(rt, True)
        col.pack_end(rc, False)
        col.add_attribute(ri, "icon-name", S_ICON)
        col.add_attribute(rt, "text", S_LABEL)
        col.add_attribute(rt, "weight", S_WEIGHT)
        col.set_cell_data_func(rc, lambda c, cell, m, it, d: cell.set_property(
            "text", str(m[it][S_COUNT]) if m[it][S_KEY] not in ("", "hdr") else ""))
        col.set_expand(True)
        self.side_view.append_column(col)
        self.side_view.get_selection().connect("changed", self._on_side_changed)
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_size_request(230, -1)
        sw.add(self.side_view)
        outer.pack1(sw, False, False)

        inner = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        tb = Gtk.Box(spacing=8, border_width=6)
        self.search = Gtk.SearchEntry(placeholder_text="Ada göre ara")
        self.search.connect("search-changed", lambda *_: self.refilter())
        tb.pack_start(self.search, True, True, 0)
        self.cmb_status = Gtk.ComboBoxText()
        for t in ("Tüm dosyalar", "Yalnızca sağlam görünenler", "Kurtarılamayanları gizle"):
            self.cmb_status.append_text(t)
        self.cmb_status.set_active(2)
        self.cmb_status.connect("changed", lambda *_: self.refilter())
        tb.pack_start(self.cmb_status, False, False, 0)
        self.chk_hide_small = Gtk.CheckButton(label="Küçük görselleri gizle")
        self.chk_hide_small.set_tooltip_text(
            "Simgeleri ve çok küçük resimleri gizler (en uzun kenarı seçilen pikselden küçük olanlar; "
            "ölçüsü bilinmeyenlerde 16 KB'tan küçük olanlar).")
        self.chk_hide_small.set_active(self.cfg.get("hide_small", True))
        self.chk_hide_small.connect("toggled", self._on_hide_small)
        tb.pack_start(self.chk_hide_small, False, False, 0)
        self.btn_all = Gtk.Button(label="Görünenleri seç")
        self.btn_all.connect("clicked", lambda *_: self.select_visible(True))
        self.btn_none = Gtk.Button(label="Seçimi temizle")
        self.btn_none.connect("clicked", lambda *_: self.select_visible(False))
        tb.pack_start(self.btn_all, False, False, 0)
        tb.pack_start(self.btn_none, False, False, 0)
        modes = Gtk.Box()
        modes.get_style_context().add_class("linked")
        self.rb_list = Gtk.RadioButton(label="Liste", draw_indicator=False)
        self.rb_gal = Gtk.RadioButton.new_with_label_from_widget(self.rb_list, "Galeri")
        self.rb_gal.set_mode(False)
        self.rb_gal.set_tooltip_text("Fotoğrafları küçük resimler olarak göster")
        modes.pack_start(self.rb_list, False, False, 0)
        modes.pack_start(self.rb_gal, False, False, 0)
        self.rb_gal.connect("toggled", lambda b: self.set_view_mode("galeri" if b.get_active() else "liste"))
        tb.pack_end(modes, False, False, 0)
        center.pack_start(tb, False, False, 0)

        # GtkTreeModelFilter / GtkTreeModelSort her eklemede tüm satırları dolaşıyor (80 bin satırda
        # dakikalarca donma); süzme ve sıralama Python'da, görünüm düz bir ListStore.
        self.store = Gtk.ListStore(*ROW_TYPES)
        self.view = Gtk.TreeView(model=self.store, fixed_height_mode=True, enable_search=False)
        self.view.set_rubber_banding(False)
        tog = Gtk.CellRendererToggle()
        tog.connect("toggled", self._on_toggled)
        c = Gtk.TreeViewColumn("", tog, active=C_CHECK)
        c.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        c.set_fixed_width(32)
        self.view.append_column(c)
        c = Gtk.TreeViewColumn("Ad")
        pi, pt = Gtk.CellRendererPixbuf(), Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.MIDDLE)
        c.pack_start(pi, False)
        c.pack_start(pt, True)
        c.add_attribute(pi, "icon-name", C_ICON)
        c.add_attribute(pt, "text", C_NAME)
        self._col(c, C_NAME, 260, expand=True)
        for title, text_col, sort_col, width in (("Boyut", C_SIZE_T, C_SIZE, 80), ("Tür", C_TYPE, C_TYPE, 110),
                                                 ("Tarih", C_DATE, C_MTIME, 125), ("Konum", C_LOC, C_LOC, 200)):
            r = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.START if text_col == C_LOC else Pango.EllipsizeMode.END)
            if text_col == C_SIZE_T:
                r.set_property("xalign", 1.0)
            self._col(Gtk.TreeViewColumn(title, r, text=text_col), sort_col, width)
        rs = Gtk.CellRendererText()
        cs = Gtk.TreeViewColumn("Durum", rs, text=C_STATUS_T)
        cs.set_cell_data_func(rs, lambda col, cell, m, it, d: cell.set_property(
            "foreground", STATUS_COLOR.get(m[it][C_STATUS], "#888")), None)
        self._col(cs, C_STATUS_T, 170)
        self.view.get_selection().connect("changed", self._on_row_changed)
        self.view.connect("row-activated", self._on_row_activated)
        sw2 = Gtk.ScrolledWindow()
        sw2.add(self.view)
        self.empty = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.empty.get_style_context().add_class("dk-dim")
        self.center_stack = Gtk.Stack()
        self.center_stack.add_named(sw2, "liste")
        self.center_stack.add_named(self._build_gallery(), "galeri")
        self.center_stack.add_named(self.empty, "bos")
        center.pack_start(self.center_stack, True, True, 0)
        inner.pack1(center, True, False)
        inner.pack2(self._build_preview(), False, False)
        outer.pack2(inner, True, False)
        page.pack_start(outer, True, True, 0)

        page.pack_start(Gtk.Separator(), False, False, 0)
        foot = Gtk.Box(spacing=8, border_width=8)
        self.lbl_sel = Gtk.Label(xalign=0)
        foot.pack_start(self.lbl_sel, True, True, 0)
        self.btn_verify = Gtk.Button(label="Görünenleri doğrula")
        self.btn_verify.set_tooltip_text(
            "Listede görünen dosyaların yapısını baştan sona denetler (JPEG, PNG, GIF, MP4/MOV, MP3, PDF, "
            "ZIP ve Office belgeleri): sağlam mı, nereden sonra bozuk? Diske yazmaz.")
        self.btn_verify.connect("clicked", lambda *_: self.verify_visible())
        self.verifying = False
        self.btn_recover = Gtk.Button(label="Seçilenleri kurtar…")
        self.btn_recover.get_style_context().add_class("suggested-action")
        self.btn_recover.connect("clicked", lambda *_: self.recover_selected())
        foot.pack_end(self.btn_recover, False, False, 0)
        foot.pack_end(self.btn_verify, False, False, 0)
        page.pack_start(foot, False, False, 0)
        return page

    def _col(self, col, sort_id, width, expand=False):
        col.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        col.set_fixed_width(width)
        col.set_resizable(True)
        col.set_expand(expand)
        col.set_clickable(True)
        col.connect("clicked", self._on_header, sort_id)
        self.sort_columns.append((col, sort_id))
        self.view.append_column(col)

    def _build_preview(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, border_width=10)
        box.set_size_request(300, -1)
        self.pv_image = Gtk.Image()
        self.pv_image.set_size_request(280, 210)
        self.pv_spinner = Gtk.Spinner()
        ov = Gtk.Overlay()
        ov.add(self.pv_image)
        ov.add_overlay(self.pv_spinner)
        self.pv_spinner.set_halign(Gtk.Align.CENTER)
        self.pv_spinner.set_valign(Gtk.Align.CENTER)
        box.pack_start(ov, False, False, 0)
        # videonun kareleri: tıklanan kare yukarıda büyük görünür
        self.pv_frames = Gtk.FlowBox(homogeneous=True, selection_mode=Gtk.SelectionMode.NONE,
                                     min_children_per_line=3, max_children_per_line=3,
                                     row_spacing=3, column_spacing=3)
        self.pv_frames.set_no_show_all(True)
        box.pack_start(self.pv_frames, False, False, 0)
        self.pv_name = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.pv_name.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        box.pack_start(self.pv_name, False, False, 0)
        self.pv_info = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.pv_info.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        box.pack_start(self.pv_info, False, False, 0)
        self.btn_open = Gtk.Button(label="Önizle (varsayılan uygulamayla aç)")
        self.btn_open.connect("clicked", lambda *_: self.open_current())
        self.btn_open.set_sensitive(False)
        box.pack_start(self.btn_open, False, False, 0)
        self.btn_repair = Gtk.Button(label="Videoyu onar…")
        self.btn_repair.set_tooltip_text(
            "Dizini (moov) olmayan ya da bozuk videoyu, aynı telefon / kamerayla çekilmiş sağlam bir "
            "örnek videonun ayarlarıyla yeniden kurar. Görüntü kurtarılır, ses kurtarılmaz.")
        self.btn_repair.connect("clicked", lambda *_: self.repair_current())
        self.btn_repair.set_no_show_all(True)
        box.pack_start(self.btn_repair, False, False, 0)
        self.btn_salvage = Gtk.Button(label="Karelerini kurtar…")
        self.btn_salvage.set_tooltip_text(
            "Oynatılamayan videodan anahtar kareleri (yaklaşık 1–2 saniyede bir) JPEG resim olarak çıkarır. "
            "Video kurtarılamasa bile içindeki görüntüler kurtarılabilir.")
        self.btn_salvage.connect("clicked", lambda *_: self.salvage_current())
        self.btn_salvage.set_no_show_all(True)
        box.pack_start(self.btn_salvage, False, False, 0)
        self.pv_note = Gtk.Label(xalign=0, wrap=True,
                                 label="Önizleme bellekteki geçici bir klasöre yazılır, diske yazılmaz; "
                                       "pencere kapanınca silinir.")
        self.pv_note.get_style_context().add_class("dk-dim")
        box.pack_end(self.pv_note, False, False, 0)
        self.current_id = None
        self._preview_empty()
        return box

    # ── tarama ──
    def start_scan(self, it=None):
        row = None
        if it is None:
            row = self.src_list.get_selected_row()
            if not row:
                return
            it = row.item
        if row is not None and it.kind in ("folder", "image", "saved") and not it.path:
            self._choose_for(row)
            if not it.path:
                return
        opts = {}
        if it.kind != "saved":  # yeni tarama: neleri arayalım?
            opts = self._ask_scan_options(it)
            if opts is None:
                return
        quick, deep = opts.get("quick", True), opts.get("deep", True) and it.kind != "trash"
        source = "trash" if it.kind == "trash" else (it.scan_source if it.kind == "saved" else it.path)
        if it.kind == "saved" and not source:
            self._error("Bu taramanın yapıldığı disk takılı değil. Diski takıp listeyi yenileyin.")
            return
        resume = False
        session = None
        if it.kind == "saved":
            st = session_state(it.header)
            resume = st == "yarida" or (st == "durduruldu" and getattr(it, "force_resume", False))
            if resume:
                session = it.path
        elif it.kind in ("device", "image", "folder"):
            session = self._new_session_path(source, it)
            if session is None:
                return
        need_root = source != "trash" and not os.access(source, os.R_OK)
        if self.engine and (self.engine.as_root != need_root or not self.engine.alive()):
            self.engine.close()
            self.engine = None
        if self.engine is None:
            try:
                self.engine = Engine(need_root)
            except OSError as e:
                self._error("Tarama başlatılamadı: %s" % e)
                return
        else:
            self.engine.send(cmd="reset")
        self.source = source
        self.source_item = it
        self._reset_results()
        self.session_path = session
        self._fr0 = None
        self.btn_resume.hide()
        if session:
            self.lbl_autosave.set_text("Tarama sürerken kendiliğinden kaydediliyor: %s" % session)
            self.lbl_autosave.show()
            self.cfg.update(last_session=session, auto_resume=True)
            save_config(self.cfg, source)
        else:
            self.lbl_autosave.hide()
        self.scanning = True
        self.t_scan = time.time()
        self.lbl_status.set_text("Yetki bekleniyor… (disk okumak için şifre istenir)" if need_root
                                 else ("Kayıt açılıyor…" if it.kind == "saved" else "Tarama başlıyor…"))
        if it.kind == "saved" and resume:
            self.lbl_status.set_text(self.lbl_status.get_text() + " · son tarama kaldığı yerden sürecek")
        self.btn_save.set_sensitive(False)
        self.btn_stop.show()
        self.btn_stop.set_sensitive(True)
        self.stack.set_visible_child_name("sonuc")
        if it.kind == "saved" and not resume:
            self.engine.send(cmd="load", path=it.path, source=source)
            return
        if it.kind == "saved":
            prm = (it.header.get("progress") or {}).get("params") or {}
            self.engine.send(cmd="scan", source=source, quick=prm.get("quick", True), deep=prm.get("deep", True),
                             trash=bool(prm.get("trash")), home=os.path.expanduser("~"), uid=os.getuid(),
                             resume=it.path, autosave=dict(path=it.path, meta=it.header.get("gui") or {}),
                             **{k: prm.get(k) for k in motor.FILTER_KEYS})
            return
        meta = dict(title=it.title, subtitle=it.subtitle, kind=it.kind, folder=it.folder, folder_rel=it.folder_rel)
        folder = it.kind == "folder"
        self.engine.send(cmd="scan", source=source, quick=quick, deep=deep,
                         trash=folder, home=os.path.expanduser("~"), uid=os.getuid(),
                         autosave=dict(path=session, meta=meta) if session else None,
                         types=opts.get("types"), min_image_px=opts.get("min_image_px"),
                         # klasör seçildiyse: yalnızca o klasördeki silinenler (ve çöpe atılanlar)
                         folder_rel=it.folder_rel if folder else None, trash_folder=it.folder if folder else None)

    def _ask_scan_options(self, it):
        """Tarama öncesi penceresi; seçimler bir dahaki sefere hatırlanır. Vazgeçilirse None."""
        dlg = ScanOptionsDialog(self.get_toplevel(), it, self.cfg)
        ok = dlg.run() == Gtk.ResponseType.OK
        res = dlg.result() if ok else None
        dlg.destroy()
        if res:
            self.cfg["scan_types"] = res["types"]
            if res["types"] is None or "Fotoğraf" in res["types"]:
                self.cfg["min_image_px"] = res["min_image_px"]
            if it.kind in ("device", "image"):
                self.cfg.update(scan_quick=res["quick"], scan_deep=res["deep"])
            save_config(self.cfg, it.path if it.kind != "trash" else None)
        return res

    # ── oturum kaydı: yer, devam ──
    def _session_dir_for(self, source):
        for d in session_dirs(self.cfg):
            if os.access(d, os.W_OK) and not motor.dest_conflict(source, d):
                return d
        return None

    def _update_savedir_label(self):
        dirs = session_dirs(self.cfg)
        d = self.cfg.get("save_dir") if self.cfg.get("save_dir") in dirs else (dirs[0] if dirs else None)
        self.lbl_savedir.set_text("Tarama kayıtları: %s" % os.path.join(d, SESSION_DIRNAME) if d else "")

    def choose_save_dir(self):
        dlg = Gtk.FileChooserDialog(title="Tarama kayıtları nereye yazılsın?", transient_for=self.get_toplevel(),
                                    action=Gtk.FileChooserAction.SELECT_FOLDER)
        dlg.add_buttons("Vazgeç", Gtk.ResponseType.CANCEL, "Seç", Gtk.ResponseType.OK)
        mounts = removable_mounts()
        for _, m in mounts:
            dlg.add_shortcut_folder(m)
        dlg.set_current_folder(self.cfg.get("save_dir") or (mounts[0][1] if mounts else os.path.expanduser("~")))
        path = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
        dlg.destroy()
        if path:
            self.cfg["save_dir"] = path
            save_config(self.cfg, self.source if self.scanning else None)
            self._update_savedir_label()

    def _new_session_path(self, source, it):
        """Yeni taramanın oturum kaydı: kayıt yerinde 'Dosya Kurtarma taramaları/Tarama <disk> <tarih>'.
        Kayıt yeri taranan diskteyse sıradaki (USB, ev) kullanılır; hiçbiri olmazsa sorulur."""
        d = self._session_dir_for(source)
        if d is None:
            p = self._ask_save_path(source, it, "Tarama sonuçları nereye kaydedilsin?",
                                    "Kayıt yeri taranan diskte ya da yazılamıyor. Tarama sürerken sonuçlar "
                                    "buraya kendiliğinden kaydedilir.", cancel_label="Vazgeç")
            return p
        sd = os.path.join(d, SESSION_DIRNAME)
        try:
            os.makedirs(sd, exist_ok=True)
        except OSError as e:
            self._error("Kayıt klasörü oluşturulamadı (%s): %s" % (sd, e.strerror))
            return None
        title = "".join(ch for ch in it.title if ch.isalnum() or ch in " -_.")[:40].strip()
        base = os.path.join(sd, "Tarama %s%s" % (title + " " if title else "", time.strftime("%Y-%m-%d %H.%M")))
        path, i = base + SCAN_EXT, 2
        while os.path.exists(path):
            path, i = "%s (%d)%s" % (base, i, SCAN_EXT), i + 1
        return path

    def pending_session(self):
        """Yarıda kalmış (pencere kapanmış) son tarama varsa (yol, başlık)."""
        last = find_last_session(self.cfg)
        if last and session_state(last[1]) == "yarida":
            return last
        return None

    def _on_map(self, *_):
        if not self._resume_checked:
            self._resume_checked = True
            GLib.idle_add(self._auto_resume)

    def _auto_resume(self):
        """Açılışta son tarama: yarıda kaldıysa kaldığı yerden sürer; sonuç sayfası açıkken kapatıldıysa
        sonuçlar yeniden açılır."""
        if self.engine or self.scanning:
            return False
        last = find_last_session(self.cfg)
        if not last:
            return False
        path, h = last
        st = session_state(h)
        if st != "yarida" and not (self.cfg.get("auto_resume") and self.cfg.get("last_session") == path):
            return False
        if st != "yarida" and (h.get("count") or 0) > AUTO_OPEN_MAX:
            # bitmiş büyük tarama her açılışta yüklenmesin (492 bin dosya: 1 dk %100 işlemci, 2,3 GB)
            self.src_hint.set_text("Son tarama (%s, %s dosya) bitmişti. Açmak için listedeki 'Son tarama' "
                                   "satırına tıklayın." % ((h.get("gui") or {}).get("title") or h.get("source"),
                                                          "{:,}".format(h.get("count") or 0).replace(",", ".")))
            return False
        meta = h.get("gui") or {}
        it = SourceItem("saved", "Son tarama: %s" % (meta.get("title") or h.get("source")),
                        session_subtitle(path, h), path, "document-open-recent")
        it.header, it.scan_source = h, resolve_scan_source(h)
        if it.scan_source is None:
            self.src_hint.set_text("Son tarama (%s) %s, ama disk takılı değil. Takıp listeyi yenileyin."
                                   % (meta.get("title") or "", "yarıda kaldı" if st == "yarida" else "açılamadı"))
            return False
        self.start_scan(it)
        return False

    def resume_scan(self):
        it = self.source_item
        if not it or it.kind != "saved":
            return
        it.force_resume = True
        try:
            it.header = motor.read_scan_header(it.path)
        except (OSError, ValueError, EOFError) as e:
            self._error("Kayıt okunamadı: %s" % e)
            return
        self.start_scan(it)

    def stop_scan(self):
        if self.engine and self.scanning:
            self.engine.send(cmd="stop")
            self.btn_stop.set_sensitive(False)
            self.lbl_status.set_text("Durduruluyor…")

    def back_to_sources(self):
        if self.selected and not self._confirm("Seçimler kaybolacak. Yeni taramaya geçilsin mi?"):
            return
        if self.scanning:
            self.stop_scan()
        self.cfg["auto_resume"] = False  # açılışta bu sonuçlar kendiliğinden açılmasın
        save_config(self.cfg, self.source if self.scanning else None)
        self.fill_sources()
        self.stack.set_visible_child_name("kaynak")

    def confirm_close(self):
        """Pencere kapanmadan önce. Oturum kaydı varsa sorulmaz: motor taramayı durdurur, son hali kayda
        yazar ve çıkar; açılınca kaldığı yerden sürer. Yalnızca kurtarma sürerken ya da kaydı olmayan
        sonuçlar (çöp kutusu) varken sorulur."""
        if self.recovering:
            return self._confirm("Dosya kurtarma sürüyor. Yine de kapatılsın mı?")
        if self.session_path or not self.files or self.results_saved:
            return True
        return self._confirm("Bu sonuçlar (%d dosya) kaydedilmedi; pencere kapanınca kaybolur. "
                             "Yine de kapatılsın mı?" % len(self.files))

    # ── tarama sonuçlarını kaydetme ──
    def _ask_save_path(self, source, it, title, note_text, cancel_label="Vazgeç"):
        """Tarama kaydının yolunu sorar (USB bellek başta seçili). Taranan diske izin vermez."""
        name = "Tarama %s%s%s" % (
            ("".join(ch for ch in (it.title if it else "") if ch.isalnum() or ch in " -_.")[:40].strip() + " ")
            if it and it.title else "", time.strftime("%Y-%m-%d %H.%M"), SCAN_EXT)
        while True:
            dlg = Gtk.FileChooserDialog(title=title, transient_for=self.get_toplevel(),
                                        action=Gtk.FileChooserAction.SAVE)
            dlg.add_buttons(cancel_label, Gtk.ResponseType.CANCEL, "Kaydet", Gtk.ResponseType.OK)
            dlg.set_default_response(Gtk.ResponseType.OK)
            dlg.set_do_overwrite_confirmation(True)
            mounts = removable_mounts()
            for _, m in mounts:
                dlg.add_shortcut_folder(m)
            dlg.set_current_folder(mounts[0][1] if mounts else os.path.expanduser("~"))
            dlg.set_current_name(name)
            note = Gtk.Label(xalign=0, wrap=True, max_width_chars=90, label=note_text + (
                " Takılı USB bellek soldaki listede ve başta seçili." if mounts else ""))
            note.show()
            dlg.set_extra_widget(note)
            resp = dlg.run()
            path = dlg.get_filename()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK or not path:
                return None
            if not path.endswith(SCAN_EXT):
                path += SCAN_EXT
            folder = os.path.dirname(path)
            why = motor.dest_conflict(source, folder)
            if not why and not os.access(folder, os.W_OK):
                why = "Bu klasöre yazma izniniz yok."
            if not why:
                return path
            self._error(why.replace("Kurtarılan dosyalar", "Tarama kaydı"))
            name = os.path.basename(path)

    def save_results(self):
        if self.saving:
            return
        if not self.files or not self.engine or not self.engine.alive():
            self._error("Kaydedilecek tarama sonucu yok.")
            return
        path = self._ask_save_path(
            self.source, self.source_item, "Tarama sonuçlarını nereye kaydedeyim?",
            "Kayıtta bulunan %d dosyanın adı, klasörü ve diskteki yeri olur; dosyaların içeriği olmaz. "
            "Taranan diske kaydedilemez." % len(self.files))
        if path:
            self._send_save(path)

    def _send_save(self, path):
        it = self.source_item
        meta = dict(title=it.title if it else "", subtitle=it.subtitle if it else "", kind=it.kind if it else "",
                    folder=getattr(it, "folder", None), folder_rel=getattr(it, "folder_rel", None),
                    warnings=list(self.warnings))
        self.saving = True
        self.btn_save.set_sensitive(False)
        self._status_before_save = self.lbl_status.get_text()
        self.lbl_status.set_text("Tarama sonuçlarının kopyası kaydediliyor…")
        self.engine.send(cmd="save", path=path, source=self.source, uid=os.getuid(), gid=os.getgid(), meta=meta)

    def _saved(self, e):
        self.saving = False
        self.btn_save.set_sensitive(bool(self.files))
        self.lbl_status.set_text(getattr(self, "_status_before_save", ""))
        if e.get("error"):
            self._error("Tarama kaydedilemedi: %s" % e["error"])
            return
        if not self.session_path:
            self.results_saved = True
        self.lbl_status.set_text("%s · kopyası kaydedildi: %s" % (self.lbl_status.get_text(), e.get("path")))

    def _autosaved(self, e):
        when = time.strftime("%H:%M")
        if e.get("complete"):
            self.results_saved = True
            self.lbl_autosave.set_text("Sonuçlar kaydedildi: %s (%d dosya, %s)" % (e["path"], e["count"], when))
        else:
            self.lbl_autosave.set_text("Tarama sürerken kendiliğinden kaydediliyor: %s · son kayıt %s, %d dosya"
                                       % (e["path"], when, e["count"]))
        self.lbl_autosave.show()

    # ── galeri ──
    def _build_gallery(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.gal = GalleryGrid(self)
        box.pack_start(self.gal, True, True, 0)
        self.gal_lbl = Gtk.Label(wrap=True, xalign=0, margin_start=8, margin_end=8, margin_top=4, margin_bottom=4)
        self.gal_lbl.get_style_context().add_class("dk-dim")
        box.pack_start(self.gal_lbl, False, False, 0)
        return box

    def set_view_mode(self, mode):
        self.view_mode = mode
        if mode == "galeri":
            self._gal_fill()
        else:
            self.gal.set_items([])
            self.gal._last_req = None
            self._request_thumbs([])
        self._update_empty()

    def thumb_wanted(self, fid):
        if fid in self.thumb_failed:
            return False
        r = self.rows.get(fid)
        if r is None or r[C_STATUS] == motor.ST_ZEROED:
            return False
        if r[C_EXT] in VIDEO_EXTS:
            return fid not in self.video_frames or fid not in self.thumb_cache
        return fid not in self.thumb_cache and r[C_EXT] in IMAGE_EXTS and r[C_SIZE] <= 40 * motor.MB

    def _side_parent_key(self, key):
        it = self.side_iters.get(key)
        par = self.side.iter_parent(it) if it is not None else None
        pk = self.side[par][S_KEY] if par is not None else "all"
        return pk if pk.startswith("dir:") else "all"

    def _gal_fill(self, keep_scroll=False):
        """Galeri: süzgeçten geçen fotoğraflar. 'Tüm dosyalar' ya da bir klasör seçiliyken gerçek
        klasörler (DCIM gibi) kutucuk olarak, içine girilir; derin taramanın adsız dosyaları
        klasörsüz, düz akar. Tür / uzantı süzgecinde ya da aramada her şey düz."""
        rows, files = self.rows, self.files
        photos = [fid for fid in self.iter_by_id if rows[fid][C_CAT] in GAL_CATS]
        self.gal_all = photos
        key = self.filter_key
        folders = (key == "all" or key.startswith("dir:")) and not self._flt[2]
        items, direct, groups = [], photos, {}
        base = key[4:] if key.startswith("dir:") else None
        if folders:
            while True:
                groups, direct = {}, []
                for fid in photos:
                    if base is None:
                        e = files[fid]
                        if e["origin"] == "carve":
                            direct.append(fid)
                            continue
                        ck = "dir:" + e["root"]
                    else:
                        rest = rows[fid][C_FKEY][len(base):]
                        if not rest.startswith("/"):
                            direct.append(fid)
                            continue
                        ck = "dir:" + base + "/" + rest[1:].split("/", 1)[0]
                    g = groups.get(ck)
                    if g is None:
                        g = groups[ck] = [0, 0, fid]
                    g[0 if rows[fid][C_CAT] == "Fotoğraf" else 1] += 1
                # tek alt klasörlü ara klasörleri atla (sda1 › Users › ad › … tek tek açılmasın)
                if not direct and len(groups) == 1:
                    base = next(iter(groups))[4:]
                    continue
                break
            if key != "all":
                items.append(("up", self._side_parent_key(key), "Üst klasör"))

            def label(ck):
                it = self.side_iters.get(ck)
                return self.side[it][S_LABEL] if it is not None else ck.rsplit("/", 1)[-1]
            def count(npic, nvid):
                return " · ".join(t for t in ("%d fotoğraf" % npic if npic else "",
                                               "%d video" % nvid if nvid else "") if t)
            tiles = sorted(((label(ck), ck, count(a, b), rep) for ck, (a, b, rep) in groups.items()),
                           key=lambda t: t[0].casefold())
            items += [("dir", ck, lab, n, rep) for lab, ck, n, rep in tiles]
        items += [("file", fid) for fid in direct]
        self.gal_items = direct
        self.gal.set_items(items, keep_scroll)
        self._gal_t, self._gal_n = time.time(), self._photo_n
        if not photos:
            self.gal_lbl.set_text("Bu görünümde fotoğraf ya da video yok. Soldan 'Tüm dosyalar'ı ya da "
                                  "'Dosya türü → Fotoğraf / Video'yu seçin, durum süzgecini değiştirin.")
            return
        where = ("Konum: " + base.replace("/", " › ")) if base else \
            ("Tüm konumlar" if folders else "Düz görünüm (klasörsüz)")
        parts = [where]
        if groups:
            parts.append("%d klasör" % len(groups))
        parts.append("%d öğe burada" % len(direct) if folders else "%d öğe" % len(direct))
        if folders and len(direct) != len(photos):
            parts.append("alt klasörlerle %d" % len(photos))
        if any(rows[f][C_CAT] == "Video" for f in direct[:2000]):
            parts.append("videoların karelerini görmek için fareyi üzerinde gezdirin")
        if self.scanning:
            parts.append("tarama sürüyor, yenileri kendiliğinden eklenir")
        self.gal_lbl.set_text(" · ".join(parts))

    def _gal_open(self, key):
        self._select_side(key)
        self.gal.area.grab_focus()

    def _gal_select(self, fid):
        it = self.iter_by_id.get(fid)
        if it is not None:
            self.view.get_selection().select_iter(it)
        if self.current_id != fid:
            self._show_file(fid)

    def _gal_highlight(self, fid):
        if self.view_mode == "galeri":
            self.gal.area.queue_draw()

    def _request_thumbs(self, ids):
        """Motor, istenen resimleri sırayla geçici klasöre yazar; yeni istek eskisinin yerini alır."""
        first = self._thumb_first
        if first is not None and self.thumb_wanted(first):
            ids = [first] + [i for i in ids if i != first]
        if self.engine and self.engine.alive():
            self.engine.send(cmd="thumbs", ids=ids, dest=self._ensure_tmp() if ids else "", uid=os.getuid(),
                             gid=os.getgid(), source=self.source)

    def _thumb_ready(self, e):
        fid = e.get("id")
        if e.get("path"):
            self.thumb_q.put((fid, e["path"], e))
            return
        if e.get("frames"):
            self.thumb_q.put((fid, None, e))
            return
        if e.get("error") != "atlandı":
            self._thumb_set(fid, None)
            if fid == self.current_id and self.rows.get(fid, [None] * 16)[C_CAT] == "Video":
                self.pv_spinner.stop()
                self.pv_image.set_from_icon_name("video-x-generic", Gtk.IconSize.DIALOG)
                self.pv_info.set_text(self.pv_info.get_text() + "\nVideodan kare alınamadı (%s)."
                                      % e.get("error", "bozuk olabilir"))

    def _thumb_decoder(self):
        """Küçük resimleri arayüzü dondurmadan ayrı iş parçacığında çöz; geçici dosyayı hemen sil."""
        while True:
            fid, path, ev = self.thumb_q.get()
            if ev.get("frames"):  # video: kareler
                frames = []
                for t, p in ev["frames"]:
                    try:
                        with open(p, "rb") as fp:
                            frames.append((t, fp.read()))
                        os.unlink(p)
                    except OSError:
                        pass
                cover = None
                if frames:  # ilk kare çoğu zaman karanlık / jenerik: ikinciyi kapak yap
                    try:
                        cover = pixbuf_from_bytes(frames[min(1, len(frames) - 1)][1], THUMB_W, THUMB_H)
                    except GLib.Error:
                        cover = None
                # normal öncelik: dönen gösterge sürekli yeniden çizim isterken boşta çağrısı bekleyip duruyordu
                GLib.idle_add(self._frames_set, fid, cover, ev.get("duration"), frames, priority=GLib.PRIORITY_DEFAULT)
                continue
            pb = None
            try:
                if "orient" in ev:  # EXIF'e gömülü hazır küçük resim (yönü ana resmin EXIF'inde)
                    pb = exif_thumb_pixbuf(path, ev["orient"], ev.get("aspect"))
                else:
                    pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, THUMB_W, THUMB_H, True)
                    pb = pb.apply_embedded_orientation() or pb
                    w, h = pb.get_width(), pb.get_height()
                    k = min(THUMB_W / w, THUMB_H / h)  # döndürülen dikey fotoğraf kutucuktan taşmasın
                    if k < 1:
                        pb = pb.scale_simple(max(1, round(w * k)), max(1, round(h * k)),
                                             GdkPixbuf.InterpType.BILINEAR)
            except GLib.Error:
                pb = None
            try:
                os.unlink(path)
            except OSError:
                pass
            GLib.idle_add(self._thumb_set, fid, pb, priority=GLib.PRIORITY_DEFAULT)

    def _frames_set(self, fid, cover, dur, frames):
        if fid not in self.rows:
            return False
        if not frames:
            return self._thumb_set(fid, None)
        self.video_frames[fid] = (dur, frames)
        while len(self.video_frames) > VIDEO_CACHE:
            self.video_frames.popitem(last=False)
        if fid == self._thumb_first:
            self._thumb_first = None
        if fid == self.current_id:
            self._pane_frames(fid)
        return self._thumb_set(fid, cover)

    def _thumb_set(self, fid, pb):
        if fid not in self.rows:
            return False
        if pb is not None:
            self.thumb_cache[fid] = pb
            self.thumb_cache.move_to_end(fid)
            while len(self.thumb_cache) > THUMB_CACHE:
                self.thumb_cache.popitem(last=False)
        else:
            self.thumb_failed.add(fid)
        if self.view_mode == "galeri":
            self.gal.area.queue_draw()
        return False

    def _reset_results(self):
        self.rows.clear()
        self.iter_by_id = {}
        self.store = Gtk.ListStore(*ROW_TYPES)
        self.view.set_model(self.store)
        self._dirty_sort = False
        self.results_saved = False
        self.gal_items, self.gal_all = [], []
        self._photo_n = 0
        self.thumb_cache.clear()
        self.thumb_failed.clear()
        self.video_frames.clear()
        self._thumb_first = None
        self.gal.set_items([])
        self.gal._last_req = None
        self.side.clear()
        self.files.clear()
        self.selected.clear()
        self.preview_paths.clear()
        self.preview_pending.clear()
        self.verify_asked.clear()
        if getattr(self, "verifying", False):
            self.verifying = False
            self.btn_verify.set_label("Görünenleri doğrula")
        self.pending_open.clear()
        self.side_iters = {}
        self.side_counts = {}
        self.side_dirty = set()
        self.filter_key = "all"
        self._update_flt()
        self.focus_done = False
        self.fs_roots = set()
        self.warnings = []
        self.lbl_warn.set_text("")
        self.lbl_warn.hide()
        self.progress.set_fraction(0)
        self._preview_empty()
        it = self.side.append(None, ["Tüm dosyalar", "all", 0, "view-list-symbolic", 700])
        self.side_iters["all"] = it
        self.side_counts["all"] = 0
        self.hdr_loc = self.side.append(None, ["Dosya konumu", "hdr", 0, "folder-symbolic", 700])
        self.hdr_type = self.side.append(None, ["Dosya türü", "hdr", 0, "view-grid-symbolic", 700])
        self.side_view.get_selection().select_iter(it)
        self._update_footer()
        self._update_empty()

    def _side_node(self, key, label, parent, icon, weight=400):
        it = self.side_iters.get(key)
        if it is None:
            it = self.side.append(parent, [label, key, 0, icon, weight])
            self.side_iters[key] = it
            self.side_counts[key] = 0
            path = self.side.get_path(parent) if parent else None
            if path is not None and len(path) <= 2:
                self.side_view.expand_row(path, False)
            if self.source_item.kind == "folder" and not self.focus_done and key.startswith("dir:"):
                want = self._focus_keys()
                if key in want:
                    self.focus_done = True
                    GLib.idle_add(self._select_side, key)
        return it

    def _focus_keys(self):
        it = self.source_item
        keys = set()
        for root in self.fs_roots:
            keys.add("dir:" + root + (it.folder_rel or ""))
        keys.add("dir:Çöp kutusu" + it.folder)
        return keys

    def _select_side(self, key):
        it = self.side_iters.get(key)
        if it:
            path = self.side.get_path(it)
            self.side_view.expand_to_path(path)
            self.side_view.get_selection().select_iter(it)
            self.side_view.scroll_to_cell(path, None, False, 0, 0)
        return False

    def _count(self, key, n=1):
        self.side_counts[key] = self.side_counts.get(key, 0) + n
        self.side_dirty.add(key)

    def _add_file(self, e):
        fid = e["id"]
        self.files[fid] = e
        origin, root, d = e["origin"], e["root"], e["dir"] or ""
        cat, ext = e["cat"], e["ext"] or ""
        if origin == "carve":
            fkey = "Derin tarama (adsız)"
            loc = "Derin tarama"
            rk = "dir:" + fkey
            self._side_node(rk, fkey, self.hdr_loc, "system-search-symbolic")
            self._count(rk)
        else:
            fkey = root + d
            loc = fkey
            rk = "dir:" + root
            icon = "user-trash-symbolic" if origin == "trash" else "drive-harddisk-symbolic"
            parent = self._side_node(rk, root, self.hdr_loc, icon)
            self._count(rk)
            acc = root
            for part in [p for p in d.split("/") if p]:
                acc += "/" + part
                k = "dir:" + acc
                parent = self._side_node(k, part, parent, "folder-symbolic")
                self._count(k)
        ck = "cat:" + cat
        cit = self._side_node(ck, cat, self.hdr_type, CAT_ICON.get(cat, "text-x-generic"))
        self._count(ck)
        ek = "ext:" + ext
        self._side_node(ek, ext.upper() or "(uzantısız)", cit, CAT_ICON.get(cat, "text-x-generic"))
        self._count(ek)
        self._count("all")
        st = e["status"]
        row = [fid, False, e["name"], float(e["size"]), fmt_size(e["size"]),
               "%s (%s)" % (ext.upper(), cat) if ext else cat, float(e["mtime"] or 0),
               fmt_date(e["mtime"]), loc, STATUS_TEXT.get(st, st), st, cat, ext,
               fkey, CAT_ICON.get(cat, "text-x-generic"), origin]
        self.rows[fid] = row
        if cat == "Fotoğraf":
            self._photo_n += 1
        if self._passes(row):
            self.iter_by_id[fid] = self.store.insert_with_valuesv(-1, ALL_COLS, row)
            if self.sort_col is not None:
                self._dirty_sort = True

    def _flush_side(self):
        for k in self.side_dirty:
            it = self.side_iters.get(k)
            if it:
                self.side[it][S_COUNT] = self.side_counts[k]
        self.side_dirty.clear()

    def _drain(self):
        eng = self.engine
        if not eng:
            return True
        n = 0
        while n < 3000:
            try:
                e = eng.events.get_nowait()
            except queue.Empty:
                break
            n += 1
            try:
                self._handle(e)
            except Exception:  # tek bir olay döngüyü durdurmasın (zamanlayıcı ölür, pencere donar)
                import traceback
                traceback.print_exc()
                self._warn("Bir sonuç gösterilemedi (iç hata); ayrıntı oturum günlüğünde.")
        if n:
            self._flush_side()
            self._update_empty()
            self.btn_save.set_sensitive(bool(self.files) and not self.saving)
        # tarama sürerken yeni satırlar sona eklenir; sıralama seyrek yenilenir (80 bin satır ~1 sn)
        if self._dirty_sort and time.time() - self._last_rebuild > max(8.0, 30 * self._rebuild_cost):
            self._rebuild(gallery=False)
        if (self.view_mode == "galeri" and self._photo_n != self._gal_n and time.time() - self._gal_t > 2.5
                and not self._dirty_sort):
            self._gal_fill(keep_scroll=True)  # sonsuz kaydırma: yeni bulunanlar sona eklenir
        if self.scanning and self.progress.get_fraction() == 0 and not getattr(self, "_deep", False):
            self.progress.pulse()
        return True

    def _handle(self, e):
        ev = e.get("ev")
        if ev == "ready":
            if self.scanning:
                self.lbl_status.set_text("Taranıyor…")
        elif ev == "volume":
            if e.get("named"):
                self.fs_roots.add(e["root"])
            elif self.source_item.kind == "folder" and e.get("fs", "").startswith("ext"):
                self._warn("Bu klasör bir %s bölümünde: silinen dosyaların adı ve klasörü bulunamaz. "
                           "Derin tarama sonuçları soldaki 'Dosya türü' altında." % e["fs"])
        elif ev == "file":
            self._add_file(e)
        elif ev == "phase":
            self._deep = e.get("fraction") is not None
            if e.get("fraction") is not None:
                fr = e["fraction"]
                self.progress.set_fraction(fr)
                if getattr(self, "_fr0", None) is None:  # devam eden taramada başlangıç oranı
                    self._fr0, self._t0 = fr, time.time()
                el = time.time() - self._t0
                eta = ""
                if fr - self._fr0 > 0.01:
                    eta = " · kalan ~%s" % fmt_dur(el * (1 - fr) / (fr - self._fr0))
                self.lbl_status.set_text("Derin tarama: %%%d · %s / %s%s · %d dosya bulundu" % (
                    fr * 100, fmt_size(e.get("done", 0)), fmt_size(e.get("total", 0)), eta, len(self.files)))
            else:
                self.lbl_status.set_text("%s · %d dosya bulundu" % (e.get("text", ""), len(self.files)))
        elif ev == "warning":
            self._warn(e["message"])
        elif ev == "error":
            self._warn(e["message"])
        elif ev == "done":
            self.scanning = False
            self._deep = False
            self.btn_stop.hide()
            self.progress.set_fraction(1.0)
            if e.get("loaded"):
                meta = getattr(self, "loaded_meta", {}) or {}
                self.scan_took = meta.get("scan_took") or 0
                self.results_saved = True
                self.lbl_status.set_text("Kayıtlı tarama açıldı: %d dosya · kaydedilme %s%s%s" % (
                    len(self.files), fmt_date(getattr(self, "loaded_saved", None)),
                    " · tarama %s sürmüştü" % fmt_dur(self.scan_took) if self.scan_took else "",
                    " · tarama durdurulmuştu, 'Taramaya devam et' ile sürdürebilirsiniz"
                    if not self.loaded_progress.get("complete", True) else ""))
            else:
                word = "Tarama durduruldu" if e.get("stopped") else "Tarama bitti"
                self.scan_took = time.time() - self.t_scan
                sk = e.get("skipped") or {}
                skipped = ", ".join(t for t in (
                    "%d küçük görsel" % sk["küçük"] if sk.get("küçük") else "",
                    "%d başka türde dosya" % sk["tür"] if sk.get("tür") else "",
                    "%d klasör dışı dosya" % sk["klasör"] if sk.get("klasör") else "") if t)
                self.lbl_status.set_text("%s: %d dosya bulundu · %s%s" % (
                    word, len(self.files), fmt_dur(self.scan_took), " · atlanan: " + skipped if skipped else ""))
            self.btn_save.set_sensitive(bool(self.files) and not e.get("loaded"))
            if self._dirty_sort:
                self._rebuild()
            if self.view_mode == "galeri":
                self._gal_fill(keep_scroll=True)
            self._update_empty()
        elif ev == "autosaved":
            self._autosaved(e)
        elif ev == "autosave_error":
            self._warn("Tarama kaydı yazılamıyor (%s): %s" % (e.get("path"), e.get("error")))
        elif ev == "resumed":
            self.lbl_status.set_text("Kaldığı yerden devam ediliyor: %d dosya kayıttan yüklendi" % e["count"])
        elif ev == "loaded":
            self.loaded_progress = e.get("progress") or {}
            if not self.loaded_progress.get("complete", True):
                self.btn_resume.show()
            self.loaded_meta, self.loaded_saved = e.get("meta") or {}, e.get("saved")
            for w in (self.loaded_meta.get("warnings") or []):
                self._warn(w)
        elif ev == "saved":
            self._saved(e)
        elif ev == "thumb":
            self._thumb_ready(e)
        elif ev == "verified":
            self._verified(e)
        elif ev == "verify_done":
            self._verify_done(e)
        elif ev == "repair_done":
            self._repair_done(e)
        elif ev == "salvage_progress":
            w = getattr(self, "salvage_dlg", None)
            if w and e.get("total"):
                w.bar.set_fraction(e["done"] / e["total"])
                w.bar.set_text("%d / %d anahtar kare" % (e["done"], e["total"]))
        elif ev == "salvage_done":
            self._salvage_done(e)
        elif ev == "rec_progress":
            if self.progress_dlg:
                self.progress_dlg.bar.set_fraction(e["fraction"])
        elif ev == "rec_done":
            if e.get("preview"):
                self._preview_ready(e)
            else:
                self._recover_done(e)
        elif ev == "exit":
            self._engine_exit(e.get("code"))

    def _engine_exit(self, code):
        eng = self.engine
        self.engine = None
        was_busy = self.scanning or self.recovering
        self.scanning = False
        self.btn_stop.hide()
        if self.progress_dlg:
            self.progress_dlg.destroy()
            self.progress_dlg = None
            self.recovering = False
        if not was_busy:
            return
        if eng and eng.as_root and code in (126, 127):
            self.lbl_status.set_text("Yetki verilmedi: disk okunamadı.")
            self.stack.set_visible_child_name("kaynak")
            self._error("Diski okumak için yönetici şifresi gerekiyor; işlem iptal edildi.")
        else:
            tail = "\n".join((eng.err_tail if eng else [])[-6:])
            self.lbl_status.set_text("Tarama süreci beklenmedik şekilde kapandı.")
            self._error("Tarama süreci kapandı (çıkış kodu %s).\n\n%s" % (code, tail))

    def _warn(self, msg):
        if msg in self.warnings:
            return
        self.warnings.append(msg)
        self.lbl_warn.set_text("\n".join("⚠ " + w for w in self.warnings[-4:]))
        self.lbl_warn.show()

    def _update_empty(self):
        if self.rows:
            if self.center_stack.get_visible_child_name() != self.view_mode:
                self.center_stack.set_visible_child_name(self.view_mode)
            return
        if self.scanning:
            self.empty.set_text("Taranıyor… Bulunan dosyalar burada listelenecek.")
        else:
            self.empty.set_markup(
                "<b>Silinmiş dosya bulunamadı.</b>\n\nSSD'lerde silinen dosyalar TRIM ile kısa sürede kalıcı "
                "olarak silinir.\nUSB bellek ve hafıza kartlarında derin tarama daha çok sonuç verir.")
        self.center_stack.set_visible_child_name("bos")

    # ── süzme / seçim ──
    def _update_flt(self):
        px = (self.cfg.get("min_image_px") or 256) if self.chk_hide_small.get_active() else 0
        self._flt = (self.filter_key, self.cmb_status.get_active(), self.search.get_text().strip().casefold(), px)

    def _on_hide_small(self, b):
        self.cfg["hide_small"] = b.get_active()
        save_config(self.cfg, self.source)
        self.refilter()

    def _passes(self, r):
        key, mode, q, small = self._flt
        if small and r[C_CAT] == "Fotoğraf":
            e = self.files[r[C_ID]]
            w, h = e.get("w"), e.get("h")
            if (max(w, h) < small) if (w and h) else (r[C_SIZE] < SMALL_BYTES and r[C_EXT] in IMAGE_EXTS):
                return False
        if key not in ("all", "hdr"):
            if key.startswith("dir:"):
                fk, want = r[C_FKEY], key[4:]
                if fk != want and not fk.startswith(want + "/"):
                    return False
            elif key.startswith("cat:"):
                if r[C_CAT] != key[4:]:
                    return False
            elif key.startswith("ext:"):
                if r[C_EXT] != key[4:]:
                    return False
        st = r[C_STATUS]
        if mode == 1 and st not in (motor.ST_OK, motor.ST_VERIFIED):
            return False
        if mode == 2 and st == motor.ST_ZEROED:
            return False
        if q and q not in r[C_NAME].casefold():
            return False
        return True

    def _rebuild(self, gallery=True):
        """Görünen listeyi baştan kur: süz, sırala, yeni ListStore'a toplu ekle (görünüme bağlı değilken)."""
        t = time.perf_counter()
        rows = [r for r in self.rows.values() if self._passes(r)]
        c = self.sort_col
        if c is not None:
            rows.sort(key=(lambda r: r[c].casefold()) if c in TEXT_SORT else (lambda r: r[c]),
                      reverse=self.sort_desc)
        store = Gtk.ListStore(*ROW_TYPES)
        ins = store.insert_with_valuesv
        self.iter_by_id = {r[C_ID]: ins(-1, ALL_COLS, r) for r in rows}
        self.store = store
        self.view.set_model(store)
        for col, sid in self.sort_columns:
            col.set_sort_indicator(sid == c)
            if sid == c:
                col.set_sort_order(Gtk.SortType.DESCENDING if self.sort_desc else Gtk.SortType.ASCENDING)
        cur = self.current_id
        if cur in self.iter_by_id:
            path = store.get_path(self.iter_by_id[cur])
            self.view.get_selection().select_path(path)
            self.view.scroll_to_cell(path, None, True, 0.4, 0)
        self._dirty_sort = False
        self._last_rebuild = time.time()
        self._rebuild_cost = time.perf_counter() - t
        if gallery and self.view_mode == "galeri":
            self._gal_fill()

    def _on_header(self, col, sid):
        if self.sort_col == sid:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col, self.sort_desc = sid, sid in (C_SIZE, C_MTIME)  # boyut / tarih: büyükten küçüğe
        self._rebuild()

    def refilter(self):
        self._update_flt()
        self._rebuild()

    def _on_side_changed(self, sel):
        m, it = sel.get_selected()
        if it is None:
            return
        self.filter_key = m[it][S_KEY]
        self.refilter()

    def _on_toggled(self, cell, path):
        it = self.store.get_iter(Gtk.TreePath.new_from_string(path))
        fid = self.store[it][C_ID]
        self._set_checked(fid, not self.rows[fid][C_CHECK])
        self._update_footer()

    def _set_checked(self, fid, val):
        row = self.rows.get(fid)
        if row is None or row[C_CHECK] == val:
            return
        row[C_CHECK] = val
        it = self.iter_by_id.get(fid)
        if it is not None:
            self.store.set_value(it, C_CHECK, val)
        if val:
            self.selected[fid] = int(row[C_SIZE])
        else:
            self.selected.pop(fid, None)
        if self.view_mode == "galeri":
            self.gal.area.queue_draw()

    def select_visible(self, val):
        ids = self.gal_all if self.view_mode == "galeri" else list(self.iter_by_id)
        for fid in ids:
            self._set_checked(fid, val)
        self._update_footer()

    def _update_footer(self):
        n = len(self.selected)
        self.btn_recover.set_sensitive(n > 0 and not self.recovering)
        if n:
            self.lbl_sel.set_markup("<b>%d dosya seçili</b> · %s" % (n, fmt_size(sum(self.selected.values()))))
        else:
            self.lbl_sel.set_text("Kurtarmak istediğiniz dosyaları soldaki kutucuklarla işaretleyin.")

    # ── önizleme ──
    def _preview_empty(self):
        self.current_id = None
        self.pv_image.set_from_icon_name("edit-find-symbolic", Gtk.IconSize.DIALOG)
        self.pv_name.set_markup("<b>Önizleme</b>")
        self.pv_info.set_text("Listeden bir dosya seçin.")
        self.btn_open.set_sensitive(False)
        self.pv_spinner.stop()
        self._clear_pane_frames()

    def _clear_pane_frames(self):
        for c in self.pv_frames.get_children():
            c.destroy()
        self.pv_frames.hide()

    def _pane_frames(self, fid):
        """Sağ panel: büyük kare + altında tüm kareler (zamanlarıyla)."""
        dur, frames = self.video_frames[fid]
        self.video_frames.move_to_end(fid)
        self.pv_spinner.stop()
        self._clear_pane_frames()
        sw = (PANE_W - 30) // 3
        for i, (t, data) in enumerate(frames):
            try:
                small = pixbuf_from_bytes(data, sw, sw * 3 // 4)
            except GLib.Error:
                continue
            img = Gtk.Image.new_from_pixbuf(small)
            ev = Gtk.EventBox()
            ev.add(img)
            ev.set_tooltip_text("%s / %s" % (fmt_clock(t), fmt_clock(dur)) if dur else "Kare %d" % (i + 1))
            ev.connect("button-press-event", lambda w, e, d=data, f=fid: self._pane_big(f, d))
            self.pv_frames.add(ev)
        if len(frames) > 1:
            for c in self.pv_frames.get_children():  # no_show_all: show_all() alt öğeleri göstermez
                c.show_all()
            self.pv_frames.show()
        self._pane_big(fid, frames[min(1, len(frames) - 1)][1])
        if dur and "Süre:" not in self.pv_info.get_text():
            self.pv_info.set_markup(self.pv_info.get_label() + "\nSüre: " + fmt_clock(dur)
                                    + (" · aşağıdaki karelere tıklayın" if len(frames) > 1 else ""))

    def _pane_big(self, fid, data):
        if fid != self.current_id:
            return False
        try:
            self.pv_image.set_from_pixbuf(pixbuf_from_bytes(data, PANE_W, PANE_H))
        except GLib.Error:
            self.pv_image.set_from_icon_name("video-x-generic", Gtk.IconSize.DIALOG)
        return True

    def _on_row_changed(self, sel):
        m, it = sel.get_selected()
        if it is None:
            return
        fid = m[it][C_ID]
        if fid == self.current_id:  # aynı satır için tekrar gelen sinyal
            return
        self._show_file(fid)

    def _show_file(self, fid):
        e = self.files.get(fid)
        if not e:
            return
        self.current_id = fid
        self._gal_highlight(fid)
        self.pv_name.set_markup("<b>%s</b>" % GLib.markup_escape_text(e["name"]))
        st = e["status"]
        lines = ["Boyut: %s" % fmt_size(e["size"]),
                 "Tür: %s" % ((e["ext"] or "?").upper() + " · " + e["cat"]),
                 "Tarih: %s" % (fmt_date(e["mtime"]) or "bilinmiyor"),
                 *(["Ölçü: %d × %d piksel" % (e["w"], e["h"])] if e.get("w") and e.get("h") else []),
                 "Konum: %s" % ("Derin tarama (asıl adı ve klasörü bilinmiyor)" if e["origin"] == "carve"
                                else (e["root"] + (e["dir"] or "/")))]
        self._pane_lines = lines
        self._set_pane_info(e)
        if (e["ext"] or "").lower() in motor.VERIFIERS and not e.get("chk") and self.engine \
                and self.engine.alive() and fid not in self.verify_asked:
            self.verify_asked.add(fid)
            self.engine.send(cmd="verify", ids=[fid], front=True, source=self.source)
        recoverable = st != motor.ST_ZEROED
        self.btn_open.set_sensitive(recoverable and e["size"] <= 1024 * motor.MB)
        self._update_repair_btn(e)
        icon = CAT_ICON.get(e["cat"], "text-x-generic")
        self.pv_image.set_from_icon_name(icon, Gtk.IconSize.DIALOG)
        self.pv_spinner.stop()
        self._clear_pane_frames()
        if e["ext"] in VIDEO_EXTS and recoverable:
            if fid in self.video_frames:
                self._pane_frames(fid)
            elif fid not in self.thumb_failed:
                self.pv_spinner.start()
                self._thumb_first = fid
                if self.view_mode == "galeri":
                    self.gal._last_req = None
                    self.gal._want_thumbs()
                else:
                    self._request_thumbs([])
            return
        if fid in self.preview_paths:
            self._show_thumb(fid)
        elif recoverable and e["ext"] in IMAGE_EXTS and e["size"] <= 40 * motor.MB:
            GLib.timeout_add(250, self._auto_preview, fid)

    def _set_pane_info(self, e):
        st = e["status"]
        info = GLib.markup_escape_text("\n".join(self._pane_lines))
        info += '\nDurum: <span foreground="%s">%s</span>' % (STATUS_COLOR.get(st, "#888"),
                                                               GLib.markup_escape_text(STATUS_TEXT.get(st, st)))
        if e.get("chk"):
            info += "\nDoğrulama: " + GLib.markup_escape_text(e["chk"])
        elif (e["ext"] or "").lower() in motor.VERIFIERS:
            info += '\n<span foreground="#888">Doğrulama: denetleniyor…</span>'
        if e.get("note"):
            info += "\n" + GLib.markup_escape_text(e["note"])
        self.pv_info.set_markup(info)

    def _update_repair_btn(self, e):
        can = ((e["ext"] or "").lower() in REPAIR_EXTS and e["status"] in (motor.ST_CORRUPT, motor.ST_PARTIAL)
               and e["status"] != motor.ST_ZEROED)
        self.btn_repair.set_visible(can)
        self.btn_salvage.set_visible(can)

    def _choose_ref(self):
        """Örnek video seçtir; seçilen yol ya da None."""
        dlg = Gtk.FileChooserDialog(title="Örnek video: aynı telefon / kamerayla çekilmiş sağlam bir video",
                                    transient_for=self.get_toplevel(), action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("Vazgeç", Gtk.ResponseType.CANCEL, "Seç", Gtk.ResponseType.OK)
        flt = Gtk.FileFilter()
        flt.set_name("Videolar (MP4, MOV)")
        for pat in ("*.mp4", "*.MP4", "*.mov", "*.MOV", "*.m4v", "*.3gp"):
            flt.add_pattern(pat)
        dlg.add_filter(flt)
        resp = dlg.run()
        ref = dlg.get_filename()
        dlg.destroy()
        return ref if resp == Gtk.ResponseType.OK and ref else None

    def repair_current(self):
        fid = self.current_id
        e = self.files.get(fid)
        if e is None or not self.engine or not self.engine.alive():
            return
        top = self.get_toplevel()
        ref = self._choose_ref()
        if not ref:
            return
        d = DestDialog(top, e["size"], 1, self.source)
        d.ok.set_label("Onar")
        resp = d.run()
        target = d.target()
        d.destroy()
        if resp != Gtk.ResponseType.OK or not target:
            return
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as err:
            self._error("Klasör oluşturulamadı: %s" % err.strerror)
            return
        w = Gtk.Dialog(title="Video onarılıyor", transient_for=top, modal=True)
        box = w.get_content_area()
        box.set_border_width(14)
        box.set_spacing(10)
        box.add(Gtk.Label(label="%s onarılıyor…\nÖrnek: %s" % (e["name"], os.path.basename(ref)), xalign=0))
        w.bar = Gtk.ProgressBar()
        box.add(w.bar)
        w.add_button("İptal", Gtk.ResponseType.CANCEL)
        w.connect("response", lambda *_: self.engine and self.engine.send(cmd="cancel"))
        w.connect("delete-event", lambda *_: True)
        w.show_all()
        w.timer = GLib.timeout_add(150, lambda: (w.bar.pulse(), True)[1])
        self.repair_dlg = w
        self.engine.send(cmd="repair", id=fid, ref=ref, dest=target, uid=os.getuid(), gid=os.getgid(),
                         source=self.source)

    def _repair_done(self, e):
        w = getattr(self, "repair_dlg", None)
        if w:
            GLib.source_remove(w.timer)
            w.destroy()
            self.repair_dlg = None
        if e.get("error"):
            self._error("Video onarılamadı: %s" % e["error"])
            return
        path = e.get("path") or ""
        msg = "<b>Video onarıldı.</b>\n%s · %d NAL birimi%s" % (
            e.get("codec", ""), e.get("nals", 0),
            " · %s ses / bozuk veri atlandı" % fmt_size(e["skipped"]) if e.get("skipped") else "")
        if e.get("chk"):
            msg += "\nDoğrulama: " + GLib.markup_escape_text(e["chk"])
        if e.get("note"):
            msg += "\n<b>Not:</b> " + GLib.markup_escape_text(e["note"])
        msg += "\nSes kurtarılmadı (yalnızca görüntü).\n\n" + GLib.markup_escape_text(path)
        d = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True, message_type=Gtk.MessageType.INFO,
                              buttons=Gtk.ButtonsType.NONE)
        d.set_markup(msg)
        d.add_button("Tamam", Gtk.ResponseType.CLOSE)
        d.add_button("Videoyu aç", Gtk.ResponseType.ACCEPT)
        if d.run() == Gtk.ResponseType.ACCEPT and path:
            self._launch(path)
        d.destroy()

    def salvage_current(self, ref=None, target=None):
        fid = self.current_id
        e = self.files.get(fid)
        if e is None or not self.engine or not self.engine.alive():
            return
        top = self.get_toplevel()
        if target is None:
            d = DestDialog(top, e["size"], 1, self.source)
            d.ok.set_label("Kareleri kurtar")
            resp = d.run()
            target = d.target()
            d.destroy()
            if resp != Gtk.ResponseType.OK or not target:
                return
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as err:
            self._error("Klasör oluşturulamadı: %s" % err.strerror)
            return
        w = Gtk.Dialog(title="Kareler kurtarılıyor", transient_for=top, modal=True)
        box = w.get_content_area()
        box.set_border_width(14)
        box.set_spacing(10)
        box.add(Gtk.Label(label="%s içindeki anahtar kareler aranıyor…%s" % (
            e["name"], "\nÖrnek: %s" % os.path.basename(ref) if ref else ""), xalign=0))
        w.bar = Gtk.ProgressBar(show_text=True)
        w.bar.set_text("Video taranıyor…")
        box.add(w.bar)
        w.add_button("Durdur", Gtk.ResponseType.CANCEL)
        w.connect("response", lambda *_: self.engine and self.engine.send(cmd="cancel"))
        w.connect("delete-event", lambda *_: True)
        w.show_all()
        self.salvage_dlg, self._salvage_req = w, (fid, target)
        self.engine.send(cmd="salvage", id=fid, ref=ref, dest=target, uid=os.getuid(), gid=os.getgid(),
                         source=self.source)

    def _salvage_done(self, e):
        w = getattr(self, "salvage_dlg", None)
        if w:
            w.destroy()
            self.salvage_dlg = None
        top = self.get_toplevel()
        if e.get("error"):
            if "örnek video" not in e["error"]:
                self._error("Kareler kurtarılamadı: %s" % e["error"])
                return
            d = Gtk.MessageDialog(transient_for=top, modal=True, message_type=Gtk.MessageType.WARNING,
                                  buttons=Gtk.ButtonsType.NONE, text="Kareler kurtarılamadı")
            d.format_secondary_text(e["error"])
            d.add_button("Vazgeç", Gtk.ResponseType.CANCEL)
            d.add_button("Örnek video seç…", Gtk.ResponseType.ACCEPT)
            resp = d.run()
            d.destroy()
            fid, target = getattr(self, "_salvage_req", (None, None))
            if resp == Gtk.ResponseType.ACCEPT and fid == self.current_id:
                ref = self._choose_ref()
                if ref:
                    self.salvage_current(ref, target)
            return
        path = e.get("path") or ""
        msg = "<b>%d kare kurtarıldı.</b>\n%s · %d anahtar kare bulundu%s\nAyarlar: %s" % (
            e.get("saved", 0), e.get("codec", ""), e.get("keys", 0),
            " · %d tanesi kısmen bozuk" % e["partial"] if e.get("partial") else "",
            GLib.markup_escape_text(e.get("params", "")))
        msg += ("\nYalnızca anahtar kareler kurtarılabilir; aradaki kareler öncekilere dayandığı için tek "
                "başına çözülemez.\n\n" + GLib.markup_escape_text(path))
        d = Gtk.MessageDialog(transient_for=top, modal=True, message_type=Gtk.MessageType.INFO,
                              buttons=Gtk.ButtonsType.NONE)
        d.set_markup(msg)
        d.add_button("Tamam", Gtk.ResponseType.CLOSE)
        d.add_button("Klasörü aç", Gtk.ResponseType.ACCEPT)
        if d.run() == Gtk.ResponseType.ACCEPT and path:
            self._launch(path)
        d.destroy()

    def verify_visible(self):
        if self.verifying:
            self.engine.send(cmd="verify", ids=[], source=self.source)
            return
        if not self.engine or not self.engine.alive():
            return
        ids = [r[C_ID] for r in self.store]
        if self.view_mode == "galeri":
            ids = [i for i in self.gal_items]
        todo = [i for i in ids if (self.files[i]["ext"] or "").lower() in motor.VERIFIERS
                and not self.files[i].get("chk")]
        if not todo:
            self.lbl_status.set_text("Görünenler arasında denetlenecek dosya yok (desteklenen türler: "
                                     "JPEG, PNG, GIF, MP4/MOV, MP3, PDF, ZIP ve Office belgeleri; "
                                     "denetlenmiş olanlar atlanır).")
            return
        self.verifying = True
        self._verify_n = [0, 0, len(todo)]  # sağlam, bozuk, toplam
        self.btn_verify.set_label("Doğrulamayı durdur")
        self.engine.send(cmd="verify", ids=todo, source=self.source)

    def _verified(self, e):
        fid = e.get("id")
        f = self.files.get(fid)
        if f is None or not e.get("status"):
            return
        f["status"], f["chk"] = e["status"], e.get("chk")
        r = self.rows.get(fid)
        if r is not None:
            r[C_STATUS], r[C_STATUS_T] = e["status"], STATUS_TEXT.get(e["status"], e["status"])
            it = self.iter_by_id.get(fid)
            if it is not None:
                self.store.set(it, [C_STATUS, C_STATUS_T], [r[C_STATUS], r[C_STATUS_T]])
        if fid == self.current_id and getattr(self, "_pane_lines", None):
            self._set_pane_info(f)
            self._update_repair_btn(f)
        if "done" in e and self.verifying:
            n = self._verify_n
            n[0] += e["status"] == motor.ST_VERIFIED
            n[1] += e["status"] == motor.ST_CORRUPT
            self.lbl_status.set_text("Doğrulanıyor: %d / %d · sağlam %d · bozuk %d" % (
                e["done"], e["total"], n[0], n[1]))
        if self.view_mode == "galeri":
            self.gal.area.queue_draw()

    def _verify_done(self, e):
        if not self.verifying:
            return
        self.verifying = False
        self.btn_verify.set_label("Görünenleri doğrula")
        n = self._verify_n
        self.lbl_status.set_text("Doğrulama %s: sağlam %d · bozuk %d%s" % (
            "durduruldu" if e.get("stopped") else "bitti", n[0], n[1],
            " · bozukları görmek için 'Durum' sütununa göre sıralayın" if n[1] else ""))

    def _auto_preview(self, fid):
        if fid == self.current_id and fid not in self.preview_paths:
            self._request_preview(fid)
        return False

    def _ensure_tmp(self):
        if not self.tmpdir:
            base = os.environ.get("XDG_RUNTIME_DIR") or "/dev/shm"
            clean_stale_tmp(base)
            self.tmpdir = tempfile.mkdtemp(prefix=TMP_PREFIX, dir=base)
            with open(os.path.join(self.tmpdir, ".pid"), "w") as fp:
                fp.write(str(os.getpid()))
        return self.tmpdir

    def _trim_previews(self, need):
        """Önizleme klasörü PREVIEW_LIMIT'i aşmasın: en eski önizlemeleri sil (şu an gösterilen hariç)."""
        sizes = {}
        for fid, path in self.preview_paths.items():
            try:
                sizes[fid] = os.path.getsize(path) + (os.path.getsize(path + ".kare.png")
                                                       if os.path.exists(path + ".kare.png") else 0)
            except OSError:
                sizes[fid] = 0
        total = sum(sizes.values())
        for fid in list(self.preview_paths):
            if total + need <= PREVIEW_LIMIT:
                break
            if fid == self.current_id:
                continue
            path = self.preview_paths.pop(fid)
            for q in (path, path + ".kare.png"):
                try:
                    os.unlink(q)
                except OSError:
                    pass
            total -= sizes.get(fid, 0)

    def _request_preview(self, fid):
        if not self.engine or not self.engine.alive():
            return
        self.pv_spinner.start()
        if fid in self.preview_pending:  # zaten istendi; yanıt gelince gösterilir
            return
        e = self.files.get(fid)
        self._trim_previews(e["size"] if e else 0)
        self.preview_pending.add(fid)
        self.engine.send(cmd="preview", ids=[fid], dest=self._ensure_tmp(), uid=os.getuid(), gid=os.getgid(),
                         source=self.source)

    def _preview_ready(self, e):
        fid = e.get("id")
        self.preview_pending.discard(fid)
        if e.get("path") and fid is not None:
            self.preview_paths[fid] = e["path"]
        err = None
        if not e.get("path"):
            err = e.get("error") or "; ".join(e.get("errors") or []) or "bilinmeyen hata"
        if fid == self.current_id:
            self.pv_spinner.stop()
            if err:
                self.pv_info.set_text(self.pv_info.get_text() + "\nÖnizleme yapılamadı: " + err)
            else:
                self._show_thumb(fid)
        if fid in self.pending_open:
            self.pending_open.discard(fid)
            if fid in self.preview_paths:
                self._launch(self.preview_paths[fid])
            elif err:
                self._error("Önizleme açılamadı: " + err)

    def _show_thumb(self, fid):
        path = self.preview_paths.get(fid)
        e = self.files.get(fid)
        if not path or not e:
            return
        if e["ext"] in IMAGE_EXTS:
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 280, 210, True)
                self.pv_image.set_from_pixbuf(pb)
            except GLib.Error:
                self.pv_image.set_from_icon_name("image-missing", Gtk.IconSize.DIALOG)
                self.pv_info.set_text(self.pv_info.get_text() + "\nResim açılamadı: dosya bozuk olabilir.")
        elif e["ext"] in VIDEO_EXTS and shutil.which("ffmpeg"):
            thumb = path + ".kare.png"

            def work():
                ok = False
                for ss in ("1", "0"):
                    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", ss, "-i", path, "-frames:v", "1",
                                        "-vf", "scale=280:-1", thumb], capture_output=True, timeout=30)
                    if r.returncode == 0 and os.path.exists(thumb):
                        ok = True
                        break
                GLib.idle_add(done, ok, priority=GLib.PRIORITY_DEFAULT)

            def done(ok):
                if fid != self.current_id:
                    return False
                if ok:
                    try:
                        self.pv_image.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(thumb, 280, 210, True))
                    except GLib.Error:
                        ok = False
                if not ok:
                    self.pv_info.set_text(self.pv_info.get_text() + "\nVideodan kare alınamadı: dosya bozuk olabilir.")
                return False
            threading.Thread(target=work, daemon=True).start()

    def open_current(self):
        fid = self.current_id
        if fid is None:
            return
        if fid in self.preview_paths:
            self._launch(self.preview_paths[fid])
        else:
            self.pending_open.add(fid)
            self._request_preview(fid)

    def _on_row_activated(self, view, path, col):
        self.open_current()

    def _launch(self, path):
        try:
            Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(path, None), None)
        except GLib.Error as e:
            self._error("Açılamadı: %s" % e.message)

    # ── kurtarma ──
    def recover_selected(self):
        if not self.selected or not self.engine or not self.engine.alive():
            if self.selected:
                self._error("Tarama süreci kapalı; yeniden tarayın.")
            return
        total = sum(self.selected.values())
        dlg = DestDialog(self.get_toplevel(), total, len(self.selected), self.source)
        resp = dlg.run()
        target, keep = dlg.target(), dlg.keep.get_active()
        dlg.destroy()
        if resp != Gtk.ResponseType.OK or not target:
            return
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            self._error("Klasör oluşturulamadı: %s" % e.strerror)
            return
        self.recovering = True
        self._update_footer()
        self._show_progress(len(self.selected))
        self.engine.send(cmd="recover", ids=sorted(self.selected), dest=target, uid=os.getuid(),
                         gid=os.getgid(), flat=not keep, source=self.source)

    def _show_progress(self, n):
        d = Gtk.Dialog(title="Kurtarılıyor", transient_for=self.get_toplevel(), modal=True)
        d.set_default_size(420, -1)
        box = d.get_content_area()
        box.set_border_width(14)
        box.set_spacing(10)
        box.add(Gtk.Label(label="%d dosya kurtarılıyor…" % n, xalign=0))
        d.bar = Gtk.ProgressBar()
        box.add(d.bar)
        d.add_button("İptal", Gtk.ResponseType.CANCEL)
        d.connect("response", lambda *_: self.engine and self.engine.send(cmd="cancel"))
        d.connect("delete-event", lambda *_: True)
        d.show_all()
        self.progress_dlg = d

    def _recover_done(self, e):
        self.recovering = False
        if self.progress_dlg:
            self.progress_dlg.destroy()
            self.progress_dlg = None
        self._update_footer()
        if e.get("error"):
            self._error(e["error"])
            return
        dest = e.get("dest")
        msg = "<b>%d dosya kurtarıldı.</b>" % e.get("ok", 0)
        if e.get("cancelled"):
            msg += " (iptal edildi)"
        if e.get("failed"):
            msg += "\n%d dosya kurtarılamadı:\n%s" % (e["failed"], GLib.markup_escape_text("\n".join(e.get("errors", []))))
        if e.get("verified"):
            msg += "\n%d dosyanın yapısı denetlendi: sağlam." % e["verified"]
        if e.get("corrupt_n"):
            names = e.get("corrupt") or []
            msg += "\n<b>%d dosya bozuk çıktı</b> (yine de kaydedildi; bir kısmı açılabilir):\n%s%s" % (
                e["corrupt_n"], GLib.markup_escape_text("\n".join(names[:15])),
                "\n…" if e["corrupt_n"] > 15 else "")
        msg += "\n\n%s" % GLib.markup_escape_text(dest or "")
        d = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True, message_type=Gtk.MessageType.INFO,
                              buttons=Gtk.ButtonsType.NONE)
        d.set_markup(msg)
        d.add_button("Tamam", Gtk.ResponseType.CLOSE)
        d.add_button("Klasörü aç", Gtk.ResponseType.ACCEPT)
        if d.run() == Gtk.ResponseType.ACCEPT and dest:
            self._launch(dest)
        d.destroy()

    # ── yardımcılar ──
    def _error(self, text):
        d = Gtk.MessageDialog(transient_for=self.get_toplevel() if self.get_toplevel().is_toplevel() else None,
                              modal=True, message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.OK,
                              text=text)
        d.run()
        d.destroy()

    def _confirm(self, text):
        d = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True, message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.YES_NO, text=text)
        r = d.run()
        d.destroy()
        return r == Gtk.ResponseType.YES

    def shutdown(self):
        if self.engine:
            self.engine.close()
            self.engine = None
        if self.tmpdir:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            self.tmpdir = None

    def _on_destroy(self, *_):
        self.shutdown()



def set_app_icon(win, app_id, svg):
    """Kurulu temadaki <app_id> simgesini, yoksa depodaki SVG'yi kullan."""
    if Gtk.IconTheme.get_default().has_icon(app_id):
        win.set_icon_name(app_id)
    else:
        try:
            win.set_icon_from_file(svg)
        except GLib.Error:
            pass


class KurtarmaPenceresi(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1180, 740)
        set_app_icon(self, APP_ID, os.path.join(HERE, "simge.svg"))
        hb = Gtk.HeaderBar(show_close_button=True, title=APP_NAME,
                           subtitle="Silinen dosyaları bul, seç, kurtar")
        self.set_titlebar(hb)
        self.panel = KurtarmaPaneli()
        self.add(self.panel)
        self.connect("delete-event", self._on_close)

    def _on_close(self, *_):
        if not self.panel.confirm_close():
            return True
        self.panel.shutdown()
        return False


def main():
    GLib.set_prgname(APP_ID)  # WM_CLASS = masaüstü dosyasının adı → doğru simge
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def activate(a):
        win = a.get_active_window()
        if win is None:  # açık pencere yeniden öne getirilince düğmeleri bozma
            win = KurtarmaPenceresi(a)
            win.show_all()
            win.panel.btn_stop.hide()
            win.panel.lbl_warn.hide()
        win.present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
