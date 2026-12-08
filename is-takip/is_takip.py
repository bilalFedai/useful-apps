#!/usr/bin/env python3
"""İş Takip — iş ilanlarını toplar, CV'ye uyumunu (ATS) ölçer, başvuruları takip eder.

- İlanlar herkese açık kaynaklardan (kaynaklar.py) ya da elle yapıştırılarak gelir.
- Her ilan CV ile karşılaştırılır (ats.py): uyum yüzdesi, CV'de olan / eksik beceriler.
- Durum: yeni → kaydedildi → başvuruldu → mülakat → teklif / olumsuz; notlar ve "yanıt yok" hatırlatması.
- Veriler bu bilgisayarda: ~/.local/share/useful-apps/is-takip/ilanlar.db, ayarlar
  ~/.config/useful-apps/is-takip.json. CV hiçbir yere gönderilmez.

`TakipPaneli` başka bir pencereye (Araçlar) gömülebilir.
"""

import glob
import json
import os
import re
import sqlite3
import sys
import threading
import time


def _sanitize_snap_env():
    """Snap ile kurulu VS Code terminalinden başlatılınca sızan GTK/GIO yollarını temizle."""
    keys = ("GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE", "GIO_MODULE_DIR",
            "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "GSETTINGS_SCHEMA_DIR", "LOCPATH")
    bad = [k for k in keys if "/snap/" in os.environ.get(k, "")]
    if not bad or os.environ.get("IS_TAKIP_SANITIZED"):
        return
    env = dict(os.environ)
    for k in bad:
        env.pop(k, None)
    for k in ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS"):
        orig = env.pop(f"{k}_VSCODE_SNAP_ORIG", None)
        if orig is not None:
            env[k] = orig
    env["IS_TAKIP_SANITIZED"] = "1"
    os.execve(sys.executable, [sys.executable] + sys.argv, env)


if __name__ == "__main__":
    _sanitize_snap_env()

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ats  # noqa: E402
import kaynaklar  # noqa: E402

ROOT = os.path.dirname(HERE)
APP_ID = "io.github.bilalfedai.IsTakip"
DATA_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                        "useful-apps", "is-takip")
CONFIG_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                           "useful-apps", "is-takip.json")

STATUSES = [("yeni", "Yeni"), ("kaydedildi", "Kaydedildi"), ("basvuruldu", "Başvuruldu"),
            ("mulakat", "Mülakat"), ("teklif", "Teklif"), ("olumsuz", "Olumsuz"), ("gizlendi", "Gizlendi")]
STATUS_NAME = dict(STATUSES)
FOLLOW_UP_DAYS = 10  # başvurudan bu kadar gün sonra yanıt yoksa hatırlat

DEFAULTS = dict(
    cv_paths=[],
    keywords=["java", "spring boot", "backend", "software architect"],
    title_include=["java", "spring", "backend", "back-end", "back end", "architect", "mimar", "software engineer",
                   "software developer", "yazılım", "kotlin", "platform engineer", "microservice", "mikroservis"],
    title_exclude=["junior", "intern", "stajyer", "frontend", "front-end", "android", "ios", "mobile", "sales",
                   "account", "marketing", "designer", "test automation", "qa ", "customer success", "support",
                   "data scientist", "recruit", "associate", "career day", "training specialist", "ai trainer", "php",
                   "ruby", "rust", ".net", "c#", "python", "golang", "node"],
    sources=dict(himalayas=True, remotive=True, remoteok=True, arbeitnow=False, sirket=True),
    companies=list(kaynaklar.DEFAULT_COMPANIES),
    last_fetch={},
    min_score=40,
    only_remote=False,
)


def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    if not cfg["cv_paths"]:
        cfg["cv_paths"] = guess_cvs()
    return cfg


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CONFIG_PATH)


def guess_cvs():
    """Deponun cv/ klasöründeki en yeni İngilizce ve Türkçe PDF (yoksa en yeni PDF)."""
    pdfs = sorted(glob.glob(os.path.join(ROOT, "cv", "**", "*.pdf"), recursive=True), key=os.path.getmtime,
                  reverse=True)
    out = []
    for tag in ("_en", "_tr"):
        p = next((x for x in pdfs if tag in os.path.basename(x).lower()), None)
        if p:
            out.append(p)
    return out or pdfs[:1]


# ───────────────────────────── veritabanı ─────────────────────────────


