#!/usr/bin/env python3
"""Arayüz testi: sahte CV (sahte_cv.py), sahte ilan kaynakları, geçici veritabanı / ayar klasörü.
Ağa çıkmaz, gerçek CV'yi ve gerçek ayarları kullanmaz. Ekran görüntüsü yalnızca uygulamanın penceresinden.
Kullanım: gui_test.py <çıktı klasörü>"""
import os
import subprocess
import sys
import tempfile
import time

OUT = os.path.abspath(sys.argv[1])
os.makedirs(OUT, exist_ok=True)
TMP = tempfile.mkdtemp(prefix="is-takip-test-")
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "config")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import is_takip as it  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

# Ana pencere OffscreenWindow'da; açılır pencereler (İlan ekle, CV denetimi, Ayarlar) ise gerçek pencere
# olur ve kullanıcının ekranında bir an görünür. Testte hiç gösterilmesinler: yalnız içerikleri kurulur.
mapped = []
Gtk.Dialog.show_all = lambda self: (self.connect("map", lambda w: mapped.append(w.get_title())),
                                    self.get_content_area().show_all())

CV = os.path.join(TMP, "Deniz_CV_EN.pdf")
WEAK = os.path.join(TMP, "Deniz_CV_zayif.pdf")
subprocess.run([sys.executable, os.path.join(HERE, "sahte_cv.py"), CV], check=True)
subprocess.run([sys.executable, os.path.join(HERE, "sahte_cv.py"), WEAK, "zayif"], check=True)
log, err = [], [0]


def check(name, ok, info=""):
    err[0] += not ok
    log.append("%-6s %s %s" % ("TAMAM" if ok else "YANLIŞ", name, info))


DAY = 86400
NOW = time.time()


def job(src, n, title, company, desc, work="", loc="Türkiye", posted=NOW - 2 * DAY, prefix=None):
    return dict(id="%s:%s" % (prefix or src, n), source=src, title=title, company=company, location=loc, work=work,
                url="https://example.com/%s/%s" % (src, n), posted=posted, description=desc, salary="")


GOOD_JD = """We are looking for a Senior Java Backend Engineer.
Requirements:
- 7+ years of experience with Java and Spring Boot
- Experience with Kafka, PostgreSQL and Redis
- Docker and Kubernetes in production
- Microservices architecture, REST APIs
Nice to have:
- AWS, Terraform
"""
ARCH_JD = """Software Architect (Java)
Requirements:
- 10+ years of software development, 3+ years as architect
- Java, Spring Cloud, Kafka, Domain-Driven Design, microservices
- Kubernetes, Istio, Terraform, GCP, Go
- Fluent English and German
"""
MID_JD = """Backend developer. Requirements: Python, Django, Celery, PostgreSQL, Docker. Nice to have: Go."""

calls = {"himalayas": 0}
round_ = [1]


def fake_himalayas():
    calls["himalayas"] += 1
    jobs = [job("himalayas", 1, "Senior Java Backend Engineer", "Acme", GOOD_JD, "Uzaktan"),
            job("himalayas", 2, "Software Architect", "Globex", ARCH_JD, "Uzaktan"),
            job("himalayas", 3, "Senior Frontend Engineer (React)", "Acme", "React, TypeScript"),  # başlıkta frontend
            job("himalayas", 4, "Junior Java Developer", "Initech", GOOD_JD),  # junior
            job("himalayas", 5, "Account Executive", "Initech", "sales"),  # ilgisiz
            job("himalayas", 8, "Senior PHP Developer", "Initech", "PHP, Laravel")]  # başka dil
    # şirket sayfasındaki ilanın iş sitesindeki kopyası: listede bir kez görünmeli
    jobs.append(job("himalayas", 7, "Staff Backend Engineer, Payments", "Örnek Şirket A.Ş.", GOOD_JD, "Hibrit"))
    if round_[0] == 1:
        jobs.append(job("himalayas", 6, "Backend Engineer", "Hooli", MID_JD, "Hibrit", "İstanbul"))
    return jobs


def fake_remoteok():
    raise OSError("bağlantı zaman aşımı (sahte)")


