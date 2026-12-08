#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tahmin Pro - Premier League, La Liga, Serie A ve Süper Lig

Veri    : DATA_DIR klasöründeki football-data dosyaları (.xlsx ve .csv)
Model   : Poisson tabanlı takım gücü. Gol ve şut (xG vekili) birlikte kullanılır.
          Dinlenme günü farkı küçük bir etki olarak eklenir.
Fikstür : API-Football (FOOTBALL_API_KEY varsa) veya DATA_DIR/fixtures.csv
Yorum   : NVIDIA NIM veya Groq (OpenAI uyumlu API)
Kayıt   : tahmin_gecmis.db (SQLite). Tahminler tarihe göre saklanır ve sonuçlarla karşılaştırılır.
"""

import os
import re
import math
import glob
import queue
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import tkinter as tk
from tkinter import ttk, messagebox
from dotenv import load_dotenv
from openai import OpenAI

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def _env(name, default=""):
    return os.getenv(name, default).strip().strip('"').strip("'").strip()


# ---------------------------------------------------------------------------
# Ayarlar
# ---------------------------------------------------------------------------
DATA_DIR = (ROOT / (_env("DATA_DIR") or "csv")).resolve()
DB_PATH = ROOT / "tahmin_gecmis.db"
HISTORY_DIR = ROOT / "gecmis_tahminler"   # her kayıt burada tarihli bir txt olur
FOOTBALL_API_KEY = _env("FOOTBALL_API_KEY")
SEASON = int(_env("SEASON") or 2026)
NVIDIA_API_KEY = _env("NVIDIA_API_KEY")
GROQ_API_KEY = _env("GROQ_API_KEY")
NVIDIA_MODEL = _env("NVIDIA_MODEL")
GROQ_MODEL = _env("GROQ_MODEL") or "openai/gpt-oss-120b"
# Web araması yapabilen Groq modelleri (Groq dokümanı: browser_search destekli modeller)
# groq/compound: Groq'un kendi web arama sistemi (araç çağrısını içeride yönetir)
SEARCH_MODELS = ("groq/compound", "openai/gpt-oss-120b", "openai/gpt-oss-20b")
SEARCH_MODEL = _env("SEARCH_MODEL") or "groq/compound"

WINDOW_DAYS = 7          # önümüzdeki kaç gün
MAX_GOALS = 8            # Poisson matrisi sınırı
PRIOR = 5.0              # küçük örneklemi 1.0'a çeken yumuşatma
HALF_LIFE_DAYS = 540     # eski maçların ağırlığı ~1.5 yılda yarıya iner
ALPHA_SHOTS = 0.5        # 0 = sadece gol, 1 = sadece şut tabanlı xG vekili
REST_BETA = 0.0          # dinlenme etkisi. Backtest'te (iki dönemde de) 0 en iyi sonucu verdi, bu yüzden kapalı.
REST_CAP = 14            # dinlenme günü üst sınırı
TZ_TR = "Europe/Istanbul"
TZ_UK = "Europe/London"
CUTOFF_OLD = pd.Timestamp("2014-07-01")   # bundan önceki goll-only dosyalar kullanılır
# 2020-21 Süper Lig dosyası 21 takım / 420 maç içeriyor, sezon 380 maç olmalı.
# Doğrulanmadan kullanılmaz: bu aralıktaki T1 maçları dışarıda bırakılır.
# 2019-20 sezonunun Temmuz 2020 maçları (COVID ertelemesi) bu aralığın dışında kalır.
EXCLUDED_WINDOWS = [("TUR", pd.Timestamp("2020-08-01"), pd.Timestamp("2021-06-30"))]

LEAGUES = {
    "ENG": {"name": "Premier League", "api_id": 39},
    "ESP": {"name": "La Liga", "api_id": 140},
    "ITA": {"name": "Serie A", "api_id": 135},
    "TUR": {"name": "Süper Lig", "api_id": 203},
    "UCL": {"name": "Şampiyonlar Ligi", "api_id": 2},
    "UEL": {"name": "Avrupa Ligi", "api_id": 3},
}
FD_TO_LEAGUE = {"E0": "ENG", "SP1": "ESP", "I1": "ITA", "T1": "TUR"}
# Avrupa kupaları football-data'da yok; API-Football'dan gelir. Dosyadaki Div kodu CL / EL.
API_COMPS = {"UCL": "CL", "UEL": "EL"}
ALL_DIV_TO_LEAGUE = {**FD_TO_LEAGUE, "CL": "UCL", "EL": "UEL"}
API_BASE = "https://api.goal-api.com/v1"   # goal-api.com (FOOTBALL_API_KEY)
LEAGUE_SEARCH = {"ENG": "premier league", "ESP": "la liga", "ITA": "serie a",
                 "TUR": "super lig", "UCL": "uefa champions league", "UEL": "uefa europa league"}
GOAL_IDS_FILE = DATA_DIR / "lig_idleri_v2.json"   # goal-api lig kimlikleri (metin)
_GOAL_IDS = {}
FINISHED_STATUS = {"FT", "AET", "PEN"}
HISTORY_SEASONS = 3      # Avrupa kupaları için kaç geçmiş sezon indirilsin

PROVIDERS = {
    "NVIDIA": {"base_url": "https://integrate.api.nvidia.com/v1", "key": NVIDIA_API_KEY,
               "model": NVIDIA_MODEL, "suggestions": []},
    "Groq": {"base_url": "https://api.groq.com/openai/v1", "key": GROQ_API_KEY,
             "model": GROQ_MODEL, "suggestions": ["openai/gpt-oss-120b"]},
}

# ---------------------------------------------------------------------------
# Takım adı normalizasyonu
# ---------------------------------------------------------------------------
TR_MAP = str.maketrans({
    "ş": "s", "Ş": "s", "ı": "i", "İ": "i", "ğ": "g", "Ğ": "g",
    "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c",
})
ALIASES = {
    "manchester united": "man united", "man utd": "man united",
    "manchester city": "man city",
    "nottingham forest": "nott'm forest", "nottm forest": "nott'm forest",
    "wolverhampton wanderers": "wolves", "wolverhampton": "wolves",
    "tottenham hotspur": "tottenham", "spurs": "tottenham",
    "newcastle united": "newcastle", "west ham united": "west ham",
    "leeds united": "leeds", "leicester city": "leicester", "ipswich town": "ipswich",
    "brighton and hove albion": "brighton", "brighton hove albion": "brighton",
    "atletico madrid": "ath madrid", "atletico de madrid": "ath madrid",
    "athletic club": "ath bilbao", "athletic bilbao": "ath bilbao",
    "real sociedad": "sociedad", "real betis": "betis",
    "internazionale": "inter", "inter milan": "inter", "ac milan": "milan",
    "hellas verona": "verona",
    "adana demirspor": "ad demirspor",
    "istanbul basaksehir": "buyuksehyr", "basaksehir": "buyuksehyr",
    "goztep": "goztepe",
    "caykur rizespor": "rizespor",
    "fatih karagumruk": "karagumruk",
    "bb bodrumspor": "bodrum",
    "erzurum bb": "erzurum bb",
    "coventry city": "coventry", "hull city": "hull",
    "celta vigo": "celta", "deportivo alaves": "alaves",
    "deportivo de a coruna": "la coruna", "espanyol": "espanol",
    "racing santander": "santander", "rayo vallecano": "vallecano",
    "parma calcio 1913": "parma", "ssc napoli": "napoli",
    "amed sportif faaliyetler": "amedspor",
    "corendon alanyaspor": "alanyaspor",
    "tumosan konyaspor": "konyaspor",
    "corum": "yeni corumspor", "corumspor": "yeni corumspor",
    "us sassuolo calcio": "sassuolo", "genoa cfc": "genoa",
}


def norm_team(name):
    s = str(name).translate(TR_MAP).lower().strip()
    s = s.replace("&", " and ")
    s = re.sub(r"\b(fc|afc|cf|fk|sk)\b", " ", s)
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return ALIASES.get(s, s)


# ---------------------------------------------------------------------------
# Veri okuma
# ---------------------------------------------------------------------------
def parse_dt(series):
    """ISO, GG/AA/YYYY, GG/AA/YY ve 'Sat Aug 14 1993' biçimlerini tanır."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series)
    s = series.astype(str).str.strip()
    out = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%a %b %d %Y"):
        miss = out.isna()
        if not miss.any():
            break
        out[miss] = pd.to_datetime(s[miss], format=fmt, errors="coerce")
    return out


def _first_col(df, names):
    for n in names:
        if n in df.columns:
            return pd.to_numeric(df[n], errors="coerce")
    return pd.Series(np.nan, index=df.index)


def _build_frame(league, dt, home, away, hg, ag, hs, as_, hst, ast, oh, od, oa):
    """Ortak biçim. Şut yoksa xG vekili gole eşit olur."""
    f = pd.DataFrame({
        "league": league,
        "date": dt,
        "home": home.map(norm_team),
        "away": away.map(norm_team),
        "hg": hg, "ag": ag,
        "hs": hs, "as": as_, "hst": hst, "ast": ast,
        "oH": oh, "oD": od, "oA": oa,
    })
    f = f.dropna(subset=["date", "hg", "ag", "home", "away"])
    has_shots_h = f["hs"].notna() & f["hst"].notna()
    has_shots_a = f["as"].notna() & f["ast"].notna()
    f["hx"] = np.where(has_shots_h,
                       0.30 * f["hst"] + 0.03 * np.clip(f["hs"] - f["hst"], 0, None),
                       f["hg"])
    f["ax"] = np.where(has_shots_a,
                       0.30 * f["ast"] + 0.03 * np.clip(f["as"] - f["ast"], 0, None),
                       f["ag"])
    f["has_shots"] = has_shots_h & has_shots_a
    return f


def _fd_frame(df, league):
    """football-data formatı (E0, SP1, I1, T1 sayfaları ve csv'leri)."""
    return _build_frame(
        league=league,
        dt=parse_dt(df["Date"]),
        home=df["HomeTeam"], away=df["AwayTeam"],
        hg=pd.to_numeric(df["FTHG"], errors="coerce"),
        ag=pd.to_numeric(df["FTAG"], errors="coerce"),
        hs=_first_col(df, ["HS"]), as_=_first_col(df, ["AS"]),
        hst=_first_col(df, ["HST"]), ast=_first_col(df, ["AST"]),
        oh=_first_col(df, ["AvgH", "B365H", "PSH"]),
        od=_first_col(df, ["AvgD", "B365D", "PSD"]),
        oa=_first_col(df, ["AvgA", "B365A", "PSA"]),
    )


def _old_frame(df, league):
    """Eski dosyalar: Date, Team 1, FT, Team 2 (gol verisi, şut yok)."""
    parts = df["FT"].astype(str).str.extract(r"^\s*(\d+)\s*-\s*(\d+)\s*$")
    return _build_frame(
        league=league,
        dt=parse_dt(df["Date"]),
        home=df["Team 1"], away=df["Team 2"],
        hg=pd.to_numeric(parts[0], errors="coerce"),
        ag=pd.to_numeric(parts[1], errors="coerce"),
        hs=pd.Series(np.nan, index=df.index), as_=pd.Series(np.nan, index=df.index),
        hst=pd.Series(np.nan, index=df.index), ast=pd.Series(np.nan, index=df.index),
        oh=pd.Series(np.nan, index=df.index), od=pd.Series(np.nan, index=df.index),
        oa=pd.Series(np.nan, index=df.index),
    )


def _read_any(path):
    if str(path).lower().endswith(".csv"):
        return pd.read_csv(path, encoding="utf-8-sig", low_memory=False)
    return pd.read_excel(path)


def _tag(frame, src):
    frame["src"] = src
    return frame


