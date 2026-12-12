#!/usr/bin/env python3
"""iPhone Fotoğrafları — aktarım motoru (pencereden ayrı süreç; telefon bağlantısı koparsa pencere donmasın).

iPhone'un medya bölümü ifuse ile bağlanır (Apple'ın AFC hizmeti; kilit açıkken "Bu Bilgisayara Güven"
bir kez onaylanmış olmalı). Albümler telefonun Fotoğraflar veritabanından (PhotoData/Photos.sqlite)
okunur; dosyalar DCIM/ altındadır. Okunamazsa albümsüz, tarihe göre aktarılır.

Komutlar (her satır bir JSON olayı basar, stdout):
  cihazlar                                   → {"ev": "cihazlar", "liste": [...]}
  eslestir   --udid U                        → {"ev": "eslestir", "ok": bool, "mesaj": ...}
  kutuphane  (--udid U | --kaynak KLASÖR)    → {"ev": "kutuphane", ...}
  aktar      (--udid U | --kaynak KLASÖR) --hedef KLASÖR [--album ID ...] [--albumsuz] [--tumu]
             [--duzenlenmis] [--canli] [--jpg]
             → ilerleme / bekliyor / baglandi / bitti / hata

--kaynak: telefon yerine bir klasör (test için; telefonun kök dizini gibi DCIM/ ve PhotoData/ içerir).
IPHONE_FOTO_KOPMA=N (yalnız --kaynak ile): N. dosyada bağlantı kopmuş gibi davranır (test).
IPHONE_FOTO_YAVAS=S (yalnız --kaynak ile): her dosyadan önce S saniye bekler (test).
"""

import argparse
import errno
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

APPLE_EPOCH = 978307200  # 2001-01-01 UTC
FOTO_UZ = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".gif", ".dng", ".tif", ".tiff", ".webp"}
VIDEO_UZ = {".mov", ".mp4", ".m4v", ".avi", ".3gp"}
KOPMA_HATALARI = {errno.ENOTCONN, errno.EIO, errno.ENODEV, errno.ENXIO, errno.ESHUTDOWN, errno.ECONNRESET,
                  errno.EPIPE, errno.ETIMEDOUT, errno.ECONNABORTED}
# Photos.sqlite ZGENERICALBUM.ZKIND
ALBUM, PAYLASILAN, KLASOR = 2, 1505, 4000

KLASOR_ALBUMLER = "Albümler"
KLASOR_ALBUMSUZ = "Albümde olmayanlar"
KLASOR_TUMU = "Tüm fotoğraflar"
DIZIN = ".iphone-foto-dizin.json"  # hedefte: önceki aktarımlarda alınan dosyalar


def ev(tur, **kw):
    kw["ev"] = tur
    sys.stdout.write(json.dumps(kw, ensure_ascii=False) + "\n")
    sys.stdout.flush()


class Koptu(Exception):
    """Telefonla bağlantı koptu (kablo, kilit, USB kısıtlı modu…)."""


class Durdur(Exception):
    pass


# ───────────────────────────── cihaz ─────────────────────────────


def _run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.SubprocessError) as e:
        return -1, str(e)


def turkce_hata(metin):
    m = metin.lower()
    if "passcode" in m or "unlock" in m or "locked" in m:
        return "iPhone kilitli: kilidi açıp yeniden deneyin."
    if "trust" in m or "pair" in m or "pairing" in m:
        return ("iPhone bu bilgisayara güvenmiyor: telefonun kilidini açın, çıkan pencerede "
                "'Güven'e dokunun ve parolanızı girin, sonra 'Eşleştir'e basın.")
    if "lockdown" in m:
        return "iPhone'a bağlanılamadı (lockdownd): kilidi açıp kabloyu çıkarıp takın."
    if "no device" in m or "not found" in m:
        return "iPhone bulunamadı: kabloyla takılı ve kilidi açık mı?"
    return metin or "bilinmeyen hata"


def cihazlar():
    rc, out = _run(["idevice_id", "-l"])
    liste = []
    for udid in (out.split() if rc == 0 else []):
        if not re.fullmatch(r"[0-9A-Fa-f-]{20,}", udid):
            continue
        d = dict(udid=udid, ad="iPhone", surum="", model="", eslesmis=False, mesaj="")
        rc2, out2 = _run(["idevicepair", "-u", udid, "validate"])
        d["eslesmis"] = rc2 == 0 and "SUCCESS" in out2
        if d["eslesmis"]:
            for k, key in (("ad", "DeviceName"), ("surum", "ProductVersion"), ("model", "ProductType")):
                rc3, v = _run(["ideviceinfo", "-u", udid, "-k", key])
                if rc3 == 0 and v:
                    d[k] = v.splitlines()[0]
        else:
            d["mesaj"] = turkce_hata(out2)
        liste.append(d)
    return liste


