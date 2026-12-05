#!/usr/bin/env python3
"""Sistem Monitörü — Ubuntu/GNOME sistem tepsisi (tray) göstergesi.

Panelde ve açılır menüde canlı sistem bilgilerini gösterir:
CPU yükü/sıcaklığı/frekansı, GPU yükü/sıcaklığı/VRAM/güç, RAM/Swap,
ağ indirme/yükleme hızı, disk G/Ç ve doluluk, pil, fanlar, en çok
kaynak kullanan süreçler.

Ek Python paketi gerektirmez: GTK3 + (Ayatana)AppIndicator3 ve /proc, /sys,
nvidia-smi kullanır.
"""

import fcntl
import glob
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
from collections import deque


def _sanitize_snap_env():
    """Snap ile kurulu VS Code vb. terminalinden başlatılınca sızan GTK/GIO yollarını temizle.

    Bu değişkenler /snap altındaki (farklı glibc ile derlenmiş) kütüphaneleri yükletip
    süreci çökertir. gi import edilmeden önce temizlenip süreç yeniden başlatılır.
    """
    keys = ("GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE", "GIO_MODULE_DIR",
            "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "GSETTINGS_SCHEMA_DIR", "LOCPATH")
    bad = [k for k in keys if "/snap/" in os.environ.get(k, "")]
    if not bad or os.environ.get("SYSMON_TRAY_SANITIZED"):
        return
    env = dict(os.environ)
    for k in bad:
        env.pop(k, None)
    for k in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        orig = env.pop(f"{k}_VSCODE_SNAP_ORIG", None)
        if orig is not None:
            env[k] = orig
    env["SYSMON_TRAY_SANITIZED"] = "1"
    os.execve(sys.executable, [sys.executable] + sys.argv, env)


if __name__ == "__main__":
    _sanitize_snap_env()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    gi.require_version("AppIndicator3", "0.1")
    from gi.repository import AppIndicator3 as AppIndicator

from gi.repository import Gdk, GLib, Gtk

try:  # Ubuntu'da python3-gi-cairo paketi; yoksa sabit simgeye düşülür
    import cairo
except ImportError:
    cairo = None

APP_ID = "sysmon-tray"
APP_NAME = "Sistem Monitörü"

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), APP_ID
)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
RUNTIME_DIR = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/{APP_ID}-{os.getuid()}", APP_ID
)
AUTOSTART_FILE = os.path.expanduser(f"~/.config/autostart/{APP_ID}.desktop")

# Panel göstergeleri soldan sağa bu sırada
IND_ORDER = ("cpu", "gpu", "ram", "net", "disk")
IND_TITLES = {"cpu": "CPU", "gpu": "GPU", "ram": "RAM", "net": "Ağ", "disk": "Disk"}

PANEL_ITEMS = [
    ("cpu", "CPU göstergesi"),
    ("cpu_temp", "      CPU sıcaklığı"),
    ("gpu", "GPU göstergesi"),
    ("gpu_temp", "      GPU sıcaklığı"),
    ("vram", "      VRAM kullanımı"),
    ("ram", "RAM göstergesi"),
    ("net", "Ağ göstergesi (indirme / yükleme)"),
    ("disk", "Disk göstergesi (okuma / yazma)"),
]

# (saniye, menüdeki ad, kısa ad)
HISTORY_OPTIONS = [
    (30, "30 saniye", "30 sn"),
    (60, "1 dakika", "1 dk"),
    (120, "2 dakika", "2 dk"),
    (300, "5 dakika", "5 dk"),
    (600, "10 dakika", "10 dk"),
    (1800, "30 dakika", "30 dk"),
]
MAX_HISTORY = max(h[0] for h in HISTORY_OPTIONS)
GRAPH_COLUMNS = 24  # simgedeki grafik en fazla bu kadar sütun

COLORS = {
    "cpu": (0.36, 0.84, 0.45),   # yeşil
    "gpu": (0.72, 0.52, 0.98),   # mor
    "ram": (0.38, 0.65, 0.98),   # mavi
    "rx": (0.30, 0.82, 0.90),    # camgöbeği — indirme
    "tx": (0.98, 0.60, 0.25),    # turuncu — yükleme
    "dr": (0.95, 0.80, 0.30),    # sarı — disk okuma
    "dw": (0.95, 0.45, 0.60),    # pembe — disk yazma
}

DEFAULTS = {
    "interval": 2,
    "history": 120,
    "net_unit": "bytes",  # "bytes" (MB/s) veya "bits" (Mbps)
    "panel": {
        "cpu": True,
        "cpu_temp": True,
        "gpu": True,
        "gpu_temp": True,
        "vram": False,
        "ram": True,
        "net": True,
        "disk": False,
    },
    "alerts": True,
    "alert_cpu_temp": 90,
    "alert_gpu_temp": 87,
    "alert_ram": 92,
    "alert_cooldown": 300,
}

FIGURE_SPACE = " "  # rakam genişliğinde boşluk — panelin zıplamasını azaltır


# ───────────────────────────── yardımcılar ──────────────────────────────


