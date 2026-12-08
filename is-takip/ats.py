"""CV denetimi (ATS okunabilirliği) ve ilan–CV eşleştirmesi. Her şey bu bilgisayarda yapılır; CV
hiçbir yere gönderilmez.

ATS (Applicant Tracking System): şirketlerin başvuruları topladığı sistemler (Workday, Greenhouse,
Lever, SuccessFactors…). CV'yi metne çevirip alanlara ayırır, işe alımcı da çoğu zaman anahtar
kelimeyle arar. Bu yüzden: (1) CV'nin metni düzgün çıkmalı, (2) ilanın istediği beceriler CV'de
ilanın kullandığı adlarla geçmeli.
"""

import re
import subprocess

# ───────────────────────────── beceri sözlüğü ─────────────────────────────
# ad: (ağırlık, [düzenli ifadeler]). Ağırlık: ilanda geçince ne kadar önemli (3 temel, 1 yan beceri).
SKILLS = {
    "Java": (3, [r"\bjava\b(?!\s*script)"]),
    "Spring Boot": (3, [r"spring[\s-]*boot"]),
    "Spring": (2, [r"\bspring\b(?![\s-]*boot)"]),
    "Spring Cloud": (2, [r"spring[\s-]*cloud"]),
    "Spring Kafka": (1, [r"spring[\s-]*kafka"]),
    "WebFlux / reaktif": (2, [r"webflux", r"\breactive\b", r"reaktif", r"project reactor"]),
    "Kotlin": (2, [r"\bkotlin\b"]),
    "Go": (2, [r"\bgolang\b", r"(?<!to )(?<!let's )\bgo\b(?=[ \t]*(?:[,;/)\n]|\.(?:\s|$)|$)|"
               r"\s+(?:and|or|ve|veya|developer|language|programming|geliştirici)\b)"]),
    "Python": (2, [r"\bpython\b"]),
    "Scala": (1, [r"\bscala\b"]),
    "Rust": (2, [r"\brust\b"]),
    "PHP": (2, [r"\bphp\b", r"\blaravel\b", r"\bsymfony\b"]),
    "Ruby": (2, [r"\bruby\b", r"\brails\b"]),
    "C++": (2, [r"\bc\+\+", r"\bcpp\b"]),
    "Elixir": (1, [r"\belixir\b"]),
    "C#/.NET": (2, [r"\bc#", r"\.net\b"]),
    "Node.js": (1, [r"node\.?js"]),
    "TypeScript": (1, [r"typescript"]),
    "Angular": (1, [r"\bangular"]),
    "React": (1, [r"\breact\b(?!ive)"]),
    "Mikroservis": (3, [r"micro[\s-]*services?", r"mikro[\s-]*servis"]),
    "Dağıtık sistemler": (2, [r"distributed systems?", r"dağıtık"]),
    "Olay güdümlü mimari": (2, [r"event[\s-]*driven", r"olay güdümlü"]),
    "DDD": (2, [r"domain[\s-]*driven", r"\bddd\b"]),
    "CQRS / event sourcing": (1, [r"\bcqrs\b", r"event[\s-]*sourcing"]),
    "Sistem tasarımı": (2, [r"system design", r"sistem tasarım", r"solution design", r"\barchitect(?:s|ed|ing)?\b",
                            r"(?:software|system|solution|application|enterprise|technical) architecture",
                            r"(?:yazılım|sistem|çözüm|uygulama|kurumsal) mimari", r"\bmimar\b"]),
    "REST API": (2, [r"\brest(?:ful)?\b", r"web services?"]),
    "gRPC": (1, [r"\bgrpc\b"]),
    "GraphQL": (1, [r"graphql"]),
    "API gateway": (1, [r"api[\s-]*gateway", r"\bkong\b", r"apigee"]),
    "Kafka": (3, [r"\bkafka\b"]),
    "RabbitMQ": (2, [r"rabbit\s*mq"]),
    "JMS / MQ": (1, [r"\bjms\b", r"ibm\s*mq", r"active\s*mq", r"oracle aq"]),
    "Mesaj kuyrukları": (1, [r"message (?:queue|broker)s?", r"messaging", r"mesaj kuyru"]),
    "SQL": (2, [r"\bsql\b", r"pl/sql"]),
    "Oracle": (2, [r"\boracle\b"]),
    "PostgreSQL": (2, [r"postgre", r"\bpostgres\b"]),
    "MySQL": (1, [r"\bmysql\b", r"mariadb"]),
    "MongoDB": (1, [r"mongo"]),
    "Redis": (2, [r"\bredis\b"]),
    "Hazelcast": (1, [r"hazelcast"]),
    "Cache": (1, [r"\bcach(?:e|ing)\b", r"önbellek"]),
    "Elasticsearch": (1, [r"elastic\s*search", r"\belk\b", r"opensearch"]),
    "Cassandra": (1, [r"cassandra"]),
    "NoSQL": (1, [r"\bnosql\b"]),
    "Hibernate / JPA": (2, [r"hibernate", r"\bjpa\b"]),
    "Docker": (2, [r"docker", r"container"]),
    "Kubernetes": (3, [r"kubernetes", r"\bk8s\b"]),
    "OpenShift": (1, [r"openshift"]),
    "Helm": (1, [r"\bhelm\b"]),
    "AWS": (2, [r"\baws\b", r"amazon web services"]),
    "Azure": (2, [r"\bazure\b"]),
    "GCP": (2, [r"\bgcp\b", r"google cloud"]),
    "Bulut": (1, [r"\bcloud\b", r"\bbulut\b"]),
    "Terraform": (1, [r"terraform"]),
    "CI/CD": (2, [r"ci\s*/\s*cd", r"continuous (?:integration|delivery|deployment)"]),
    "Jenkins": (1, [r"jenkins"]),
    "GitLab CI / GitHub Actions": (1, [r"gitlab", r"github actions"]),
    "Git": (1, [r"\bgit\b"]),
    "Maven / Gradle": (1, [r"\bmaven\b", r"\bgradle\b"]),
    "Linux": (1, [r"\blinux\b"]),
    "Test (JUnit, Mockito)": (2, [r"junit", r"mockito", r"unit test", r"birim test", r"\btdd\b"]),
    "Testcontainers": (1, [r"testcontainers"]),
    "Gözlemlenebilirlik": (2, [r"observability", r"prometheus", r"grafana", r"opentelemetry", r"monitoring",
                               r"gözlemlenebilir"]),
    "Performans": (1, [r"performance", r"performans", r"scalab", r"ölçeklen", r"high[\s-]*throughput",
                       r"low[\s-]*latency"]),
    "Güvenlik / OAuth2": (2, [r"oauth", r"openid", r"\boidc\b", r"\bjwt\b", r"keycloak", r"identity server",
                              r"security", r"güvenlik"]),
    "Nginx": (1, [r"nginx"]),
    "WSO2": (1, [r"wso2"]),
    "Camunda / BPM": (1, [r"camunda", r"\bbpmn?\b"]),
    "Toplu iş (batch)": (1, [r"\bbatch\b", r"spring batch", r"quartz"]),
    "Mainframe / COBOL": (1, [r"mainframe", r"cobol", r"\bdb2\b"]),
    "Eski sistem modernizasyonu": (1, [r"legacy", r"moderniz", r"migration", r"göç"]),
    "Bankacılık / fintech": (2, [r"\bbank", r"fintech", r"payment", r"ödeme", r"finans"]),
    "Telekom": (1, [r"telecom", r"telekom"]),
    "Agile / Scrum": (1, [r"\bagile\b", r"\bscrum\b", r"çevik"]),
    "Ekip liderliği / mentorluk": (2, [r"mentor", r"tech(?:nical)? lead", r"team lead", r"lead(?:ing)? (?:a |the )?team",
                                       r"ekip lider", r"takım lider"]),
}
_RX = {k: [re.compile(p, re.I) for p in v[1]] for k, v in SKILLS.items()}