class Iphone:
    """ifuse ile bağlanan iPhone medya bölümü (/var/mobile/Media)."""

    def __init__(self, udid):
        self.udid = udid
        base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        self.kok = os.path.join(base, "iphone-foto", udid)

    def var_mi(self):
        rc, out = _run(["idevice_id", "-l"], timeout=10)
        return rc == 0 and self.udid in out.split()

    def bagla(self):
        os.makedirs(self.kok, exist_ok=True)
        self.ayir()
        rc, out = _run(["ifuse", "-u", self.udid, self.kok], timeout=40)
        if rc != 0 or not os.path.ismount(self.kok):
            raise RuntimeError(turkce_hata(out))
        try:
            os.stat(os.path.join(self.kok, "DCIM"))
        except OSError as e:
            self.ayir()
            raise RuntimeError("iPhone bağlandı ama fotoğraflar okunamadı (%s). Kilidi açık mı?" % e.strerror)

    def ayir(self):
        if os.path.ismount(self.kok) or self._kopuk_mu():
            fm = shutil.which("fusermount") or shutil.which("fusermount3")
            _run([fm, "-uz", self.kok] if fm else ["umount", "-l", self.kok], timeout=15)

    def _kopuk_mu(self):
        try:
            os.stat(self.kok)
            return False
        except OSError as e:
            return e.errno == errno.ENOTCONN

    def kopma_kontrol(self, n):
        pass


class Klasor:
    """Test: telefon yerine bir klasör. IPHONE_FOTO_KOPMA=N → N. dosyada bir kez 'bağlantı koptu'."""

    def __init__(self, kok):
        self.kok = os.path.abspath(kok)
        k = os.environ.get("IPHONE_FOTO_KOPMA")
        self.kopma, self.kopuk_bitis = (int(k) if k else None), 0

    def var_mi(self):
        return time.time() >= self.kopuk_bitis

    def bagla(self):
        if not self.var_mi():
            raise RuntimeError("cihaz yok (sahte kopma)")
        if not os.path.isdir(os.path.join(self.kok, "DCIM")):
            raise RuntimeError("Klasörde DCIM yok: %s" % self.kok)

    def ayir(self):
        pass

    def kopma_kontrol(self, n):
        if os.environ.get("IPHONE_FOTO_YAVAS"):  # test: yavaş telefon (dosya başına saniye)
            time.sleep(float(os.environ["IPHONE_FOTO_YAVAS"]))
        if self.kopma is not None and n == self.kopma:
            self.kopma = None
            self.kopuk_bitis = time.time() + 1.5
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected (sahte)")


# ───────────────────────────── kütüphane ─────────────────────────────


class Varlik:
    __slots__ = ("pk", "dizin", "ad", "tarih", "video", "canli", "boyut")

    def __init__(self, pk, dizin, ad, tarih, video=False, canli=False):
        self.pk, self.dizin, self.ad, self.tarih = pk, dizin, ad, tarih
        self.video, self.canli, self.boyut = video, canli, None

    @property
    def yol(self):
        return "%s/%s" % (self.dizin, self.ad)


def _sutunlar(con, tablo):
    return {r[1] for r in con.execute("pragma table_info(%s)" % tablo)}


