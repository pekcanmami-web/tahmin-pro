#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fikstür teşhisi: önümüzdeki 7 gün için Süper Lig ve Şampiyonlar Ligi maçlarını
goal-api'den ham haliyle çeker ve teshis_cikti.txt dosyasına yazar.

Kullanım: python fikstur_teshis.py   (tahmin_pro.py ile aynı klasörde çalıştır)
"""
import os, json
from datetime import date, timedelta
import requests
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))
KEY = os.environ.get("FOOTBALL_API_KEY", "").strip()
BASE = "https://api.goal-api.com/v1"
OUT = os.path.join(ROOT, "teshis_cikti.txt")
LINES = []


def say(*a):
    s = " ".join(str(x) for x in a)
    print(s)
    LINES.append(s)


def get(path, params=None):
    headers = {"Authorization": f"Bearer {KEY}", "X-AUTH-APIKEY": KEY}
    r = requests.get(BASE + path, headers=headers, params=params or {}, timeout=30)
    return r.status_code, r.text


def leagues():
    """Tüm ligleri sayfalı çeker (sayfa başına en fazla 100)."""
    out, seen = [], set()
    for page in range(1, 40):
        code, text = get("/leagues", {"limit": 100, "page": page})
        if code != 200:
            say(f"GET /leagues sayfa {page} -> HTTP {code}: {text[:300]}")
            break
        try:
            data = json.loads(text)
        except ValueError:
            say("  JSON değil:", text[:300])
            break
        if isinstance(data, dict):
            data = data.get("data", data.get("items", []))
        new = [x for x in data if isinstance(x, dict) and str(x.get("id")) not in seen]
        if not new:
            break
        for x in new:
            seen.add(str(x.get("id")))
            out.append(x)
        if len(data) < 100:
            break
    say(f"GET /leagues: {len(out)} lig alındı")
    return out


def main():
    say("=== FİKSTÜR TEŞHİSİ ===")
    say("FOOTBALL_API_KEY dolu mu:", "evet" if KEY else "HAYIR (.env dosyasını kontrol et)")
    if not KEY:
        return
    today = date.today()
    end = today + timedelta(days=7)
    say(f"Pencere: {today} - {end}")

    lgs = leagues()
    say(f"Lig sayısı: {len(lgs)}")
    wanted = {"TUR": "super lig", "UCL": "champions league"}
    ids = {}
    for code, kw in wanted.items():
        hits = []
        for lg in lgs:
            name = str(lg.get("name", "")).replace("ü", "u").replace("Ü", "u").lower()
            if kw in name:
                hits.append((len(name), lg.get("name"), str(lg.get("id"))))
        hits.sort()
        say(f"{code} ('{kw}') eşleşmeleri: {[h[1] for h in hits]}")
        if hits:
            ids[code] = hits[0][2]
            say(f"  seçilen: {hits[0][1]} id={hits[0][2]}")

    for code, lid in ids.items():
        say(f"\n--- {code} ---")
        code1, text1 = get(f"/leagues/{lid}/fixtures",
                           {"from": today.isoformat(), "to": end.isoformat(), "limit": 100})
        if code1 != 200:
            say(f"  HATA gövdesi: {text1[:300]}")
        say(f"GET /leagues/{lid}/fixtures (from/to) -> HTTP {code1}, {len(text1)} karakter")
        say("  ham başlangıç:", text1[:700].replace("\n", " "))
        try:
            items = json.loads(text1)
            if isinstance(items, dict):
                items = items.get("data", items.get("items", []))
            say(f"  kayıt sayısı: {len(items)}")
            if items and isinstance(items[0], dict):
                say("  ilk kaydın alanları:", sorted(items[0].keys()))
                say("  ilk kayıt:", json.dumps(items[0], ensure_ascii=False)[:700])
        except Exception as e:
            say("  okunamadı:", e)

        # Tarih bazlı deneme (dokümanda geçen /fixtures/date/{tarih} yolu)
        total = 0
        for i in range(8):
            d = (today + timedelta(days=i)).isoformat()
            c, t = get(f"/fixtures/date/{d}", {"leagueId": lid, "limit": 100})
            n = "?"
            try:
                j = json.loads(t)
                if isinstance(j, dict):
                    j = j.get("data", j.get("items", []))
                n = len(j)
                total += n
            except Exception:
                pass
            say(f"  /fixtures/date/{d} -> HTTP {c}, kayıt: {n}")
        say(f"  tarih bazlı toplam: {total}")

    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(LINES))
    say(f"\nÇıktı kaydedildi: {OUT}  (bu dosyayı paylaş)")


if __name__ == "__main__":
    main()