REQ_HEAD = re.compile(r"(requirements?|qualifications?|must[\s-]*have|what you(?:'ll)? (?:need|bring)|"
                      r"who you are|you have|aranan nitelikler|gereksinimler|beklentilerimiz|nitelikler)", re.I)
NICE_HEAD = re.compile(r"(nice[\s-]*to[\s-]*have|bonus|preferred|plus\b|would be a plus|tercih (?:sebebi|nedeni)|"
                       r"artı)", re.I)
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years?|yrs?|yıl)", re.I)
LANGS = {"Almanca": r"\bgerman\b|deutsch|almanca", "Fransızca": r"\bfrench\b|fransızca",
         "Hollandaca": r"\bdutch\b|hollandaca", "İspanyolca": r"\bspanish\b|ispanyolca",
         "Lehçe": r"\bpolish\b(?! your)", "Japonca": r"japanese", "Arapça": r"arabic|arapça"}
# programlama dilleri: ilan bunlardan birini istiyor ve CV'de hiçbiri yoksa uyum çok düşer
MAIN_LANGS = {"Java", "Kotlin", "Scala", "Python", "Go", "C#/.NET", "Node.js", "TypeScript", "Rust", "PHP", "Ruby",
              "C++", "Elixir"}
SENIOR = re.compile(r"\b(senior|sr\.?|lead|principal|staff|architect|kıdemli|mimar|uzman)\b", re.I)
JUNIOR = re.compile(r"\b(junior|jr\.?|intern|stajyer|graduate|entry[\s-]*level|yeni mezun)\b", re.I)