def _photos_oku(kok, gecici):
    """Photos.sqlite → (varlıklar {pk: Varlik}, albümler [dict], gizli sayısı, paylaşılan albüm sayısı)"""
    src = os.path.join(kok, "PhotoData", "Photos.sqlite")
    if not os.path.isfile(src):
        return None
    dst = os.path.join(gecici, "Photos.sqlite")
    for ek in ("", "-wal", "-shm"):  # son değişiklikler -wal'da olabilir
        if os.path.exists(src + ek):
            shutil.copyfile(src + ek, dst + ek)
    con = sqlite3.connect(dst)
    tablolar = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    at = "ZASSET" if "ZASSET" in tablolar else "ZGENERICASSET"
    if at not in tablolar or "ZGENERICALBUM" not in tablolar:
        return None
    sc = _sutunlar(con, at)
    alan = ["Z_PK", "ZDIRECTORY", "ZFILENAME", "ZDATECREATED"] + [
        c if c in sc else "NULL" for c in ("ZKIND", "ZKINDSUBTYPE", "ZTRASHEDSTATE", "ZHIDDEN")]
    varliklar, gizli = {}, 0
    for pk, dizin, ad, tarih, kind, alt, cop, gz in con.execute("select %s from %s" % (", ".join(alan), at)):
        if not dizin or not ad or cop:
            continue  # "Son Silinenler"deki ya da dosyası olmayan kayıt
        if gz:
            gizli += 1
            continue
        t = (tarih or 0) + APPLE_EPOCH if tarih else None
        varliklar[pk] = Varlik(pk, dizin, ad, t, video=kind == 1, canli=alt == 2)
    ac = _sutunlar(con, "ZGENERICALBUM")
    alan = ["Z_PK", "ZTITLE", "ZKIND"] + [c if c in ac else "NULL" for c in ("ZTRASHEDSTATE", "ZPARENTFOLDER")]
    ham = {r[0]: r for r in con.execute("select %s from ZGENERICALBUM" % ", ".join(alan))}
    # albüm ↔ varlık tablosunun adı iOS sürümüne göre değişir: Z_26ASSETS(Z_26ALBUMS, Z_34ASSETS), Z_28ASSETS…
    uyeler = {}
    for t in sorted(tablolar):
        if not re.fullmatch(r"Z_\d+ASSETS", t):
            continue
        cs = _sutunlar(con, t)
        a = next((c for c in cs if re.fullmatch(r"Z_\d+ALBUMS", c)), None)
        v = next((c for c in cs if re.fullmatch(r"Z_\d+ASSETS", c)), None)
        if not a or not v:
            continue
        sira = next((c for c in cs if c.startswith("Z_FOK_")), None)
        for alb, var in con.execute("select %s, %s from %s order by %s" % (a, v, t, sira or "rowid")):
            uyeler.setdefault(alb, []).append(var)
    albumler, paylasilan = [], 0
    for pk, ad, kind, cop, ust in ham.values():
        if cop:
            continue
        if kind == PAYLASILAN:
            paylasilan += 1
            continue
        if kind != ALBUM:
            continue
        parcalar, u, gorulen = [ad or "Adsız albüm"], ust, set()
        while u in ham and u not in gorulen and ham[u][2] == KLASOR and ham[u][1]:
            gorulen.add(u)
            parcalar.insert(0, ham[u][1])
            u = ham[u][4]
        ids = []
        for v in uyeler.get(pk, []):
            if v in varliklar and v not in ids:
                ids.append(v)
        albumler.append(dict(id=pk, ad=ad or "Adsız albüm", yol=[guvenli_ad(p) for p in parcalar], varliklar=ids))
    con.close()
    albumler.sort(key=lambda a: [p.lower() for p in a["yol"]])
    return varliklar, albumler, gizli, paylasilan


def _dcim_tara(kok):
    """Veritabanı okunamazsa: DCIM'deki bütün fotoğraf ve videolar (albümsüz)."""
    varliklar, pk = {}, 0
    dcim = os.path.join(kok, "DCIM")
    for d in sorted(os.listdir(dcim)):
        p = os.path.join(dcim, d)
        if not os.path.isdir(p):
            continue
        adlar = sorted(os.listdir(p))
        kokler = {os.path.splitext(a)[0].upper() for a in adlar if os.path.splitext(a)[1].lower() in FOTO_UZ}
        for a in adlar:
            uz = os.path.splitext(a)[1].lower()
            if uz not in FOTO_UZ | VIDEO_UZ or a.startswith("."):
                continue
            if uz == ".mov" and os.path.splitext(a)[0].upper() in kokler:
                continue  # canlı fotoğrafın videosu: fotoğrafla birlikte
            pk += 1
            try:
                t = os.stat(os.path.join(p, a)).st_mtime
            except OSError:
                t = None
            varliklar[pk] = Varlik(pk, "DCIM/" + d, a, t, video=uz in VIDEO_UZ,
                                   canli=uz in FOTO_UZ and os.path.splitext(a)[0].upper() in kokler)
    return varliklar