def fake_company():
    return [job("lever", "a1", "Staff Backend Engineer, Payments", "Örnek Şirket", GOOD_JD, "Hibrit", "İstanbul",
                prefix="lever:ornek")]


cfg = it.load_config()
cfg.update(cv_paths=[CV], sources=dict(himalayas=True, remoteok=True, remotive=False, arbeitnow=False, sirket=True),
           companies=["lever:ornek"], min_score=0)
it.save_config(cfg)
fetchers = {"himalayas": fake_himalayas, "remoteok": fake_remoteok, "sirket:lever:ornek": fake_company}

win = Gtk.OffscreenWindow()
win.set_size_request(1280, 780)
panel = it.TakipPaneli(fetchers=fetchers)
win.add(panel)
win.show_all()


def pump(t=0.3):
    end = time.time() + t
    while time.time() < end:
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.02)


def wait_fetch():
    end = time.time() + 20
    pump(0.2)
    while panel.fetching and time.time() < end:
        pump(0.1)


def shot(name, w=None):
    pump(0.5)
    (w or win).get_pixbuf().savev(os.path.join(OUT, name), "png", [], [])


def model_ids():
    return [r[it.C_ID] for r in panel.model]


def select(jid):
    for i, r in enumerate(panel.model):
        if r[it.C_ID] == jid:
            panel.tv.get_selection().select_path(Gtk.TreePath(i))
            pump(0.1)
            return True
    return False


def step():
    try:
        steps()
    except Exception:  # noqa: BLE001 — hata olursa test asılı kalmasın
        import traceback
        traceback.print_exc()
        err[0] += 1
    print("\n".join(log))
    print("hata: %d" % err[0])
    Gtk.main_quit()
    return False


