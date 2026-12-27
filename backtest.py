"""
Backtest du scoring CryptoPassport.

Rejoue l'historique (token_snapshots + events) pour verifier si les signaux
reconstructibles (risque, momentum, liquidite, holders) predisent réellement
les rendements futurs des tokens.

Limites assumées :
- Biais de survie : seuls les tokens historises (snapshots) sont testes ;
  les rugs expresses n'ont pas d'historique de prix.
- Le score complet n'est pas reconstruisable (status/concentration absents de
  l'historique) ; on testee les 4 composants disponibles (~75/100 pts du score).
"""
import argparse
import bisect
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta

import requests

from cryptopassport_tool import SUPABASE_URL, HEADERS


def page(table, select, order, cap, extra=None):
    rows, offset = [], 0
    while len(rows) < cap:
        params = {"select": select, "order": order,
                  "limit": min(1000, cap - len(rows)), "offset": offset}
        if extra:
            params.update(extra)
        r = requests.get(f"{SUPABASE_URL}/{table}", params=params,
                         headers=HEADERS, timeout=60)
        r.raise_for_status()
        d = r.json()
        if not d:
            break
        rows.extend(d)
        offset += len(d)
        if len(d) < min(1000, cap):
            break
    return rows


def parse_ts(s):
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def rank(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    rx, ry = rank(xs), rank(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    cov = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    sx = math.sqrt(sum((v - mx) ** 2 for v in rx))
    sy = math.sqrt(sum((v - my) ** 2 for v in ry))
    return cov / (sx * sy) if sx * sy else None


def _median(vals):
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return None
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2


def quintile_means(points, key, horizon):
    """Mediane du rendement avant par quintile de `key` (robuste aux outliers)."""
    data = [(p[key], p[horizon]) for p in points
            if p.get(key) is not None and p.get(horizon) is not None]
    if len(data) < 25:
        return None
    data.sort(key=lambda x: x[0])
    n = len(data)
    out = []
    for q in range(5):
        chunk = data[q * n // 5:(q + 1) * n // 5]
        out.append(_median([c[1] for c in chunk]) * 100)
    return out


def main():
    ap = argparse.ArgumentParser(description="Backtest du scoring CryptoPassport")
    ap.add_argument("--snap-cap", type=int, default=90000, help="max snapshots a charger")
    ap.add_argument("--event-cap", type=int, default=40000, help="max events risque a charger")
    ap.add_argument("--min-snaps", type=int, default=15, help="snapshots minimum par token")
    ap.add_argument("--lookback-h", type=float, default=1.0, help="fenetre momentum (heures)")
    ap.add_argument("--horizons", default="1,3,6", help="horizons (heures) separes par virgule")
    args = ap.parse_args()
    horizons = [int(h) for h in args.horizons.split(",")]

    print("[*] Chargement des snapshots...")
    snaps = page("token_snapshots", "mint,ts,price,liquidity,holders",
                 "id.asc", args.snap_cap)
    by_mint = defaultdict(list)
    for s in snaps:
        if s.get("price"):
            by_mint[s["mint"]].append(s)
    for m in by_mint:
        by_mint[m].sort(key=lambda x: x["ts"])
    print(f"[+] {len(snaps)} snapshots, {len(by_mint)} tokens")

    print("[*] Chargement des events de risque (risk_upgrade)...")
    events = page("events", "mint,created_at,payload", "created_at.asc",
                  args.event_cap, extra={"type": "eq.risk_upgrade"})
    risk_by_mint = defaultdict(list)
    for e in events:
        sc = (e.get("payload") or {}).get("score")
        ts = parse_ts(e.get("created_at"))
        if sc is not None and ts:
            risk_by_mint[e["mint"]].append((ts, sc))
    for m in risk_by_mint:
        risk_by_mint[m].sort(key=lambda x: x[0])
    print(f"[+] {len(events)} events, {len(risk_by_mint)} tokens avec score de risque")

    def risk_at(mint, t):
        """Dernier score de risque connu <= t (None si aucun)."""
        evs = risk_by_mint.get(mint)
        if not evs:
            return None
        best = None
        for ts, sc in evs:
            if ts <= t:
                best = sc
            else:
                break
        return best

    # --- Construction des points de decision (logique temporelle) ---
    points = []
    lookback = timedelta(hours=args.lookback_h)
    for mint, series in by_mint.items():
        if len(series) < args.min_snaps:
            continue
        times = [parse_ts(s["ts"]) for s in series]
        # filtre les ts non parsables en gardant les index
        valid = [(i, times[i], s) for i, s in enumerate(series)
                 if times[i] and s.get("price")]
        if len(valid) < args.min_snaps:
            continue
        vt = [v[1] for v in valid]
        vp = [v[2]["price"] for v in valid]
        for k, (i, t, s) in enumerate(valid):
            p0 = vp[k]
            # prix le plus proche dans le passe (fenetre momentum)
            past_target = t - lookback
            pi = bisect.bisect_left(vt, past_target)
            # choisir entre pi-1 et pi selon la proximite
            cand = [j for j in (pi - 1, pi) if 0 <= j < k]
            if not cand:
                continue
            j = min(cand, key=lambda x: abs((vt[x] - past_target).total_seconds()))
            p_prev = vp[j]
            if not p_prev:
                continue
            mom = p0 / p_prev - 1
            liq = s.get("liquidity") or 0
            hold = s.get("holders")
            risk = risk_at(mint, t)

            pt = {"ts": t, "risk": risk, "momentum": mom,
                  "liquidity": liq, "holders": hold}
            for h in horizons:
                target = t + timedelta(hours=h)
                fj = bisect.bisect_left(vt, target)
                if fj < len(vt):
                    pt[f"h{h}"] = vp[fj] / p0 - 1
            # score de qualite composite (plus haut = meilleur)
            if risk is not None:
                q = 0.40 * (1 - risk / 100)
                if liq > 0:
                    q += 0.30 * min(math.log1p(liq) / math.log(200000), 1)
                if hold:
                    q += 0.30 * min(hold / 2000, 1)
                pt["quality"] = q
                # philosophie RECALIBREE (comme le nouveau score_token) :
                # holders augmente (echelle log) + penalite de pump extreme
                qn = 0.35 * (1 - risk / 100)
                if liq > 0:
                    qn += 0.15 * min(math.log1p(liq) / math.log(200000), 1)
                if hold:
                    qn += 0.25 * min(math.log1p(hold) / math.log(20000), 1)
                pump = min(max(mom / 0.40, 0.0), 1.0) * 0.10
                pt["quality_new"] = qn - pump
            points.append(pt)

    print(f"[+] {len(points)} points de decision\n")
    if len(points) < 50:
        print("[!] Pas assez de points — augmente --snap-cap.")
        return

    # (signal, libelle, sens attendu pour que ca marche)
    #   "up"   : plus de valeur -> meilleur rendement  (corr positive = OK)
    #   "down" : moins de valeur -> meilleur rendement (corr negative = OK)
    SIGNALS = [
        ("risk", "Risque (score bas=bon)", "down"),
        ("momentum", "Momentum passe", "up"),
        ("liquidity", "Liquidite", "up"),
        ("holders", "Holders", "up"),
        ("quality", "QUALITE composite (ancien)", "up"),
        ("quality_new", "QUALITE recalibree (nouveau)", "up"),
    ]
    for h in horizons:
        key = f"h{h}"
        valid = [p for p in points if p.get(key) is not None]
        print(f"=== Horizon +{h}h ({len(valid)} points avec rendement futur) ===")
        for sig, label, direction in SIGNALS:
            xs = [p[sig] for p in valid if p.get(sig) is not None]
            ys = [p[key] for p in valid if p.get(sig) is not None]
            if len(xs) < 25:
                continue
            c = spearman(xs, ys)
            qm = quintile_means(valid, sig, key)
            ctxt = f"{c:+.3f}" if c is not None else "n/a"
            verdict = ""
            if c is not None:
                a = abs(c)
                force = "fort" if a >= 0.3 else "moyen" if a >= 0.15 else "faible"
                if direction == "up":
                    ok = c > 0
                else:
                    ok = c < 0
                verdict = f" [{force}] " + ("cohérent avec le sens attendu"
                                            if ok else "INVERSE (le contraire marche)")
            print(f"  {label:<24} corr={ctxt}{verdict}")
            if qm:
                bars = " ".join(f"{v:+.1f}%" for v in qm)
                print(f"  {'':<24} Q1(bas)->Q5(haut): {bars}")
        print()

    print("Lecture (medianes, robustes aux outliers) :")
    print("  - Risque: score BAS = bon -> corr NEGATIVE attendue.")
    print("  - Holders/Liq/Qualite: valeur HAUTE = bon -> corr POSITIVE attendue.")
    print("  - Momentum: si corr NEGATIVE, courir apres le pump est perdant (mean reversion).")
    print("  - |corr| < 0.15 = signal faible ; > 0.3 = exploitable.")


if __name__ == "__main__":
    main()