def kutuphane(kaynak, durdu=lambda: False):
    with tempfile.TemporaryDirectory(prefix="iphone-foto-") as tmp:
        try:
            sonuc = _photos_oku(kaynak.kok, tmp)
            neden = "" if sonuc else "Fotoğraflar veritabanı bulunamadı"
        except (sqlite3.Error, OSError) as e:
            sonuc, neden = None, "Fotoğraflar veritabanı okunamadı: %s" % e
    if sonuc:
        varliklar, albumler, gizli, paylasilan = sonuc
    else:
        varliklar, albumler, gizli, paylasilan = _dcim_tara(kaynak.kok), [], 0, 0
    # boyut + telefonda var mı (iCloud'da "iPhone Saklama Alanını Optimize Et" açıksa asıl dosya telefonda yok)
    t0 = time.time()
    for i, v in enumerate(varliklar.values()):
        if durdu():
            raise Durdur()
        try:
            v.boyut = os.stat(os.path.join(kaynak.kok, v.yol)).st_size
        except OSError as e:
            if e.errno in KOPMA_HATALARI and e.errno != errno.EIO:
                raise Koptu(str(e))
            v.boyut = None
        if time.time() - t0 > 0.3:
            t0 = time.time()
            ev("okunuyor", n=i + 1, toplam=len(varliklar))
    return dict(varliklar=varliklar, albumler=albumler, gizli=gizli, paylasilan=paylasilan,
                albumlu=bool(sonuc), neden=neden)


def _ozet(ids, varliklar):
    vs = [varliklar[i] for i in ids]
    return dict(sayi=len(vs), eksik=sum(v.boyut is None for v in vs), boyut=sum(v.boyut or 0 for v in vs),
                video=sum(v.video for v in vs))


def albumsuz_ids(kut):
    icinde = {i for a in kut["albumler"] for i in a["varliklar"]}
    return [pk for pk in sorted(kut["varliklar"]) if pk not in icinde]


def kutuphane_ozeti(kut):
    """Pencere için: albümler ve sayıları; seçimin gerçek boyutunu (bir fotoğraf birden çok albümde olabilir)
    hesaplayabilsin diye kimlikler ve boyutlar da."""
    vs = kut["varliklar"]
    bos = albumsuz_ids(kut)
    return dict(albumler=[dict(id=a["id"], ad=a["ad"], yol="/".join(a["yol"]), ids=a["varliklar"],
                               **_ozet(a["varliklar"], vs)) for a in kut["albumler"]],
                albumsuz=dict(ids=bos, **_ozet(bos, vs)), tumu=_ozet(sorted(vs), vs),
                boyutlar={str(pk): v.boyut for pk, v in vs.items()}, gizli=kut["gizli"],
                paylasilan=kut["paylasilan"], albumlu=kut["albumlu"], neden=kut["neden"])


# ───────────────────────────── aktarım ─────────────────────────────

YASAK = re.compile(r'[\x00-\x1f/\\:*?"<>|]')


def guvenli_ad(s):
    """Her dosya sisteminde (exFAT / FAT32 / NTFS dahil) geçerli klasör adı."""
    s = YASAK.sub("_", s or "").strip().rstrip(".")
    if s in ("", ".", ".."):
        s = "_"
    return s[:120]


def _ay(t):
    return time.strftime("%Y-%m", time.localtime(t)) if t else "Tarihsiz"


