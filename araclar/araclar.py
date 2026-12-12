#!/usr/bin/env python3
"""Araçlar — useful-apps uygulamalarını sekmelerde toplayan pencere.

Tepsi uygulamaları (Sistem Monitörü, Ağ Monitörü, Opera VPN) yine kendi süreçlerinde, üst
panelde çalışır; bu pencere onları başlatıp durdurur, oturum açılışında başlamalarını ayarlar ve
kısa bir durum gösterir. Dosya Kurtarma ise doğrudan bir sekme olarak gömülüdür.

Yeni sekme eklemek: `Tab` alt sınıfı yaz, `TABS` listesine ekle.
"""

import importlib.util
import os
import signal
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sanitize_snap_env():
    """Snap ile kurulu VS Code terminalinden başlatılınca sızan GTK/GIO yollarını temizle."""
    keys = ("GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE", "GIO_MODULE_DIR",
            "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "GSETTINGS_SCHEMA_DIR", "LOCPATH")
    bad = [k for k in keys if "/snap/" in os.environ.get(k, "")]
    if not bad or os.environ.get("ARACLAR_SANITIZED"):
        return
    env = dict(os.environ)
    for k in bad:
        env.pop(k, None)
    for k in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        orig = env.pop(f"{k}_VSCODE_SNAP_ORIG", None)
        if orig is not None:
            env[k] = orig
    env["ARACLAR_SANITIZED"] = "1"
    os.execve(sys.executable, [sys.executable] + sys.argv, env)


if __name__ == "__main__":
    _sanitize_snap_env()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

APP_ID = "io.github.bilalfedai.Araclar"
AUTOSTART_DIR = os.path.expanduser("~/.config/autostart")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def find_pids(script):
    """Komut satırında bu betik yolu geçen süreçler (yalnızca bu kullanıcının)."""
    pids = []
    me = os.getuid()
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            if os.stat("/proc/" + d).st_uid != me:
                continue
            with open("/proc/%s/cmdline" % d, "rb") as f:
                args = f.read().split(b"\x00")
        except OSError:
            continue
        for a in args[1:3]:
            a = a.decode("utf-8", "replace")
            if a and not a.startswith("/") and not a.startswith("-"):
                try:
                    a = os.path.normpath(os.path.join(os.readlink("/proc/%s/cwd" % d), a))
                except OSError:
                    continue
            if a == script:
                pids.append(int(d))
                break
    return pids


def port_listening(port):
    want = ":%04X" % port
    for fn in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(fn) as f:
                for line in f.readlines()[1:]:
                    p = line.split()
                    if p[1].endswith(want) and p[3] == "0A":
                        return True
        except OSError:
            pass
    return False


def label(text="", dim=False, bold=False, wrap=True, sel=False):
    lab = Gtk.Label(xalign=0, wrap=wrap, selectable=sel)
    if bold:
        lab.set_markup("<b>%s</b>" % GLib.markup_escape_text(text))
    else:
        lab.set_text(text)
    if dim:
        lab.get_style_context().add_class("dim-label")
    return lab


# ───────────────────────────── sekmeler ─────────────────────────────


class Tab(Gtk.Box):
    title = "?"
    icon = "applications-system"

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10, border_width=18)

    def refresh(self):
        """Sekme görünürken birkaç saniyede bir çağrılır."""

    def shutdown(self):
        pass


