"""Backtest des TP : re-simule les recommandations avec differentes
structures de take-profit pour trouver celle qui maximise l'esperance.

Variants :
- CURRENT : TPs propres a chaque reco (TP1 +50%, TP2 ATH, TP3 2x ATH)
- EARLY   : +25% (vendre 40%) / +60% (30%) / +150% (solde) — encaisser vite
- MID     : +35% (40%) / +90% (30%) / +200% (solde)
SL fixe a -30% partout (valide par backtest_sl).
"""
import statistics as st

from cryptopassport_tool import (fetch_snapshots_since, load_history,
                                 new_paper, paper_close_at, paper_pnl,
                                 paper_step)

VARIANTS = {
    "CURRENT": None,                    # TPs d'origine de la reco
    "EARLY": (1.25, 1.60, 2.50),
    "MID": (1.35, 1.90, 3.00),
}


def simulate(rec: dict, snapshots: list, tps):
    entry = rec["entry_price"]
    sim = dict(rec)
    sim["sl"] = entry * 0.7
    if tps:
        sim["tp1"], sim["tp2"], sim["tp3"] = (entry * f for f in tps)
    sim["paper"] = new_paper(entry)
    paper_step(sim, entry)
    for _ts, price in snapshots:
        paper_step(sim, price)
        if sim["paper"]["closed"]:
            break
    if not sim["paper"]["closed"]:
        last = snapshots[-1][1] if snapshots else entry
        paper_close_at(sim, last, "END")
    return paper_pnl(sim), sim["paper"]["closed"]


def main():
    history = load_history()
    results = {name: [] for name in VARIANTS}
    n_sim = 0
    for rec in history.get("recs", []):
        snaps = fetch_snapshots_since(rec["mint"], rec["recommended_at"])
        if len(snaps) < 10:
            continue
        n_sim += 1
        for name, tps in VARIANTS.items():
            pnl, closed = simulate(rec, snaps, tps)
            results[name].append((rec.get("symbol"), pnl, closed))

    print(f"[+] {n_sim} recos simulables\n")
    print(f"{'TP':<9}{'moyen':<10}{'mediane':<10}{'gagnants':<12}"
          f"{'TP1 touches':<13}{'meilleur':<16}{'pire':<14}")
    print("-" * 84)
    for name, rows in results.items():
        if not rows:
            continue
        pnls = [p for _, p, _ in rows]
        tp1_hits = sum(1 for _, _, c in rows if c in ("TP3", "EXIT"))
        best = max(rows, key=lambda x: x[1])
        worst = min(rows, key=lambda x: x[1])
        wins = sum(1 for p in pnls if p > 0)
        print(f"{name:<9}{st.mean(pnls):+.1f}%{'':<4}{st.median(pnls):+.1f}%{'':<4}"
              f"{wins}/{len(pnls)}{'':<8}{tp1_hits:<13}"
              f"{best[0]} {best[1]:+.0f}%{'':<4}{worst[0]} {worst[1]:+.0f}%")


if __name__ == "__main__":
    main()