class Plan:
    """Hedef dosyalar: [(kaynak yolu, hedef yolu, jpg'ye çevir, tarih)] — sırası ve adları her seferinde aynı
    (yarıda kalınca kaldığı yerden sürsün)."""

    def __init__(self, kut, kaynak, hedef, album_ids, albumsuz, tumu, duzenlenmis, canli, jpg):
        self.ogeler, self._adlar, self.kok = [], {}, kaynak.kok
        self.hedef, self.duzenlenmis, self.canli, self.jpg = hedef, duzenlenmis, canli, jpg
        self.eksik, self._eksik_pk = [], set()  # telefonda dosyası olmayanlar (iCloud'da)
        vs = kut["varliklar"]
        secili = set(album_ids)
        for a in kut["albumler"]:
            if a["id"] in secili:
                d = os.path.join(hedef, KLASOR_ALBUMLER, *a["yol"])
                for pk in a["varliklar"]:
                    self._ekle(vs[pk], d)
        if albumsuz:
            for pk in albumsuz_ids(kut):
                self._ekle(vs[pk], os.path.join(hedef, KLASOR_ALBUMSUZ, _ay(vs[pk].tarih)))
        if tumu:
            for pk in sorted(vs, key=lambda p: (vs[p].tarih or 0, p)):
                self._ekle(vs[pk], os.path.join(hedef, KLASOR_TUMU, _ay(vs[pk].tarih)))

    def _ad(self, d, ad):
        """Klasörde ad çakışırsa 'ad (2).uz' (büyük / küçük harf ayrımı olmayan dosya sistemleri için)."""
        kullanilan = self._adlar.setdefault(d, set())
        k, uz = os.path.splitext(ad)
        aday, n = ad, 1
        while aday.lower() in kullanilan:
            n += 1
            aday = "%s (%d)%s" % (k, n, uz)
        kullanilan.add(aday.lower())
        return aday

    def _hedef_ad(self, ad):
        k, uz = os.path.splitext(ad)
        return (k + ".jpg", True) if self.jpg and uz.lower() in (".heic", ".heif") else (ad, False)

    def _ekle(self, v, d):
        if v.boyut is None:
            if v.pk not in self._eksik_pk:
                self._eksik_pk.add(v.pk)
                self.eksik.append(v)
            return
        ad, cevir = self._hedef_ad(v.ad)
        ad = self._ad(d, ad)
        self.ogeler.append((v.yol, os.path.join(d, ad), cevir, v.tarih, v.boyut))
        k = os.path.splitext(ad)[0]
        if self.canli and not v.video:
            mov = os.path.splitext(v.yol)[0] + ".MOV"
            b = self._boyut(mov)
            if b is not None:
                self.ogeler.append((mov, os.path.join(d, self._ad(d, k + ".mov")), False, v.tarih, b))
        if self.duzenlenmis:
            adj = os.path.join("PhotoData", "Mutations", v.dizin, os.path.splitext(v.ad)[0], "Adjustments")
            try:
                adlar = os.listdir(os.path.join(self.kok, adj))
            except OSError:
                adlar = []
            for a in sorted(adlar):
                if a.startswith("FullSizeRender."):
                    src = adj + "/" + a
                    hedef_ad, cevir = self._hedef_ad(k + " (düzenlenmiş)" + os.path.splitext(a)[1].lower())
                    b = self._boyut(src)
                    if b is not None:
                        self.ogeler.append((src, os.path.join(d, self._ad(d, hedef_ad)), cevir, v.tarih, b))

    def _boyut(self, rel):
        try:
            return os.stat(os.path.join(self.kok, rel)).st_size
        except OSError:
            return None