class Store:
    COLS = ("id", "source", "title", "company", "location", "work", "url", "posted", "description", "salary")

    def __init__(self, path=None):
        path = path or os.path.join(DATA_DIR, "ilanlar.db")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.execute("""create table if not exists jobs (
                id text primary key, source text, title text, company text, location text, work text,
                url text, posted real, description text, salary text,
                first_seen real, last_seen real, gone integer default 0,
                status text default 'yeni', status_ts real, applied_ts real, notes text default '',
                score integer, match text)""")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def upsert(self, jobs, scorer):
        """Yeni ilanları ekle, var olanların içeriğini güncelle (durum / not korunur). (eklenen, güncellenen)"""
        now, new, upd = time.time(), 0, 0
        with self.lock, self.db:
            for j in jobs:
                m = scorer(j)
                row = self.db.execute("select id from jobs where id=?", (j["id"],)).fetchone()
                vals = [j.get(c) for c in self.COLS]
                if row is None:
                    self.db.execute("insert into jobs (%s, first_seen, last_seen, status, status_ts, score, match) "
                                    "values (%s, ?, ?, 'yeni', ?, ?, ?)" % (", ".join(self.COLS),
                                                                             ", ".join("?" * len(self.COLS))),
                                    vals + [now, now, now, m["score"], json.dumps(m, ensure_ascii=False)])
                    new += 1
                else:
                    self.db.execute("update jobs set %s, last_seen=?, gone=0, score=?, match=? where id=?"
                                    % ", ".join("%s=?" % c for c in self.COLS[1:]),
                                    vals[1:] + [now, m["score"], json.dumps(m, ensure_ascii=False), j["id"]])
                    upd += 1
        return new, upd

    def mark_gone(self, prefix, seen_ids):
        """Bu kaynağın son taramada görünmeyen ilanları: kaldırılmış."""
        with self.lock, self.db:
            rows = self.db.execute("select id from jobs where id like ? and gone=0", (prefix + "%",)).fetchall()
            for r in rows:
                if r["id"] not in seen_ids:
                    self.db.execute("update jobs set gone=1 where id=?", (r["id"],))

    def all(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("select * from jobs")]

    def get(self, jid):
        with self.lock:
            r = self.db.execute("select * from jobs where id=?", (jid,)).fetchone()
        return dict(r) if r else None

    def set(self, jid, **kw):
        if "status" in kw:
            kw["status_ts"] = time.time()
            if kw["status"] == "basvuruldu":
                cur = self.get(jid)
                if cur and not cur.get("applied_ts"):
                    kw["applied_ts"] = time.time()
        with self.lock, self.db:
            self.db.execute("update jobs set %s where id=?" % ", ".join("%s=?" % k for k in kw),
                            list(kw.values()) + [jid])

    def rescore(self, scorer):
        with self.lock:
            rows = [dict(r) for r in self.db.execute("select * from jobs")]
        with self.lock, self.db:
            for r in rows:
                m = scorer(r)
                self.db.execute("update jobs set score=?, match=? where id=?",
                                (m["score"], json.dumps(m, ensure_ascii=False), r["id"]))


# ───────────────────────────── yardımcılar ─────────────────────────────


def label(text="", dim=False, bold=False, wrap=True, markup=False, xalign=0, sel=False):
    lb = Gtk.Label(xalign=xalign, selectable=sel)
    lb.set_line_wrap(wrap)
    lb.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if markup:
        lb.set_markup(text)
    elif bold:
        lb.set_markup("<b>%s</b>" % GLib.markup_escape_text(text))
    else:
        lb.set_text(text)
    if dim:
        lb.get_style_context().add_class("dim-label")
    return lb


def esc(s):
    return GLib.markup_escape_text(s or "")


def ago(ts):
    if not ts:
        return ""
    d = (time.time() - ts) / 86400
    if d < 1:
        return "bugün"
    if d < 2:
        return "dün"
    if d < 60:
        return "%d gün önce" % d
    return time.strftime("%d.%m.%Y", time.localtime(ts))


def score_color(s):
    return "#1f7a3a" if s >= 75 else "#8a6d00" if s >= 55 else "#b4561e" if s >= 35 else "#999999"


def dup_key(r):
    """Aynı ilanı farklı kaynaklarda tanımak için: başlık + şirket adının ilk sözcüğü."""
    comp = re.sub(r"[^\w]+", " ", (r.get("company") or "").lower()).split()
    return re.sub(r"\W+", " ", (r.get("title") or "").lower()).strip(), comp[0] if comp else ""


def title_ok(title, cfg):
    t = " %s " % (title or "").lower()
    if any(x.lower() in t for x in cfg["title_exclude"] if x.strip()):
        return False
    return any(x.lower() in t for x in cfg["title_include"] if x.strip())


# ───────────────────────────── pencereler ─────────────────────────────


class AddDialog(Gtk.Dialog):
    """LinkedIn / Kariyer.net gibi yerlerden ilanı elle ekleme: metni yapıştır."""

    def __init__(self, parent):
        super().__init__(title="İlan ekle", transient_for=parent, modal=True)
        self.set_default_size(640, 620)
        self.add_button("Vazgeç", Gtk.ResponseType.CANCEL)
        self.ok = self.add_button("Ekle", Gtk.ResponseType.OK)
        self.ok.get_style_context().add_class("suggested-action")
        box = self.get_content_area()
        box.set_border_width(12)
        box.set_spacing(8)
        box.pack_start(label("LinkedIn, Kariyer.net ya da bir şirketin sitesindeki ilanı ekleyin: başlığı, "
                             "şirketi ve ilan metninin tamamını yapıştırın. Uyumu CV'nizle hemen ölçülür.",
                             dim=True), False, False, 0)
        g = Gtk.Grid(column_spacing=8, row_spacing=6)
        self.e = {}
        for i, (k, lab) in enumerate((("title", "Pozisyon"), ("company", "Şirket"), ("location", "Konum"),
                                      ("url", "Bağlantı"))):
            g.attach(label(lab, wrap=False), 0, i, 1, 1)
            e = Gtk.Entry(hexpand=True)
            e.connect("changed", lambda *_: self._upd())
            g.attach(e, 1, i, 1, 1)
            self.e[k] = e
        g.attach(label("Çalışma", wrap=False), 0, 4, 1, 1)
        self.work = Gtk.ComboBoxText()
        for w in ("Belirtilmemiş", "Uzaktan", "Hibrit", "Ofis"):
            self.work.append_text(w)
        self.work.set_active(0)
        g.attach(self.work, 1, 4, 1, 1)
        box.pack_start(g, False, False, 0)
        box.pack_start(label("İlan metni", bold=True), False, False, 0)
        self.tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.tv.get_buffer().connect("changed", lambda *_: self._upd())
        sw = Gtk.ScrolledWindow()
        sw.add(self.tv)
        box.pack_start(sw, True, True, 0)
        self._upd()
        self.show_all()

    def _upd(self):
        b = self.tv.get_buffer()
        txt = b.get_text(b.get_start_iter(), b.get_end_iter(), False)
        self.ok.set_sensitive(bool(self.e["title"].get_text().strip()) and len(txt.strip()) > 40)

    def job(self):
        b = self.tv.get_buffer()
        txt = b.get_text(b.get_start_iter(), b.get_end_iter(), False).strip()
        w = self.work.get_active_text()
        loc = self.e["location"].get_text().strip()
        return dict(id="elle:%d" % (time.time() * 1000), source="elle", title=self.e["title"].get_text().strip(),
                    company=self.e["company"].get_text().strip(), location=loc,
                    work="" if w == "Belirtilmemiş" else w, url=self.e["url"].get_text().strip(), posted=time.time(),
                    description=txt, salary="")