def read_file(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def read_int(path):
    try:
        return int(read_file(path))
    except (TypeError, ValueError):
        return None


def fmt_bytes(n, decimals=1):
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            if unit == "B":
                return f"{n:.0f} B"
            return f"{n:.{decimals}f} {unit}"
        n /= 1024


def fmt_rate(n):
    return fmt_bytes(n) + "/s"


def fmt_speed(n, bits=False, pad=False):
    """Hız: bayt (KB/s, MB/s; 1024 tabanlı) veya bit (Kbps, Mbps; 1000 tabanlı)."""
    if bits:
        v, base, units = n * 8 / 1000, 1000, ("Kbps", "Mbps", "Gbps")
    else:
        v, base, units = n / 1024, 1024, ("KB/s", "MB/s", "GB/s")
    i = 0
    while v >= 1000 and i < len(units) - 1:
        v /= base
        i += 1
    num = "0" if v < 0.05 else (f"{v:.1f}" if v < 10 else f"{v:.0f}")
    if pad:
        num = num.rjust(4).replace(" ", FIGURE_SPACE)
    return f"{num} {units[i]}"


def fmt_pct(v, pad=False):
    if v is None:
        return "—"
    s = f"{v:.0f}"
    # Panelde tek haneli değerleri 2 hane genişliğinde tut (zıplamayı azaltır, yer kaplamaz)
    lead = FIGURE_SPACE * max(0, 2 - len(s)) if pad else ""
    return f"{lead}%{s}"


def fmt_temp(t):
    return "—" if t is None else f"{t:.0f}°C"


def fmt_duration(sec):
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m = sec // 60
    parts = []
    if d:
        parts.append(f"{d} g")
    if d or h:
        parts.append(f"{h} sa")
    parts.append(f"{m} dk")
    return " ".join(parts)


def short_cpu_name(name):
    for junk in ("(R)", "(TM)", "(tm)", " CPU", " Processor", " with Radeon Graphics"):
        name = name.replace(junk, "")
    name = re.sub(r"\s+\S+-Core\b", "", name)  # "8-Core", "Eight-Core" (yalnızca "-Core" silinince "8" kalıyordu)
    name = name.split("@")[0]
    return " ".join(name.split())


def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(CONFIG_FILE) as f:
            user = json.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        os.replace(tmp, CONFIG_FILE)
    except OSError as e:
        print(f"Ayarlar kaydedilemedi: {e}", file=sys.stderr)


# ───────────────────────────── toplayıcılar ─────────────────────────────


class Cpu:
    def __init__(self):
        self.prev = self._read()
        self.model = "CPU"
        for line in (read_file("/proc/cpuinfo", "") or "").splitlines():
            if line.startswith("model name"):
                self.model = short_cpu_name(line.split(":", 1)[1].strip())
                break
        self.freq_paths = sorted(
            glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")
        )
        self.max_freq = None
        mx = [read_int(p.replace("scaling_cur_freq", "cpuinfo_max_freq")) for p in self.freq_paths]
        mx = [m for m in mx if m]
        if mx:
            self.max_freq = max(mx) / 1000

    @staticmethod
    def _read():
        res = {}
        with open("/proc/stat") as f:
            for line in f:
                if not line.startswith("cpu"):
                    break
                p = line.split()
                vals = [int(x) for x in p[1:9]]
                idle = vals[3] + vals[4]  # idle + iowait
                res[p[0]] = (idle, sum(vals))
        return res

    def sample(self):
        cur = self._read()
        out = {}
        for k, (idle, total) in cur.items():
            pi, pt = self.prev.get(k, (idle, total))
            dt = total - pt
            out[k] = 0.0 if dt <= 0 else max(0.0, min(100.0, 100.0 * (1 - (idle - pi) / dt)))
        self.prev = cur
        cores = [out[k] for k in sorted((k for k in out if k != "cpu"), key=lambda s: int(s[3:]))]

        freqs = [read_int(p) for p in self.freq_paths]
        freqs = [f / 1000 for f in freqs if f]
        if not freqs:
            for line in (read_file("/proc/cpuinfo", "") or "").splitlines():
                if line.startswith("cpu MHz"):
                    freqs.append(float(line.split(":")[1]))
        return {
            "total": out.get("cpu", 0.0),
            "cores": cores,
            "freq_avg": sum(freqs) / len(freqs) if freqs else None,
            "freq_max": max(freqs) if freqs else None,
            "load": os.getloadavg(),
        }


class Sensors:
    """hwmon üzerinden CPU/disk sıcaklıkları ve fanlar."""

    CPU_HWMON = ("coretemp", "k10temp", "zenpower", "cpu_thermal")
    DISK_HWMON = ("nvme", "drivetemp")

    def __init__(self):
        cpu_candidates = []
        self.disk_temps = []  # (etiket, yol)
        self.fans = []  # (etiket, yol)
        acpi = None
        for h in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
            name = read_file(h + "/name", "")
            temps = sorted(glob.glob(h + "/temp*_input"))
            if name in self.CPU_HWMON:
                for t in temps:
                    label = read_file(t.replace("_input", "_label"), "") or ""
                    prio = 0 if label.startswith(("Package", "Tctl", "Tdie")) else 1
                    cpu_candidates.append((prio, t))
            elif name in self.DISK_HWMON and temps:
                model = read_file(h + "/device/model") or name.upper()
                self.disk_temps.append((" ".join(model.split()), temps[0]))
            elif name == "acpitz" and temps:
                acpi = temps[0]
            for fan in sorted(glob.glob(h + "/fan*_input")):
                label = read_file(fan.replace("_input", "_label")) or (
                    f"{name} {os.path.basename(fan).split('_')[0]}"
                )
                self.fans.append((label, fan))

        self.cpu_temp_path = None
        if cpu_candidates:
            cpu_candidates.sort()
            self.cpu_temp_path = cpu_candidates[0][1]
        else:
            for z in glob.glob("/sys/class/thermal/thermal_zone*"):
                if read_file(z + "/type") in ("x86_pkg_temp", "cpu-thermal", "cpu_thermal"):
                    self.cpu_temp_path = z + "/temp"
                    break
            if not self.cpu_temp_path:
                self.cpu_temp_path = acpi

    @staticmethod
    def _temp(path):
        v = read_int(path) if path else None
        return None if v is None else v / 1000

    def sample(self):
        return {
            "cpu_temp": self._temp(self.cpu_temp_path),
            "disk_temps": [(lbl, self._temp(p)) for lbl, p in self.disk_temps],
            "fans": [(lbl, read_int(p)) for lbl, p in self.fans],
        }


class Gpus:
    NV_FIELDS = [
        "name", "utilization.gpu", "utilization.memory", "temperature.gpu",
        "memory.used", "memory.total", "power.draw", "power.limit",
        "clocks.gr", "clocks.mem", "fan.speed", "pstate",
    ]

    def __init__(self):
        self.nvsmi = shutil.which("nvidia-smi")
        self.nv_next_try = 0.0
        self.nv_last = []
        self.amd, self.intel = [], []
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]*")):
            if "-" in os.path.basename(card):
                continue
            dev = card + "/device"
            vendor = read_file(dev + "/vendor")
            if vendor == "0x1002" and os.path.exists(dev + "/gpu_busy_percent"):
                self.amd.append(card)
            elif vendor == "0x8086" and os.path.exists(card + "/gt_cur_freq_mhz"):
                self.intel.append(card)

    @staticmethod
    def _num(s):
        s = s.strip()
        try:
            return float(s)
        except ValueError:
            return None  # "[N/A]", "[Not Supported]" vb.

    def _nvidia(self):
        if not self.nvsmi or time.monotonic() < self.nv_next_try:
            return []
        try:
            r = subprocess.run(
                [self.nvsmi, "--query-gpu=" + ",".join(self.NV_FIELDS),
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4,
            )
            if r.returncode != 0:
                raise RuntimeError(r.stderr.strip() or r.stdout.strip())
        except Exception:
            # Sürücü yüklü değilse (ör. prime-select intel) sürekli deneme: 30 sn bekle
            self.nv_next_try = time.monotonic() + 30
            return []
        gpus = []
        for line in r.stdout.strip().splitlines():
            v = [x.strip() for x in line.split(",")]
            if len(v) < len(self.NV_FIELDS):
                continue
            n = [self._num(x) for x in v]
            gpus.append({
                "vendor": "NVIDIA",
                "name": v[0].replace("NVIDIA ", "").replace("GeForce ", ""),
                "util": n[1], "mem_util": n[2], "temp": n[3],
                "vram_used": n[4] * 1024**2 if n[4] is not None else None,
                "vram_total": n[5] * 1024**2 if n[5] is not None else None,
                "power": n[6], "power_limit": n[7],
                "clock": n[8], "mem_clock": n[9], "fan": n[10],
                "pstate": v[11] if v[11] and "N/A" not in v[11] else None,
            })
        return gpus

    def _amd(self, card):
        dev = card + "/device"
        hw = glob.glob(dev + "/hwmon/hwmon*")
        temp = power = None
        if hw:
            t = read_int(hw[0] + "/temp1_input")
            temp = t / 1000 if t is not None else None
            p = read_int(hw[0] + "/power1_average") or read_int(hw[0] + "/power1_input")
            power = p / 1e6 if p is not None else None
        clock = None
        for line in (read_file(dev + "/pp_dpm_sclk", "") or "").splitlines():
            if "*" in line:
                try:
                    clock = float(line.split(":")[1].strip().rstrip("*").strip().lower().rstrip("mhz"))
                except (IndexError, ValueError):
                    pass
        return {
            "vendor": "AMD", "name": "AMD GPU",
            "util": read_int(dev + "/gpu_busy_percent"), "temp": temp,
            "vram_used": read_int(dev + "/mem_info_vram_used"),
            "vram_total": read_int(dev + "/mem_info_vram_total"),
            "power": power, "power_limit": None, "clock": clock,
            "mem_clock": None, "fan": None, "mem_util": None, "pstate": None,
        }

    def _intel(self, card):
        return {
            "vendor": "Intel", "name": "Intel iGPU",
            "clock": read_int(card + "/gt_cur_freq_mhz"),
            "clock_max": read_int(card + "/gt_max_freq_mhz"),
        }

    def sample(self):
        dgpus = self._nvidia() + [self._amd(c) for c in self.amd]
        igpus = [self._intel(c) for c in self.intel]
        return dgpus, igpus


class Memory:
    @staticmethod
    def sample():
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) * 1024
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        cache = info.get("Cached", 0) + info.get("Buffers", 0) + info.get("SReclaimable", 0)
        stotal = info.get("SwapTotal", 0)
        sused = stotal - info.get("SwapFree", 0)
        return {
            "total": total, "used": total - avail, "avail": avail, "cache": cache,
            "pct": 100 * (total - avail) / total if total else 0,
            "swap_total": stotal, "swap_used": sused,
            "swap_pct": 100 * sused / stotal if stotal else 0,
        }