def skills_in(text):
    """Metinde geçen beceriler → {ad: geçiş sayısı}"""
    out = {}
    for k, rxs in _RX.items():
        n = sum(len(r.findall(text)) for r in rxs)
        if n:
            out[k] = n
    return out


def _sections(desc):
    """İlan metnini 'zorunlu' ve 'tercih' bölümlerine ayır (başlıklara göre; yoksa hepsi zorunlu)."""
    req, nice, mode = [], [], "req"
    for line in desc.splitlines():
        s = line.strip()
        if 0 < len(s) < 80:
            if NICE_HEAD.search(s):
                mode = "nice"
            elif REQ_HEAD.search(s):
                mode = "req"
        (nice if mode == "nice" else req).append(line)
    return "\n".join(req), "\n".join(nice)


def _experience_part(text):
    """CV'nin deneyim bölümü: 'Experience / Deneyim' başlığından eğitim / beceriler başlığına kadar."""
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if len(ln.strip()) < 40
                  and re.search(r"\b(experience|deneyim|iş tecrübesi)\b", ln, re.I)), None)
    if start is None:
        return text
    end = next((i for i in range(start + 1, len(lines)) if len(lines[i].strip()) < 40 and re.search(
        r"^\s*(education|eğitim|technical skills|teknik (?:beceriler|yetenekler)|skills|yetenekler|beceriler)\b",
        lines[i], re.I)), len(lines))
    return "\n".join(lines[start:end])


def cv_years(cv_text):
    """CV'nin deneyim bölümündeki en eski başlangıç tarihinden bugüne yıl (kabaca)."""
    years = []
    for line in _experience_part(cv_text).splitlines():
        for m in re.finditer(r"(?:\b\d{1,2}/)?((?:19|20)\d\d)\s*[–—-]", line):
            years.append(int(m.group(1)))
    if not years:
        return None
    import datetime
    return datetime.date.today().year - min(years)