class CvDialog(Gtk.Dialog):
    """CV dosyaları ve ATS denetim raporu."""

    def __init__(self, parent, panel):
        super().__init__(title="CV denetimi (ATS)", transient_for=parent, modal=True)
        self.panel = panel
        self.set_default_size(720, 700)
        self.add_button("Kapat", Gtk.ResponseType.CLOSE)
        box = self.get_content_area()
        box.set_border_width(12)
        box.set_spacing(8)
        hb = Gtk.Box(spacing=8)
        self.lbl_files = label("")
        hb.pack_start(self.lbl_files, True, True, 0)
        b = Gtk.Button(label="CV seç…")
        b.connect("clicked", self._choose)
        hb.pack_start(b, False, False, 0)
        box.pack_start(hb, False, False, 0)
        box.pack_start(label("ATS (başvuru takip sistemi) CV'yi metne çevirir ve anahtar kelimeyle arar. Denetim "
                             "bu bilgisayarda yapılır; CV hiçbir yere gönderilmez.", dim=True), False, False, 0)
        self.report = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.add(self.report)
        box.pack_start(sw, True, True, 0)
        self._fill()
        self.show_all()

    def _choose(self, *_):
        dlg = Gtk.FileChooserDialog(title="CV seçin (PDF; İngilizce ve Türkçe birlikte seçilebilir)",
                                    transient_for=self, action=Gtk.FileChooserAction.OPEN, select_multiple=True)
        dlg.add_buttons("Vazgeç", Gtk.ResponseType.CANCEL, "Seç", Gtk.ResponseType.OK)
        f = Gtk.FileFilter()
        f.set_name("PDF")
        f.add_pattern("*.pdf")
        f.add_pattern("*.PDF")
        dlg.add_filter(f)
        if self.panel.cfg["cv_paths"]:
            dlg.set_current_folder(os.path.dirname(self.panel.cfg["cv_paths"][0]))
        if dlg.run() == Gtk.ResponseType.OK and dlg.get_filenames():
            self.panel.set_cvs(dlg.get_filenames())
            self._fill()
        dlg.destroy()

    def _fill(self):
        for c in self.report.get_children():
            self.report.remove(c)
        paths = self.panel.cfg["cv_paths"]
        self.lbl_files.set_markup("<b>CV:</b> %s" % esc(", ".join(os.path.basename(p) for p in paths) or "seçilmedi"))
        icons = {"ok": ("✔", "#1f7a3a"), "warn": ("!", "#b26b00"), "bad": ("✖", "#d33c3c"), "info": ("i", "#2f6db5")}
        for p in paths:
            r = self.panel.cv_reports.get(p) or ats.check_cv(p)
            self.report.pack_start(label('<span size="large"><b>%s</b></span>   ATS okunabilirlik: '
                                         '<span foreground="%s"><b>%d / 100</b></span>' % (
                                             esc(os.path.basename(p)), score_color(r["score"]), r["score"]),
                                         markup=True), False, False, 4)
            for st, t, d in r["items"]:
                ic, col = icons[st]
                self.report.pack_start(label('<span foreground="%s"><b>%s</b></span>  <b>%s</b> — %s' % (
                    col, ic, esc(t), esc(d)), markup=True), False, False, 0)
            sk = sorted(r["skills"], key=lambda k: -ats.SKILLS[k][0])
            self.report.pack_start(label("<b>CV'de tanınan beceriler (%d):</b> %s%s" % (
                len(sk), esc(", ".join(sk)), "  ·  deneyim ~%d yıl" % r["years"] if r["years"] else ""),
                markup=True), False, False, 4)
            self.report.pack_start(Gtk.Separator(), False, False, 6)
        self.report.show_all()