class TrayTab(Tab):
    """Bir tepsi uygulamasını yöneten sekme: durum, başlat/durdur, oturum açılışında başlat."""
    script = ""
    autostart_name = ""
    run_args = ()        # python3'e betikten önce verilecek seçenekler (ör. -I)
    description = ""
    autostart_comment = ""
    autostart_icon = "applications-system"
    autostart_extra = ""

    def __init__(self):
        super().__init__()
        head = Gtk.Box(spacing=12)
        head.pack_start(Gtk.Image.new_from_icon_name(self.icon, Gtk.IconSize.DIALOG), False, False, 0)
        v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        t = Gtk.Label(xalign=0)
        t.set_markup("<span size='x-large'><b>%s</b></span>" % GLib.markup_escape_text(self.title))
        v.pack_start(t, False, False, 0)
        v.pack_start(label(self.description, dim=True), False, False, 0)
        head.pack_start(v, True, True, 0)
        self.pack_start(head, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=8, margin_top=6)
        self.lbl_state = Gtk.Label(xalign=0)
        grid.attach(label("Panel simgesi:", bold=True, wrap=False), 0, 0, 1, 1)
        grid.attach(self.lbl_state, 1, 0, 1, 1)
        btns = Gtk.Box(spacing=6)
        self.btn_start = Gtk.Button(label="Başlat")
        self.btn_start.connect("clicked", lambda *_: self.start())
        self.btn_stop = Gtk.Button(label="Durdur")
        self.btn_stop.connect("clicked", lambda *_: self.stop())
        self.btn_restart = Gtk.Button(label="Yeniden başlat")
        self.btn_restart.connect("clicked", lambda *_: (self.stop(), GLib.timeout_add(800, self._start_later)))
        for b in (self.btn_start, self.btn_stop, self.btn_restart):
            btns.pack_start(b, False, False, 0)
        grid.attach(btns, 1, 1, 1, 1)
        self.chk_auto = Gtk.CheckButton(label="Oturum açılışında başlat")
        self.chk_auto.set_active(os.path.exists(self.autostart_path()))
        self.chk_auto.connect("toggled", self._on_auto)
        grid.attach(self.chk_auto, 1, 2, 1, 1)
        self.pack_start(grid, False, False, 0)
        self.extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10)
        self.pack_start(self.extra, True, True, 0)
        self.refresh()

    def autostart_path(self):
        return os.path.join(AUTOSTART_DIR, self.autostart_name + ".desktop")

    def pids(self):
        return find_pids(self.script)

    def _start_later(self):
        self.start()
        return False

    def start(self):
        if self.pids():
            return
        subprocess.Popen(["/usr/bin/python3", *self.run_args, self.script], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         cwd=os.path.dirname(self.script))
        GLib.timeout_add(1500, lambda: self.refresh() and False)

    def stop(self):
        for pid in self.pids():
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        GLib.timeout_add(800, lambda: self.refresh() and False)

    def _on_auto(self, chk):
        path = self.autostart_path()
        try:
            if chk.get_active():
                os.makedirs(AUTOSTART_DIR, exist_ok=True)
                with open(path, "w") as f:
                    f.write("[Desktop Entry]\nType=Application\nName=%s\nComment=%s\n"
                            "Exec=/usr/bin/python3 %s%s\nIcon=%s\nX-GNOME-Autostart-enabled=true\n"
                            "X-GNOME-Autostart-Delay=5\n%s"
                            % (self.title, self.autostart_comment,
                               "".join(a + " " for a in self.run_args), self.script,
                               self.autostart_icon, self.autostart_extra))
            elif os.path.exists(path):
                os.remove(path)
        except OSError as e:
            chk.set_active(not chk.get_active())
            dlg = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True,
                                    message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.OK,
                                    text="Ayarlanamadı: %s" % e.strerror)
            dlg.run()
            dlg.destroy()

    def refresh(self):
        running = bool(self.pids())
        self.lbl_state.set_markup('<span foreground="%s">●</span> %s' % (
            "#2e9e4f" if running else "#d33c3c", "çalışıyor" if running else "kapalı"))
        self.btn_start.set_sensitive(not running)
        self.btn_stop.set_sensitive(running)
        self.btn_restart.set_sensitive(running)