class Network:
    def __init__(self):
        self._phys = {}
        self.prev = None
        self.prev_t = None
        self.session_rx = 0
        self.session_tx = 0
        self._link_cache = None
        self.nmcli = shutil.which("nmcli")

    def _is_phys(self, iface):
        if iface not in self._phys:
            self._phys[iface] = os.path.exists(f"/sys/class/net/{iface}/device")
        return self._phys[iface]

    def _read(self):
        rows = {}
        with open("/proc/net/dev") as f:
            for line in f.readlines()[2:]:
                name, data = line.split(":", 1)
                name = name.strip()
                if name == "lo":
                    continue
                v = data.split()
                rows[name] = (int(v[0]), int(v[8]))
        phys = {k: v for k, v in rows.items() if self._is_phys(k)}
        rows = phys or rows  # sanal makinelerde fiziksel arayüz görünmeyebilir
        return rows

    @staticmethod
    def default_iface():
        best = None
        for line in (read_file("/proc/net/route", "") or "").splitlines()[1:]:
            p = line.split()
            if len(p) > 6 and p[1] == "00000000":
                metric = int(p[6])
                if best is None or metric < best[1]:
                    best = (p[0], metric)
        return best[0] if best else None

    @staticmethod
    def iface_ip(iface):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            packed = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", iface[:15].encode()))
            return socket.inet_ntoa(packed[20:24])
        except OSError:
            return None
        finally:
            s.close()

    @staticmethod
    def wifi(iface):
        for line in (read_file("/proc/net/wireless", "") or "").splitlines()[2:]:
            name, data = line.split(":", 1)
            if name.strip() == iface:
                p = data.split()
                try:
                    quality = float(p[1].rstrip("."))
                    level = float(p[2].rstrip("."))
                    return {"quality": min(100, quality / 70 * 100), "dbm": level}
                except (IndexError, ValueError):
                    return None
        return None

    @staticmethod
    def _leading_num(text):
        m = re.match(r"\s*([\d.]+)", text or "")
        return float(m.group(1)) if m else None

    def link_info(self, iface):
        """Bağlantı türü ve hızı. nmcli çağrısı 10 sn önbelleklenir."""
        now = time.monotonic()
        c = self._link_cache
        if c and c[0] == iface and now - c[1] < 10:
            return c[2]
        if os.path.isdir(f"/sys/class/net/{iface}/wireless"):
            info = {"type": "wifi"}
            if self.nmcli:
                try:
                    r = subprocess.run(
                        [self.nmcli, "-t", "-f", "IN-USE,SSID,FREQ,RATE,SIGNAL", "dev", "wifi",
                         "list", "ifname", iface, "--rescan", "no"],
                        capture_output=True, text=True, timeout=3,
                    )
                    for line in r.stdout.splitlines():
                        f = [x.replace("\\:", ":") for x in re.split(r"(?<!\\):", line)]
                        if len(f) >= 5 and f[0] == "*":
                            info.update(ssid=f[1], freq=self._leading_num(f[2]),
                                        rate=self._leading_num(f[3]), signal=self._leading_num(f[4]))
                            break
                except (OSError, subprocess.SubprocessError):
                    pass
        elif os.path.exists(f"/sys/class/net/{iface}/device"):
            info = {"type": "ethernet"}
            sp = read_int(f"/sys/class/net/{iface}/speed")
            if sp and sp > 0:
                info["rate"] = sp
        else:
            info = {"type": "virtual"}
        self._link_cache = (iface, now, info)
        return info

    def sample(self):
        now = time.monotonic()
        rows = self._read()
        rx = sum(v[0] for v in rows.values())
        tx = sum(v[1] for v in rows.values())
        drx = dtx = 0
        rrx = rtx = 0.0
        if self.prev is not None:
            # Arayüz bazında fark al: arayüz kapanıp açılınca sayaç sıfırlanabilir
            for k, (r, t) in rows.items():
                pr, pt = self.prev.get(k, (r, t))
                drx += max(0, r - pr)
                dtx += max(0, t - pt)
            dt = max(1e-3, now - self.prev_t)
            rrx, rtx = drx / dt, dtx / dt
            self.session_rx += drx
            self.session_tx += dtx
        self.prev, self.prev_t = rows, now
        iface = self.default_iface()
        return {
            "rx_rate": rrx, "tx_rate": rtx,
            "session_rx": self.session_rx, "session_tx": self.session_tx,
            "boot_rx": rx, "boot_tx": tx,
            "iface": iface,
            "ip": self.iface_ip(iface) if iface else None,
            "wifi": self.wifi(iface) if iface else None,
            "link": self.link_info(iface) if iface else None,
        }


class Disks:
    REAL_FS = {
        "ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "vfat", "exfat",
        "ntfs", "ntfs3", "fuseblk", "zfs", "jfs", "reiserfs", "bcachefs",
    }

    def __init__(self):
        self.devices = [
            os.path.basename(d) for d in glob.glob("/sys/block/*")
            if os.path.exists(d + "/device")
            and not os.path.basename(d).startswith(("loop", "ram", "zram"))
        ]
        self.prev = None
        self.prev_t = None

    def _io(self):
        r = w = 0
        with open("/proc/diskstats") as f:
            for line in f:
                p = line.split()
                if len(p) > 9 and p[2] in self.devices:
                    r += int(p[5]) * 512
                    w += int(p[9]) * 512
        return r, w

    @staticmethod
    def _unescape(path):
        return path.replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")

    def mounts(self):
        seen, out = set(), []
        for line in (read_file("/proc/mounts", "") or "").splitlines():
            p = line.split()
            if len(p) < 3:
                continue
            dev, mnt, fs = p[0], self._unescape(p[1]), p[2]
            if not dev.startswith("/dev/") or fs not in self.REAL_FS:
                continue
            if mnt.startswith(("/boot", "/snap", "/var/snap", "/var/lib/docker")) or dev in seen:
                continue
            seen.add(dev)
            try:
                st = os.statvfs(mnt)
            except OSError:
                continue
            total = st.f_blocks * st.f_frsize
            if total == 0:
                continue
            free = st.f_bavail * st.f_frsize
            used = total - st.f_bfree * st.f_frsize
            out.append({"mount": mnt, "total": total, "used": used, "free": free,
                        "pct": 100 * used / (used + free) if used + free else 0})
        return out[:6]

    def sample(self):
        now = time.monotonic()
        r, w = self._io()
        rr = rw = 0.0
        if self.prev is not None:
            dt = max(1e-3, now - self.prev_t)
            rr = max(0, r - self.prev[0]) / dt
            rw = max(0, w - self.prev[1]) / dt
        self.prev, self.prev_t = (r, w), now
        return {"read_rate": rr, "write_rate": rw, "mounts": self.mounts()}