class SettingsDialog(Gtk.Dialog):
    def __init__(self, parent, cfg):
        super().__init__(title="Ayarlar", transient_for=parent, modal=True)
        self.cfg = cfg
        self.set_default_size(640, 640)
        self.add_button("Vazgeç", Gtk.ResponseType.CANCEL)
        self.add_button("Kaydet", Gtk.ResponseType.OK).get_style_context().add_class("suggested-action")
        box = self.get_content_area()
        box.set_border_width(12)
        box.set_spacing(6)
        self.e = {}
        for k, lab, hint in (("keywords", "Arama sözcükleri", "uzaktan iş sitelerinde aranır (en çok 4)"),
                             ("title_include", "Başlıkta geçmeli (biri)", ""),
                             ("title_exclude", "Başlıkta geçmesin", "")):
            box.pack_start(label("<b>%s</b> %s" % (esc(lab), ("<small>(%s)</small>" % esc(hint)) if hint else ""),
                                 markup=True), False, False, 0)
            e = Gtk.Entry(text=", ".join(cfg[k]))
            box.pack_start(e, False, False, 0)
            self.e[k] = e
        box.pack_start(label("<b>Kaynaklar</b>", markup=True), False, False, 4)
        self.src = {}
        for k, lab in (("himalayas", "Himalayas — Türkiye'den çalışılabilen uzaktan işler (önerilen)"),
                       ("remotive", "Remotive — uzaktan yazılım işleri"),
                       ("remoteok", "Remote OK — uzaktan işler"),
                       ("arbeitnow", "Arbeitnow — çoğu Almanya, uzaktan olanlar"),
                       ("sirket", "Şirketlerin kariyer sayfaları (aşağıdaki liste)")):
            c = Gtk.CheckButton(label=lab)
            c.set_active(cfg["sources"].get(k, False))
            box.pack_start(c, False, False, 0)
            self.src[k] = c
        box.pack_start(label("<b>Şirketler</b> <small>(her satıra bir tane: lever:ad, greenhouse:ad, ashby:ad, "
                             "smartrecruiters:Ad — şirketin kariyer sayfası adresindeki ad)</small>", markup=True),
                       False, False, 4)
        self.tv = Gtk.TextView()
        self.tv.get_buffer().set_text("\n".join(cfg["companies"]))
        sw = Gtk.ScrolledWindow(min_content_height=140)
        sw.add(self.tv)
        box.pack_start(sw, True, True, 0)
        hb = Gtk.Box(spacing=8)
        self.lbl_chk = label("", dim=True)
        b = Gtk.Button(label="Şirketleri denetle")
        b.connect("clicked", self._check)
        hb.pack_start(b, False, False, 0)
        hb.pack_start(self.lbl_chk, True, True, 0)
        box.pack_start(hb, False, False, 0)
        self.show_all()

    def companies(self):
        b = self.tv.get_buffer()
        return [x.strip() for x in b.get_text(b.get_start_iter(), b.get_end_iter(), False).splitlines() if x.strip()]

    def _check(self, *_):
        specs = self.companies()
        self.lbl_chk.set_text("Denetleniyor…")

        def run():
            res = ["%s: %s" % (s, kaynaklar.check_company(s)) for s in specs]
            GLib.idle_add(self.lbl_chk.set_text, "  ·  ".join(res), priority=GLib.PRIORITY_DEFAULT)
        threading.Thread(target=run, daemon=True).start()

    def apply(self):
        for k, e in self.e.items():
            self.cfg[k] = [x.strip() for x in e.get_text().split(",") if x.strip()]
        for k, c in self.src.items():
            self.cfg["sources"][k] = c.get_active()
        self.cfg["companies"] = self.companies()


# ───────────────────────────── ana panel ─────────────────────────────

C_ID, C_SCORE, C_SCORE_T, C_COLOR, C_TITLE, C_COMPANY, C_WHERE, C_SOURCE, C_DATE, C_DATE_T, C_STATUS, C_WEIGHT = range(12)