def match(job_text, title, cv_text):
    """İlan ↔ CV. dict(score 0–100, have, missing_req, missing_nice, notes[])"""
    req_text, nice_text = _sections(job_text)
    req = skills_in(title + "\n" + req_text)
    nice = {k: v for k, v in skills_in(nice_text).items() if k not in req}
    cv = skills_in(cv_text)
    total = got = 0.0
    for k, n in req.items():
        w = SKILLS[k][0] * (1.5 if n > 1 else 1)
        total += w
        got += w if k in cv else 0
    for k in nice:
        w = SKILLS[k][0] * 0.4
        total += w
        got += w if k in cv else 0
    score = 100 * got / total if total else 0
    notes = []
    want = [int(m.group(1)) for m in YEARS.finditer(req_text) if 1 <= int(m.group(1)) <= 25]
    have_years = cv_years(cv_text)
    if want and have_years is not None:
        w = max(want)
        if have_years >= w:
            notes.append(("ok", "Deneyim: ilan %d+ yıl istiyor, CV'de ~%d yıl" % (w, have_years)))
        else:
            notes.append(("warn", "Deneyim: ilan %d+ yıl istiyor, CV'de ~%d yıl" % (w, have_years)))
            score *= 0.85
    main = [k for k in req if k in MAIN_LANGS]
    if main and not any(k in cv for k in main):
        notes.append(("warn", "İlanın ana dili %s; CV'nde geçmiyor" % " / ".join(main)))
        score *= 0.6
    for lang, rx in LANGS.items():
        if re.search(rx, req_text, re.I) and not re.search(rx, cv_text, re.I):
            notes.append(("warn", "%s isteniyor olabilir (ilan metninde geçiyor)" % lang))
            score *= 0.8
            break
    if JUNIOR.search(title):
        notes.append(("warn", "Başlıkta junior / stajyer geçiyor: deneyiminin altında olabilir"))
        score *= 0.6
    elif SENIOR.search(title):
        notes.append(("ok", "Kıdemli seviye ilan"))
    if not req and not nice:
        notes.append(("warn", "İlanda tanınan teknik beceri yok (metin çok kısa ya da teknik değil)"))
    return dict(score=round(score), have=sorted([k for k in req if k in cv], key=lambda k: -SKILLS[k][0]),
                missing_req=sorted([k for k in req if k not in cv], key=lambda k: -SKILLS[k][0]),
                missing_nice=sorted([k for k in nice if k not in cv], key=lambda k: -SKILLS[k][0]),
                have_nice=sorted([k for k in nice if k in cv]), notes=notes)


# ───────────────────────────── CV denetimi ─────────────────────────────


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def cv_text(path):
    """PDF'in metni, ATS'nin göreceği gibi (okuma sırasıyla)."""
    return _run(["pdftotext", "-enc", "UTF-8", path, "-"])


HEADINGS = {
    "İletişim": None,
    "Özet / profil": r"\b(summary|profile|about me|profil|özet|hakkımda)\b",
    "Deneyim": r"\b(experience|employment|work history|deneyim|iş tecrübesi|tecrübe)\b",
    "Eğitim": r"\b(education|eğitim)\b",
    "Beceriler": r"\b(skills|technologies|technical|yetenekler|beceriler|teknolojiler|yetkinlikler)\b",
}