def load_all_matches(log):
    """Tüm kaynakları okur, birleştirir, tekrarları ve sorunlu sezonları temizler."""
    frames = []

    # 1) football-data Excel dosyaları (all-euro-data-*.xls / .xlsx)
    for path in sorted(glob.glob(str(DATA_DIR / "all-euro-data-*.xls*"))):
        try:
            sheets = pd.read_excel(path, sheet_name=None)
        except Exception as e:
            log.append(f"{Path(path).name} okunamadı ({e}). .xls için 'xlrd' gerekebilir.")
            continue
        for code, league in FD_TO_LEAGUE.items():
            if code in sheets and len(sheets[code]):
                frames.append(_fd_frame(sheets[code], league))

    # 2) Süper Lig csv'leri (T1_1415.csv ... T1_2627.csv)
    for path in sorted(DATA_DIR.glob("T1_*.csv")):
        frames.append(_fd_frame(_read_any(path), "TUR"))

    # 3) İngiltere / İspanya / İtalya 2024-27 (Div kolonlu)
    p = DATA_DIR / "ing_isp_ita_2024-2027.csv"
    if p.exists():
        df = _read_any(p)
        for code, league in FD_TO_LEAGUE.items():
            sub = df[df["Div"].astype(str).str.strip() == code]
            if len(sub):
                frames.append(_fd_frame(sub, league))

    # 3a) İnternetten indirilen güncel sezon dosyaları (guncel_E0.csv ...)
    for path in sorted(DATA_DIR.glob("guncel_*.csv")):
        df = _read_any(path)
        for code, league in FD_TO_LEAGUE.items():
            sub = df[df["Div"].astype(str).str.strip() == code]
            if len(sub):
                frames.append(_fd_frame(sub, league))

    # 3b) Elle eklenen sonuçlar (sonuc_cevir.py ile üretilir, Div kolonlu)
    for path in sorted(DATA_DIR.glob("manuel_*.csv")):
        df = _read_any(path)
        for code, league in FD_TO_LEAGUE.items():
            sub = df[df["Div"].astype(str).str.strip() == code]
            if len(sub):
                frames.append(_tag(_fd_frame(sub, league), "manuel"))

    # 3c) API-Football: Şampiyonlar Ligi ve Avrupa Ligi (api_CL_2023.csv ...)
    for path in sorted(DATA_DIR.glob("api_*.csv")):
        df = _read_any(path)
        for code, league in ALL_DIV_TO_LEAGUE.items():
            sub = df[df["Div"].astype(str).str.strip() == code]
            if len(sub):
                frames.append(_tag(_fd_frame(sub, league), "api"))

    # 3d) Web aramasıyla (Groq) bulunan sonuçlar (web_*.csv). Model eğitimine GİRMEZ
    # (fit_all bunları filtreler); yalnızca bu sonuçlarla tahminlerin sonucunu doldurmak için.
    for path in sorted(DATA_DIR.glob("web_*.csv")):
        df = _read_any(path)
        for code, league in ALL_DIV_TO_LEAGUE.items():
            sub = df[df["Div"].astype(str).str.strip() == code]
            if len(sub):
                frames.append(_tag(_fd_frame(sub, league), "web"))

    # 4) Eski gol-only arşiv (yalnızca CUTOFF_OLD öncesi, çakışma olmasın diye)
    old_files = {
        "ingiltere_1993-2024.csv": "ENG",
        "ispanya_1993-2024.csv": "ESP",
        "italya_1993-2024.csv": "ITA",
        "super_lig_1994-2024.csv": "TUR",
    }
    for fn, league in old_files.items():
        p = DATA_DIR / fn
        if p.exists():
            f = _old_frame(_read_any(p), league)
            frames.append(f[f["date"] < CUTOFF_OLD])

    if not frames:
        raise RuntimeError(f"Veri bulunamadı. Klasörü kontrol et: {DATA_DIR}")

    allm = pd.concat(frames, ignore_index=True)
    allm["src"] = allm["src"].fillna("veri")
    # Aynı maç birden fazla kaynakta varsa şut verisi olanı tut
    allm = allm.sort_values("has_shots", ascending=False, kind="stable")
    allm = allm.drop_duplicates(["league", "date", "home", "away"], keep="first")

    # 3e) API'den gelen iç lig sonuçları (apidom_*.csv). Veride zaten olan maçlar atlanır:
    # aynı lig, aynı gün ve aynı takım varsa (takım adı yazımı farklı olsa bile) eklenmez.
    dom_frames = []
    for path in sorted(DATA_DIR.glob("apidom_*.csv")):
        df = _read_any(path)
        for code, league in FD_TO_LEAGUE.items():
            sub = df[df["Div"].astype(str).str.strip() == code]
            if len(sub):
                dom_frames.append(_tag(_fd_frame(sub, league), "api"))
    if dom_frames:
        dom = pd.concat(dom_frames, ignore_index=True).drop_duplicates(["league", "date", "home", "away"])
        seen = set(zip(allm["league"], allm["date"], allm["home"])) | \
               set(zip(allm["league"], allm["date"], allm["away"]))
        is_new = [not ((l, d, h) in seen or (l, d, a) in seen)
                  for l, d, h, a in zip(dom["league"], dom["date"], dom["home"], dom["away"])]
        new_rows = dom[np.array(is_new, dtype=bool)]
        log.append(f"API'den {len(new_rows)} yeni iç lig maçı eklendi ({len(dom) - len(new_rows)} tanesi zaten veride).")
        allm = pd.concat([allm, new_rows], ignore_index=True)
    allm = allm.sort_values("date").reset_index(drop=True)
    allm["hg"] = allm["hg"].astype(int)
    allm["ag"] = allm["ag"].astype(int)
    allm["season"] = allm["date"].apply(lambda d: d.year if d.month >= 7 else d.year - 1)

    # Şüpheli veri aralıklarını çıkar
    for lg, start, end in EXCLUDED_WINDOWS:
        mask = (allm["league"] == lg) & (allm["date"] >= start) & (allm["date"] <= end)
        if mask.any():
            log.append(f"{LEAGUES[lg]['name']} {start.date()} - {end.date()} arası {int(mask.sum())} maç "
                       f"dışarıda bırakıldı (veri şüpheli).")
            allm = allm[~mask].reset_index(drop=True)

    return allm


def build_rest_index(matches):
    """(lig, takım) -> maç tarihleri (numpy datetime64, sıralı)."""
    idx = {}
    for lg, home, away, d in zip(matches["league"], matches["home"], matches["away"], matches["date"]):
        t = np.datetime64(d)
        idx.setdefault((lg, home), []).append(t)
        idx.setdefault((lg, away), []).append(t)
    return {k: np.array(sorted(v)) for k, v in idx.items()}


def rest_days(rest_index, league, team, when):
    arr = rest_index.get((league, team))
    if arr is None or len(arr) == 0:
        return float(REST_CAP)
    i = np.searchsorted(arr, np.datetime64(when), side="left")
    if i == 0:
        return float(REST_CAP)
    days = (np.datetime64(when) - arr[i - 1]) / np.timedelta64(1, "D")
    return float(min(days, REST_CAP))


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
def _ratios(df, w, h_obs, a_obs):
    """Hücum/savunma oranları. Kanıt yoksa 1.0'a çekilir (PRIOR ile yumuşatılır)."""
    avg_h = float(np.average(h_obs, weights=w))
    avg_a = float(np.average(a_obs, weights=w))
    d = pd.DataFrame({
        "home": df["home"].to_numpy(), "away": df["away"].to_numpy(),
        "hg": w * h_obs, "ag": w * a_obs,
        "eh": w * avg_h, "ea": w * avg_a,
    })
    H = d.groupby("home")[["hg", "ag", "eh", "ea"]].sum()
    A = d.groupby("away")[["hg", "ag", "eh", "ea"]].sum()
    teams = H.index.union(A.index)
    H = H.reindex(teams, fill_value=0.0)
    A = A.reindex(teams, fill_value=0.0)
    return {
        "avg_h": avg_h, "avg_a": avg_a,
        "att_h": (H["hg"] + PRIOR) / (H["eh"] + PRIOR),
        "def_h": (H["ag"] + PRIOR) / (H["ea"] + PRIOR),
        "att_a": (A["ag"] + PRIOR) / (A["ea"] + PRIOR),
        "def_a": (A["hg"] + PRIOR) / (A["eh"] + PRIOR),
        "teams": teams,
    }


def fit_league(df, half_life=HALF_LIFE_DAYS, alpha=ALPHA_SHOTS):
    ref = df["date"].max()
    days = (ref - df["date"]).dt.days.to_numpy()
    w = 0.5 ** (days / half_life)
    g = _ratios(df, w, df["hg"].to_numpy(float), df["ag"].to_numpy(float))
    x = _ratios(df, w, df["hx"].to_numpy(float), df["ax"].to_numpy(float))
    teams = g["teams"]
    blend = {}
    for k in ("att_h", "def_h", "att_a", "def_a"):
        gs = g[k].reindex(teams, fill_value=1.0)
        xs = x[k].reindex(teams, fill_value=1.0)
        blend[k] = (1 - alpha) * gs + alpha * xs
    games = (df.groupby("home").size().reindex(teams, fill_value=0)
             + df.groupby("away").size().reindex(teams, fill_value=0))
    return {
        "avg_h": g["avg_h"], "avg_a": g["avg_a"],
        "avg_hx": x["avg_h"], "avg_ax": x["avg_a"],
        "teams": set(teams), "games": games,
        **blend,
    }


def fit_all(matches, **kw):
    if "src" in matches.columns:
        matches = matches[matches["src"] != "web"]   # web aramasından gelen skorlar modeli bozmasın
    return {lg: fit_league(g, **kw) for lg, g in matches.groupby("league")}


def _poisson(lam):
    return np.array([math.exp(-lam) * lam ** k / math.factorial(k) for k in range(MAX_GOALS + 1)])


def predict_match(model, home, away, rest_diff=0.0, beta=REST_BETA):
    if home not in model["teams"] or away not in model["teams"]:
        return None
    rd = float(np.clip(rest_diff, -4, 4))
    lam_h = float(model["att_h"][home] * model["def_a"][away] * model["avg_h"] * math.exp(beta * rd))
    lam_a = float(model["att_a"][away] * model["def_h"][home] * model["avg_a"] * math.exp(-beta * rd))

    mat = np.outer(_poisson(lam_h), _poisson(lam_a))
    mat /= mat.sum()
    p_home = float(np.tril(mat, -1).sum())
    p_draw = float(np.trace(mat))
    p_away = float(np.triu(mat, 1).sum())
    i, j = np.indices(mat.shape)
    over25 = float(mat[(i + j) > 2].sum())
    btts = float(mat[1:, 1:].sum())
    order = np.argsort(mat, axis=None)[::-1][:3]
    top_scores = []
    for idx in order:
        a, b = np.unravel_index(idx, mat.shape)
        top_scores.append((f"{a}-{b}", float(mat[a, b])))

    probs = [p_home, p_draw, p_away]
    pick_idx = int(np.argmax(probs))
    return {
        "home_xg": lam_h, "away_xg": lam_a,
        "p_home": p_home, "p_draw": p_draw, "p_away": p_away,
        "over25": over25, "btts": btts, "top_scores": top_scores,
        "pick_idx": pick_idx, "confidence": probs[pick_idx],
    }


PICK_LABELS = ["Ev Sahibi (MS 1)", "Beraberlik (X)", "Deplasman (MS 2)"]


def reliability_score(confidence, games_h, games_a):
    """Güvenilirlik = model güveni x veri yeterliliği. Ekipler 25+ maçla tam yeterli sayılır."""
    sufficiency = min(1.0, min(games_h, games_a) / 25.0)
    return confidence * sufficiency * 100.0


def market_probs(odds):
    if odds is None or any(x is None or np.isnan(x) or x <= 1.0 for x in odds):
        return None
    inv = [1.0 / x for x in odds]
    s = sum(inv)
    return [v / s for v in inv]


def recent_form(matches, team, league, n=5):
    m = matches[(matches["league"] == league) & ((matches["home"] == team) | (matches["away"] == team))]
    m = m.sort_values("date", ascending=False).head(n)
    res = []
    for _, r in m.iterrows():
        gf, ga = (r["hg"], r["ag"]) if r["home"] == team else (r["ag"], r["hg"])
        res.append("G" if gf > ga else ("B" if gf == ga else "M"))
    return " ".join(res) if res else "veri yok"


# ---------------------------------------------------------------------------
# Güncel sonuçları internetten indirme (football-data.co.uk, anahtar gerekmez)
# ---------------------------------------------------------------------------
FD_SEASON_PATH = "2627"   # 2026-27 sezonu
FD_CODES = ("E0", "SP1", "I1", "T1")


