"""İş ilanı kaynakları: yalnızca herkese açık, izinli arayüzler (LinkedIn / Kariyer.net taranmaz; onların
ilanları uygulamaya metin olarak yapıştırılır). İsteklerde kişisel bilgi yok: yalnızca arama sözcükleri.

Her kaynak ilanları ortak biçimde döndürür:
  dict(id, source, title, company, location, work ("Uzaktan" | "Hibrit" | "Ofis" | ""), url, posted
       (unix zamanı), description (düz metin), salary)

Kullanım koşulları: Remotive günde en çok birkaç istek ister ve kaynağın gösterilmesini; Remote OK
ilana bağlantı ve kaynak adını ister; Himalayas da bağlantı ister. Uygulama her ilanda kaynağı ve
bağlantısını gösterir, kaynakları en sık `MIN_INTERVAL`'de bir yeniler.
"""

import datetime
import html
import html.parser
import json
import re
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (X11; Linux x86_64) is-takip/1.0"
TIMEOUT = 25
# kaynak → en kısa yenileme aralığı (sn)
MIN_INTERVAL = {"remotive": 6 * 3600, "remoteok": 3600, "himalayas": 3600, "arbeitnow": 3600, "sirket": 3600}
SOURCE_NAMES = {"himalayas": "Himalayas", "remotive": "Remotive", "remoteok": "Remote OK",
                "arbeitnow": "Arbeitnow", "lever": "Lever", "greenhouse": "Greenhouse", "ashby": "Ashby",
                "smartrecruiters": "SmartRecruiters", "elle": "Elle eklendi"}
# şirket kariyer sayfaları (tür:ad); Türkiye'de işe alan ve arayüzü açık olduğu denenmiş olanlar
DEFAULT_COMPANIES = ["lever:trendyol", "lever:insiderone", "lever:commencis", "lever:picus", "lever:iyzico",
                     "lever:dreamgames", "ashby:codeway", "smartrecruiters:DeliveryHero"]


