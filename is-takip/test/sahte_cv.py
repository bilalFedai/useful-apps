#!/usr/bin/env python3
"""Test için uydurma bir kişinin CV'sini PDF olarak üretir (gerçek CV testte kullanılmaz).
Kullanım: sahte_cv.py <çıktı.pdf> [zayif]   — 'zayif': tarih karışık, rakamsız, zayıf fiiller."""
import sys

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

GOOD = """Deniz Örnek
Senior Backend Engineer · İstanbul · deniz.ornek@example.com · +90 555 000 00 00 · linkedin.com/in/deniz-ornek-test

SUMMARY
Backend engineer with 9 years of experience designing Java and Spring Boot microservices for banking and
telecom. Led the migration of 120 services to Kubernetes and cut release time by 60%.

EXPERIENCE
Lead Backend Engineer — Örnek Bank Teknoloji, 03/2019 – Present
- Designed an event-driven payment platform on Kafka handling 4 million transactions per day.
- Built 35 Spring Boot microservices with PostgreSQL, Redis and REST APIs; introduced OAuth2 and Keycloak.
- Reduced p99 latency from 800 ms to 120 ms by redesigning caching and database indexes.
- Mentored 6 engineers; set up CI/CD with Jenkins, Docker, Kubernetes and Helm.

Backend Developer — Örnek Telekom, 07/2016 – 02/2019
- Developed Java 8 services with Spring, Hibernate and Oracle for 20 million subscribers.
- Automated deployments with GitLab CI and wrote JUnit and Mockito tests (85% coverage).

EDUCATION
B.Sc. Computer Engineering — Örnek University, 09/2012 – 06/2016

SKILLS
Java, Spring Boot, Spring Cloud, Hibernate, Kafka, RabbitMQ, PostgreSQL, Oracle, Redis, Docker, Kubernetes,
Helm, Jenkins, Git, REST, Microservices, Domain-Driven Design, OAuth2, Keycloak, JUnit, Mockito, AWS, Linux

LANGUAGES
English (fluent), Turkish (native)
"""

WEAK = """Deniz Örnek
Developer · deniz.ornek@example.com

EXPERIENCE
Developer — Örnek Bank Teknoloji, Mar 2019 – Present
- Worked on payment services.
- Responsible for backend development with Java and Spring Boot.
- Helped with Kafka integration and involved in Docker work.

Developer — Örnek Telekom, 07/2016 – 2019
- Worked on Java services with Oracle.
- Participated in testing.

EDUCATION
Computer Engineering — Örnek University, 2012 – 2016

SKILLS
Java, Spring Boot, Kafka, Oracle, Docker, Git
""" + "\n".join("Additional project notes about backend maintenance tasks and support work." for _ in range(12))


def main():
    out = sys.argv[1]
    text = WEAK if len(sys.argv) > 2 and sys.argv[2] == "zayif" else GOOD
    w, h, m = 595, 842, 40
    surf = cairo.PDFSurface(out, w, h)
    cr = cairo.Context(surf)
    lay = PangoCairo.create_layout(cr)
    lay.set_font_description(Pango.FontDescription("DejaVu Sans 8.5"))
    lay.set_width((w - 2 * m) * Pango.SCALE)
    lay.set_wrap(Pango.WrapMode.WORD)
    lay.set_text(text, -1)
    cr.move_to(m, m)
    PangoCairo.show_layout(cr, lay)
    surf.finish()


main()