class SistemTab(TrayTab):
    title = "Sistem Monitörü"
    icon = "utilities-system-monitor"
    script = os.path.join(ROOT, "sysmon-tray", "sysmon_tray.py")
    autostart_name = "sysmon-tray"
    autostart_comment = "Panelde CPU/GPU/RAM/ağ bilgileri"
    autostart_icon = "utilities-system-monitor"
    description = ("Üst panelde CPU, GPU, RAM, ağ ve disk kullanımı, geçmiş grafikleriyle. "
                   "Ayrıntılar panel simgesinin menüsünde.")

    def __init__(self):
        super().__init__()
        self.lbl_now = label(sel=True)
        self.extra.pack_start(label("Şu an", bold=True), False, False, 0)
        self.extra.pack_start(self.lbl_now, False, False, 0)
        self._prev = None
        self.refresh()

    def refresh(self):
        super().refresh()
        if not hasattr(self, "lbl_now"):
            return
        try:
            with open("/proc/stat") as f:
                c = [int(x) for x in f.readline().split()[1:]]
            idle, total = c[3] + c[4], sum(c)
            cpu = ""
            if self._prev:
                di, dt = idle - self._prev[0], total - self._prev[1]
                cpu = "%%%d" % round(100 * (1 - di / dt)) if dt else ""
            self._prev = (idle, total)
            mem = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":")
                    mem[k] = int(v.split()[0])
            used = mem["MemTotal"] - mem["MemAvailable"]
            with open("/proc/loadavg") as f:
                load = f.read().split()[:3]
            with open("/proc/uptime") as f:
                up = float(f.read().split()[0])
            self.lbl_now.set_text("CPU: %s · yük %s\nRAM: %.1f / %.1f GB (%%%d)\nÇalışma süresi: %d sa %d dk" % (
                cpu or "ölçülüyor…", " ".join(load), used / 1048576, mem["MemTotal"] / 1048576,
                100 * used / mem["MemTotal"], up // 3600, up % 3600 // 60))
        except (OSError, ValueError, KeyError):
            pass


class AgTab(TrayTab):
    title = "Ağ Monitörü"
    icon = "network-workgroup"
    script = os.path.join(ROOT, "netmon-tray", "netmon_tray.py")
    autostart_name = "netmon-tray"
    autostart_comment = "Panelde ağ gecikmesi, paket kaybı ve DNS"
    autostart_icon = "network-workgroup"
    description = ("Üst panelde ping, paket kaybı, modem gecikmesi ve DNS; kesintileri kaydeder, "
                   "DNS sunucusunu değiştirir.")
    log_dir = os.path.join(ROOT, "netmon-tray", "kayit")

    def __init__(self):
        super().__init__()
        top = Gtk.Box(spacing=8)
        top.pack_start(label("Son kesintiler", bold=True), True, True, 0)
        b = Gtk.Button(label="Kayıt klasörünü aç")
        b.connect("clicked", lambda *_: self._open_logs())
        top.pack_end(b, False, False, 0)
        self.extra.pack_start(top, False, False, 0)
        self.lbl_out = label(sel=True)
        self.lbl_out.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        sw = Gtk.ScrolledWindow()
        sw.add(self.lbl_out)
        self.extra.pack_start(sw, True, True, 0)
        self._mtime = None
        self.refresh()

    def _open_logs(self):
        d = self.log_dir if os.path.isdir(self.log_dir) else os.path.expanduser("~/.local/state/netmon-tray")
        try:
            Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(d, None), None)
        except GLib.Error:
            pass

    def refresh(self):
        super().refresh()
        if not hasattr(self, "lbl_out"):
            return
        path = os.path.join(self.log_dir, "kesintiler.log")
        try:
            mt = os.path.getmtime(path)
        except OSError:
            self.lbl_out.set_text("Henüz kayıtlı kesinti yok.")
            return
        if mt == self._mtime:
            return
        self._mtime = mt
        rows = []
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [ln for ln in f.readlines()[-200:] if not ln.startswith("#")]
        for ln in reversed(lines[-15:]):
            p = ln.rstrip("\n").split("\t")
            if len(p) < 3:
                continue
            try:
                dur = float(p[1])
            except ValueError:
                continue
            hint = p[5] if len(p) > 5 else ""
            rows.append("%s · %s · %s%s" % (p[0][:16], ("%d sn" % dur) if dur < 120 else ("%d dk" % (dur // 60)),
                                            p[2], (" — " + hint) if hint else ""))
        self.lbl_out.set_text("\n".join(rows) or "Henüz kayıtlı kesinti yok.")


class VpnTab(TrayTab):
    title = "Opera VPN"
    icon = "network-vpn"
    script = os.path.join(ROOT, "opera-vpn", "opera-vpn-tray.py")
    run_args = ("-I",)
    autostart_name = "opera-vpn-tray"
    autostart_comment = "Üst çubukta Opera VPN aç/kapa simgesi"
    autostart_icon = os.path.join(ROOT, "opera-vpn", "icons", "opera-vpn-default.png")
    description = ("Opera'nın ücretsiz VPN'i yerel proxy olarak: HTTP 127.0.0.1:18080. JDownloader, "
                   "Firefox (FoxyProxy) gibi programlar bu adresi kullanır.")

    def __init__(self):
        super().__init__()
        self.extra.pack_start(label("VPN bağlantısı", bold=True), False, False, 0)
        row = Gtk.Box(spacing=8)
        self.lbl_vpn = Gtk.Label(xalign=0)
        row.pack_start(self.lbl_vpn, False, False, 0)
        self.btn_vpn_on = Gtk.Button(label="VPN'i aç")
        self.btn_vpn_on.connect("clicked", lambda *_: self._vpn("opera-vpn.sh", "start"))
        self.btn_vpn_off = Gtk.Button(label="VPN'i kapat")
        self.btn_vpn_off.connect("clicked", lambda *_: self._vpn("opera-vpn-durdur.sh"))
        row.pack_start(self.btn_vpn_on, False, False, 0)
        row.pack_start(self.btn_vpn_off, False, False, 0)
        self.extra.pack_start(row, False, False, 0)
        self.lbl_out = label(dim=True, sel=True)
        self.extra.pack_start(self.lbl_out, False, False, 0)
        self.extra.pack_start(label("Sunucu seçimi, Tor ve sahte alan adı ayarları panel simgesinin menüsünde.",
                                    dim=True), False, False, 0)
        self.refresh()

    def _vpn(self, script, *args):
        path = os.path.join(ROOT, "opera-vpn", script)
        self.btn_vpn_on.set_sensitive(False)
        self.btn_vpn_off.set_sensitive(False)
        self.lbl_out.set_text("Bekleyin…")

        def done(proc, res):
            try:
                _, out, _ = proc.communicate_utf8_finish(res)
            except GLib.Error as e:
                out = e.message
            self.lbl_out.set_text((out or "").strip().splitlines()[-1] if (out or "").strip() else "")
            self.refresh()

        proc = Gio.Subprocess.new([path, *args], Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
        proc.communicate_utf8_async(None, None, done)

    def refresh(self):
        super().refresh()
        if not hasattr(self, "lbl_vpn"):
            return
        on = port_listening(18080)
        tor = port_listening(9050)
        self.lbl_vpn.set_markup('<span foreground="%s">●</span> %s%s' % (
            "#2e9e4f" if on else "#d33c3c", "açık (127.0.0.1:18080)" if on else "kapalı",
            " · Tor çalışıyor" if tor else ""))
        self.btn_vpn_on.set_sensitive(not on)
        self.btn_vpn_off.set_sensitive(on)


class KurtarmaTab(Tab):
    title = "Dosya Kurtarma"
    icon = "drive-harddisk"

    def __init__(self):
        super().__init__()
        self.set_border_width(0)
        mod = load_module("dosya_kurtarma", os.path.join(ROOT, "dosya-kurtarma", "dosya_kurtarma.py"))
        self.panel = mod.KurtarmaPaneli()
        self.pack_start(self.panel, True, True, 0)

    def shutdown(self):
        self.panel.shutdown()


class UsbTab(Tab):
    title = "USB Temizle"
    icon = "drive-removable-media"

    def __init__(self):
        super().__init__()
        self.set_border_width(0)
        mod = load_module("usb_temizle", os.path.join(ROOT, "usb-temizle", "usb_temizle.py"))
        self.panel = mod.TemizlePaneli()
        self.pack_start(self.panel, True, True, 0)

    def refresh(self):
        self.panel.refresh()

    def shutdown(self):
        self.panel.shutdown()


class IsTakipTab(Tab):
    title = "İş Takip"
    icon = "x-office-address-book"

    def __init__(self):
        super().__init__()
        self.set_border_width(0)
        mod = load_module("is_takip", os.path.join(ROOT, "is-takip", "is_takip.py"))
        self.panel = mod.TakipPaneli()
        self.pack_start(self.panel, True, True, 0)

    def shutdown(self):
        self.panel.shutdown()


class FotoTab(Tab):
    title = "iPhone Fotoğrafları"
    icon = "phone"

    def __init__(self):
        super().__init__()
        self.set_border_width(0)
        mod = load_module("iphone_foto", os.path.join(ROOT, "iphone-foto", "iphone_foto.py"))
        self.panel = mod.FotoPaneli()
        self.pack_start(self.panel, True, True, 0)

    def refresh(self):
        self.panel.refresh()

    def shutdown(self):
        self.panel.shutdown()


TABS = [SistemTab, AgTab, VpnTab, KurtarmaTab, UsbTab, FotoTab, IsTakipTab]


def set_app_icon(win, app_id, svg):
    """Kurulu temadaki <app_id> simgesini, yoksa depodaki SVG'yi kullan."""
    if Gtk.IconTheme.get_default().has_icon(app_id):
        win.set_icon_name(app_id)
    else:
        try:
            win.set_icon_from_file(svg)
        except GLib.Error:
            pass


class AraclarPenceresi(Gtk.ApplicationWindow):
    def __init__(self, app, start_tab=None):
        super().__init__(application=app, title="Araçlar")
        self.set_default_size(1180, 760)
        set_app_icon(self, APP_ID, os.path.join(ROOT, "araclar", "simge.svg"))
        hb = Gtk.HeaderBar(show_close_button=True)
        self.set_titlebar(hb)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        sw = Gtk.StackSwitcher(stack=self.stack)
        hb.set_custom_title(sw)
        self.tabs = []
        for cls in TABS:
            try:
                tab = cls()
            except Exception as e:  # bir sekme bozulsa da pencere açılsın
                tab = Tab()
                tab.title, tab.icon = cls.title, cls.icon
                tab.pack_start(label("Bu sekme açılamadı: %s" % e), False, False, 0)
            self.tabs.append(tab)
            tab.show_all()  # Gtk.Stack görünmeyen sekmeye geçmez (set_visible_child yok sayılır)
            self.stack.add_titled(tab, cls.__name__, tab.title)
        self.add(self.stack)
        if start_tab:
            for t in self.tabs:
                if start_tab.lower() in t.title.lower():
                    self.stack.set_visible_child(t)
        else:
            # yarıda kalmış dosya kurtarma taraması varsa o sekmeyle aç: görününce kaldığı yerden sürer
            for t in self.tabs:
                if isinstance(t, KurtarmaTab) and t.panel.pending_session():
                    self.stack.set_visible_child(t)
        GLib.timeout_add_seconds(3, self._tick)
        self.connect("delete-event", self._on_close)

    def _tick(self):
        cur = self.stack.get_visible_child()
        if cur is not None:
            cur.refresh()
        return True

    def _on_close(self, *_):
        for t in self.tabs:
            if isinstance(t, (KurtarmaTab, UsbTab, FotoTab)) and not t.panel.confirm_close():
                self.stack.set_visible_child(t)
                return True
        for t in self.tabs:
            t.shutdown()
        return False


def main():
    start_tab = sys.argv[1] if len(sys.argv) > 1 else None
    GLib.set_prgname(APP_ID)  # WM_CLASS = masaüstü dosyasının adı → doğru simge
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def activate(a):
        win = a.get_active_window()
        if win is None:  # açık pencere yeniden öne getirilince düğmeleri bozma
            win = AraclarPenceresi(a, start_tab)
            win.show_all()
            for t in win.tabs:
                if isinstance(t, KurtarmaTab):
                    t.panel.btn_stop.hide()
                    t.panel.lbl_warn.hide()
        win.present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