def _fetch_csv(url):
    """Döner: (yanıt veya None, not). SSL hatasında aynı adresi http ile dener."""
    try:
        return requests.get(url, timeout=30), None
    except requests.exceptions.SSLError:
        alt = url.replace("https://", "http://", 1)
        try:
            return requests.get(alt, timeout=30), "https sertifika hatası, http ile denendi"
        except requests.RequestException as e:
            return None, f"SSL hatası, http de başarısız ({e.__class__.__name__})"
    except requests.RequestException as e:
        return None, f"bağlantı hatası ({e.__class__.__name__}) - adres: {url}"


def download_current_results(log):
    """Dört ligin güncel sezon dosyasını indirip DATA_DIR/guncel_<kod>.csv olarak kaydeder."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ok = 0
    for code in FD_CODES:
        url = f"https://www.football-data.co.uk/mmz4281/{FD_SEASON_PATH}/{code}.csv"
        resp, note = _fetch_csv(url)
        if resp is None:
            log.append(f"{code}: {note}")
            continue
        if resp.status_code != 200 or b"HomeTeam" not in resp.content[:500]:
            log.append(f"{code}: sunucu dosya vermedi (HTTP {resp.status_code}) - adres: {url}")
            continue
        (DATA_DIR / f"guncel_{code}.csv").write_bytes(resp.content)
        ok += 1
        if note:
            log.append(f"{code}: {note}")
    return ok


# ---------------------------------------------------------------------------
# Ek bağlam verisi: eksikler (sakat/cezalı) ve kadro değeri
# Bu veriler modelin olasılıklarını DEĞİŞTİRMEZ, sadece maç detayında ve LLM analizinde gösterilir.
# ---------------------------------------------------------------------------
EXTRA = {"absences": {}, "squads": {}}


def load_extra_data():
    absences, squads = {}, {}
    p = DATA_DIR / "eksikler.csv"
    if p.exists():
        df = pd.read_csv(p, encoding="utf-8-sig", dtype=str).fillna("")
        for _, r in df.iterrows():
            lg = r.get("Lig", "").strip()
            if lg not in LEAGUES or not r.get("Takim", "").strip():
                continue
            note = f", {r['Not'].strip()}" if r.get("Not", "").strip() else ""
            text = f"{r.get('Oyuncu', '').strip()} ({r.get('Durum', '').strip()}{note})"
            absences.setdefault((lg, norm_team(r["Takim"])), []).append(text)
    p2 = DATA_DIR / "kadro_degeri.csv"
    if p2.exists():
        df = pd.read_csv(p2, encoding="utf-8-sig", dtype=str).fillna("")
        for _, r in df.iterrows():
            lg = r.get("Lig", "").strip()
            if lg not in LEAGUES:
                continue
            try:
                value = float(str(r.get("KadroDegeri_M_EUR", "")).replace(",", "."))
            except ValueError:
                continue
            squads[(lg, norm_team(r.get("Takim", "")))] = (value, r.get("Guncelleme", "").strip() or "tarih yok")
    return absences, squads


def extra_lines(r):
    """Maç detayı ve LLM için ek bağlam satırları."""
    out = []
    for side, key in (("Ev", "home_key"), ("Deplasman", "away_key")):
        ab = EXTRA["absences"].get((r["league"], r[key]), [])
        out.append(f"Eksikler {side.lower()}: " + (", ".join(ab) if ab else "bilgi yok"))
    for side, key in (("ev", "home_key"), ("deplasman", "away_key")):
        sq = EXTRA["squads"].get((r["league"], r[key]))
        if sq:
            out.append(f"Kadro değeri {side}: {sq[0]:.0f} M€ (güncelleme: {sq[1]})")
        else:
            out.append(f"Kadro değeri {side}: bilgi yok")
    return out


# ---------------------------------------------------------------------------
# Fikstür
# ---------------------------------------------------------------------------
FIXTURE_FILES = ("fixtures.csv", "fikstur.csv")


def _fixtures_from_file(league_code):
    name = next((n for n in FIXTURE_FILES if (DATA_DIR / n).exists()), None)
    if name is None:
        raise RuntimeError("FOOTBALL_API_KEY yok ve klasörde fixtures.csv bulunamadı.")
    df = pd.read_csv(DATA_DIR / name, encoding="utf-8-sig", low_memory=False)
    now = pd.Timestamp.now(tz=TZ_TR).tz_localize(None)
    end = now + pd.Timedelta(days=WINDOW_DAYS)
    out = []
    if "Div" in df.columns:
        inv = {v: k for k, v in FD_TO_LEAGUE.items()}
        if league_code not in inv:
            return []   # UCL / UEL fikstürü yalnızca API'den gelir
        sub = df[df["Div"].astype(str).str.strip() == inv[league_code]].reset_index(drop=True)
        dt = parse_dt(sub["Date"])
        if "Time" in sub.columns:
            dt = pd.to_datetime(dt.dt.strftime("%Y-%m-%d") + " " + sub["Time"].fillna("00:00").astype(str))
        dt = (dt.dt.tz_localize(TZ_UK, ambiguous="NaT", nonexistent="NaT")
                .dt.tz_convert(TZ_TR).dt.tz_localize(None))
        home, away = sub["HomeTeam"], sub["AwayTeam"]
        oh = _first_col(sub, ["AvgH", "B365H"])
        od = _first_col(sub, ["AvgD", "B365D"])
        oa = _first_col(sub, ["AvgA", "B365A"])
    else:
        sub = df[df["Lig"].astype(str).str.strip() == league_code].reset_index(drop=True)
        dt = parse_dt(sub["Tarih"])
        home, away = sub["EvSahibi"], sub["Deplasman"]
        oh = oa = od = pd.Series(np.nan, index=sub.index)
    keep = ((dt >= now) & (dt < end)).to_numpy()
    for i in np.where(keep)[0]:
        odds = (float(oh.iloc[i]), float(od.iloc[i]), float(oa.iloc[i]))
        out.append({"league": league_code, "date": dt.iloc[i].strftime("%Y-%m-%d %H:%M"),
                    "home": home.iloc[i], "away": away.iloc[i],
                    "odds": odds if not any(np.isnan(odds)) else None})
    return out


def _fixtures_from_api(league_code):
    today = date.today()
    items = goal_all(f"/leagues/{goal_league_id(league_code)}/fixtures",
                     {"from": today.isoformat(), "to": (today + timedelta(days=WINDOW_DAYS)).isoformat()})
    _goal_sample(f"fixtures_{league_code}", items)
    out = []
    for it in items:
        if _goal_finished(it) or _goal_live(it):
            continue   # bitmiş ya da oynanan maçlar tahmin listesine girmez
        when = _goal_when(it)
        out.append({"league": league_code, "date": when.strftime("%Y-%m-%d %H:%M"),
                    "home": _goal_team(it, "home"), "away": _goal_team(it, "away"), "odds": None})
    return out


# ---------------------------------------------------------------------------
# goal-api.com (FOOTBALL_API_KEY). Maç ve lig alanları API dokümanındaki adlara göre:
# lig kimliği metin, maç alanları kickoffUtc / homeTeam.name / homeScore.
# İlk yanıt csv/api_ornek/ klasörüne örnek olarak yazılır (kontrol için).
# ---------------------------------------------------------------------------
def goal_get(path, params=None):
    """Tek GET isteği. Yanıt liste ya da {"data": [...]} olabilir; her zaman listeyi döner."""
    if not FOOTBALL_API_KEY:
        raise RuntimeError("FOOTBALL_API_KEY .env dosyasında yok.")
    headers = {"Authorization": f"Bearer {FOOTBALL_API_KEY}", "X-AUTH-APIKEY": FOOTBALL_API_KEY}
    r = requests.get(f"{API_BASE}{path}", headers=headers, params=params or {}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"API HTTP {r.status_code} ({path}): {r.text[:200]}")
    data = r.json()
    if isinstance(data, dict):
        data = data.get("data", data.get("items", []))
    return data if isinstance(data, list) else []


def goal_all(path, params, page_size=100, max_pages=40):
    """Sayfalı listeyi birleştirir. API 'offset' ile sayfalar. Yeni kayıt gelmezse durur."""
    out, seen = [], set()
    for page in range(max_pages):
        items = goal_get(path, {**params, "limit": page_size, "offset": page * page_size})
        new = 0
        for it in items:
            key = str(it.get("id")) if isinstance(it, dict) and it.get("id") is not None else repr(it)
            if key in seen:
                continue
            seen.add(key)
            out.append(it)
            new += 1
        if new == 0 or len(items) < page_size:
            break
    return out


def _goal_sample(name, items):
    """Gerçek yanıtın bir örneğini kaydeder (alan adları kontrol edilebilsin diye)."""
    if not items:
        return
    import json
    folder = DATA_DIR / "api_ornek"
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"{name}.json"
    if not p.exists():
        p.write_text(json.dumps(items[:2], ensure_ascii=False, indent=2), encoding="utf-8")


def goal_league_id(code):
    """Lig kodu (ENG, TUR, UCL...) için goal-api lig kimliği. Bulunamazsa hata verir; sonucu dosyaya yazar."""
    if code in _GOAL_IDS:
        return _GOAL_IDS[code]
    if GOAL_IDS_FILE.exists():
        import json
        _GOAL_IDS.update(json.loads(GOAL_IDS_FILE.read_text(encoding="utf-8")))
        if code in _GOAL_IDS:
            return _GOAL_IDS[code]
    kw = LEAGUE_SEARCH[code]
    leagues = goal_all("/leagues", {})
    _goal_sample("leagues", leagues)
    hits = []
    for lg in leagues:
        name = str(lg.get("name", "")).translate(TR_MAP).lower().strip()
        if name == kw:
            hits.insert(0, (0, name, str(lg.get("id"))))   # tam ad eşleşmesi önceliklidir
            continue
        bad = ("women", "kadin", "conference", "afc", "caf", "ofc", "concacaf", "conmebol", "gulf", "agcff")
        if kw in name and not any(b in name for b in bad):
            hits.append((len(name), name, str(lg.get("id"))))
    if not hits:
        raise RuntimeError(f"goal-api'de '{kw}' ligi bulunamadı.")
    hits.sort()   # en kısa ad ana ligdir (ör. "La Liga" < "La Liga 2")
    _GOAL_IDS[code] = hits[0][2]
    import json
    GOAL_IDS_FILE.write_text(json.dumps(_GOAL_IDS, ensure_ascii=False, indent=2), encoding="utf-8")
    return _GOAL_IDS[code]


def _goal_when(it):
    """Maç başlangıcı (İstanbul saati, saat dilimli)."""
    raw = it.get("kickoffUtc") or it.get("kickoff") or it.get("date")
    t = pd.Timestamp(raw)
    t = t.tz_localize("UTC") if t.tzinfo is None else t
    return t.tz_convert(TZ_TR)


def _goal_team(it, side):
    team = it.get(f"{side}Team")
    nm = it.get(f"{side}TeamName") or (team.get("name") if isinstance(team, dict) else "")
    return str(nm or "")


def _goal_score(it, side):
    """90 dakika skoru: önce FT alanı, yoksa genel skor. Yoksa None."""
    for k in (f"{side}TeamFtScore", f"{side}TeamScore", f"{side}Score"):
        v = it.get(k)
        if v is not None and str(v) != "":
            try:
                return int(v)
            except (TypeError, ValueError):
                pass
    return None


_NOT_FINISHED = {"SCHEDULED", "NOT_STARTED", "NS", "TBD", "POSTPONED", "CANCELLED", "CANCELED",
                 "SUSPENDED", "ABANDONED", "LIVE", "IN_PLAY", "PAUSED", "HT", "1H", "2H"}


def _goal_live(it):
    st = str(it.get("matchStatus") or it.get("status") or "").upper()
    return str(it.get("matchLive") or "0") not in ("0", "", "False", "false") or st in {"LIVE", "IN_PLAY", "PAUSED", "HT", "1H", "2H"}


def _goal_finished(it):
    """Bitmiş maç: durum FINISHED/FT benzeri ya da durum yokken skor var."""
    st = str(it.get("matchStatus") or it.get("status") or "").upper()
    if _goal_live(it) or st in _NOT_FINISHED:
        return False
    return _goal_score(it, "home") is not None and _goal_score(it, "away") is not None


def api_finished_frame(items, div):
    """Biten maçları football-data biçimli DataFrame'e çevirir."""
    rows = []
    for it in items:
        if not _goal_finished(it):
            continue
        hs, as_ = _goal_score(it, "home"), _goal_score(it, "away")
        if hs is None or as_ is None:
            continue
        when = _goal_when(it)
        hg, ag = int(hs), int(as_)
        rows.append({
            "Div": div, "Date": when.strftime("%d/%m/%Y"), "Time": when.strftime("%H:%M"),
            "HomeTeam": _goal_team(it, "home"), "AwayTeam": _goal_team(it, "away"),
            "FTHG": hg, "FTAG": ag,
            "FTR": "H" if hg > ag else ("D" if hg == ag else "A"),
        })
    return pd.DataFrame(rows, columns=["Div", "Date", "Time", "HomeTeam", "AwayTeam",
                                       "FTHG", "FTAG", "FTR"])


