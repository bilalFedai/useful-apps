#!/usr/bin/env python3
"""ats.py ve kaynaklar.py'nin ağsız, CV'siz parçaları. Kullanım: birim_test.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ats  # noqa: E402
import kaynaklar as k  # noqa: E402

err = 0


def check(name, ok, info=""):
    global err
    err += not ok
    print("%-6s %s %s" % ("TAMAM" if ok else "YANLIŞ", name, info))


CV = """EXPERIENCE
Lead Engineer, 03/2017 – Present
Java, Spring Boot, Kafka, PostgreSQL, Docker, Kubernetes, microservices
EDUCATION
2010 – 2014"""
sk = ats.skills_in
check("Go: liste sonunda", "Go" in sk("Kubernetes, Terraform, Go\n- x"))
check("Go: fiil değil", "Go" not in sk("ready to go to production") and "Go" not in sk("our go-to person"))
check("mimari: rol ve 'software architecture'", "Sistem tasarımı" in sk("Software Architect")
      and "Sistem tasarımı" in sk("yazılım mimarisi") and "Sistem tasarımı" not in sk("microservices architecture"))
check("Türkçe ad", "Mikroservis" in sk("mikroservis mimarisi") and "Spring Boot" in sk("Spring Boot deneyimi"))
check("CV yılı deneyim bölümünden", ats.cv_years(CV) >= 9 and ats.cv_years(CV) < 12, str(ats.cv_years(CV)))
m = ats.match("Requirements:\n- Rust, PostgreSQL, Docker, Kubernetes", "Senior Backend Engineer", CV)
check("ana dil eşleşmezse düşük", m["score"] < 50 and any("Rust" in n[1] for n in m["notes"]), str(m["score"]))
m = ats.match("Requirements:\n- 5+ years Java, Spring Boot, Kafka\nNice to have:\n- AWS", "Senior Java Engineer", CV)
check("uyumlu ilan yüksek, tercih ayrı", m["score"] >= 85 and m["missing_nice"] == ["AWS"] and not m["missing_req"],
      str(m))
m = ats.match("Requirements: Java, Spring", "Junior Java Developer", CV)
check("junior başlık cezası", any("junior" in n[1] for n in m["notes"]) and m["score"] <= 60, str(m["score"]))
m = ats.match("Requirements:\n- Java, Spring Boot\n- Fluent German", "Java Developer", CV)
check("dil uyarısı", any("Almanca" in n[1] for n in m["notes"]))
R = dict(work="Uzaktan")
check("konum: İstanbul ofis", k.in_reach(dict(location="Istanbul, Turkey", work="Ofis")))
check("konum: Malezya uzaktan değil", not k.in_reach(dict(R, location="Kuala Lumpur, Malaysia")))
check("konum: EMEA uzaktan", k.in_reach(dict(R, location="Remote - EMEA")))
check("konum: Berlin ofis değil", not k.in_reach(dict(location="Berlin", work="Hibrit")))
check("HTML → metin", k.html_text("<p>A&amp;B</p><ul><li>x</li><li>y</li></ul>").split() == ["A&B", "x", "y"]
      or "A&B" in k.html_text("<p>A&amp;B</p>"), repr(k.html_text("<p>A&amp;B</p><ul><li>x</li></ul>")))
print("hata: %d" % err)
sys.exit(1 if err else 0)