def check_cv(path):
    """ATS okunabilirlik denetimi → dict(score, items=[(durum ok|warn|bad, başlık, açıklama)], text)"""
    items = []
    text = cv_text(path)
    info = _run(["pdfinfo", path])
    pages = int(re.search(r"Pages:\s*(\d+)", info).group(1)) if re.search(r"Pages:\s*(\d+)", info) else 0
    words = len(text.split())
    if words < 150:
        items.append(("bad", "Metin okunamıyor",
                      "PDF'ten yalnızca %d kelime çıktı. CV resim olarak kaydedilmiş olabilir; ATS içini okuyamaz. "
                      "Word / Docs / HTML'den 'PDF olarak kaydet' ile çıkarın." % words))
    else:
        items.append(("ok", "Metin okunabiliyor", "%d kelime, %d sayfa." % (words, pages)))
    pua = sum(1 for c in text if 0xE000 <= ord(c) <= 0xF8FF)
    bad_chars = text.count("�") + pua
    if bad_chars > 3:
        items.append(("warn", "Okunamayan karakterler",
                      "%d karakter bozuk çıkıyor (simge yazı tipleri, özel ikonlar). Telefon / e-posta ikonları "
                      "yerine düz yazı kullanın." % bad_chars))
    email = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    phone = re.search(r"\+?\d[\d\s()-]{8,}\d", text)
    linked = re.search(r"linkedin\.com/in/[\w-]+", text, re.I)
    miss = [n for n, v in (("e-posta", email), ("telefon", phone), ("LinkedIn adresi", linked)) if not v]
    items.append(("warn" if miss else "ok", "İletişim bilgileri",
                  "Eksik: %s." % ", ".join(miss) if miss else "E-posta, telefon ve LinkedIn metinde bulunuyor."))
    head_lines = [ln.strip() for ln in text.splitlines() if 0 < len(ln.strip()) < 60]
    for name, rx in HEADINGS.items():
        if rx is None:
            continue
        if not any(re.search(rx, ln, re.I) for ln in head_lines):
            items.append(("warn", "Bölüm başlığı: %s" % name,
                          "Standart bir '%s' başlığı bulunamadı. ATS bölümleri başlıklarından tanır "
                          "(Experience, Education, Skills / Deneyim, Eğitim, Yetenekler)." % name))
    mmyy = len(re.findall(r"\b\d{1,2}/(?:19|20)\d\d\b", text))
    bare = re.findall(r"(?<![/\d])(?:19|20)\d\d\s*[–—-]\s*(?:(?:19|20)\d\d|present|günümüz|halen|now)|"
                      r"\d{1,2}/(?:19|20)\d\d\s*[–—-]\s*(?:19|20)\d\d\b", text, re.I)
    if mmyy and bare:
        items.append(("warn", "Tarih biçimi karışık", "Çoğu tarihte ay var (08/2021), %d tanesinde yok (ör. '%s'). "
                      "ATS süreyi hesaplarken hepsi aynı biçimde olsun: AA/YYYY." % (len(bare), bare[0])))
    if pages > 2:
        items.append(("warn", "Uzunluk", "%d sayfa. 10 yıla kadar deneyim için 2 sayfa yeterli." % pages))
    fonts = _run(["pdffonts", path]).splitlines()[2:]
    unemb = [ln.split()[0] for ln in fonts if len(ln.split()) >= 5 and ln.split()[-5] == "no"]
    if unemb:
        items.append(("warn", "Gömülü olmayan yazı tipi", "Bazı sistemlerde farklı görünebilir: %s" % ", ".join(unemb[:3])))
    imgs = [ln for ln in _run(["pdfimages", "-list", path]).splitlines()[2:] if ln.strip()]
    if imgs:
        items.append(("info", "Fotoğraf var", "Türkiye'de olağan. Yurt dışı başvurularında (İngiltere, Hollanda, "
                      "ABD) fotoğrafsız sürüm kullanın; ATS fotoğrafı okumaz, bazı şirketler fotoğraflı CV'yi "
                      "ayrımcılık riskinden ötürü eler."))
    weak = len(re.findall(r"(?im)^\s*[•·▪-]?\s*(worked on|responsible for|involved in|helped|çalıştım|görev aldım|yer aldım)\b",
                          text))
    if weak >= 2:
        items.append(("warn", "Zayıf fiiller", "%d madde 'Worked on / Responsible for' gibi başlıyor. Ne yaptığınızı ve "
                      "sonucunu yazın: 'Built…', 'Designed…', 'Reduced… by 40%%'." % weak))
    nums = len(re.findall(r"\b\d+(?:[.,]\d+)?\s*(?:%|\+|k\b|m\b|x\b|tps|rps|ms\b|services|mikroservis|"
                          r"microservices|teams|ekip|million|milyon|users|kullanıcı)", text, re.I))
    if nums < 3:
        items.append(("warn", "Ölçülebilir sonuç az", "CV'de rakamla gösterilen etki neredeyse yok (%d). Kaç "
                      "servis, kaç istek, ne kadar hızlanma, kaç ekip… İşe alımcılar etkiyi rakamla görmek ister."
                      % nums))
    pen = {"bad": 35, "warn": 8, "info": 0, "ok": 0}
    score = max(0, 100 - sum(pen[s] for s, _, _ in items))
    return dict(score=score, items=items, text=text, skills=skills_in(text), years=cv_years(text), pages=pages)