def download_api_domestic(log, codes=None):
    """Dört ligin güncel sezon sonuçlarını goal-api'den indirir: DATA_DIR/apidom_<kod>_<sezon>.csv."""
    if not FOOTBALL_API_KEY:
        log.append("Lig sonuçları atlandı: FOOTBALL_API_KEY yok.")
        return 0
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    written = 0
    for code, lg in FD_TO_LEAGUE.items():
        if codes is not None and lg not in codes:
            continue
        try:
            items = goal_all(f"/leagues/{goal_league_id(lg)}/fixtures",
                             {"from": f"{SEASON}-07-01", "to": today})
        except Exception as e:
            log.append(f"{LEAGUES[lg]['name']}: {e}")
            continue
        df = api_finished_frame(items, code)
        if df.empty:
            log.append(f"{LEAGUES[lg]['name']}: biten maç bulunamadı")
            continue
        df.to_csv(DATA_DIR / f"apidom_{code}_{SEASON}.csv", index=False, encoding="utf-8-sig")
        written += 1
    return written


def cup_needs_download(lg):
    """Kupa (UCL/UEL) için geçmiş sezonlar eksik/boşsa ya da güncel sezon 1 günden eskiyse True."""
    div = API_COMPS[lg]
    for season in range(SEASON - HISTORY_SEASONS, SEASON + 1):
        path = DATA_DIR / f"api_{div}_{season}.csv"
        if not path.exists():
            return True
        try:
            has_rows = len(pd.read_csv(path)) > 0
        except Exception:
            has_rows = False
        age = time.time() - path.stat().st_mtime
        if season == SEASON and age > 86400:
            return True
        if season < SEASON and not has_rows and age > 7 * 86400:
            return True
    return False


def download_api_competitions(log, comps=None):
    """UCL ve UEL sonuçlarını DATA_DIR/api_<CL|EL>_<sezon>.csv olarak kaydeder. Dönüş: yazılan dosya sayısı."""
    if not FOOTBALL_API_KEY:
        log.append("Avrupa kupaları atlandı: FOOTBALL_API_KEY yok.")
        return 0
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    written = 0
    for lg, div in API_COMPS.items():
        if comps is not None and lg not in comps:
            continue
        for season in range(SEASON - HISTORY_SEASONS, SEASON + 1):
            path = DATA_DIR / f"api_{div}_{season}.csv"
            if path.exists() and season < SEASON:
                try:
                    has_rows = len(pd.read_csv(path)) > 0
                except Exception:
                    has_rows = False
                recent = time.time() - path.stat().st_mtime < 7 * 86400
                if has_rows or recent:
                    continue   # geçmiş sezon zaten indirildi (boşsa haftada bir yeniden denenir)
            try:
                items = goal_all(f"/leagues/{goal_league_id(lg)}/fixtures",
                                 {"from": f"{season}-07-01", "to": f"{season + 1}-06-30"})
            except Exception as e:
                log.append(f"{LEAGUES[lg]['name']} {season}: {e}")
                continue
            df = api_finished_frame(items, div)
            if df.empty:
                log.append(f"{LEAGUES[lg]['name']} {season}: biten maç bulunamadı")
                if season == SEASON:
                    continue
            # Geçmiş sezon boş bile olsa yazılır ki her çalıştırmada yeniden sorgulanmasın
            df.to_csv(path, index=False, encoding="utf-8-sig")
            written += 1
    return written


def fetch_fixtures(league_code):
    return _fixtures_from_api(league_code) if FOOTBALL_API_KEY else _fixtures_from_file(league_code)


def build_rows(models, matches, fixtures, rest_index, beta=REST_BETA):
    rows, unknown = [], []
    for f in fixtures:
        model = models.get(f["league"])
        label = f"{f['home']} - {f['away']}"
        if model is None:
            unknown.append(label)
            continue
        hk, ak = norm_team(f["home"]), norm_team(f["away"])
        when = pd.Timestamp(f["date"])
        rh = rest_days(rest_index, f["league"], hk, when)
        ra = rest_days(rest_index, f["league"], ak, when)
        p = predict_match(model, hk, ak, rest_diff=rh - ra, beta=beta)
        if p is None:
            unknown.append(label)
            continue
        mk = market_probs(f.get("odds"))
        p.update(f)
        p["home_key"], p["away_key"] = hk, ak
        p["rest_h"], p["rest_a"] = rh, ra
        p["games_h"] = int(model["games"].get(hk, 0))
        p["games_a"] = int(model["games"].get(ak, 0))
        p["reliability"] = reliability_score(p["confidence"], p["games_h"], p["games_a"])
        p["market"] = mk
        if mk:
            p["market_pick_p"] = mk[p["pick_idx"]]
            p["edge"] = p["confidence"] - mk[p["pick_idx"]]
        else:
            p["market_pick_p"] = None
            p["edge"] = None
        p["pick"] = PICK_LABELS[p["pick_idx"]]
        p["form_h"] = recent_form(matches, hk, f["league"])
        p["form_a"] = recent_form(matches, ak, f["league"])
        rows.append(p)
    rows.sort(key=lambda r: r["reliability"], reverse=True)
    return rows, unknown


# ---------------------------------------------------------------------------
# Kayıt (SQLite): tahminler tarihe göre saklanır
# ---------------------------------------------------------------------------
def db_connect():
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS predictions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT, created_day TEXT,
        match_date TEXT, league TEXT, home TEXT, away TEXT, hkey TEXT, akey TEXT,
        pick TEXT, p_home REAL, p_draw REAL, p_away REAL,
        reliability REAL, market_pick_p REAL, edge REAL,
        score TEXT, outcome TEXT, correct INTEGER)""")
    return con


def save_predictions(rows):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db_connect() as con:
        # Aynı gün aynı maç tekrar kaydedilirse, sonuçlanmamış eski kayıt silinir (çift satır olmasın)
        con.executemany(
            """DELETE FROM predictions WHERE created_day=? AND league=? AND match_date=?
               AND hkey=? AND akey=? AND score IS NULL""",
            [(now[:10], r["league"], r["date"], r["home_key"], r["away_key"]) for r in rows])
        con.executemany(
            """INSERT INTO predictions (created_at, created_day, match_date, league, home, away,
               hkey, akey, pick, p_home, p_draw, p_away, reliability, market_pick_p, edge)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(now, now[:10], r["date"], r["league"], r["home"], r["away"], r["home_key"], r["away_key"],
              r["pick"], r["p_home"], r["p_draw"], r["p_away"], r["reliability"],
              r["market_pick_p"], r["edge"]) for r in rows])
    export_prediction_file(now)
    return len(rows)


def history_path(created_at):
    return HISTORY_DIR / ("tahmin_" + created_at.replace(":", "-").replace(" ", "_") + ".txt")


def dedupe_saved():
    """Aynı gün, aynı maç birden fazla kaydedildiyse tek satır bırakır.
    Sonuçlu olan (varsa) ya da en yeni kayıt tutulur. Etkilenen txt dosyaları yeniden yazılır."""
    with db_connect() as con:
        rows = con.execute(
            """SELECT id, created_at, created_day, league, match_date, hkey, akey, score
               FROM predictions ORDER BY (score IS NULL) ASC, created_at DESC, id DESC""").fetchall()
        seen, delete_ids, affected = set(), [], set()
        for pid, created, day, lg, md, hk, ak, score in rows:
            key = (day, lg, md, hk, ak)
            if key in seen:
                delete_ids.append(pid)
                affected.add(created)
            else:
                seen.add(key)
        if delete_ids:
            con.executemany("DELETE FROM predictions WHERE id=?", [(i,) for i in delete_ids])
    for created in affected:
        if export_prediction_file(created) is None:
            history_path(created).unlink(missing_ok=True)
    return len(delete_ids)


def export_prediction_file(created_at):
    """Bir kaydın tüm satırlarını tarihli bir txt dosyasına yazar. Sonuçlar varsa onları da ekler."""
    with db_connect() as con:
        rows = con.execute(
            """SELECT match_date, league, home, away, pick, p_home, p_draw, p_away, reliability,
                      market_pick_p, edge, score, correct
               FROM predictions WHERE created_at=? ORDER BY reliability DESC""", (created_at,)).fetchall()
    if not rows:
        return None
    HISTORY_DIR.mkdir(exist_ok=True)
    fname = history_path(created_at)
    done = [r for r in rows if r[11] is not None]
    lines = [
        "TAHMIN PRO - KAYITLI TAHMINLER",
        f"Kayit zamani : {created_at}",
        f"Mac sayisi   : {len(rows)}",
        f"Sonuclanan   : {len(done)}" + (f", dogru: {sum(1 for r in done if r[12] == 1)}" if done else ""),
        "",
        "Ornek olcu: Ev% / Ber% / Dep% model olasiliklaridir. Piyasa% ve Fark, bahis oranlarindan gelir.",
        "Fark = model olasiligi - piyasa olasiligi (secilen tahmin icin).",
        "",
        f"{'Lig':<16}{'Mac tarihi':<18}{'Mac':<36}{'Tahmin':<20}{'Ev%':>6}{'Ber%':>7}{'Dep%':>7}"
        f"{'Guv':>6}{'Piy%':>7}{'Fark':>7}{'Gercek skor':>13}{'Dogru':>8}",
        "-" * 140,
    ]
    for (md, lg, h, a, pick, ph, pdw, pa, rel, piy, edge, score, correct) in rows:
        dogru = "-" if correct is None else ("EVET" if correct else "HAYIR")
        lines.append(
            f"{LEAGUES[lg]['name']:<16}{str(md)[:16]:<18}{(h + ' - ' + a)[:35]:<36}{pick[:19]:<20}"
            f"{ph*100:>6.1f}{pdw*100:>7.1f}{pa*100:>7.1f}{rel:>6.0f}"
            f"{(f'{piy*100:.1f}' if piy is not None else '-'):>7}"
            f"{(f'{edge*100:+.1f}' if edge is not None else '-'):>7}"
            f"{(score or '-'):>10}{dogru:>8}")
    fname.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return fname


def saved_days():
    with db_connect() as con:
        return [r[0] for r in con.execute("SELECT DISTINCT created_day FROM predictions ORDER BY created_day DESC")]


def saved_for_day(day):
    with db_connect() as con:
        cur = con.execute(
            """SELECT created_at, match_date, league, home, away, pick, p_home, p_draw, p_away,
                      reliability, market_pick_p, edge, score, correct
               FROM predictions WHERE created_day=? ORDER BY reliability DESC""", (day,))
        return cur.fetchall()


def update_results(matches):
    """Kaydedilmiş tahminlerin sonuçlarını, elimizdeki maç verisinden doldurur.
    Etkilenen kayıtların txt dosyaları da sonuçlarla yeniden yazılır."""
    res = {}
    for lg, hk, ak, d, hg, ag in zip(matches["league"], matches["home"], matches["away"],
                                       matches["date"], matches["hg"], matches["ag"]):
        outcome = "1" if hg > ag else ("X" if hg == ag else "2")
        res[(lg, hk, ak, d.strftime("%Y-%m-%d"))] = (f"{hg}-{ag}", outcome)
    updated = 0
    touched = set()
    with db_connect() as con:
        pending = con.execute("SELECT id, league, hkey, akey, match_date, pick FROM predictions WHERE score IS NULL").fetchall()
        for pid, lg, hk, ak, md, pick in pending:
            key = (lg, hk, ak, str(md)[:10])
            if key not in res:
                continue
            score, outcome = res[key]
            pick_code = {"Ev Sahibi (MS 1)": "1", "Beraberlik (X)": "X", "Deplasman (MS 2)": "2"}[pick]
            con.execute("UPDATE predictions SET score=?, outcome=?, correct=? WHERE id=?",
                        (score, outcome, int(pick_code == outcome), pid))
            updated += 1
        touched = {r[0] for r in con.execute(
            "SELECT DISTINCT created_at FROM predictions WHERE score IS NOT NULL").fetchall()}
    if updated:
        for created in touched:
            export_prediction_file(created)
    return updated


