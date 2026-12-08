#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Geriye dönük test: cutoff tarihinden önceki verilerle eğitilir, sonraki maçlar tahmin edilir.
Gol-only model, gol+şut modeli ve dinlenme etkisi karşılaştırılır. Bahis piyasasıyla kıyaslanır.

Kullanım: python backtest.py            (cutoff 2025-08-01 ve 2026-08-01)
          python backtest.py 2026-08-01
"""
import sys
import math
import warnings
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
import tahmin_pro as t  # aynı veri ve model katmanı


def evaluate(matches, rest_index, cutoff, alpha, beta):
    train = matches[matches["date"] < cutoff]
    test = matches[(matches["date"] >= cutoff) & matches["oH"].notna() & matches["oD"].notna() & matches["oA"].notna()]
    models = t.fit_all(train, alpha=alpha)
    ll_model, ll_market, hit_model, hit_market, n = [], [], [], [], 0
    for _, r in test.iterrows():
        m = models.get(r["league"])
        if m is None:
            continue
        rh = t.rest_days(rest_index, r["league"], r["home"], r["date"])
        ra = t.rest_days(rest_index, r["league"], r["away"], r["date"])
        p = t.predict_match(m, r["home"], r["away"], rest_diff=rh - ra, beta=beta)
        mk = t.market_probs([r["oH"], r["oD"], r["oA"]])
        if p is None or mk is None:
            continue
        y = 0 if r["hg"] > r["ag"] else (1 if r["hg"] == r["ag"] else 2)
        mp = [p["p_home"], p["p_draw"], p["p_away"]]
        ll_model.append(-math.log(max(mp[y], 1e-9)))
        ll_market.append(-math.log(max(mk[y], 1e-9)))
        hit_model.append(int(int(np.argmax(mp)) == y))
        hit_market.append(int(int(np.argmax(mk)) == y))
        n += 1
    if n == 0:
        return None
    return {"n": n, "ll_model": np.mean(ll_model), "acc_model": np.mean(hit_model),
            "ll_market": np.mean(ll_market), "acc_market": np.mean(hit_market)}


def main():
    log = []
    matches = t.load_all_matches(log)
    rest_index = t.build_rest_index(matches)
    cutoffs = [pd.Timestamp(sys.argv[1])] if len(sys.argv) > 1 else [pd.Timestamp("2025-08-01"), pd.Timestamp("2026-08-01")]
    for c in cutoffs:
        print(f"\n=== Cutoff {c.date()} ===")
        print(f"{'Ayar':<28}{'Maç':>6}{'Log-loss':>11}{'Doğruluk':>10}")
        for alpha in (0.0, 0.5, 1.0):
            for beta in (0.0, 0.01, 0.02):
                res = evaluate(matches, rest_index, c, alpha, beta)
                if res is None:
                    print("Test maçı yok.")
                    break
                label = f"şut ağırlığı {alpha:.1f}, dinlenme {beta:.2f}"
                print(f"{label:<28}{res['n']:>6}{res['ll_model']:>11.4f}{res['acc_model']:>10.3f}")
        print(f"{'Bahis piyasası':<28}{'':>6}{res['ll_market']:>11.4f}{res['acc_market']:>10.3f}")
    print("\nDüşük log-loss daha iyidir. Piyasa satırı kıyas noktasıdır.")


if __name__ == "__main__":
    main()