class Battery:
    STATUS_TR = {
        "Charging": "Şarj oluyor", "Discharging": "Pilde", "Full": "Dolu",
        "Not charging": "Şarj olmuyor", "Unknown": "Bilinmiyor",
    }

    def __init__(self):
        self.paths = []
        for p in sorted(glob.glob("/sys/class/power_supply/*")):
            if read_file(p + "/type") == "Battery" and read_file(p + "/scope") != "Device":
                self.paths.append(p)

    def sample(self):
        if not self.paths:
            return None
        p = self.paths[0]
        status = read_file(p + "/status", "Unknown")
        cap = read_int(p + "/capacity")

        def pair(prefix):
            return (read_int(f"{p}/{prefix}_now"), read_int(f"{p}/{prefix}_full"),
                    read_int(f"{p}/{prefix}_full_design"))

        e_now, e_full, e_design = pair("energy")
        unit = "energy"
        if e_now is None:
            e_now, e_full, e_design = pair("charge")
            unit = "charge"

        volt = read_int(p + "/voltage_now")
        power = read_int(p + "/power_now")
        current = read_int(p + "/current_now")
        watts = None
        if power is not None:
            watts = power / 1e6
        elif current is not None and volt is not None:
            watts = current * volt / 1e12

        rate = power if unit == "energy" else current  # µW veya µA
        remaining = None
        if rate and rate > 0 and e_now is not None:
            if status == "Discharging":
                remaining = e_now / rate * 3600
            elif status == "Charging" and e_full:
                remaining = max(0, e_full - e_now) / rate * 3600

        health = 100 * e_full / e_design if e_full and e_design else None
        return {
            "pct": cap, "status": status, "status_tr": self.STATUS_TR.get(status, status),
            "watts": watts, "remaining": remaining, "health": health,
            "cycles": read_int(p + "/cycle_count"),
        }


class Processes:
    def __init__(self):
        self.prev = {}
        self.prev_t = None
        self.tck = os.sysconf("SC_CLK_TCK")
        self.page = os.sysconf("SC_PAGE_SIZE")
        self.ncpu = os.cpu_count() or 1

    def sample(self, n=5):
        now = time.monotonic()
        cur, cpu_by, mem_by, count = {}, {}, {}, 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/stat", "rb") as f:
                    data = f.read()
            except OSError:
                continue
            l, r = data.find(b"("), data.rfind(b")")
            name = data[l + 1:r].decode(errors="replace")
            fields = data[r + 2:].split()
            try:
                ticks = int(fields[11]) + int(fields[12])
                rss = int(fields[21]) * self.page
                key = (pid, fields[19])  # pid + başlangıç zamanı (pid yeniden kullanımı)
            except (IndexError, ValueError):
                continue
            count += 1
            cur[key] = ticks
            prev = self.prev.get(key)
            if prev is not None:
                cpu_by[name] = cpu_by.get(name, 0) + (ticks - prev)
            if rss:
                mem_by[name] = mem_by.get(name, 0) + rss
        top_cpu = []
        if self.prev_t is not None:
            dt = max(1e-3, now - self.prev_t)
            scale = 100.0 / (dt * self.tck * self.ncpu)  # toplam CPU'ya göre %
            top_cpu = sorted(((k, v * scale) for k, v in cpu_by.items() if v > 0),
                             key=lambda x: -x[1])[:n]
        top_mem = sorted(mem_by.items(), key=lambda x: -x[1])[:n]
        self.prev, self.prev_t = cur, now
        return {"top_cpu": top_cpu, "top_mem": top_mem, "count": count}


# ─────────────────────────────── arayüz ────────────────────────────────


class Lines:
    """Bir menüde sabit sayıda satır; kullanılmayanlar gizlenir."""

    def __init__(self, menu, count, indent=True):
        self.indent = indent
        self.items = []
        for _ in range(count):
            it = Gtk.MenuItem(label="")
            it.set_no_show_all(True)
            menu.append(it)
            self.items.append(it)

    def set(self, lines):
        for i, it in enumerate(self.items):
            if i < len(lines):
                it.set_label(("     " if self.indent else "") + lines[i])
                it.show()
            else:
                it.hide()


class Series:
    """Zaman damgalı değer geçmişi (en fazla MAX_HISTORY saniye tutulur)."""

    def __init__(self):
        self.d = deque()

    def add(self, t, v):
        self.d.append((t, v))
        cutoff = t - MAX_HISTORY - 30
        while self.d and self.d[0][0] < cutoff:
            self.d.popleft()

    def stats(self, now, sec):
        vals = [v for t, v in self.d if t >= now - sec and v is not None]
        if not vals:
            return None
        return sum(vals) / len(vals), max(vals)

    def columns(self, now, sec, n, agg="mean"):
        """Son `sec` saniyeyi n sütuna böl (sütun ortalaması ya da en yükseği). Henüz verisi olmayan
        baştaki sütunlar None döner; böylece grafik sağdan sola doğru dolar."""
        start = now - sec
        buckets = [[] for _ in range(n)]
        for t, v in self.d:
            if t < start or v is None:
                continue
            buckets[min(n - 1, int((t - start) / sec * n))].append(v)
        out, last = [], None
        for b in buckets:
            if b:
                last = max(b) if agg == "max" else sum(b) / len(b)
            out.append(last)
        return out