def accuracy_summary(day=None):
    with db_connect() as con:
        if day:
            r = con.execute("SELECT COUNT(*), SUM(correct) FROM predictions WHERE score IS NOT NULL AND created_day=?", (day,)).fetchone()
        else:
            r = con.execute("SELECT COUNT(*), SUM(correct) FROM predictions WHERE score IS NOT NULL").fetchone()
    n, c = r[0] or 0, r[1] or 0
    return n, c


# ---------------------------------------------------------------------------
# Web araması ile sonuç arama (Google arama bağlantılı). Bulunanlar onaylanmadan kaydedilmez.
# ---------------------------------------------------------------------------
LEAGUE_TO_CODE = {"ENG": "E0", "ESP": "SP1", "ITA": "I1", "TUR": "T1", "UCL": "CL", "UEL": "EL"}


def pending_matches():
    """Sonucu henüz girilmemiş kayıtlı maçlar."""
    with db_connect() as con:
        rows = con.execute(
            """SELECT DISTINCT league, match_date, home, away, hkey, akey
               FROM predictions WHERE score IS NULL ORDER BY match_date""").fetchall()
    return rows


def _groq_search_call(model, prompt):
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Mutlaka web'de ara. Yanıtın sonunda yalnızca istenen JSON dizisini yaz."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
    }
    if not model.startswith("groq/compound"):
        # gpt-oss modelleri için yerleşik tarayıcı aracı
        body["tools"] = [{"type": "browser_search"}]
        body["tool_choice"] = "auto"
        body["reasoning_effort"] = "low"
    r = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
        json=body, timeout=180,
    )
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}: {r.text[:300]}"
    msg = r.json()["choices"][0]["message"]
    text = (msg.get("content") or "").strip()
    return (text or None), ("boş yanıt" if not text else None)


def web_search_request(prompt):
    """Groq yerleşik browser_search ile arama yapar. Bozuk araç çağrısı olursa yeniden dener."""
    if not GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY .env dosyasında yok.")
    models = [SEARCH_MODEL] if SEARCH_MODEL in SEARCH_MODELS else []
    models += [m for m in SEARCH_MODELS if m not in models]
    last_err = ""
    empty_text = None
    for model in models:
        for attempt in range(3):
            text, err = _groq_search_call(model, prompt)
            if text:
                if re.fullmatch(r"\s*\[\s*\]\s*", text):
                    # Boş liste: sonuç bulunamadı, bir sonraki modeli dene
                    empty_text = text
                    last_err = f"{model}: boş liste"
                    break
                return text
            last_err = f"{model}: {err}"
            if err and "output_parse_failed" not in err and "boş" not in err:
                break  # başka türlü bir hata: bu modelde tekrar denemenin anlamı yok
    if empty_text is not None:
        return empty_text  # tüm modeller boş liste dediyse bunu döndür
    raise RuntimeError(
        "Arama modeli geçerli bir yanıt üretemedi. Birkaç dakika sonra tekrar dene. "
        f"Son hata: {last_err}"
    )


def parse_json_array(text):
    """Yanıttan JSON dizisini çıkarır."""
    text = re.sub(r"```(?:json)?", "", text)
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        raise RuntimeError("Web araması JSON döndürmedi.")
    import json
    return json.loads(text[start:end + 1])


def build_existing(matches):
    """Veride zaten olan maçlar: (lig, tarih, ev_key, dep_key) -> (hg, ag)."""
    out = {}
    if matches is None:
        return out
    for lg, d, h, a, hg, ag in zip(matches["league"], matches["date"], matches["home"],
                                   matches["away"], matches["hg"], matches["ag"]):
        out[(lg, d.strftime("%Y-%m-%d"), h, a)] = (int(hg), int(ag))
    return out


LEAGUE_ALIASES = {
    "e0": "ENG", "premier league": "ENG", "premier lig": "ENG", "ingiltere": "ENG",
    "sp1": "ESP", "la liga": "ESP", "ispanya": "ESP",
    "i1": "ITA", "serie a": "ITA", "italya": "ITA",
    "t1": "TUR", "super lig": "TUR", "süper lig": "TUR", "super league": "TUR", "turkiye super lig": "TUR",
    "ucl": "UCL", "sampiyonlar ligi": "UCL", "uefa sampiyonlar ligi": "UCL", "champions league": "UCL",
    "uel": "UEL", "avrupa ligi": "UEL", "uefa avrupa ligi": "UEL", "europa league": "UEL",
}


def _league_code(text):
    key = str(text).strip().lower().translate(TR_MAP)
    key = re.sub(r"\s+", " ", key)
    return LEAGUE_ALIASES.get(key) or LEAGUE_ALIASES.get(str(text).strip().lower())


def _domain(url):
    from urllib.parse import urlparse
    host = urlparse(str(url)).netloc.lower()
    return host[4:] if host.startswith("www.") else host


SEARCH_DEBUG = {}


def web_find_results(date_from, date_to, pending, existing):
    """Sonucu bekleyen kayıtlı maçlar ile son günlerin bitmiş maçlarının skorlarını web aramasıyla ister.
    Her sonuç için: veriyle çelişki var mı, kaç farklı kaynak var, tahminle eşleşiyor mu hesaplanır."""
    today = pd.Timestamp.now(tz=TZ_TR).strftime("%Y-%m-%d")
    lines = []
    for lg, md, home, away, hk, ak in pending:
        if str(md)[:10] <= today:
            lines.append(f"- {LEAGUES[lg]['name']} | {str(md)[:10]} | {home} - {away}")
    listing = "\n".join(lines) if lines else "(liste yok, tarih aralığındaki bitmiş maçları ara)"
    prompt = (
        f"Bugünün tarihi {today}. Aşağıdaki maçların tam maç skorlarını web'de ara. "
        "Her maç için sonucu ayrı ayrı ara. Maç oynanmış ve bitmiş olmalı.\n\n"
        f"Aranacak maçlar:\n{listing}\n\n"
        f"Ek olarak {date_from} - {date_to} arasında bu dört ligde oynanan ve bitmiş diğer maçlar varsa onları da ekle: "
        "İngiltere Premier League, İspanya La Liga, İtalya Serie A, Türkiye Süper Lig, UEFA Şampiyonlar Ligi, UEFA Avrupa Ligi.\n"
        "KURALLAR: Sadece sonucu bulunan ve bitmiş maçları yaz. Oynanmamış, ertelenmiş ya da skoru bulunamayan maçı ekleme. "
        "Tahmin etme, uydurma. Her sonuç için en az bir kaynak sitesi ve bağlantısı ver (mümkünse iki).\n\n"
        "Yanıtı SADECE şu biçimde bir JSON dizisi olarak ver, başka metin yazma:\n"
        '[{"lig": "Premier League|La Liga|Serie A|Süper Lig", "tarih": "YYYY-MM-DD", '
        '"ev": "ev sahibi takım", "dep": "deplasman takım", "skor": "2-1", '
        '"kaynaklar": [{"site": "site adı", "url": "https://..."}]}]'
    )
    text = web_search_request(prompt)
    SEARCH_DEBUG.clear()
    SEARCH_DEBUG["raw"] = text[:600]
    items = parse_json_array(text)
    SEARCH_DEBUG["count"] = len(items) if isinstance(items, list) else -1

    pred_index = {}
    for lg, md, home, away, hk, ak in pending:
        pred_index.setdefault((lg, str(md)[:10], hk, ak), True)

    out, seen = [], set()
    dropped = []
    for it in (items if isinstance(items, list) else []):
        if not isinstance(it, dict):
            dropped.append("dict değil")
            continue
        lg = _league_code(it.get("lig", ""))
        m = re.match(r"^\s*(\d{1,2})\s*[-–:]\s*(\d{1,2})\s*$", str(it.get("skor", "")))
        try:
            tarih = pd.Timestamp(str(it.get("tarih", ""))[:10]).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            tarih = ""
        ev, dep = str(it.get("ev", "")).strip(), str(it.get("dep", "")).strip()
        if not (lg and m and tarih and ev and dep):
            dropped.append(f"{it.get('lig','?')} {it.get('tarih','?')} {it.get('ev','?')}-{it.get('dep','?')} skor={it.get('skor','?')}")
            continue
        key = (lg, tarih, norm_team(ev), norm_team(dep))
        if key in seen:
            continue
        seen.add(key)

        srcs = []
        for src in it.get("kaynaklar", []) or []:
            if isinstance(src, dict) and src.get("url"):
                srcs.append({"site": str(src.get("site", "")), "url": str(src["url"])})
        domains = {_domain(x["url"]) for x in srcs if _domain(x["url"])}
        hg, ag = int(m.group(1)), int(m.group(2))

        # Veriyle çelişki kontrolü
        veri = None
        for (elg, ed, eh, ea), (ehg, eag) in ((k, v) for k, v in existing.items() if k[0] == lg and k[1] == tarih):
            if eh == key[2] and ea == key[3]:
                veri = (ehg, eag)
                break
        # Ters sıra kontrolü: aynı iki takım, ev/deplasman yer değiştirmiş
        ters = any(k[0] == lg and k[1] == tarih and k[2] == key[3] and k[3] == key[2] for k in existing)
        if veri is None and ters:
            durum = "TERS SIRA (ev/deplasman farklı)"
        elif veri is None:
            durum = "yeni"
        elif veri == (hg, ag):
            durum = "veride aynı"
        else:
            durum = f"ÇELİŞKİ (veri {veri[0]}-{veri[1]})"

        ok = durum == "yeni" and len(domains) >= 2 and not ters
        out.append({
            "lig": lg, "tarih": tarih, "ev": ev, "dep": dep,
            "hg": hg, "ag": ag, "skor": f"{hg}-{ag}",
            "srcs": srcs, "domains": len(domains),
            "durum": durum,
            "pred": key in pred_index,
            "ok": ok,
            "sec": ok,  # başlangıçta sadece doğrulanmış yeni sonuçlar seçili
        })
    SEARCH_DEBUG["dropped"] = dropped[:10]
    SEARCH_DEBUG["valid"] = len(out)
    return out


def write_manual_results(items):
    """Onaylanan sonuçları manuel_<kod>.csv dosyalarına yazar (aynı maç tekrar yazılmaz)."""
    by_code = {}
    for it in items:
        code = LEAGUE_TO_CODE[it["lig"]]
        d = pd.Timestamp(it["tarih"])
        hg, ag = it["hg"], it["ag"]
        by_code.setdefault(code, []).append({
            "Div": code, "Date": d.strftime("%d/%m/%Y"), "Time": "",
            "HomeTeam": it["ev"], "AwayTeam": it["dep"],
            "FTHG": hg, "FTAG": ag, "FTR": "H" if hg > ag else ("D" if hg == ag else "A"),
        })
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for code, rows in by_code.items():
        path = DATA_DIR / f"web_{code}.csv"
        new = pd.DataFrame(rows).astype(object)
        if path.exists():
            old = pd.read_csv(path, encoding="utf-8-sig", dtype=object)
            merged = pd.concat([old, new], ignore_index=True)
            merged = merged.drop_duplicates(["Date", "HomeTeam", "AwayTeam"], keep="last")
        else:
            merged = new
        merged.to_csv(path, index=False, encoding="utf-8-sig")
    return sum(len(v) for v in by_code.values())


# ---------------------------------------------------------------------------
# LLM (NVIDIA / Groq, OpenAI uyumlu)
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "Sen deneyimli bir futbol veri analistisin. Yanıtını Türkçe ve kısa yaz. "
    "Yalnızca verilen istatistiklere dayan, kesin sonuç veya bahis tavsiyesi verme."
)