class TakipPaneli(Gtk.Box):
    def __init__(self, store=None, cfg=None, fetchers=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.cfg = cfg or load_config()
        self.store = store or Store()
        self.fetchers = fetchers  # test için: {ad: işlev}
        self.cv_text, self.cv_reports, self.fetching, self.current = "", {}, False, None
        self.rows, self._refilling, self._showing = [], False, False
        self.view_key = "aktif"
        self._note_timer = None
        self._build()
        self.load_cv()
        self.reload()
        GLib.idle_add(self._auto_fetch)

    # ── kurulum ──
    def _build(self):
        bar = Gtk.Box(spacing=8, border_width=8)
        self.btn_fetch = Gtk.Button(label="İlanları yenile")
        self.btn_fetch.connect("clicked", lambda *_: self.fetch(force=True))
        bar.pack_start(self.btn_fetch, False, False, 0)
        self.spin = Gtk.Spinner()
        bar.pack_start(self.spin, False, False, 0)
        self.lbl_status = label("", dim=True, wrap=False)
        self.lbl_status.set_ellipsize(Pango.EllipsizeMode.END)
        bar.pack_start(self.lbl_status, True, True, 0)
        for text, fn in (("İlan ekle…", self.add_job), ("CV denetimi…", self.show_cv), ("Ayarlar…", self.settings)):
            b = Gtk.Button(label=text)
            b.connect("clicked", lambda _b, fn=fn: fn())
            bar.pack_start(b, False, False, 0)
            if text.startswith("CV"):
                self.btn_cv = b
        self.pack_start(bar, False, False, 0)
        self.pack_start(Gtk.Separator(), False, False, 0)

        paned = Gtk.Paned()
        self.pack_start(paned, True, True, 0)
        # sol: görünümler
        self.side = Gtk.ListBox()
        self.side.connect("row-selected", self._on_view)
        self.side_rows = {}
        for key, text in (("aktif", "İlanlar"), ("yeni", "Yeni"), ("kaydedildi", "Kaydedilenler"),
                          ("basvuruldu", "Başvurulanlar"), ("takip", "Yanıt bekleyen (%d+ gün)" % FOLLOW_UP_DAYS),
                          ("mulakat", "Mülakat"), ("teklif", "Teklif"), ("olumsuz", "Olumsuz"),
                          ("gizlendi", "Gizlenenler"), ("hepsi", "Tümü")):
            row = Gtk.ListBoxRow()
            row.key = key
            hb = Gtk.Box(spacing=6, border_width=6)
            hb.pack_start(label(text, wrap=False), True, True, 0)
            row.count = label("", dim=True, wrap=False)
            hb.pack_end(row.count, False, False, 0)
            row.add(hb)
            self.side.add(row)
            self.side_rows[key] = row
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_size_request(190, -1)
        sw.add(self.side)
        paned.pack1(sw, False, False)

        inner = Gtk.Paned()
        paned.pack2(inner, True, False)
        # orta: liste
        mid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, border_width=6)
        fb = Gtk.Box(spacing=8)
        self.search = Gtk.SearchEntry(placeholder_text="Pozisyon, şirket ya da beceri ara")
        self.search.connect("search-changed", lambda *_: self.refill())
        fb.pack_start(self.search, True, True, 0)
        self.chk_remote = Gtk.CheckButton(label="Yalnız uzaktan / hibrit")
        self.chk_remote.set_active(self.cfg.get("only_remote", False))
        self.chk_remote.connect("toggled", self._filters_changed)
        fb.pack_start(self.chk_remote, False, False, 0)
        fb.pack_start(label("En az uyum %", wrap=False), False, False, 0)
        self.sp_min = Gtk.SpinButton.new_with_range(0, 100, 5)
        self.sp_min.set_value(self.cfg.get("min_score", 40))
        self.sp_min.connect("value-changed", self._filters_changed)
        fb.pack_start(self.sp_min, False, False, 0)
        mid.pack_start(fb, False, False, 0)
        self.model = Gtk.ListStore(str, int, str, str, str, str, str, str, float, str, str, int)
        self.tv = Gtk.TreeView(model=self.model)
        self.tv.set_search_column(C_TITLE)
        for title, col, extra in (("Uyum", C_SCORE_T, dict(foreground=C_COLOR)), ("Pozisyon", C_TITLE, dict(weight=C_WEIGHT)),
                                  ("Şirket", C_COMPANY, {}), ("Konum", C_WHERE, {}),
                                  ("Tarih", C_DATE_T, {}), ("Durum", C_STATUS, {})):
            r = Gtk.CellRendererText()
            if col in (C_TITLE, C_COMPANY, C_WHERE):
                r.set_property("ellipsize", Pango.EllipsizeMode.END)
            c = Gtk.TreeViewColumn(title, r, text=col, **extra)
            c.set_resizable(True)
            c.set_sort_column_id({C_SCORE_T: C_SCORE, C_DATE_T: C_DATE}.get(col, col))
            if col == C_TITLE:
                c.set_expand(True)
                c.set_min_width(220)
            elif col in (C_COMPANY, C_WHERE):
                c.set_min_width(100)
                c.set_max_width(170)
            self.tv.append_column(c)
        self.model.set_sort_column_id(C_SCORE, Gtk.SortType.DESCENDING)
        self.tv.get_selection().connect("changed", self._on_select)
        sw = Gtk.ScrolledWindow()
        sw.add(self.tv)
        mid.pack_start(sw, True, True, 0)
        self.lbl_count = label("", dim=True)
        mid.pack_start(self.lbl_count, False, False, 0)
        inner.pack1(mid, True, False)
        # sağ: ayrıntı
        self.detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, border_width=12)
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_size_request(400, -1)
        sw.add(self.detail)
        inner.pack2(sw, False, False)
        self._build_detail()
        self.side.select_row(self.side_rows["aktif"])

    def _build_detail(self):
        d = self.detail
        self.d_title = label("", markup=True, sel=True)
        d.pack_start(self.d_title, False, False, 0)
        self.d_meta = label("", sel=True)
        d.pack_start(self.d_meta, False, False, 0)
        hb = Gtk.Box(spacing=6)
        self.d_open = Gtk.Button(label="İlanı aç")
        self.d_open.connect("clicked", lambda *_: self._open_url())
        hb.pack_start(self.d_open, False, False, 0)
        self.d_status = Gtk.ComboBoxText()
        for k, n in STATUSES:
            self.d_status.append(k, n)
        self.d_status.connect("changed", self._on_status)
        hb.pack_start(self.d_status, False, False, 0)
        self.d_applied = Gtk.Button(label="Başvurdum")
        self.d_applied.get_style_context().add_class("suggested-action")
        self.d_applied.connect("clicked", lambda *_: self.d_status.set_active_id("basvuruldu"))
        hb.pack_start(self.d_applied, False, False, 0)
        d.pack_start(hb, False, False, 0)
        self.d_score = label("", markup=True)
        d.pack_start(self.d_score, False, False, 0)
        self.d_bar = Gtk.LevelBar(min_value=0, max_value=100)
        d.pack_start(self.d_bar, False, False, 0)
        self.d_match = label("", markup=True, sel=True)
        d.pack_start(self.d_match, False, False, 0)
        d.pack_start(label("<b>Notlarım</b>", markup=True), False, False, 0)
        self.d_notes = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, height_request=70)
        self.d_notes.get_buffer().connect("changed", self._on_notes)
        fr = Gtk.Frame()
        fr.add(self.d_notes)
        d.pack_start(fr, False, False, 0)
        d.pack_start(label("<b>İlan metni</b>", markup=True), False, False, 0)
        self.d_desc = label("", sel=True)
        d.pack_start(self.d_desc, False, False, 0)
        self.d_src = label("", dim=True, markup=True)
        d.pack_start(self.d_src, False, False, 0)
        self._show_job(None)

    # ── CV ──
    def load_cv(self):
        texts, self.cv_reports = [], {}
        for p in self.cfg["cv_paths"]:
            if os.path.isfile(p):
                r = ats.check_cv(p)
                self.cv_reports[p] = r
                texts.append(r["text"])
        self.cv_text = "\n".join(texts)
        if self.cv_reports:
            worst = min(r["score"] for r in self.cv_reports.values())
            self.btn_cv.set_label("CV denetimi (%d/100)…" % worst)
        else:
            self.btn_cv.set_label("CV seçin…")

    def set_cvs(self, paths):
        self.cfg["cv_paths"] = list(paths)
        save_config(self.cfg)
        self.load_cv()
        self.store.rescore(self.scorer)
        self.reload()

    def scorer(self, job):
        if not self.cv_text:
            return dict(score=0, have=[], missing_req=[], missing_nice=[], have_nice=[],
                        notes=[("warn", "CV seçilmedi: uyum ölçülemiyor")])
        return ats.match(job.get("description") or "", job.get("title") or "", self.cv_text)

    # ── liste ──
    def _filters_changed(self, *_):
        self.cfg["only_remote"] = self.chk_remote.get_active()
        self.cfg["min_score"] = int(self.sp_min.get_value())
        save_config(self.cfg)
        self.refill()

    def _on_view(self, lb, row):
        if row is not None:
            self.view_key = row.key
            self.refill()

    def reload(self):
        self.rows = self.store.all()
        self.refill()

    def _in_view(self, r, key):
        st = r["status"]
        if key == "aktif":
            return st in ("yeni", "kaydedildi") and not r["gone"]
        if key == "takip":
            return st == "basvuruldu" and r.get("applied_ts") and time.time() - r["applied_ts"] > FOLLOW_UP_DAYS * 86400
        if key == "hepsi":
            return True
        return st == key

    def refill(self):
        q = self.search.get_text().strip().lower()
        minsc = int(self.sp_min.get_value())
        only_remote = self.chk_remote.get_active()
        counts = {k: 0 for k in self.side_rows}
        for r in self.rows:
            for k in counts:
                if self._in_view(r, k) and (k not in ("aktif", "yeni") or r["score"] >= minsc):
                    counts[k] += 1
        for k, row in self.side_rows.items():
            row.count.set_text(str(counts[k]) if counts[k] else "")
        sel = self.current
        self._refilling = True  # liste yenilenirken seçim kaybı ayrıntıyı kapatmasın
        self.model.clear()
        shown, seen = 0, set()
        # aynı ilan hem şirket sayfasında hem bir iş sitesinde olabilir: şirket sayfasındaki (ya da elle
        # eklenen) kalır, öteki gizlenir
        for r in sorted(self.rows, key=lambda r: r["source"] in ("himalayas", "remotive", "remoteok", "arbeitnow")):
            key = dup_key(r)
            if key in seen and r["status"] == "yeni":  # dokunulmamış kopya; durumu değiştirildiyse görünür
                continue
            seen.add(key)
            if not self._in_view(r, self.view_key):
                continue
            if self.view_key in ("aktif", "yeni") and r["score"] < minsc:
                continue
            if only_remote and r["work"] not in ("Uzaktan", "Hibrit"):
                continue
            if q and q not in ("%s %s %s %s" % (r["title"], r["company"], r["location"], r["match"] or "")).lower():
                continue
            where = " · ".join(x for x in (r["location"], r["work"]) if x)
            self.model.append([r["id"], r["score"] or 0, "%d%%" % (r["score"] or 0), score_color(r["score"] or 0),
                               r["title"], r["company"], where,
                               kaynaklar.SOURCE_NAMES.get(r["source"], r["source"]), r["posted"] or r["first_seen"] or 0,
                               ago(r["posted"] or r["first_seen"]),
                               STATUS_NAME.get(r["status"], r["status"]) + (" (kalktı)" if r["gone"] else ""),
                               Pango.Weight.BOLD if r["status"] == "yeni" else Pango.Weight.NORMAL])
            shown += 1
        self.lbl_count.set_text("%d ilan gösteriliyor%s" % (shown, " (uyumu %%%d altındakiler gizli)" % minsc
                                                          if self.view_key in ("aktif", "yeni") and minsc else ""))
        if sel:  # seçili ilan bu görünümden çıktıysa (ör. durumu değişti) ayrıntısı açık kalır
            for i, row in enumerate(self.model):
                if row[C_ID] == sel:
                    self.tv.get_selection().select_path(Gtk.TreePath(i))
                    break
        self._refilling = False

    def _on_select(self, selection):
        if self._refilling:
            return
        m, it = selection.get_selected()
        jid = m[it][C_ID] if it else None
        if jid == self.current:
            return
        self._flush_notes()
        self.current = jid
        self._show_job(self.store.get(jid) if jid else None)

    def _show_job(self, r):
        self._showing = True
        vis = r is not None
        for w in (self.d_open, self.d_status, self.d_applied, self.d_bar, self.d_notes.get_parent()):
            w.set_visible(vis)
        if not vis:
            self.d_title.set_markup('<span size="large"><b>İlan seçin</b></span>')
            self.d_meta.set_text("Soldan bir görünüm, ortadan bir ilan seçin. 'İlanları yenile' kaynaklardan yeni "
                                 "ilanları getirir; 'İlan ekle…' ile LinkedIn / Kariyer.net ilanlarını "
                                 "yapıştırabilirsiniz.")
            for w in (self.d_score, self.d_match, self.d_desc, self.d_src):
                w.set_text("")
            self._showing = False
            return
        self.d_title.set_markup('<span size="large"><b>%s</b></span>' % esc(r["title"]))
        meta = [r["company"], r["location"], r["work"], r["salary"],
                "yayın: %s" % ago(r["posted"]) if r["posted"] else "",
                kaynaklar.SOURCE_NAMES.get(r["source"], r["source"])]
        self.d_meta.set_text(" · ".join(x for x in meta if x))
        self.d_status.set_active_id(r["status"])
        m = json.loads(r["match"] or "{}")
        sc = r["score"] or 0
        self.d_score.set_markup('<span size="x-large" foreground="%s"><b>Uyum %%%d</b></span>' % (score_color(sc), sc))
        self.d_bar.set_value(sc)
        parts = []
        if m.get("have"):
            parts.append('<span foreground="#1f7a3a"><b>CV\'nde olan:</b></span> %s' % esc(", ".join(m["have"])))
        if m.get("missing_req"):
            parts.append('<span foreground="#d33c3c"><b>İlanın istediği, CV\'nde geçmeyen:</b></span> %s'
                         % esc(", ".join(m["missing_req"])))
        if m.get("missing_nice"):
            parts.append('<span foreground="#b26b00"><b>Tercih sebebi, CV\'nde geçmeyen:</b></span> %s'
                         % esc(", ".join(m["missing_nice"])))
        if m.get("have_nice"):
            parts.append('<b>Tercih sebebi, CV\'nde olan:</b> %s' % esc(", ".join(m["have_nice"])))
        for st, t in m.get("notes", []):
            parts.append('<span foreground="%s">%s</span> %s' % ("#1f7a3a" if st == "ok" else "#b26b00",
                                                                 "✔" if st == "ok" else "!", esc(t)))
        if m.get("missing_req"):
            parts.append("<small>Eksiklerden gerçekten bildiklerinizi CV'ye ilanın kullandığı adla ekleyin; ATS "
                         "anahtar kelimeyle arar. Bilmediğinizi eklemeyin.</small>")
        self.d_match.set_markup("\n".join(parts))
        self.d_notes.get_buffer().set_text(r["notes"] or "")
        self.d_desc.set_text((r["description"] or "")[:20000])
        src = kaynaklar.SOURCE_NAMES.get(r["source"], r["source"])
        extra = ""
        if r["status"] == "basvuruldu" and r.get("applied_ts"):
            extra = " · başvuru: %s" % ago(r["applied_ts"])
        self.d_src.set_markup("Kaynak: %s%s%s" % (
            '<a href="%s">%s</a>' % (esc(r["url"]), esc(src)) if r["url"] else esc(src),
            " · ilan kaldırılmış (son taramada yoktu)" if r["gone"] else "", esc(extra)))
        self._showing = False

    def _open_url(self):
        r = self.store.get(self.current) if self.current else None
        if r and r["url"]:
            try:
                Gio.AppInfo.launch_default_for_uri(r["url"], None)
            except GLib.Error as e:
                self.lbl_status.set_text("Açılamadı: %s" % e.message)

    def _on_status(self, combo):
        if getattr(self, "_showing", False) or not self.current:
            return
        st = combo.get_active_id()
        self.store.set(self.current, status=st)
        for r in self.rows:
            if r["id"] == self.current:
                r.update(self.store.get(self.current))
        self.refill()
        self._show_job(self.store.get(self.current))

    def _on_notes(self, buf):
        if getattr(self, "_showing", False) or not self.current:
            return
        if self._note_timer:
            GLib.source_remove(self._note_timer)
        self._note_timer = GLib.timeout_add(800, self._flush_notes)

    def _flush_notes(self):
        if self._note_timer:
            GLib.source_remove(self._note_timer)
            self._note_timer = None
        if self.current:
            b = self.d_notes.get_buffer()
            txt = b.get_text(b.get_start_iter(), b.get_end_iter(), False)
            cur = self.store.get(self.current)
            if cur and cur["notes"] != txt:
                self.store.set(self.current, notes=txt)
                for r in self.rows:
                    if r["id"] == self.current:
                        r["notes"] = txt
        return False

    # ── ilan toplama ──
    def _auto_fetch(self):
        last = max(self.cfg["last_fetch"].values(), default=0)
        if time.time() - last > 6 * 3600:
            self.fetch(force=False)
        return False

    def _plan(self, force):
        now, cfg, plan = time.time(), self.cfg, []
        want = lambda t: title_ok(t, cfg)  # noqa: E731
        fetchers = self.fetchers or {
            "himalayas": lambda: kaynaklar.himalayas(cfg["keywords"]),
            "remotive": kaynaklar.remotive, "remoteok": kaynaklar.remoteok, "arbeitnow": kaynaklar.arbeitnow}
        for name, fn in fetchers.items():
            if name.startswith("sirket:"):
                continue
            if cfg["sources"].get(name) and (force and name != "remotive" or
                                             now - cfg["last_fetch"].get(name, 0) > kaynaklar.MIN_INTERVAL[name]):
                plan.append((name, name + ":", fn))
        if cfg["sources"].get("sirket"):
            for spec in cfg["companies"]:
                key = "sirket:" + spec
                if force or now - cfg["last_fetch"].get(key, 0) > kaynaklar.MIN_INTERVAL["sirket"]:
                    fn = (self.fetchers or {}).get(key) or (lambda spec=spec: kaynaklar.company(spec, want))
                    plan.append((key, spec + ":", fn))
        return plan

    def fetch(self, force=True):
        if self.fetching:
            return
        plan = self._plan(force)
        if not plan:
            if not any(self.cfg["sources"].values()):
                self.lbl_status.set_text("Hiç kaynak seçili değil: Ayarlar'dan seçin ya da 'İlan ekle…' ile yapıştırın.")
            elif force:
                self.lbl_status.set_text("Kaynaklar yakın zamanda yenilendi (Remotive en çok 6 saatte bir).")
            return
        self.fetching = True
        self.btn_fetch.set_sensitive(False)
        self.spin.start()
        cfg = dict(self.cfg)

        def run():
            res, errors, total_new = [], [], 0
            for i, (key, prefix, fn) in enumerate(plan):
                GLib.idle_add(self.lbl_status.set_text, "İlanlar alınıyor: %s (%d/%d)…" % (
                    key.replace("sirket:", ""), i + 1, len(plan)), priority=GLib.PRIORITY_DEFAULT)
                try:
                    jobs = fn()
                except Exception as e:  # noqa: BLE001 — bir kaynak bozulsa da ötekiler sürsün
                    errors.append("%s: %s" % (key.replace("sirket:", ""), e))
                    continue
                ok = [j for j in jobs if title_ok(j["title"], cfg)]
                new, _ = self.store.upsert(ok, self.scorer)
                self.store.mark_gone(prefix, {j["id"] for j in ok})
                total_new += new
                res.append((key, len(jobs), len(ok), new))
            GLib.idle_add(self._fetched, res, errors, total_new, priority=GLib.PRIORITY_DEFAULT)
        threading.Thread(target=run, daemon=True).start()

    def _fetched(self, res, errors, total_new):
        now = time.time()
        for key, _, _, _ in res:
            self.cfg["last_fetch"][key] = now
        save_config(self.cfg)
        self.fetching = False
        self.btn_fetch.set_sensitive(True)
        self.spin.stop()
        seen = sum(r[2] for r in res)
        msg = "%d yeni ilan · %d ilgili ilan %d kaynaktan · %s" % (total_new, seen, len(res),
                                                                 time.strftime("%H:%M"))
        if errors:
            msg += " · hata: " + "; ".join(errors[:2])
        self.lbl_status.set_text(msg)
        self.lbl_status.set_tooltip_text("\n".join(errors) or None)
        self.reload()
        return False

    # ── pencereler ──
    def add_job(self):
        dlg = AddDialog(self.get_toplevel())
        if dlg.run() == Gtk.ResponseType.OK:
            j = dlg.job()
            self.store.upsert([j], self.scorer)
            self.store.set(j["id"], status="kaydedildi")
            self.reload()
            self.side.select_row(self.side_rows["kaydedildi"])
            self.current = None
            for i, row in enumerate(self.model):
                if row[C_ID] == j["id"]:
                    self.tv.get_selection().select_path(Gtk.TreePath(i))
        dlg.destroy()

    def show_cv(self):
        dlg = CvDialog(self.get_toplevel(), self)
        dlg.run()
        dlg.destroy()

    def settings(self):
        dlg = SettingsDialog(self.get_toplevel(), self.cfg)
        if dlg.run() == Gtk.ResponseType.OK:
            dlg.apply()
            save_config(self.cfg)
        dlg.destroy()

    def refresh(self):
        """Araçlar penceresi görünür sekmede birkaç saniyede bir çağırır."""
        return False

    def shutdown(self):
        self._flush_notes()


def set_app_icon(win):
    if Gtk.IconTheme.get_default().has_icon(APP_ID):
        win.set_icon_name(APP_ID)
    else:
        try:
            win.set_icon_from_file(os.path.join(HERE, "simge.svg"))
        except GLib.Error:
            pass


class TakipPenceresi(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="İş Takip")
        self.set_default_size(1280, 800)
        set_app_icon(self)
        self.panel = TakipPaneli()
        self.add(self.panel)
        self.connect("delete-event", lambda *_: self.panel.shutdown())


def main():
    GLib.set_prgname(APP_ID)
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def activate(a):
        win = a.get_active_window() or TakipPenceresi(a)
        win.show_all()
        win.present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
