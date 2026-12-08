#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Siteden kopyaladığın maç sonuçlarını CSV'ye çevirir.

Kullanım:
    python sonuc_cevir.py sonuclar.txt E0
    python sonuc_cevir.py sonuclar.txt T1 --out csv

Lig kodları: E0 (Premier League), SP1 (La Liga), I1 (Serie A), T1 (Süper Lig)
Ayrıca ENG, ESP, ITA, TUR de kabul edilir.

Girdi (not defterine yapıştırdığın satırlar, her satır bir maç):
    21.11.2026 15:00 Arsenal 2-1 Chelsea
    21/11/2026 Galatasaray 3 - 0 Samsunspor
    2026-11-21 Real Madrid 1-1 Celta
Şut sayıları isteğe bağlıdır, skorun sonuna eklenir (ev-deplasman sırasıyla):
    21.11.2026 Arsenal 2-1 Chelsea | şut 14-9 | isabetli 5-3
Tarih satırda olmalı. Satırdaki (HT 1-0) gibi parantezli kısımlar yok sayılır.

Çıktı: csv/manuel_<LIG>.csv (football-data kolonlarıyla). Aynı dosya tekrar çalıştırılırsa
yeni maçlar eklenir, eski kayıtlar korunur.
"""
import re
import sys
import argparse
from pathlib import Path

import pandas as pd

LEAGUE_CODES = {"E0": "E0", "ENG": "E0", "SP1": "SP1", "ESP": "SP1",
                "I1": "I1", "ITA": "I1", "T1": "T1", "TUR": "T1"}

SHOT_RE = re.compile(r"\|?\s*(şut|sut|isabetli)\s*(\d{1,2})\s*[-–:]\s*(\d{1,2})", re.IGNORECASE)

LINE_RE = re.compile(
    r"^\s*(?P<date>\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{4}-\d{2}-\d{2})"
    r"(?:\s+(?P<time>\d{1,2}:\d{2}))?"
    r"\s+(?P<home>.+?)\s+(?P<hg>\d{1,2})\s*[-–:]\s*(?P<ag>\d{1,2})\s+(?P<away>.+?)\s*$"
)


def read_text(path):
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp1254", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SystemExit("Dosya okunamadı.")


def parse_date(text):
    text = text.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        return pd.to_datetime(text, format="%Y-%m-%d")
    parts = re.split(r"[./]", text)
    d, m, y = parts
    if len(y) == 2:
        y = "20" + y
    return pd.Timestamp(year=int(y), month=int(m), day=int(d))


def clean_name(name):
    name = re.sub(r"\(.*?\)", " ", name)          # (HT 1-0) gibi kısımlar
    name = re.sub(r"\b(FT|MS|AET|PEN)\b", " ", name)
    return re.sub(r"\s+", " ", name).strip(" -–|\t")


def extract_shots(line):
    """'| şut 14-9 | isabetli 5-3' kısmını ayırır. Döner: (kalan satır, sut_dict)."""
    shots = {"HS": None, "AS": None, "HST": None, "AST": None}
    for kind, a, b in SHOT_RE.findall(line):
        k = kind.lower().replace("ş", "s")
        if k == "sut":
            shots["HS"], shots["AS"] = int(a), int(b)
        else:
            shots["HST"], shots["AST"] = int(a), int(b)
    return SHOT_RE.sub(" ", line), shots


def parse_lines(text):
    rows, skipped = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        line, shots = extract_shots(line)
        clean = re.sub(r"\(.*?\)", " ", line)
        clean = re.sub(r"\s*\|\s*", " ", clean).strip()
        m = LINE_RE.match(clean)
        if not m:
            skipped.append(line)
            continue
        home, away = clean_name(m["home"]), clean_name(m["away"])
        if not home or not away:
            skipped.append(line)
            continue
        hg, ag = int(m["hg"]), int(m["ag"])
        d = parse_date(m["date"])
        rows.append({
            "Date": d.strftime("%d/%m/%Y"),
            "Time": m["time"] or "",
            "HomeTeam": home,
            "AwayTeam": away,
            "FTHG": hg,
            "FTAG": ag,
            "FTR": "H" if hg > ag else ("D" if hg == ag else "A"),
            **shots,
        })
    return rows, skipped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("league")
    ap.add_argument("--out", default="csv")
    args = ap.parse_args()

    code = LEAGUE_CODES.get(args.league.upper())
    if code is None:
        raise SystemExit(f"Bilinmeyen lig kodu: {args.league}. E0, SP1, I1 veya T1 kullan.")

    rows, skipped = parse_lines(read_text(args.input))
    if not rows:
        raise SystemExit("Hiç maç satırı bulunamadı. Satır biçimini kontrol et (tarih, takım, skor, takım).")

    new = pd.DataFrame(rows)
    new.insert(0, "Div", code)
    new = new.astype(object).where(new.notna(), None)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"manuel_{code}.csv"
    if out.exists():
        old = pd.read_csv(out, encoding="utf-8-sig", dtype=object)
        merged = pd.concat([old, new], ignore_index=True)
        merged = merged.drop_duplicates(["Date", "HomeTeam", "AwayTeam"], keep="last")
    else:
        merged = new
    merged.to_csv(out, index=False, encoding="utf-8-sig")

    print(f"{len(rows)} maç okundu, {out} dosyasına yazıldı (toplam {len(merged)} satır).")
    if skipped:
        print(f"\n{len(skipped)} satır okunamadı (biçimi kontrol et):")
        for s in skipped[:20]:
            print("  ", s)


if __name__ == "__main__":
    main()