class Aktarici:
    def __init__(self, kaynak, plan):
        self.kaynak, self.plan = kaynak, plan
        self.durdu, self.part = False, None
        self.ilk = {}  # kaynak yolu → ilk yazılan hedef (sonrakiler bağlantı / yerel kopya)
        self.say = dict(kopyalanan=0, baglanan=0, vardi=0, hata=0, kopma=0)
        self.hatalar = []
        self.okunan = 0  # kaç dosya telefondan okunmaya başlandı (sahte kopma için)
        # önceki aktarımlarda alınanlar (ör. önce albümler, sonra "Tüm fotoğraflar"): yeniden okunmasın,
        # yer kaplamasın. Anahtar: telefondaki yol + boyut + çevrildi mi; değer: hedefe göre yol.
        self.dizin_yolu = os.path.join(plan.hedef, DIZIN)
        try:
            with open(self.dizin_yolu, encoding="utf-8") as f:
                self.dizin = json.load(f)
        except (OSError, ValueError):
            self.dizin = {}
        self._yazilmadi = 0

    def toplam_bayt(self):
        gorulen, t = set(), 0
        for src, _, _, _, b in self.plan.ogeler:
            if src not in gorulen:
                gorulen.add(src)
                t += b
        return t

    def gereken_alan(self):
        gorulen, t = set(), 0
        for src, dst, _, _, b in self.plan.ogeler:
            if src in gorulen:
                continue
            gorulen.add(src)
            if not os.path.exists(dst):
                t += b
        return t

    def calistir(self):
        os.makedirs(self.plan.hedef, exist_ok=True)
        gerek = self.gereken_alan()
        bos = shutil.disk_usage(self.plan.hedef).free
        if gerek + 200 * 2 ** 20 > bos:
            raise RuntimeError("Hedefte yer yok: %s gerekiyor, %s boş." % (insan(gerek), insan(bos)))
        toplam, bitti, t0 = self.toplam_bayt(), 0, 0
        n = len(self.plan.ogeler)
        gorulen = set()
        for i, (src, dst, cevir, tarih, boyut) in enumerate(self.plan.ogeler):
            if self.durdu:
                raise Durdur()
            ilk_kez = src not in gorulen
            gorulen.add(src)
            self._tek(src, dst, cevir, tarih, boyut)
            if ilk_kez:
                bitti += boyut
            if time.time() - t0 > 0.25 or i == n - 1:
                t0 = time.time()
                ev("ilerleme", n=i + 1, toplam=n, bayt=bitti, toplam_bayt=toplam, dosya=os.path.basename(dst),
                   **self.say)

    def _tek(self, src, dst, cevir, tarih, boyut):
        if os.path.exists(dst) and (cevir or os.path.getsize(dst) == boyut):
            self.say["vardi"] += 1
            self.ilk.setdefault((src, cevir), dst)
            k = self._anahtar(src, boyut, cevir)
            if k not in self.dizin:
                self.dizin[k] = os.path.relpath(dst, self.plan.hedef)
                self._yazilmadi += 1
            return
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        onceki = self.ilk.get((src, cevir))
        if not onceki:
            eski = self.dizin.get(self._anahtar(src, boyut, cevir))
            eski = eski and os.path.join(self.plan.hedef, eski)
            if eski and os.path.exists(eski) and (cevir or os.path.getsize(eski) == boyut):
                onceki = eski
        if onceki and os.path.exists(onceki):
            try:
                os.link(onceki, dst)  # aynı fotoğraf birden çok albümde: yer kaplamasın
            except OSError:
                shutil.copy2(onceki, dst)  # exFAT / FAT32 bağlantı desteklemez
            self.say["baglanan"] += 1
            return
        deneme = 0
        while True:
            try:
                self._kopyala(src, dst, cevir, tarih)
                break
            except Koptu as e:
                self.say["kopma"] += 1
                deneme += 1
                if deneme > 20:
                    raise RuntimeError("Telefonla bağlantı defalarca koptu: %s" % e)
                self._yeniden_bagla(str(e))
            except OSError as e:  # tek dosya okunamadı (bağlantı yerinde)
                deneme += 1
                if deneme < 3 and self.kaynak.var_mi():
                    continue
                self.say["hata"] += 1
                self.hatalar.append("%s: %s" % (src, e.strerror or e))
                return
        self.say["kopyalanan"] += 1
        self.ilk[(src, cevir)] = dst
        self.dizin[self._anahtar(src, boyut, cevir)] = os.path.relpath(dst, self.plan.hedef)
        self._yazilmadi += 1
        if self._yazilmadi >= 50:
            self.dizin_yaz()

    @staticmethod
    def _anahtar(src, boyut, cevir):
        return "%s|%d|%s" % (src, boyut, "jpg" if cevir else "")

    def dizin_yaz(self):
        if not self._yazilmadi:
            return
        try:
            tmp = self.dizin_yolu + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.dizin, f, ensure_ascii=False)
            os.replace(tmp, self.dizin_yolu)
            self._yazilmadi = 0
        except OSError:
            pass

    def _kopyala(self, src, dst, cevir, tarih):
        d, ad = os.path.split(dst)
        self.part = os.path.join(d, "." + ad + (".heic" if cevir else "") + ".part")
        self.okunan += 1
        try:
            try:
                self.kaynak.kopma_kontrol(self.okunan)
                with open(os.path.join(self.kaynak.kok, src), "rb") as f, open(self.part, "wb") as g:
                    while True:
                        if self.durdu:
                            raise Durdur()
                        b = f.read(1 << 20)
                        if not b:
                            break
                        g.write(b)
            except OSError as e:
                if e.errno in KOPMA_HATALARI or not self.kaynak.var_mi():
                    if e.errno == errno.EIO and self.kaynak.var_mi() and self._bagli_mi():
                        raise  # cihaz yerinde, yalnız bu dosya okunamadı
                    raise Koptu("%s (%s)" % (e.strerror or e, os.path.basename(src)))
                raise
            if cevir:
                # heif-convert biçimi uzantıdan anlar: geçici ad .jpg ile bitmeli. Birden çok görüntülü
                # HEIC'te ada -1, -2 ekler; yalnız birincisi alınır, ötekiler silinir.
                kok = os.path.join(d, "." + ad + ".part")
                rc, out = _run(["heif-convert", "-q", "92", self.part, kok + ".jpg"], timeout=120)
                os.unlink(self.part)
                cikti = sorted(x for x in os.listdir(d) if x.startswith(os.path.basename(kok)) and x.endswith(".jpg"))
                self.part = os.path.join(d, cikti[0]) if cikti else None
                for x in cikti[1:]:
                    os.unlink(os.path.join(d, x))
                if rc != 0 or not self.part:
                    raise OSError(errno.EINVAL, "JPG'ye çevrilemedi: %s" % out[-200:])
            if tarih:
                os.utime(self.part, (tarih, tarih))
            os.replace(self.part, dst)
            self.part = None
        finally:
            if self.part and os.path.exists(self.part):
                os.unlink(self.part)
            self.part = None

    def _bagli_mi(self):
        try:
            os.listdir(os.path.join(self.kaynak.kok, "DCIM"))
            return True
        except OSError:
            return False

    def _yeniden_bagla(self, neden):
        ev("bekliyor", neden=neden)
        self.kaynak.ayir()
        while True:
            if self.durdu:
                raise Durdur()
            if self.kaynak.var_mi():
                try:
                    self.kaynak.bagla()
                    ev("baglandi")
                    return
                except RuntimeError as e:
                    ev("bekliyor", neden=str(e))
            time.sleep(2)