def key_missing_message(provider):
    var = {"NVIDIA": "NVIDIA_API_KEY", "Groq": "GROQ_API_KEY"}[provider]
    return (f"{provider} API anahtarı okunamadı.\n\n"
            f"Aranan dosya: {ROOT / '.env'}\n"
            f"Dosya var mı: {'EVET' if (ROOT / '.env').exists() else 'HAYIR'}\n"
            f"İçinde {var} satırı olmalı. Değişiklikten sonra uygulamayı yeniden aç.")


def list_models(provider):
    cfg = PROVIDERS[provider]
    if not cfg["key"]:
        raise RuntimeError(key_missing_message(provider))
    r = requests.get(cfg["base_url"].rstrip("/") + "/models",
                     headers={"Authorization": f"Bearer {cfg['key']}"}, timeout=20)
    r.raise_for_status()
    ids = [m.get("id", "") for m in r.json().get("data", [])]
    skip = ("embed", "rerank", "guard", "retriever", "detect", "ocr", "parse", "whisper", "tts", "safety", "reward")
    return sorted(i for i in ids if i and not any(k in i.lower() for k in skip))


def match_prompt(r):
    mk = (f"Piyasa (oranlardan): Ev %{r['market'][0]*100:.1f}, Ber %{r['market'][1]*100:.1f}, Dep %{r['market'][2]*100:.1f}"
          if r.get("market") else "Piyasa oranı yok")
    return (
        f"Maç: {r['home']} - {r['away']} ({LEAGUES[r['league']]['name']}, {r['date']})\n"
        f"Model: Ev %{r['p_home']*100:.1f}, Ber %{r['p_draw']*100:.1f}, Dep %{r['p_away']*100:.1f}\n"
        f"Beklenen gol: {r['home_xg']:.2f} - {r['away_xg']:.2f}\n"
        f"2.5 üst: %{r['over25']*100:.1f}, KG Var: %{r['btts']*100:.1f}\n"
        f"{mk}\n"
        f"Dinlenme: ev {r['rest_h']:.0f} gün, deplasman {r['rest_a']:.0f} gün\n"
        f"Son 5 maç (en yeni solda): ev {r['form_h']} | deplasman {r['form_a']}\n"
        f"Güvenilirlik skoru: {r['reliability']:.0f}/100\n"
        + "\n".join(extra_lines(r)) + "\n\n"
        "Bu verilere dayanarak 4-5 cümlede yorumla: favori, riskler ve dikkat edilmesi gerekenler."
    )


def ask_llm(provider, model, prompt):
    cfg = PROVIDERS[provider]
    if not cfg["key"]:
        raise RuntimeError(key_missing_message(provider))
    client = OpenAI(api_key=cfg["key"], base_url=cfg["base_url"])
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": SYSTEM_PROMPT},
                  {"role": "user", "content": prompt}],
        temperature=0.4,
        max_tokens=2000,
    )
    if not resp.choices:
        raise RuntimeError(f"{model} boş yanıt döndürdü.")
    msg = resp.choices[0].message
    text = (getattr(msg, "content", None) or getattr(msg, "reasoning_content", None) or "").strip()
    if not text:
        finish = getattr(resp.choices[0], "finish_reason", None)
        raise RuntimeError(f"{model} metin üretmedi (finish_reason={finish}). Başka bir model dene.")
    return text


# ---------------------------------------------------------------------------
# Arayüz (koyu tema)
# ---------------------------------------------------------------------------
BG = "#171a21"
PANEL = "#20242e"
FIELD = "#262b37"
FG = "#e6e9ef"
MUTED = "#9aa3b2"
ACCENT = "#4f8cff"
GOOD = "#3ddc97"
BAD = "#ff6b6b"