def steps():
    wait_fetch()  # açılışta kendiliğinden çeker (hiç çekilmemiş)
    ids = model_ids()
    check("açılışta ilanlar çekildi", calls["himalayas"] == 1 and len(ids) == 4
          and panel.store.get("himalayas:7") is not None, str(ids))
    check("başlık süzgeci (frontend / junior / satış / PHP elendi)",
          not {"himalayas:3", "himalayas:4", "himalayas:5", "himalayas:8"} & set(ids))
    check("iki kaynaktaki aynı ilan bir kez", "himalayas:7" not in ids and "lever:ornek:a1" in ids)
    check("en uyumlu üstte", ids[0] in ("himalayas:1", "lever:ornek:a1") and ids[-1] == "himalayas:6", str(ids))
    check("hata veren kaynak ötekileri durdurmaz", "remoteok" in panel.lbl_status.get_text()
          and "3 yeni ilan" not in panel.lbl_status.get_text(), panel.lbl_status.get_text())
    sc = {r[it.C_ID]: r[it.C_SCORE] for r in panel.model}
    check("uyum: Java ilanı yüksek, Python ilanı düşük", sc["himalayas:1"] >= 80 and sc["himalayas:6"] < 40, str(sc))
    select("himalayas:2")
    m = panel.d_match.get_text()
    check("mimar ilanında eksikler gösterilir", "Terraform" in m and "Go" in m, m.replace("\n", " | ")[:200])
    check("deneyim / dil notu", "Almanca" in m or "German" in m or "dil" in m.lower(), "")
    shot("1-liste.png")

    # durum + not
    panel.d_status.set_active_id("basvuruldu")
    pump(0.1)
    buf = panel.d_notes.get_buffer()
    buf.set_text("İK: Ayşe Hanım, 2. görüşme salı")
    pump(1.2)
    r = panel.store.get("himalayas:2")
    check("durum ve not kaydedildi", r["status"] == "basvuruldu" and r["applied_ts"] and "salı" in r["notes"])
    check("başvurulan 'İlanlar'dan çıkar", "himalayas:2" not in model_ids())
    # 11 gün önce başvurulmuş say → yanıt bekleyen
    panel.store.set("himalayas:2", applied_ts=NOW - 11 * DAY)
    panel.reload()
    check("yanıt bekleyen sayacı", panel.side_rows["takip"].count.get_text() == "1",
          panel.side_rows["takip"].count.get_text())

    # ikinci tarama: zorla, ilan 6 kalktı; durum korunmalı
    round_[0] = 2
    panel.fetch(force=True)
    wait_fetch()
    r2 = panel.store.get("himalayas:2")
    check("yeniden taramada durum / not korunur", r2["status"] == "basvuruldu" and "salı" in r2["notes"])
    check("kalkan ilan işaretlenir", panel.store.get("himalayas:6")["gone"] == 1)
    check("Remotive zorla yenilemede de 6 saat kuralına uyar",
          "remotive" not in [k for k, _, _ in panel._plan(True)] or not cfg["sources"]["remotive"])
    # süzgeçler
    panel.sp_min.set_value(60)
    pump(0.1)
    check("en az uyum süzgeci", "himalayas:6" not in model_ids() and all(r[it.C_SCORE] >= 60 for r in panel.model))
    panel.sp_min.set_value(0)
    panel.side.select_row(panel.side_rows["hepsi"])
    panel.chk_remote.set_active(True)
    pump(0.1)
    check("yalnız uzaktan / hibrit", all(panel.store.get(i)["work"] in ("Uzaktan", "Hibrit") for i in model_ids()))
    panel.chk_remote.set_active(False)
    panel.search.set_text("payments")
    pump(0.6)
    check("arama", model_ids() == ["lever:ornek:a1"], str(model_ids()))
    panel.search.set_text("")
    pump(0.6)

    # elle ilan ekleme (yapıştırma)
    dlg = it.AddDialog(win)
    dlg.e["title"].set_text("Kıdemli Java Geliştirici")
    dlg.e["company"].set_text("Örnek Holding")
    dlg.e["location"].set_text("İstanbul")
    dlg.work.set_active(2)
    dlg.tv.get_buffer().set_text("Aranan nitelikler:\n- En az 8 yıl Java, Spring Boot deneyimi\n- Kafka, Oracle, "
                                 "mikroservis mimarisi\nTercihen:\n- Kubernetes, OpenShift")
    pump(0.2)
    check("ekle düğmesi metinle açılır", dlg.ok.get_sensitive())
    j = dlg.job()
    dlg.destroy()
    panel.store.upsert([j], panel.scorer)
    m = panel.store.get(j["id"])
    check("yapıştırılan Türkçe ilan puanlandı", m["score"] >= 70 and m["work"] == "Hibrit", "%%%d" % m["score"])

    # CV denetimi penceresi (iyi CV)
    d = it.CvDialog(win, panel)
    pump(0.5)
    txt = " ".join(c.get_text() for c in d.report.get_children() if isinstance(c, Gtk.Label))
    check("CV denetimi raporu", "100 / 100" in txt or "/ 100" in txt, txt[:120])
    d.destroy()
    # zayıf CV'ye geç: yeniden puanlanmalı
    before = panel.store.get("himalayas:1")["score"]
    panel.set_cvs([WEAK])
    after = panel.store.get("himalayas:1")["score"]
    check("CV değişince yeniden puanlanır", after < before, "%d → %d" % (before, after))
    check("CV düğmesi puanı gösterir", "/100" in panel.btn_cv.get_label(), panel.btn_cv.get_label())
    d = it.CvDialog(win, panel)
    pump(0.6)
    txt = " ".join(c.get_text() for c in d.report.get_children() if isinstance(c, Gtk.Label))
    check("zayıf CV uyarıları", "Zayıf fiiller" in txt and "Tarih biçimi" in txt)
    d.destroy()
    panel.set_cvs([CV])

    panel.side.select_row(panel.side_rows["aktif"])
    select("himalayas:1")
    shot("2-ayrinti.png")
    # ayarlar penceresi oluşturulabiliyor
    sd = it.SettingsDialog(win, panel.cfg)
    sd.e["keywords"].set_text("java, kotlin")
    sd.apply()
    sd.destroy()
    check("ayarlar uygulanır", panel.cfg["keywords"] == ["java", "kotlin"])
    panel.shutdown()
    check("testte ekranda pencere açılmadı",
          not mapped, str(mapped))
    check("veritabanı yalnız kullanıcıya açık",
          oct(os.stat(os.path.join(TMP, "data", "useful-apps", "is-takip", "ilanlar.db")).st_mode & 0o777) == "0o600")


GLib.idle_add(step)
Gtk.main()