def insan(n):
    for b in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return "%.0f %s" % (n, b) if b == "B" else "%.1f %s" % (n, b)
        n /= 1024
    return "%.1f TB" % n


# ───────────────────────────── giriş ─────────────────────────────


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("komut", choices=["cihazlar", "eslestir", "kutuphane", "aktar"])
    ap.add_argument("--udid")
    ap.add_argument("--kaynak")
    ap.add_argument("--hedef")
    ap.add_argument("--album", type=int, nargs="*", default=[])
    for k in ("albumsuz", "tumu", "duzenlenmis", "canli", "jpg"):
        ap.add_argument("--" + k, action="store_true")
    a = ap.parse_args()

    if a.komut == "cihazlar":
        ev("cihazlar", liste=cihazlar())
        return 0
    if a.komut == "eslestir":
        rc, out = _run(["idevicepair", "-u", a.udid, "pair"], timeout=60)
        ev("eslestir", ok=rc == 0 and "SUCCESS" in out, mesaj="Eşleştirildi." if rc == 0 else turkce_hata(out))
        return 0

    kaynak = Klasor(a.kaynak) if a.kaynak else Iphone(a.udid)
    akt = None

    def dur(*_):
        if akt:
            akt.durdu = True
        else:
            kaynak.ayir()
            os._exit(1)
    signal.signal(signal.SIGTERM, dur)
    signal.signal(signal.SIGINT, dur)
    try:
        kaynak.bagla()
        ev("bagli", kok=kaynak.kok)
        while True:
            try:
                kut = kutuphane(kaynak)
                break
            except Koptu as e:
                ev("bekliyor", neden=str(e))
                kaynak.ayir()
                while not (kaynak.var_mi() and _dene(kaynak.bagla)):
                    time.sleep(2)
                ev("baglandi")
        if a.komut == "kutuphane":
            ev("kutuphane", **kutuphane_ozeti(kut))
            return 0
        plan = Plan(kut, kaynak, os.path.abspath(a.hedef), a.album, a.albumsuz, a.tumu, a.duzenlenmis,
                    a.canli, a.jpg)
        akt = Aktarici(kaynak, plan)
        ev("plan", dosya=len(plan.ogeler), bayt=akt.toplam_bayt(), gereken=akt.gereken_alan(),
           eksik=len(plan.eksik), eksik_ornek=[v.ad for v in plan.eksik[:20]])
        try:
            akt.calistir()
        finally:
            akt.dizin_yaz()
        ev("bitti", hedef=plan.hedef, eksik=len(plan.eksik), hatalar=akt.hatalar[:50], **akt.say)
        return 0
    except Durdur:
        ev("durdu", **(akt.say if akt else {}))
        return 1
    except (RuntimeError, OSError) as e:
        ev("hata", mesaj=str(e))
        return 1
    finally:
        kaynak.ayir()


def _dene(fn):
    try:
        fn()
        return True
    except RuntimeError:
        return False


if __name__ == "__main__":
    sys.exit(main())