def apply_dark_theme(root):
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    root.configure(background=BG)
    style.configure(".", background=BG, foreground=FG, fieldbackground=FIELD, font=("Segoe UI", 10))
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=FG)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED)
    style.configure("TLabelframe", background=PANEL, foreground=FG, bordercolor=PANEL)
    style.configure("TLabelframe.Label", background=PANEL, foreground=ACCENT, font=("Segoe UI", 10, "bold"))
    style.configure("TButton", background=PANEL, foreground=FG, bordercolor=PANEL, padding=(10, 5))
    style.map("TButton", background=[("active", ACCENT), ("disabled", PANEL)],
              foreground=[("disabled", MUTED)])
    style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff")
    style.map("Accent.TButton", background=[("active", "#3a74e0")])
    style.configure("TCheckbutton", background=PANEL, foreground=FG)
    style.map("TCheckbutton", background=[("active", PANEL)])
    style.configure("TCombobox", fieldbackground=FIELD, background=FIELD, foreground=FG, arrowcolor=FG)
    style.map("TCombobox", fieldbackground=[("readonly", FIELD)], foreground=[("readonly", FG)])
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(14, 6))
    style.map("TNotebook.Tab", background=[("selected", ACCENT)], foreground=[("selected", "#ffffff")])
    style.configure("Treeview", background=FIELD, fieldbackground=FIELD, foreground=FG,
                    rowheight=26, bordercolor=PANEL)
    style.configure("Treeview.Heading", background=PANEL, foreground=FG, relief="flat", font=("Segoe UI", 10, "bold"))
    style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "#ffffff")])
    style.map("Treeview.Heading", background=[("active", ACCENT)])
    style.configure("Vertical.TScrollbar", background=PANEL, troughcolor=BG, bordercolor=BG, arrowcolor=FG)
    return style


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Tahmin Pro")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1380, sw - 60), min(900, sh - 100)
        self.geometry(f"{w}x{h}+10+10")
        self.minsize(900, 600)
        apply_dark_theme(self)

        self.matches = None
        self.last_data_date = None
        self.models = {}
        self.rest_index = {}
        self.rows = []
        self.view = []
        self.queue = queue.Queue()
        self.sort_mode = tk.StringVar(value="Güvenilirliğe göre")
        self.show_all = tk.BooleanVar(value=True)
        self.provider = tk.StringVar(value="NVIDIA")
        self.model = tk.StringVar(value=PROVIDERS["NVIDIA"]["model"])
        self.history_day = tk.StringVar(value="")

        self._build_ui()
        self.after(100, self._poll)
        self._set_busy("Veriler yükleniyor...")
        self._run(self._job_load, self._on_loaded)

    # ----- arka plan -----
    def _run(self, func, callback):
        def worker():
            try:
                result, err = func(), None
            except Exception as e:
                result, err = None, e
            self.queue.put((callback, result, err))
        threading.Thread(target=worker, daemon=True).start()

    def _poll(self):
        try:
            while True:
                cb, res, err = self.queue.get_nowait()
                cb(res, err)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _job_load(self):
        log = []
        matches = load_all_matches(log)
        models = fit_all(matches)
        rest_index = build_rest_index(matches)
        EXTRA["absences"], EXTRA["squads"] = load_extra_data()
        removed = dedupe_saved()
        if removed:
            log.append(f"{removed} çift kayıt temizlendi.")
        return matches, models, rest_index, log

    def _on_loaded(self, result, err):
        self._set_idle()
        if err:
            self.status.set(f"Veri hatası: {err}")
            messagebox.showerror("Veri hatası", str(err))
            return
        self.matches, self.models, self.rest_index, log = result
        self.last_data_date = self.matches["date"].max()
        msg = f"Hazır. {len(self.matches)} maç yüklendi. Son maç verisi: {self.last_data_date.date()}."
        if log:
            msg += "  Uyarılar: " + " | ".join(log)
        self.status.set(msg)
        self._refresh_history_days()

    def _job_predict(self, leagues):
        fixtures, notes = [], []
        state = None
        cups = [lg for lg in leagues if lg in API_COMPS and FOOTBALL_API_KEY and cup_needs_download(lg)]
        models, matches, rest_index = self.models, self.matches, self.rest_index
        if cups:
            log = []
            download_api_competitions(log, cups)
            notes += log
            matches = load_all_matches(log)
            models = fit_all(matches)
            rest_index = build_rest_index(matches)
            state = (matches, models, rest_index)
        for lg in leagues:
            try:
                got = fetch_fixtures(lg)
                if not got:
                    notes.append(f"{LEAGUES[lg]['name']}: önümüzdeki 7 günde maç bulunamadı (API boş döndü)")
                fixtures += got
            except Exception as e:
                notes.append(f"{LEAGUES[lg]['name']}: {e}")
        rows, unknown = build_rows(models, matches, fixtures, rest_index)
        return rows, notes, unknown, state

    def _on_predicted(self, result, err):
        self._set_idle()
        if err:
            self.status.set(f"Tahmin hatası: {err}")
            messagebox.showerror("Tahmin hatası", str(err))
            return
        rows, notes, unknown, state = result
        if state:
            self.matches, self.models, self.rest_index = state
            self.last_data_date = self.matches["date"].max()
        self.rows = rows
        self._fill_tree()
        if not rows:
            text = "Önümüzdeki 7 günde hesaplanabilir maç bulunamadı."
        else:
            text = f"{len(rows)} maç hesaplandı. Güvenilirliğe göre sıralandı."
            first = pd.Timestamp(min(r["date"] for r in rows))
            gap = (first - self.last_data_date).days if self.last_data_date is not None else 0
            if gap > 14:
                text += (f"  NOT: Son maç verisi {self.last_data_date.date()}, ilk maç {first.date()}. "
                         "Aradaki maçlar veri setinde yoksa sonuçlar güncellenmeli.")
            elif gap > 3:
                text += f"  Son maç verisi {self.last_data_date.date()} (aradaki gün milli ara olabilir)."
        if notes:
            text += "  Uyarı: " + " | ".join(notes)
        if unknown:
            text += (f"  Geçmiş verisi olmayan maç: {len(unknown)} ({', '.join(unknown[:3])})."
                     " Kupa geçmişi API'den indirilemedi olabilir, yukarıdaki uyarıya bak.")
        self.status.set(text)

    def _job_llm(self, row, provider, model):
        return ask_llm(provider, model, match_prompt(row))

    def _on_llm(self, result, err):
        self._set_idle()
        if err:
            self.status.set(f"LLM hatası: {err}")
            messagebox.showerror("LLM hatası", str(err))
            return
        self.detail.insert("end", "\n\n--- LLM ANALİZİ ---\n" + result + "\n")
        self.detail.see("end")
        self.status.set("LLM analizi tamamlandı.")

    def _job_models(self, provider):
        return list_models(provider)

    def _on_models(self, provider, result, err):
        self._set_idle()
        if err:
            self.status.set(f"Model listesi alınamadı: {err}")
            messagebox.showerror("Model listesi hatası", str(err))
            return
        PROVIDERS[provider]["suggestions"] = result
        self.model_box.configure(values=result)
        if result and not self.model.get().strip():
            self.model.set(result[0])
        self.status.set(f"{provider}: {len(result)} model listelendi.")

    # ----- arayüz -----
    def _build_ui(self):
        self.status = tk.StringVar(value="")
        bar = tk.Label(self, textvariable=self.status, anchor="w", bg=PANEL, fg=MUTED, padx=10, pady=4,
                       wraplength=1200, justify="left")
        bar.pack(fill="x", side="bottom")

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        self.tab_pred = ttk.Frame(nb)
        self.tab_hist = ttk.Frame(nb)
        nb.add(self.tab_pred, text="Tahminler")
        nb.add(self.tab_hist, text="Geçmiş (tarihe göre)")
        self._build_predictions_tab(self.tab_pred)
        self._build_history_tab(self.tab_hist)

    def _build_predictions_tab(self, parent):
        top = ttk.LabelFrame(parent, text="Lig seçimi ve işlemler")
        top.pack(fill="x", padx=6, pady=(6, 4))
        self.league_vars = {}
        for code, cfg in LEAGUES.items():
            var = tk.BooleanVar(value=True)
            self.league_vars[code] = var
            ttk.Checkbutton(top, text=cfg["name"], variable=var).pack(side="left", padx=8, pady=6)

        self.btn_predict = ttk.Button(top, text="Önümüzdeki 7 Günü Tahmin Et",
                                      style="Accent.TButton", command=self._on_predict_click)
        self.btn_predict.pack(side="right", padx=8, pady=6)
        self.btn_save = ttk.Button(top, text="Tahminleri Kaydet", command=self._on_save_click)
        self.btn_save.pack(side="right", padx=4, pady=6)
        sort_box = ttk.Combobox(top, textvariable=self.sort_mode, state="readonly", width=20,
                                values=["Güvenilirliğe göre", "Piyasa farkına göre"])
        sort_box.pack(side="right", padx=4)
        sort_box.bind("<<ComboboxSelected>>", lambda _e: self._fill_tree())
        ttk.Label(top, text="Sıralama:").pack(side="right", padx=(8, 2))

        paned = tk.PanedWindow(parent, orient="vertical", bg=BG, sashwidth=8, sashrelief="flat", bd=0)
        paned.pack(fill="both", expand=True, padx=6, pady=4)

        table_frame = ttk.LabelFrame(paned, text="Maçlar (sürükleyerek boyutlandır)")
        cols = ("lig", "tarih", "mac", "tahmin", "ev", "ber", "dep", "xg", "ust", "piy", "fark", "guv")
        heads = {"lig": ("Lig", 120), "tarih": ("Tarih", 115), "mac": ("Maç", 250),
                 "tahmin": ("Tahmin", 150), "ev": ("Ev %", 60), "ber": ("Ber %", 60),
                 "dep": ("Dep %", 60), "xg": ("Beklenen gol", 100), "ust": ("2.5 Üst %", 80),
                 "piy": ("Piyasa %", 80),
                 "fark": ("Fark (pp)", 85), "guv": ("Güvenilirlik", 100)}
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=9)
        for c in cols:
            text, width = heads[c]
            self.tree.heading(c, text=text)
            self.tree.column(c, width=width, anchor="w" if c == "mac" else "center")
        self.tree.tag_configure("high", foreground=GOOD)
        self.tree.tag_configure("low", foreground=MUTED)
        self.tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        sb.pack(side="right", fill="y", pady=8, padx=(0, 8))
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        bottom = ttk.LabelFrame(paned, text="Maç detayı ve LLM analizi")
        ctrl = ttk.Frame(bottom)
        ctrl.pack(fill="x", padx=8, pady=6)
        ttk.Label(ctrl, text="Sağlayıcı:").pack(side="left")
        prov = ttk.Combobox(ctrl, textvariable=self.provider, values=list(PROVIDERS), state="readonly", width=9)
        prov.pack(side="left", padx=6)
        prov.bind("<<ComboboxSelected>>", self._on_provider_change)
        ttk.Label(ctrl, text="Model:").pack(side="left", padx=(10, 0))
        self.model_box = ttk.Combobox(ctrl, textvariable=self.model, values=PROVIDERS["NVIDIA"]["suggestions"], width=40)
        self.model_box.pack(side="left", padx=6)
        self.btn_models = ttk.Button(ctrl, text="Modelleri Getir", command=self._on_models_click)
        self.btn_models.pack(side="left", padx=4)
        self.btn_llm = ttk.Button(ctrl, text="Seçili maçı LLM ile analiz et", command=self._on_llm_click)
        self.btn_llm.pack(side="left", padx=10)

        text_frame = ttk.Frame(bottom)
        text_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.detail = tk.Text(text_frame, wrap="word", height=8, font=("Segoe UI", 10),
                              bg=FIELD, fg=FG, insertbackground=FG, relief="flat", padx=8, pady=6)
        dsb = ttk.Scrollbar(text_frame, orient="vertical", command=self.detail.yview)
        self.detail.configure(yscrollcommand=dsb.set)
        dsb.pack(side="right", fill="y")
        self.detail.pack(side="left", fill="both", expand=True)
        self.detail.insert("end", "Bir maç seç. Olasılıklar, dinlenme, form ve piyasa karşılaştırması burada görünür.")

        paned.add(table_frame, minsize=160, stretch="always")
        paned.add(bottom, minsize=170, stretch="never")

    def _build_history_tab(self, parent):
        top = ttk.LabelFrame(parent, text="Kayıtlı tahminler")
        top.pack(fill="x", padx=6, pady=(6, 4))
        ttk.Label(top, text="Kayıt günü:").pack(side="left", padx=(10, 4), pady=6)
        self.day_box = ttk.Combobox(top, textvariable=self.history_day, state="readonly", width=14)
        self.day_box.pack(side="left", padx=4)
        self.day_box.bind("<<ComboboxSelected>>", lambda _e: self._load_history())
        ttk.Button(top, text="Sonuçları güncelle", command=self._on_update_results).pack(side="left", padx=8)
        self.btn_fetch = ttk.Button(top, text="Seçili liglerin sonuçlarını indir", style="Accent.TButton",
                                    command=self._on_fetch_results)
        self.btn_fetch.pack(side="left", padx=4)
        self.dl_vars = {}
        for code, cfg in LEAGUES.items():
            v = tk.BooleanVar(value=code in FD_TO_LEAGUE.values())
            self.dl_vars[code] = v
            ttk.Checkbutton(top, text=cfg["name"], variable=v).pack(side="left", padx=3)
        self.btn_search = ttk.Button(top, text="Web'de sonuç ara (Groq)", command=self._on_search_click)
        self.btn_search.pack(side="left", padx=4)
        self.hide_done = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Sonuçlananları gizle", variable=self.hide_done,
                        command=self._load_history).pack(side="left", padx=6)
        ttk.Button(top, text="Seçili günü sil", command=self._on_delete_day).pack(side="left", padx=4)
        self.acc_label = ttk.Label(top, text="")
        self.acc_label.pack(side="left", padx=12)

        frame = ttk.LabelFrame(parent, text="Seçilen güne ait tahminler")
        frame.pack(fill="both", expand=True, padx=6, pady=4)
        self._build_search_panel(parent)
        cols = ("kayit", "lig", "tarih", "mac", "tahmin", "guv", "piy", "fark", "skor", "sonuc")
        heads = {"kayit": ("Kayıt", 140), "lig": ("Lig", 120), "tarih": ("Maç tarihi", 120),
                 "mac": ("Maç", 240), "tahmin": ("Tahmin", 150), "guv": ("Güvenilirlik", 95),
                 "piy": ("Piyasa %", 80), "fark": ("Fark (pp)", 80), "skor": ("Gerçek skor", 90),
                 "sonuc": ("Doğru mu", 90)}
        self.htree = ttk.Treeview(frame, columns=cols, show="headings", height=8)
        for c in cols:
            text, width = heads[c]
            self.htree.heading(c, text=text)
            self.htree.column(c, width=width, anchor="w" if c == "mac" else "center")
        self.htree.tag_configure("ok", foreground=GOOD)
        self.htree.tag_configure("bad", foreground=BAD)
        self.htree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.htree.yview)
        sb.pack(side="right", fill="y", pady=8, padx=(0, 8))
        self.htree.configure(yscrollcommand=sb.set)

    def _build_search_panel(self, parent):
        gem = ttk.LabelFrame(parent, text="Web araması sonuçları (onay bekliyor). Kaynağa çift tıkla, seçilenleri onayla")
        gem.pack(fill="both", expand=False, padx=6, pady=(0, 6))
        bar = ttk.Frame(gem)
        bar.pack(fill="x", padx=8, pady=4)
        self.gem_info = ttk.Label(bar, text="Henüz arama yapılmadı.")
        self.gem_info.pack(side="left")
        ttk.Button(bar, text="Seçilenleri onayla ve kaydet", style="Accent.TButton",
                   command=self._on_gem_confirm).pack(side="right", padx=4)
        ttk.Button(bar, text="Hepsini seç / kaldır", command=self._on_gem_toggle_all).pack(side="right", padx=4)
        ttk.Button(bar, text="Listeyi temizle", command=self._on_gem_clear).pack(side="right", padx=4)

        cols = ("sec", "lig", "tarih", "mac", "skor", "tahmin", "durum", "kaynak")
        heads = {"sec": ("Seç", 50), "lig": ("Lig", 120), "tarih": ("Tarih", 90), "mac": ("Maç", 240),
                 "skor": ("Skor", 70), "tahmin": ("Kayıtlı tahmin", 100), "durum": ("Veriyle durum", 170),
                 "kaynak": ("Kaynak (çift tıkla)", 330)}
        wrap = ttk.Frame(gem)
        wrap.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        self.gem_tree = ttk.Treeview(wrap, columns=cols, show="headings", height=6, selectmode="extended")
        for c in cols:
            self.gem_tree.heading(c, text=heads[c][0])
            self.gem_tree.column(c, width=heads[c][1], anchor="w" if c in ("mac", "kaynak") else "center")
        self.gem_tree.tag_configure("bad", foreground=BAD)
        self.gem_tree.tag_configure("ok", foreground=GOOD)
        self.gem_tree.pack(side="left", fill="both", expand=True)
        gsb = ttk.Scrollbar(wrap, orient="vertical", command=self.gem_tree.yview)
        gsb.pack(side="right", fill="y")
        self.gem_tree.configure(yscrollcommand=gsb.set)
        self.gem_tree.bind("<Double-1>", self._on_gem_open)
        self.gem_items = []

    def _gem_fill(self):
        self.gem_tree.delete(*self.gem_tree.get_children())
        for i, it in enumerate(self.gem_items):
            srcs = ", ".join(x["site"] or _domain(x["url"]) for x in it["srcs"][:2]) or "kaynak yok"
            tag = "ok" if it["ok"] else "bad"
            self.gem_tree.insert("", "end", iid=str(i), tags=(tag,), values=(
                "[x]" if it["sec"] else "[ ]", LEAGUES[it["lig"]]["name"], it["tarih"],
                f"{it['ev']} - {it['dep']}", it["skor"], "var" if it["pred"] else "-",
                it["durum"] + ("" if it["domains"] >= 2 else " / tek kaynak"),
                srcs + "  (" + (it["srcs"][0]["url"] if it["srcs"] else "") + ")"))
        # Tablodaki vurgu, "sec" durumunu yansıtsın (tek doğru kaynak)
        self.gem_tree.selection_set([str(i) for i, it in enumerate(self.gem_items) if it["sec"]])
        n_ok = sum(1 for it in self.gem_items if it["ok"])
        n_bad = sum(1 for it in self.gem_items if not it["ok"])
        self.gem_info.configure(text=f"{len(self.gem_items)} sonuç: {n_ok} doğrulanmış yeni, {n_bad} çelişki/tek kaynak")

    def _on_gem_toggle_all(self):
        if not self.gem_items:
            return
        target = not all(it["sec"] for it in self.gem_items)
        for it in self.gem_items:
            it["sec"] = target
        self._gem_fill()

    def _on_gem_clear(self):
        self.gem_items = []
        self._gem_fill()
        self.gem_info.configure(text="Liste temizlendi.")

    def _on_gem_open(self, _event=None):
        sel = self.gem_tree.selection()
        if not sel:
            return
        it = self.gem_items[int(sel[0])]
        if it["srcs"]:
            import webbrowser
            webbrowser.open(it["srcs"][0]["url"])

    def _on_gem_confirm(self):
        # Web araması satırında kutuyu işaretle/kaldır: seçim değişince tabloyu yenile
        self._sync_gem_selection()
        chosen = [it for it in self.gem_items if it["sec"]]
        if not chosen:
            messagebox.showinfo("Bilgi", "Kaydedilecek sonuç seçili değil.")
            return
        bad = [it for it in chosen if not it["ok"]]
        if bad:
            names = ", ".join(f"{it['ev']}-{it['dep']}" for it in bad)
            if not messagebox.askyesno("Uyarı", f"Seçilenler arasında doğrulanmamış sonuç var:\n{names}\n\nYine de kaydedilsin mi?"):
                return
        self._set_busy(f"{len(chosen)} sonuç kaydediliyor ve güncelleniyor...")
        self._run(lambda: self._job_confirm(chosen), self._on_confirmed)

    def _sync_gem_selection(self):
        # Tek tıkla satırın seçim durumunu değiştirmek için: Boşluk tuşu ya da çift tık yerine
        # seçili satırlar "sec" olarak işaretlenir
        selected = set(int(i) for i in self.gem_tree.selection())
        for i, it in enumerate(self.gem_items):
            it["sec"] = i in selected
        self._gem_fill()

    def _on_provider_change(self, _event=None):
        cfg = PROVIDERS[self.provider.get()]
        self.model.set(cfg["model"])
        self.model_box.configure(values=cfg["suggestions"])

    def _set_busy(self, text):
        self.status.set(text)
        for b in (self.btn_predict, self.btn_llm, self.btn_models, self.btn_save):
            b.state(["disabled"])
        self.config(cursor="watch")

    def _set_idle(self):
        for b in (self.btn_predict, self.btn_llm, self.btn_models, self.btn_save):
            b.state(["!disabled"])
        self.config(cursor="")

    # ----- tahmin sekmesi -----
    def _on_predict_click(self):
        leagues = [c for c, v in self.league_vars.items() if v.get()]
        if not leagues:
            messagebox.showwarning("Uyarı", "En az bir lig seç.")
            return
        if self.matches is None:
            messagebox.showwarning("Uyarı", "Veriler henüz yüklenmedi.")
            return
        self._set_busy("Fikstür alınıyor, gerekirse kupa geçmişi indiriliyor, tahminler hesaplanıyor...")
        self._run(lambda: self._job_predict(leagues), self._on_predicted)

    def _sorted_rows(self):
        if self.sort_mode.get() == "Piyasa farkına göre":
            key = lambda r: r["edge"] if r.get("edge") is not None else -9.0
        else:
            key = lambda r: r["reliability"]
        return sorted(self.rows, key=key, reverse=True)

    def _fill_tree(self):
        self.view = self._sorted_rows()
        self.tree.delete(*self.tree.get_children())
        for idx, r in enumerate(self.view):
            piy = f"{r['market_pick_p']*100:.1f}" if r.get("market_pick_p") is not None else "-"
            fark = f"{r['edge']*100:+.1f}" if r.get("edge") is not None else "-"
            tag = "high" if r["reliability"] >= 60 else "low"
            self.tree.insert("", "end", iid=str(idx), tags=(tag,), values=(
                LEAGUES[r["league"]]["name"], r["date"], f"{r['home']} - {r['away']}",
                r["pick"], f"{r['p_home']*100:.1f}", f"{r['p_draw']*100:.1f}", f"{r['p_away']*100:.1f}",
                f"{r['home_xg']:.1f} - {r['away_xg']:.1f}", f"{r['over25']*100:.0f}",
                piy, fark, f"{r['reliability']:.0f}"))

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        r = self.view[int(sel[0])]
        lines = [
            f"{LEAGUES[r['league']]['name']} | {r['date']}",
            f"{r['home']} - {r['away']}",
            "",
            f"Tahmin: {r['pick']}   Güvenilirlik: {r['reliability']:.0f}/100",
            f"Ev %{r['p_home']*100:.1f} | Beraberlik %{r['p_draw']*100:.1f} | Deplasman %{r['p_away']*100:.1f}",
            f"Beklenen gol: {r['home_xg']:.2f} - {r['away_xg']:.2f}",
            f"2.5 üst: %{r['over25']*100:.1f} | KG Var: %{r['btts']*100:.1f}",
            f"Dinlenme: ev {r['rest_h']:.0f} gün, deplasman {r['rest_a']:.0f} gün",
            f"Son 5 maç - ev: {r['form_h']} | deplasman: {r['form_a']}",
            f"Veri: ev {r['games_h']} maç, deplasman {r['games_a']} maç",
        ] + extra_lines(r)
        if r.get("market"):
            lines.append(f"Piyasa: Ev %{r['market'][0]*100:.1f} | Ber %{r['market'][1]*100:.1f} | Dep %{r['market'][2]*100:.1f}")
            lines.append(f"Model - piyasa farkı (seçilen tahmin): {r['edge']*100:+.1f} puan")
        else:
            lines.append("Piyasa oranı yok.")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", "\n".join(lines) + "\n")

    def _on_save_click(self):
        if not self.rows:
            messagebox.showinfo("Bilgi", "Önce tahminleri hesapla.")
            return
        n = save_predictions(self.rows)
        self._refresh_history_days()
        self.status.set(f"{n} tahmin kaydedildi (bugünün tarihi ile).")

    def _on_llm_click(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Bilgi", "Önce tablodan bir maç seç.")
            return
        provider, model = self.provider.get(), self.model.get().strip()
        if not model:
            messagebox.showwarning("Uyarı", "Bir model adı gir veya 'Modelleri Getir' ile listeden seç.")
            return
        if not PROVIDERS[provider]["key"]:
            messagebox.showerror("Anahtar eksik", key_missing_message(provider))
            return
        row = self.view[int(sel[0])]
        self._set_busy(f"{provider} ({model}) analiz yapıyor...")
        self._run(lambda: self._job_llm(row, provider, model), self._on_llm)

    def _on_models_click(self):
        provider = self.provider.get()
        if not PROVIDERS[provider]["key"]:
            messagebox.showerror("Anahtar eksik", key_missing_message(provider))
            return
        self._set_busy(f"{provider} model listesi alınıyor...")
        self._run(lambda: self._job_models(provider), lambda res, err: self._on_models(provider, res, err))

    # ----- geçmiş sekmesi -----
    def _refresh_history_days(self):
        days = saved_days()
        self.day_box.configure(values=days)
        if days and not self.history_day.get():
            self.history_day.set(days[0])
        self._load_history()

    def _load_history(self):
        day = self.history_day.get()
        self.htree.delete(*self.htree.get_children())
        if day:
            for i, r in enumerate(saved_for_day(day)):
                (created, mdate, lg, home, away, pick, ph, pd_, pa, rel, piy, edge, score, correct) = r
                if self.hide_done.get() and correct is not None:
                    continue
                sonuc = "-" if correct is None else ("Doğru" if correct else "Yanlış")
                tag = "ok" if correct == 1 else ("bad" if correct == 0 else "")
                self.htree.insert("", "end", tags=(tag,) if tag else (), values=(
                    created, LEAGUES[lg]["name"], mdate, f"{home} - {away}", pick,
                    f"{rel:.0f}", f"{piy*100:.1f}" if piy is not None else "-",
                    f"{edge*100:+.1f}" if edge is not None else "-",
                    score or "-", sonuc))
        n, c = accuracy_summary(day or None)
        if n:
            self.acc_label.configure(text=f"Sonuçlanan {n} tahmin, doğru {c} (%{c/n*100:.1f})")
        else:
            self.acc_label.configure(text="Henüz sonuçlanan tahmin yok")

    def _on_search_click(self):
        if not GROQ_API_KEY:
            messagebox.showerror("Anahtar eksik", "GROQ_API_KEY .env dosyasında yok.")
            return
        today = pd.Timestamp.now(tz=TZ_TR).tz_localize(None).normalize()
        pend = pending_matches()
        # Sonucu bekleyen, tarihi geçmiş en eski kayıt ile son 7 günün başlangıcından erken olanı al.
        # Veri dosyasının son tarihi bugün olsa bile, o aralıktaki sonuçlar yine kontrol edilir.
        past_dates = [pd.Timestamp(str(md)[:10]) for _, md, *_ in pend if pd.Timestamp(str(md)[:10]) <= today]
        start = today - pd.Timedelta(days=7)
        if past_dates:
            start = min(start, min(past_dates))
        start = max(start, today - pd.Timedelta(days=21))
        d_from, d_to = start.strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")
        self._set_busy(f"Groq {d_from} - {d_to} arasındaki maç sonuçlarını web'de arıyor, birkaç dakika sürebilir...")
        self.btn_search.state(["disabled"])
        existing = build_existing(self.matches)
        self._run(lambda: web_find_results(d_from, d_to, pend, existing), self._on_search_items)

    def _on_search_items(self, result, err):
        self._set_idle()
        self.btn_search.state(["!disabled"])
        if err:
            self.status.set(f"Arama hatası: {err}")
            messagebox.showerror("Arama hatası", str(err))
            return
        if not result:
            info = (f"Model {SEARCH_DEBUG.get('count', '?')} öğe döndürdü, "
                    f"{SEARCH_DEBUG.get('valid', 0)} tanesi geçerli. ")
            if SEARCH_DEBUG.get("dropped"):
                info += "Atılanlar: " + " | ".join(SEARCH_DEBUG["dropped"][:3]) + ". "
            self.status.set("Arama sonuç bulamadı. " + info)
            messagebox.showinfo("Arama sonucu", info + "\n\nModel yanıtı (başı):\n" + SEARCH_DEBUG.get("raw", "")[:400])
            return
        self.gem_items = result
        self._gem_fill()
        self.status.set(f"Arama {len(result)} sonuç buldu. Sonuçlanmış listesinin altındaki panelden kontrol et.")
        self._load_history()

    def _job_confirm(self, chosen):
        write_manual_results(chosen)
        log = []
        matches = load_all_matches(log)
        models = fit_all(matches)
        rest_index = build_rest_index(matches)
        updated = update_results(matches)
        return len(chosen), updated, matches, models, rest_index, log

    def _on_confirmed(self, result, err):
        self._set_idle()
        if err:
            self.status.set(f"Kayıt hatası: {err}")
            messagebox.showerror("Kayıt hatası", str(err))
            return
        n, updated, matches, models, rest_index, log = result
        self.matches, self.models, self.rest_index = matches, models, rest_index
        self.last_data_date = matches["date"].max()
        self.gem_items = [it for it in self.gem_items if not it["sec"]]   # onaylananlar listeden çıkar
        self._gem_fill()
        self._load_history()
        msg = f"{n} sonuç manuel dosyaya yazıldı, {updated} tahmin güncellendi."
        if log:
            msg += "  Uyarı: " + " | ".join(log)
        self.status.set(msg)

    def _job_fetch_results(self, sel):
        log = []
        ok = download_api_domestic(log, sel) if any(c in FD_TO_LEAGUE.values() for c in sel) else 0
        download_api_competitions(log, [c for c in sel if c in API_COMPS])
        matches = load_all_matches(log)
        models = fit_all(matches)
        rest_index = build_rest_index(matches)
        EXTRA["absences"], EXTRA["squads"] = load_extra_data()
        updated = update_results(matches)
        return ok, updated, matches, models, rest_index, log

    def _on_fetch_results(self, _event=None):
        sel = [c for c, v in self.dl_vars.items() if v.get()]
        if not sel:
            messagebox.showwarning("Uyarı", "İndirilecek en az bir lig seç.")
            return
        self._set_busy("Seçili liglerin sonuçları indiriliyor...")
        self.btn_fetch.state(["disabled"])
        self._run(lambda: self._job_fetch_results(sel), self._on_fetched)

    def _on_fetched(self, result, err):
        self._set_idle()
        self.btn_fetch.state(["!disabled"])
        if err:
            self.status.set(f"Güncelleme hatası: {err}")
            messagebox.showerror("Güncelleme hatası", str(err))
            return
        ok, updated, matches, models, rest_index, log = result
        self.matches, self.models, self.rest_index = matches, models, rest_index
        self.last_data_date = matches["date"].max()
        self.gem_items = []   # eski web arama listesi artık geçersiz
        self._gem_fill()
        self.gem_info.configure(text="Henüz arama yapılmadı.")
        self._load_history()
        msg = f"{ok} lig dosyası indirildi. {updated} tahmin için sonuç güncellendi."
        if log:
            msg += "  Uyarı: " + " | ".join(log)
        self.status.set(msg)

    def _on_delete_day(self):
        day = self.history_day.get()
        if not day:
            return
        if not messagebox.askyesno("Sil", f"{day} gününe ait tüm kayıtlı tahminler silinsin mi?"):
            return
        import shutil
        if DB_PATH.exists():
            shutil.copy(DB_PATH, DB_PATH.with_suffix(".db.yedek"))   # geri alınabilsin diye yedek
        with db_connect() as con:
            con.execute("DELETE FROM predictions WHERE created_day=?", (day,))
        self.history_day.set("")
        self._refresh_history_days()
        self.status.set(f"{day} kayıtları silindi (yedek: {DB_PATH.name}.yedek).")

    def _on_update_results(self):
        if self.matches is None:
            messagebox.showwarning("Uyarı", "Veriler henüz yüklenmedi.")
            return
        updated = update_results(self.matches)
        self._load_history()
        self.status.set(f"{updated} tahmin için sonuç güncellendi.")


if __name__ == "__main__":
    App().mainloop()