class TrayApp:
    SERIES = ("cpu", "cpu_temp", "gpu", "gpu_temp", "ram", "rx", "tx", "dr", "dw")

    def __init__(self):
        self.cfg = load_config()
        os.makedirs(RUNTIME_DIR, exist_ok=True)

        self.cpu = Cpu()
        self.sensors = Sensors()
        self.gpus = Gpus()
        self.net = Network()
        self.disks = Disks()
        self.battery = Battery()
        self.procs = Processes()

        self.series = {k: Series() for k in self.SERIES}
        self.last_snapshot = None
        self.last_alert = {}
        self.icon_seq = 0
        self.icon_files = {}
        self._cleanup_icons()
        self.gpu_available = bool(self.gpus.nvsmi or self.gpus.amd)

        self.menu = self._build_menu()

        # Panelde son eklenen gösterge en solda durur: ters sırayla oluştur
        self.inds = {}
        for key in reversed(IND_ORDER):
            ind = AppIndicator.Indicator.new(
                f"{APP_ID}-{key}", self._render_graph(key, [], 1),
                AppIndicator.IndicatorCategory.SYSTEM_SERVICES,
            )
            ind.set_title(f"{APP_NAME} — {IND_TITLES[key]}")
            ind.set_menu(self.menu)  # tüm göstergeler aynı menüyü paylaşır
            ind.set_status(AppIndicator.IndicatorStatus.PASSIVE)
            self.inds[key] = ind
        self.visible = []
        self._apply_visibility()

        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.worker = threading.Thread(target=self._worker, daemon=True)
        self.worker.start()

    # ── yardımcılar ──
    @staticmethod
    def _cleanup_icons():
        for f in glob.glob(os.path.join(RUNTIME_DIR, "*.png")):
            try:
                os.remove(f)
            except OSError:
                pass

    def _hist_short(self):
        for sec, _, short in HISTORY_OPTIONS:
            if sec == self.cfg["history"]:
                return short
        return f"{self.cfg['history']} sn"

    def _hist_long(self):
        for sec, name, _ in HISTORY_OPTIONS:
            if sec == self.cfg["history"]:
                return name
        return f"{self.cfg['history']} saniye"

    def _bits(self):
        return self.cfg.get("net_unit") == "bits"

    def _apply_visibility(self):
        p = self.cfg["panel"]
        vis = [k for k in IND_ORDER if p.get(k) and (k != "gpu" or self.gpu_available)]
        if not vis:
            vis = ["cpu"]  # menüye ulaşılabilsin diye en az bir gösterge kalmalı
        if vis == self.visible:
            return
        # Sırayı korumak için hepsini gizleyip sağdan sola yeniden göster
        for k in IND_ORDER:
            self.inds[k].set_status(AppIndicator.IndicatorStatus.PASSIVE)
        for k in reversed(vis):
            self.inds[k].set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.visible = vis
        if self.last_snapshot:
            self._update_panel(self.last_snapshot)
            self._update_icons(self.last_snapshot["t"])

    # ── menü ──
    def _build_menu(self):
        m = Gtk.Menu()

        def header(text=""):
            it = Gtk.MenuItem(label=text)
            m.append(it)
            return it

        def sep():
            s = Gtk.SeparatorMenuItem()
            m.append(s)
            return s

        def hidden_sep():
            s = Gtk.SeparatorMenuItem()
            s.set_no_show_all(True)
            m.append(s)
            return s

        self.mi_cpu = header()
        self.ln_cpu = Lines(m, 7)
        sep()
        self.ln_gpu = Lines(m, 9, indent=False)
        self.sep_gpu = hidden_sep()
        self.mi_ram = header()
        self.ln_ram = Lines(m, 3)
        sep()
        self.mi_net = header()
        self.ln_net = Lines(m, 6)
        sep()
        self.mi_disk = header()
        self.ln_disk = Lines(m, 11)
        self.sep_bat = hidden_sep()
        self.ln_bat = Lines(m, 2, indent=False)
        sep()
        self.mi_sys = header()
        self.ln_fans = Lines(m, 8)

        sep()
        for attr, title in (("ln_top_cpu", "En çok CPU kullananlar"), ("ln_top_mem", "En çok RAM kullananlar")):
            it = Gtk.MenuItem(label=title)
            sub = Gtk.Menu()
            setattr(self, attr, Lines(sub, 8, indent=False))
            it.set_submenu(sub)
            m.append(it)

        sep()
        # Grafik süresi — seçili değer başlıkta görünür
        self.mi_history = Gtk.MenuItem(label="")
        sub = Gtk.Menu()
        group = None
        for sec, name, _ in HISTORY_OPTIONS:
            r = Gtk.RadioMenuItem.new_with_label_from_widget(group, name)
            group = r
            r.set_active(self.cfg["history"] == sec)
            r.connect("toggled", self._on_history, sec)
            sub.append(r)
        self.mi_history.set_submenu(sub)
        m.append(self.mi_history)

        # Ağ hız birimi
        self.mi_unit = Gtk.MenuItem(label="")
        sub = Gtk.Menu()
        group = None
        for val, name in (("bytes", "MB/s  (bayt — dosya indirme hızı gibi)"),
                          ("bits", "Mbps  (bit — internet paketi hızı gibi)")):
            r = Gtk.RadioMenuItem.new_with_label_from_widget(group, name)
            group = r
            r.set_active(self.cfg.get("net_unit", "bytes") == val)
            r.connect("toggled", self._on_unit, val)
            sub.append(r)
        self.mi_unit.set_submenu(sub)
        m.append(self.mi_unit)

        panel_item = Gtk.MenuItem(label="Panelde göster")
        sub = Gtk.Menu()
        for key, label in PANEL_ITEMS:
            c = Gtk.CheckMenuItem(label=label)
            c.set_active(bool(self.cfg["panel"].get(key)))
            c.connect("toggled", self._on_panel_toggle, key)
            sub.append(c)
        panel_item.set_submenu(sub)
        m.append(panel_item)

        int_item = Gtk.MenuItem(label="Yenileme aralığı")
        sub = Gtk.Menu()
        group = None
        for sec in (1, 2, 3, 5, 10):
            r = Gtk.RadioMenuItem.new_with_label_from_widget(group, f"{sec} saniye")
            group = r
            r.set_active(self.cfg["interval"] == sec)
            r.connect("toggled", self._on_interval, sec)
            sub.append(r)
        int_item.set_submenu(sub)
        m.append(int_item)

        alerts = Gtk.CheckMenuItem(
            label=f"Uyarılar (CPU ≥{self.cfg['alert_cpu_temp']}°C, "
                  f"GPU ≥{self.cfg['alert_gpu_temp']}°C, RAM ≥%{self.cfg['alert_ram']})"
        )
        alerts.set_active(self.cfg["alerts"])
        alerts.connect("toggled", self._on_alerts)
        m.append(alerts)

        autostart = Gtk.CheckMenuItem(label="Oturum açılışında başlat")
        autostart.set_active(os.path.exists(AUTOSTART_FILE))
        autostart.connect("toggled", self._on_autostart)
        m.append(autostart)

        sep()
        copy = Gtk.MenuItem(label="Özeti panoya kopyala")
        copy.connect("activate", self._on_copy)
        m.append(copy)

        if shutil.which("gnome-system-monitor"):
            sysmon = Gtk.MenuItem(label="Sistem Monitörü'nü aç")
            sysmon.connect("activate", lambda *_: subprocess.Popen(
                ["gnome-system-monitor"], start_new_session=True))
            m.append(sysmon)

        quit_item = Gtk.MenuItem(label="Çıkış")
        quit_item.connect("activate", lambda *_: self.quit())
        m.append(quit_item)

        self._update_setting_labels()
        m.show_all()
        return m

    def _update_setting_labels(self):
        self.mi_history.set_label(f"Grafik süresi: {self._hist_long()}")
        self.mi_unit.set_label("Ağ hız birimi: " + ("Mbps" if self._bits() else "MB/s"))

    # ── menü olayları ──
    def _refresh_now(self):
        if self.last_snapshot:
            self._update_panel(self.last_snapshot)
            self._update_menu(self.last_snapshot)
            self._update_icons(self.last_snapshot["t"])

    def _on_panel_toggle(self, item, key):
        self.cfg["panel"][key] = item.get_active()
        save_config(self.cfg)
        self._apply_visibility()
        self._refresh_now()

    def _on_history(self, item, sec):
        if item.get_active():
            self.cfg["history"] = sec
            save_config(self.cfg)
            self._update_setting_labels()
            self._refresh_now()

    def _on_unit(self, item, val):
        if item.get_active():
            self.cfg["net_unit"] = val
            save_config(self.cfg)
            self._update_setting_labels()
            self._refresh_now()

    def _on_interval(self, item, sec):
        if item.get_active():
            self.cfg["interval"] = sec
            save_config(self.cfg)
            self.wake_event.set()

    def _on_alerts(self, item):
        self.cfg["alerts"] = item.get_active()
        save_config(self.cfg)

    def _on_autostart(self, item):
        try:
            if item.get_active():
                os.makedirs(os.path.dirname(AUTOSTART_FILE), exist_ok=True)
                with open(AUTOSTART_FILE, "w") as f:
                    f.write(
                        "[Desktop Entry]\n"
                        "Type=Application\n"
                        f"Name={APP_NAME}\n"
                        "Comment=Panelde CPU/GPU/RAM/ağ bilgileri\n"
                        f"Exec={sys.executable} {os.path.abspath(__file__)}\n"
                        "Icon=utilities-system-monitor\n"
                        "X-GNOME-Autostart-enabled=true\n"
                        "X-GNOME-Autostart-Delay=5\n"
                    )
            elif os.path.exists(AUTOSTART_FILE):
                os.remove(AUTOSTART_FILE)
        except OSError as e:
            self._notify("Otomatik başlatma ayarlanamadı", str(e))

    def _on_copy(self, *_):
        if not self.last_snapshot:
            return
        text = self._summary_text(self.last_snapshot)
        # Wayland'de (Ubuntu 24.04 varsayılanı) odaksız GTK penceresi panoya yazamayabilir
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]):
            if cmd[0] == "wl-copy" and not os.environ.get("WAYLAND_DISPLAY"):
                continue
            if shutil.which(cmd[0]):
                try:
                    subprocess.run(cmd, input=text, text=True, timeout=3, check=True)
                    return
                except (OSError, subprocess.SubprocessError):
                    pass
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(text, -1)
        cb.store()

    # ── veri toplama (arka plan iş parçacığı) ──
    def _worker(self):
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            try:
                snap = self._collect()
                GLib.idle_add(self._apply, snap)
            except Exception:
                traceback.print_exc()
            wait = max(0.2, self.cfg["interval"] - (time.monotonic() - t0))
            self.wake_event.wait(wait)
            self.wake_event.clear()

    def _collect(self):
        dgpus, igpus = self.gpus.sample()
        return {
            "t": time.monotonic(),
            "cpu": self.cpu.sample(),
            "sensors": self.sensors.sample(),
            "gpus": dgpus,
            "igpus": igpus,
            "mem": Memory.sample(),
            "net": self.net.sample(),
            "disk": self.disks.sample(),
            "bat": self.battery.sample(),
            "procs": self.procs.sample(),
            "uptime": float((read_file("/proc/uptime", "0") or "0").split()[0]),
        }

    # ── arayüz güncelleme (ana iş parçacığı) ──
    def _apply(self, s):
        self.last_snapshot = s
        try:
            self._record(s)
            avail = bool(s["gpus"])
            if avail != self.gpu_available:
                self.gpu_available = avail
                self._apply_visibility()
            self._update_panel(s)
            self._update_menu(s)
            self._update_icons(s["t"])
            self._check_alerts(s)
        except Exception:
            traceback.print_exc()
        return False

    def _record(self, s):
        t = s["t"]
        g = self._primary_gpu(s)
        vals = {
            "cpu": s["cpu"]["total"],
            "cpu_temp": s["sensors"]["cpu_temp"],
            "gpu": g.get("util") if g else None,
            "gpu_temp": g.get("temp") if g else None,
            "ram": s["mem"]["pct"],
            "rx": s["net"]["rx_rate"],
            "tx": s["net"]["tx_rate"],
            "dr": s["disk"]["read_rate"],
            "dw": s["disk"]["write_rate"],
        }
        for k, v in vals.items():
            self.series[k].add(t, v)

    def _stats(self, key):
        return self.series[key].stats(self.last_snapshot["t"], self.cfg["history"])

    @staticmethod
    def _primary_gpu(s):
        return s["gpus"][0] if s["gpus"] else None

    def _update_panel(self, s):
        p = self.cfg["panel"]
        bits = self._bits()
        labels = {}

        parts = ["CPU", fmt_pct(s["cpu"]["total"], pad=True)]
        if p.get("cpu_temp") and s["sensors"]["cpu_temp"] is not None:
            parts.append(f"{s['sensors']['cpu_temp']:.0f}°")
        labels["cpu"] = " ".join(parts)

        g = self._primary_gpu(s)
        if g:
            parts = ["GPU"]
            if g.get("util") is not None:
                parts.append(fmt_pct(g["util"], pad=True))
            if p.get("gpu_temp") and g.get("temp") is not None:
                parts.append(f"{g['temp']:.0f}°")
            if p.get("vram") and g.get("vram_total"):
                parts.append("· VRAM " + fmt_pct(100 * g["vram_used"] / g["vram_total"]))
            labels["gpu"] = " ".join(parts)

        labels["ram"] = "RAM " + fmt_pct(s["mem"]["pct"], pad=True)
        n = s["net"]
        # Panelde yer kısıtlı (saat ortada, sağ taraf dolunca GNOME etiketleri "…" ile keser)
        labels["net"] = f"↓ {fmt_speed(n['rx_rate'], bits)}  ↑ {fmt_speed(n['tx_rate'], bits)}"
        d = s["disk"]
        labels["disk"] = f"Oku {fmt_speed(d['read_rate'])}  Yaz {fmt_speed(d['write_rate'])}"

        for k in self.visible:
            self.inds[k].set_label(labels.get(k, ""), "")

    def _stat_line(self, key, fmt, extra_key=None, extra_fmt=None):
        st = self._stats(key)
        if not st:
            return None
        line = f"Son {self._hist_short()}: ortalama {fmt(st[0])} · en yüksek {fmt(st[1])}"
        if extra_key:
            ex = self._stats(extra_key)
            if ex:
                line += f" · en sıcak {extra_fmt(ex[1])}"
        return line

    def _update_menu(self, s):
        bits = self._bits()
        hs = self._hist_short()
        c, sn = s["cpu"], s["sensors"]
        freq = f" · {c['freq_avg'] / 1000:.2f} GHz" if c["freq_avg"] else ""
        self.mi_cpu.set_label(f"CPU  {fmt_pct(c['total'])} · {fmt_temp(sn['cpu_temp'])}{freq}")
        lines = [self.cpu.model]
        st = self._stat_line("cpu", fmt_pct, "cpu_temp", fmt_temp)
        if st:
            lines.append(st)
        if c["freq_max"]:
            mx = f" / maks {self.cpu.max_freq / 1000:.2f} GHz" if self.cpu.max_freq else ""
            lines.append(f"En yüksek çekirdek frekansı: {c['freq_max'] / 1000:.2f} GHz{mx}")
        la = c["load"]
        lines.append(f"Yük ortalaması: {la[0]:.2f}  {la[1]:.2f}  {la[2]:.2f}")
        cores = [f"{v:.0f}" for v in c["cores"]]
        per_line = 8
        for i in range(0, min(len(cores), per_line * 3), per_line):
            prefix = "Çekirdekler %: " if i == 0 else "                       "
            lines.append(prefix + "  ".join(x.rjust(3, FIGURE_SPACE) for x in cores[i:i + per_line]))
        self.ln_cpu.set(lines)

        # GPU'lar
        glines = []
        for gi_, g in enumerate(s["gpus"]):
            head = f"GPU  {fmt_pct(g.get('util'))} · {fmt_temp(g.get('temp'))}"
            if g.get("clock"):
                head += f" · {g['clock']:.0f} MHz"
            if g.get("power") is not None:
                head += f" · {g['power']:.1f} W"
            glines.append(head)
            sub = [g["name"] + (f"  ({g['pstate']})" if g.get("pstate") else "")]
            if gi_ == 0:
                st = self._stat_line("gpu", fmt_pct, "gpu_temp", fmt_temp)
                if st:
                    sub.append(st)
            if g.get("vram_total"):
                pct = 100 * g["vram_used"] / g["vram_total"]
                sub.append(f"VRAM: {fmt_bytes(g['vram_used'])} / {fmt_bytes(g['vram_total'])} ({fmt_pct(pct)})")
            extra = []
            if g.get("mem_util") is not None:
                extra.append(f"bellek denetleyici {fmt_pct(g['mem_util'])}")
            if g.get("mem_clock"):
                extra.append(f"bellek {g['mem_clock']:.0f} MHz")
            if g.get("power_limit"):
                extra.append(f"güç limiti {g['power_limit']:.0f} W")
            if g.get("fan") is not None:
                extra.append(f"fan {fmt_pct(g['fan'])}")
            if extra:
                sub.append(" · ".join(extra))
            glines += ["     " + x for x in sub]
        for ig in s["igpus"]:
            if ig.get("clock") is not None:
                mx = f" / {ig['clock_max']}" if ig.get("clock_max") else ""
                glines.append(f"     {ig['name']}: {ig['clock']}{mx} MHz")
        self.ln_gpu.set(glines)
        self.sep_gpu.set_visible(bool(glines))

        mem = s["mem"]
        self.mi_ram.set_label(
            f"RAM  {fmt_pct(mem['pct'])} · {fmt_bytes(mem['used'])} / {fmt_bytes(mem['total'])}"
        )
        rl = []
        st = self._stat_line("ram", fmt_pct)
        if st:
            rl.append(st)
        rl.append(f"Kullanılabilir: {fmt_bytes(mem['avail'])} · Önbellek: {fmt_bytes(mem['cache'])}")
        if mem["swap_total"]:
            rl.append(f"Swap: {fmt_bytes(mem['swap_used'])} / {fmt_bytes(mem['swap_total'])} "
                      f"({fmt_pct(mem['swap_pct'])})")
        self.ln_ram.set(rl)

        # Ağ
        n = s["net"]
        sp = lambda v: fmt_speed(v, bits)  # noqa: E731
        self.mi_net.set_label(f"Ağ  ↓ indirme {sp(n['rx_rate'])}   ↑ yükleme {sp(n['tx_rate'])}")
        nl = []
        link = n.get("link") or {}
        if n["iface"]:
            if link.get("type") == "wifi":
                parts = ["Wi-Fi"]
                if link.get("ssid"):
                    parts.append(f"“{link['ssid']}”")
                if link.get("freq"):
                    f = link["freq"]
                    parts.append("2.4 GHz" if f < 3000 else "5 GHz" if f < 5925 else "6 GHz")
                if link.get("rate"):
                    parts.append(f"bağlantı hızı {link['rate']:.0f} Mbit/s")
                sig = None
                if link.get("signal") is not None:
                    sig = f"%{link['signal']:.0f}"
                elif n["wifi"]:
                    sig = fmt_pct(n["wifi"]["quality"])
                if sig and n["wifi"]:
                    sig += f" ({n['wifi']['dbm']:.0f} dBm)"
                if sig:
                    parts.append("sinyal " + sig)
                nl.append(" · ".join(parts))
            elif link.get("type") == "ethernet":
                nl.append("Kablolu" + (f" · bağlantı hızı {link['rate']} Mbit/s" if link.get("rate") else ""))
            else:
                nl.append("Sanal arayüz / VPN")
            nl.append(f"Arayüz {n['iface']}" + (f" · IP {n['ip']}" if n["ip"] else ""))
        else:
            nl.append("Bağlantı yok")
        rx_st, tx_st = self._stats("rx"), self._stats("tx")
        if rx_st and tx_st:
            nl.append(f"Son {hs} ortalama: ↓ {sp(rx_st[0])}  ↑ {sp(tx_st[0])}")
            nl.append(f"Son {hs} en yüksek: ↓ {sp(rx_st[1])}  ↑ {sp(tx_st[1])}")
        nl.append(f"Bu oturumda: ↓ {fmt_bytes(n['session_rx'])}  ↑ {fmt_bytes(n['session_tx'])}"
                  f" · açılıştan beri: ↓ {fmt_bytes(n['boot_rx'])}  ↑ {fmt_bytes(n['boot_tx'])}")
        nl.append(f"Grafik: camgöbeği = indirme, turuncu = yükleme · üst sınır {sp(self.net_scale)}"
                  if getattr(self, "net_scale", None) else "Grafik: camgöbeği = indirme, turuncu = yükleme")
        self.ln_net.set(nl)

        # Disk
        d = s["disk"]
        self.mi_disk.set_label(f"Disk  okuma {fmt_speed(d['read_rate'])} · yazma {fmt_speed(d['write_rate'])}")
        dl = []
        r_st, w_st = self._stats("dr"), self._stats("dw")
        if r_st and w_st:
            dl.append(f"Son {hs} en yüksek: okuma {fmt_speed(r_st[1])} · yazma {fmt_speed(w_st[1])}"
                      " (grafik: sarı = okuma, pembe = yazma)")
        for mt in d["mounts"]:
            dl.append(f"{mt['mount']}: {fmt_bytes(mt['used'])} / {fmt_bytes(mt['total'])} "
                      f"({fmt_pct(mt['pct'])}) · boş {fmt_bytes(mt['free'])}")
        for lbl, t in sn["disk_temps"]:
            if t is not None:
                dl.append(f"{lbl}: {fmt_temp(t)}")
        self.ln_disk.set(dl)

        b = s["bat"]
        bl = []
        if b and b["pct"] is not None:
            head = f"Pil  %{b['pct']} · {b['status_tr']}"
            if b["watts"]:
                head += f" · {b['watts']:.1f} W"
            if b["remaining"]:
                head += (" · dolmasına " if b["status"] == "Charging" else " · kalan ") + fmt_duration(b["remaining"])
            bl.append(head)
            if b["health"]:
                cyc = f" · {b['cycles']} döngü" if b.get("cycles") else ""
                bl.append(f"     Pil sağlığı: {fmt_pct(b['health'])}{cyc}")
        self.ln_bat.set(bl)
        self.sep_bat.set_visible(bool(bl))

        self.mi_sys.set_label(
            f"Çalışma süresi: {fmt_duration(s['uptime'])} · {s['procs']['count']} süreç"
        )
        # Masaüstü anakartlarda (nct6775/it87) bağlı olmayan fanlar 0 RPM görünür: gizle
        self.ln_fans.set([f"Fan {lbl}: {rpm} RPM" for lbl, rpm in sn["fans"] if rpm])

        pr = s["procs"]
        self.ln_top_cpu.set([f"{fmt_pct(v).ljust(6)}  {name}" for name, v in pr["top_cpu"]]
                            or ["(ölçülüyor…)"])
        self.ln_top_mem.set([f"{fmt_bytes(v).ljust(9)}  {name}" for name, v in pr["top_mem"]])

    # ── simgeler: geçmiş grafikleri ──
    def _render_graph(self, key, layers, vmax):
        """layers: [(sütun değerleri, renk)], vmax: grafiğin üst sınırı."""
        if cairo is None:
            return "utilities-system-monitor"
        size, pad, r = 48, 3, 7
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        cr = cairo.Context(surf)
        # yuvarlak köşeli zemin
        x0, y0, x1, y1 = 0.5, 0.5, size - 0.5, size - 0.5
        cr.new_sub_path()
        cr.arc(x1 - r, y0 + r, r, -math.pi / 2, 0)
        cr.arc(x1 - r, y1 - r, r, 0, math.pi / 2)
        cr.arc(x0 + r, y1 - r, r, math.pi / 2, math.pi)
        cr.arc(x0 + r, y0 + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.set_source_rgba(1, 1, 1, 0.14)
        cr.fill_preserve()
        cr.clip()

        gw = gh = size - 2 * pad
        bottom = pad + gh
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        for cols, color in layers:
            n = len(cols)
            if n == 0:
                continue
            step = gw / (n - 1) if n > 1 else 0
            pts = [(pad + i * step, bottom - max(0.0, min(1.0, v / vmax)) * gh)
                   for i, v in enumerate(cols) if v is not None]
            if not pts:
                continue
            if len(pts) == 1:
                pts = [(pad + gw - 4, pts[0][1]), (pad + gw, pts[0][1])]
            cr.move_to(pts[0][0], bottom)
            for pt in pts:
                cr.line_to(*pt)
            cr.line_to(pts[-1][0], bottom)
            cr.close_path()
            cr.set_source_rgba(*color, 0.40)
            cr.fill()
            cr.move_to(*pts[0])
            for pt in pts[1:]:
                cr.line_to(*pt)
            cr.set_source_rgb(*color)
            cr.set_line_width(3)
            cr.stroke()

        # GNOME eklentisi simgeyi dosya yoluna göre önbellekliyor: her seferinde yeni ad
        # kullan, panelin henüz okuyor olabileceği bir önceki dosyayı bırak, daha eskileri sil
        self.icon_seq += 1
        path = os.path.join(RUNTIME_DIR, f"{key}-{self.icon_seq}.png")
        surf.write_to_png(path)
        hist = self.icon_files.setdefault(key, [])
        hist.append(path)
        while len(hist) > 2:
            try:
                os.remove(hist.pop(0))
            except OSError:
                pass
        return path

    def _update_icons(self, now):
        win = self.cfg["history"]
        n = max(2, min(GRAPH_COLUMNS, round(win / self.cfg["interval"])))

        def cols(k, agg="mean"):
            return self.series[k].columns(now, win, n, agg)

        def peak(*lists, floor):
            # Hız grafiklerinde ölçek = penceredeki en yüksek değer (en az `floor`)
            vals = [v for lst in lists for v in lst if v is not None]
            return max([floor] + vals)

        specs = {}
        if "cpu" in self.visible:
            specs["cpu"] = ([(cols("cpu"), COLORS["cpu"])], 100, "CPU geçmişi")
        if "gpu" in self.visible:
            specs["gpu"] = ([(cols("gpu"), COLORS["gpu"])], 100, "GPU geçmişi")
        if "ram" in self.visible:
            specs["ram"] = ([(cols("ram"), COLORS["ram"])], 100, "RAM geçmişi")
        rx, tx = cols("rx", "max"), cols("tx", "max")
        self.net_scale = peak(rx, tx, floor=64 * 1024)
        if "net" in self.visible:
            specs["net"] = ([(rx, COLORS["rx"]), (tx, COLORS["tx"])], self.net_scale, "Ağ geçmişi")
        if "disk" in self.visible:
            dr, dw = cols("dr", "max"), cols("dw", "max")
            specs["disk"] = ([(dr, COLORS["dr"]), (dw, COLORS["dw"])],
                             peak(dr, dw, floor=1024 * 1024), "Disk geçmişi")
        for key, (layers, vmax, desc) in specs.items():
            self.inds[key].set_icon_full(self._render_graph(key, layers, vmax), desc)

    # ── uyarılar ──
    def _notify(self, title, body, urgency="normal"):
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", APP_NAME, "-u", urgency,
                              "-i", "dialog-warning", title, body])

    def _alert(self, key, title, body):
        now = time.monotonic()
        if now - self.last_alert.get(key, -1e9) < self.cfg["alert_cooldown"]:
            return
        self.last_alert[key] = now
        self._notify(title, body, "critical")

    def _check_alerts(self, s):
        if not self.cfg["alerts"]:
            return
        t = s["sensors"]["cpu_temp"]
        if t is not None and t >= self.cfg["alert_cpu_temp"]:
            self._alert("cpu_temp", "CPU çok ısındı", f"CPU sıcaklığı {t:.0f}°C")
        for g in s["gpus"]:
            if g.get("temp") is not None and g["temp"] >= self.cfg["alert_gpu_temp"]:
                self._alert("gpu_temp", "GPU çok ısındı", f"{g['name']} sıcaklığı {g['temp']:.0f}°C")
        if s["mem"]["pct"] >= self.cfg["alert_ram"]:
            top = s["procs"]["top_mem"][:3]
            who = ", ".join(f"{n} ({fmt_bytes(v)})" for n, v in top)
            self._alert("ram", "RAM neredeyse dolu",
                        f"Kullanım {fmt_pct(s['mem']['pct'])}. En çok kullananlar: {who}")

    # ── özet metni ──
    def _summary_text(self, s):
        c, sn, mem, n, d = s["cpu"], s["sensors"], s["mem"], s["net"], s["disk"]
        bits = self._bits()
        out = [
            f"CPU: {self.cpu.model} — {fmt_pct(c['total'])}, {fmt_temp(sn['cpu_temp'])}"
            + (f", {c['freq_avg'] / 1000:.2f} GHz" if c["freq_avg"] else ""),
        ]
        for g in s["gpus"]:
            line = f"GPU: {g['name']} — {fmt_pct(g.get('util'))}, {fmt_temp(g.get('temp'))}"
            if g.get("vram_total"):
                line += f", VRAM {fmt_bytes(g['vram_used'])} / {fmt_bytes(g['vram_total'])}"
            if g.get("power") is not None:
                line += f", {g['power']:.1f} W"
            out.append(line)
        out.append(f"RAM: {fmt_bytes(mem['used'])} / {fmt_bytes(mem['total'])} ({fmt_pct(mem['pct'])})"
                   f", Swap {fmt_bytes(mem['swap_used'])} / {fmt_bytes(mem['swap_total'])}")
        out.append(f"Ağ: ↓ {fmt_speed(n['rx_rate'], bits)} ↑ {fmt_speed(n['tx_rate'], bits)}"
                   + (f" ({n['iface']})" if n["iface"] else ""))
        for mt in d["mounts"]:
            out.append(f"Disk {mt['mount']}: {fmt_bytes(mt['used'])} / {fmt_bytes(mt['total'])} ({fmt_pct(mt['pct'])})")
        b = s["bat"]
        if b and b["pct"] is not None:
            out.append(f"Pil: %{b['pct']} ({b['status_tr']})"
                       + (f", sağlık {fmt_pct(b['health'])}" if b["health"] else ""))
        out.append(f"Çalışma süresi: {fmt_duration(s['uptime'])}")
        return "\n".join(out)

    def quit(self):
        self.stop_event.set()
        self.wake_event.set()
        Gtk.main_quit()
        self._cleanup_icons()


def single_instance_lock():
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    fd = os.open(os.path.join(RUNTIME_DIR, "lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"{APP_NAME} zaten çalışıyor.", file=sys.stderr)
        sys.exit(0)
    return fd


def main():
    _lock = single_instance_lock()  # noqa: F841 — süreç boyunca açık kalmalı
    app = TrayApp()
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda *_: (app.quit(), False)[1])
    Gtk.main()


if __name__ == "__main__":
    main()
