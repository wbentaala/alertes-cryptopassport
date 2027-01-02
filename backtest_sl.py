"""Backtest du SL : re-simule les recommandations historiques avec
plusieurs niveaux de stop (-20/-25/-30/-40%) pour trouver le meilleur.
-20% = SL actuel ; les autres servent de comparaison.

Reutilise le moteur paper trading (meme plan d'achat/vente + trailing),
seule la distance du stop change. Limite : les recos vieilles de plus de
~2 jours n'ont plus de snapshots (retention du site) et ne sont pas
simulables. Resultat 2026-01 : -20% est optimal (meilleure moyenne et
mediane) ; l'elargir aggrave -> le probleme est l'entree, pas le stop.
"""
import statistics as st

from cryptopassport_tool import (fetch_snapshots_since, load_history,
                                 new_paper, paper_close_at, paper_pnl,
                                 paper_step)

VARIANTS = [20, 25, 30, 40]  # 20 = SL actuel ; plus larges pour comparer


def simulate(rec: dict, snapshots: list, sl_pct: int):
    entry = rec["entry_price"]
    sim = dict(rec)
    sim["sl"] = entry * (1 - sl_pct / 100)
    sim["paper"] = new_paper(entry)
    paper_step(sim, entry)  # 1ere tranche a l'entree
    for _ts, price in snapshots:
        paper_step(sim, price)
        if sim["paper"]["closed"]:
            break
    if not sim["paper"]["closed"]:
        last = snapshots[-1][1] if snapshots else entry
        paper_close_at(sim, last, "END")  # cloture forcee a la derniere valeur
    return paper_pnl(sim), sim["paper"]["closed"]


def main():
    history = load_history()
    results = {v: [] for v in VARIANTS}
    n_sim = 0
    for rec in history.get("recs", []):
        snaps = fetch_snapshots_since(rec["mint"], rec["recommended_at"])
        if len(snaps) < 10:
            continue  # pas assez de chemin de prix pour simuler
        n_sim += 1
        for v in VARIANTS:
            pnl, closed = simulate(rec, snaps, v)
            results[v].append((rec.get("symbol"), pnl, closed))

    print(f"[+] {n_sim} recos simulables (snapshots suffisants) "
          f"sur {len(history.get('recs', []))}\n")
    print(f"{'SL':<8}{'moyen':<10}{'mediane':<10}{'gagnants':<12}"
          f"{'SL touches':<12}{'meilleur':<16}{'pire':<14}")
    print("-" * 80)
    for v in VARIANTS:
        rows = results[v]
        if not rows:
            continue
        pnls = [p for _, p, _ in rows]
        sl_exits = sum(1 for _, _, c in rows if c == "SL")
        best = max(rows, key=lambda x: x[1])
        worst = min(rows, key=lambda x: x[1])
        wins = sum(1 for p in pnls if p > 0)
        print(f"-{v}%{'':<6}{st.mean(pnls):+.1f}%{'':<4}{st.median(pnls):+.1f}%{'':<4}"
              f"{wins}/{len(pnls)}{'':<8}{sl_exits:<12}"
              f"{best[0]} {best[1]:+.0f}%{'':<4}{worst[0]} {worst[1]:+.0f}%")
    print()
    print("Lecture : le meilleur SL maximise la mediane (robuste aux outliers),")
    print("pas seulement la moyenne. Verifie aussi le nb de SL touches.")


if __name__ == "__main__":
    main()