class _Text(html.parser.HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "tr", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag == "li":
            self.out.append("• ")

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        self.out.append(data)


def html_text(s):
    """HTML → okunur düz metin (paragraflar ve maddeler korunur)."""
    if not s:
        return ""
    if "<" not in s and "&lt;" in s:
        s = html.unescape(s)  # Greenhouse içeriği kaçışlı HTML
    p = _Text()
    try:
        p.feed(s)
        p.close()
        t = "".join(p.out)
    except Exception:  # noqa: BLE001 — bozuk HTML: etiketleri kaba sil
        t = re.sub(r"<[^>]+>", "\n", s)
    t = re.sub(r"[ \t ]+", " ", t)
    t = re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", t)
    return "\n".join(ln.strip() for ln in t.strip().splitlines())


def get_json(url, data=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"}, data=data)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _ts(v):
    """ISO tarih / saniye / milisaniye → unix zamanı"""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e11 else v
    try:
        return datetime.datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _work(text, remote_flag=None):
    t = (text or "").lower()
    if remote_flag is True or re.search(r"\bremote\b|uzaktan|anywhere|worldwide", t):
        return "Uzaktan"
    if re.search(r"hybrid|hibrit", t):
        return "Hibrit"
    if re.search(r"on[\s-]?site|ofis", t):
        return "Ofis"
    return ""


def _salary(lo, hi, cur, per=""):
    if not lo and not hi:
        return ""
    f = lambda v: "{:,}".format(int(v)).replace(",", ".") if v else "?"  # noqa: E731
    return "%s–%s %s%s" % (f(lo), f(hi), cur or "", " / " + per if per else "")


# ───────────────────────────── uzaktan iş siteleri ─────────────────────────────


def himalayas(keywords, country="TR", pages=3):
    """Himalayas: country'den çalışılabilen (ya da dünya geneli) uzaktan ilanlar, sözcük aramasıyla."""
    out, seen = [], set()
    for kw in keywords[:4]:
        for page in range(1, pages + 1):
            q = urllib.parse.urlencode({"q": kw, "country": country, "page": page})
            d = get_json("https://himalayas.app/jobs/api/search?" + q)
            jobs = d.get("jobs") or []
            for j in jobs:
                jid = j.get("guid") or j.get("applicationLink")
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                locs = j.get("locationRestrictions") or []
                loc = "Dünya geneli" if not locs else ("Türkiye dahil %d ülke" % len(locs) if len(locs) > 3
                                                       else ", ".join(locs))
                out.append(dict(id="himalayas:" + jid, source="himalayas", title=j.get("title", ""),
                                company=j.get("companyName", ""), location=loc, work="Uzaktan",
                                url=j.get("applicationLink") or jid, posted=_ts(j.get("pubDate")),
                                description=html_text(j.get("description") or j.get("excerpt")),
                                salary=_salary(j.get("minSalary"), j.get("maxSalary"), j.get("currency"),
                                               j.get("salaryPeriod") or "")))
            if len(jobs) < 20:
                break
    return out


TR_OK = re.compile(r"worldwide|anywhere|global|turkey|türkiye|turkiye|europe|emea|cet|eet|utc\s*\+\s*[0-3]\b|"
                   r"gmt\s*\+\s*[0-3]\b|istanbul", re.I)


def remotive():
    d = get_json("https://remotive.com/api/remote-jobs?category=software-dev")
    out = []
    for j in d.get("jobs", []):
        loc = j.get("candidate_required_location") or ""
        if loc and not TR_OK.search(loc):
            continue
        out.append(dict(id="remotive:%s" % j["id"], source="remotive", title=j.get("title", ""),
                        company=j.get("company_name", ""), location=loc or "Dünya geneli", work="Uzaktan",
                        url=j.get("url", ""), posted=_ts(j.get("publication_date")),
                        description=html_text(j.get("description")), salary=j.get("salary") or ""))
    return out


def remoteok():
    d = get_json("https://remoteok.com/api")
    out = []
    for j in d[1:] if isinstance(d, list) else []:
        loc = j.get("location") or ""
        if loc and not TR_OK.search(loc):
            continue
        out.append(dict(id="remoteok:%s" % j.get("id"), source="remoteok", title=j.get("position", ""),
                        company=j.get("company", ""), location=loc or "Dünya geneli", work="Uzaktan",
                        url=j.get("url", ""), posted=_ts(j.get("epoch")), description=html_text(j.get("description")),
                        salary=_salary(j.get("salary_min"), j.get("salary_max"), "USD", "yıl")))
    return out


def arbeitnow(pages=3):
    out = []
    for page in range(1, pages + 1):
        d = get_json("https://www.arbeitnow.com/api/job-board-api?page=%d" % page)
        for j in d.get("data", []):
            if not j.get("remote"):
                continue
            out.append(dict(id="arbeitnow:" + j["slug"], source="arbeitnow", title=j.get("title", ""),
                            company=j.get("company_name", ""), location=j.get("location") or "", work="Uzaktan",
                            url=j.get("url", ""), posted=_ts(j.get("created_at")),
                            description=html_text(j.get("description")), salary=""))
        if not d.get("links", {}).get("next"):
            break
    return out


# ───────────────────────────── şirket kariyer sayfaları ─────────────────────────────


def lever(name):
    out = []
    for j in get_json("https://api.lever.co/v0/postings/%s?mode=json" % urllib.parse.quote(name)):
        cat = j.get("categories") or {}
        parts = [j.get("descriptionPlain") or html_text(j.get("description"))]
        for li in j.get("lists") or []:
            parts.append(li.get("text", "") + "\n" + html_text(li.get("content")))
        parts.append(j.get("additionalPlain") or "")
        loc = ", ".join(cat.get("allLocations") or []) or cat.get("location") or ""
        wt = {"remote": "Uzaktan", "hybrid": "Hibrit", "on-site": "Ofis"}.get(j.get("workplaceType"), "")
        out.append(dict(id="lever:%s:%s" % (name, j["id"]), source="lever", title=j.get("text", ""),
                        company=name, location=loc, work=wt or _work(loc), url=j.get("hostedUrl", ""),
                        posted=_ts(j.get("createdAt")), description="\n\n".join(p for p in parts if p).strip(),
                        salary=_salary((j.get("salaryRange") or {}).get("min"), (j.get("salaryRange") or {}).get("max"),
                                       (j.get("salaryRange") or {}).get("currency"))))
    return out


def greenhouse(name):
    d = get_json("https://boards-api.greenhouse.io/v1/boards/%s/jobs?content=true" % urllib.parse.quote(name))
    out = []
    for j in d.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        out.append(dict(id="greenhouse:%s:%s" % (name, j["id"]), source="greenhouse", title=j.get("title", ""),
                        company=name, location=loc, work=_work(loc + " " + j.get("title", "")),
                        url=j.get("absolute_url", ""), posted=_ts(j.get("updated_at")),
                        description=html_text(j.get("content")), salary=""))
    return out


def ashby(name):
    d = get_json("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=true" % urllib.parse.quote(name))
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        loc = ", ".join([j.get("location") or ""] + [a.get("location", "") for a in j.get("secondaryLocations") or []])
        wt = {"Remote": "Uzaktan", "Hybrid": "Hibrit", "OnSite": "Ofis"}.get(j.get("workplaceType"), "")
        out.append(dict(id="ashby:%s:%s" % (name, j.get("id")), source="ashby", title=j.get("title", ""),
                        company=name, location=loc.strip(", "), work=wt or _work(loc, j.get("isRemote")),
                        url=j.get("jobUrl", ""), posted=_ts(j.get("publishedAt")),
                        description=j.get("descriptionPlain") or html_text(j.get("descriptionHtml")),
                        salary=(j.get("compensation") or {}).get("compensationTierSummary") or ""))
    return out


def smartrecruiters(name, country="tr", want=None):
    """SmartRecruiters: liste + (başlığı ilgi çekenlerin) ayrıntısı. want(başlık) → bool"""
    base = "https://api.smartrecruiters.com/v1/companies/%s/postings" % urllib.parse.quote(name)
    d = get_json(base + "?limit=100&country=" + country)
    out = []
    for j in d.get("content", []):
        if want and not want(j.get("name", "")):
            continue
        loc = j.get("location") or {}
        desc = ""
        try:
            det = get_json(base + "/" + j["id"])
            secs = (det.get("jobAd") or {}).get("sections") or {}
            desc = "\n\n".join((s.get("title", "") + "\n" + html_text(s.get("text"))) for s in secs.values()
                               if isinstance(s, dict))
        except (OSError, ValueError):
            pass
        where = ", ".join(x for x in (loc.get("city"), loc.get("country", "").upper()) if x)
        company = (j.get("company") or {}).get("name") or name
        out.append(dict(id="smartrecruiters:%s:%s" % (name, j["id"]), source="smartrecruiters",
                        title=j.get("name", ""), company=company, location=where,
                        work="Uzaktan" if loc.get("remote") else ("Hibrit" if loc.get("hybrid") else ""),
                        url="https://jobs.smartrecruiters.com/%s/%s" % (name, j["id"]),
                        posted=_ts(j.get("releasedDate")), description=desc, salary=""))
    return out


TR_CITY = re.compile(r"turkey|türkiye|turkiye|istanbul|i̇stanbul|ankara|izmir|i̇zmir|bursa|antalya|kocaeli", re.I)


def in_reach(job):
    """Türkiye'de ya da Türkiye'den çalışılabilir mi (şirket sayfaları her ülkenin ilanını verir)."""
    loc = job.get("location") or ""
    if TR_CITY.search(loc):
        return True
    return job.get("work") == "Uzaktan" and (not loc.strip() or bool(TR_OK.search(loc))
                                             or loc.strip().lower() in ("remote", "uzaktan"))


def company(spec, want=None):
    kind, _, name = spec.partition(":")
    fn = {"lever": lever, "greenhouse": greenhouse, "ashby": ashby}.get(kind)
    if fn:
        jobs = fn(name)
    elif kind == "smartrecruiters":
        jobs = smartrecruiters(name, want=want)
    else:
        raise ValueError("Bilinmeyen kariyer sayfası türü: %s (lever, greenhouse, ashby, smartrecruiters)" % kind)
    return [j for j in jobs if in_reach(j)]


def check_company(spec):
    """Şirket ekleme penceresi için: ilan sayısı ya da hata metni."""
    try:
        kind, _, name = spec.partition(":")
        if kind == "smartrecruiters":  # ayrıntı çağrısı yapmadan yalnız sayıyı al
            d = get_json("https://api.smartrecruiters.com/v1/companies/%s/postings?limit=1&country=tr"
                         % urllib.parse.quote(name))
            return int(d.get("totalFound") or 0)
        return len(company(spec))
    except (OSError, ValueError) as e:
        return str(e)
