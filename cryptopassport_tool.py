import requests
import json
import math
import os
import sys
import time
import statistics
import difflib
import html
import argparse
from datetime import datetime, timedelta, timezone


def esc(s) -> str:
    """Echappe le HTML pour Telegram : les symboles/raisons peuvent contenir
    < & > qui cassent le parse_mode=HTML (message rejette avec 400)."""
    return html.escape(str(s), quote=False)

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")


def load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        # En CI, la config vient des variables d'environnement (secrets GitHub)
        print(f"[i] Pas de config.json ({CONFIG_PATH}), utilisation des variables d'env")
        return {}
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)

# API Supabase (PostgREST) reelle derivee des chunks JS du site
SUPABASE_URL = "https://realtime.demoinvest.llc/rest/v1"
ANON_KEY = ("eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9."
            "eyJpc3MiOiJzdXBhYmFzZSIsImlhdCI6MTc4OTc3NzM4MCwiZXhwIjo0OTQ1NDUwOTgwLCJyb2xlIjoiYW5vbiJ9."
            "36kfF1xPCF_Uh1hsoXXVC3uo4f0HxlKZ8vmnnDJzcOI")

HEADERS = {"apikey": ANON_KEY, "Authorization": f"Bearer {ANON_KEY}"}
DEX_URL = "https://api.dexscreener.com/tokens/v1/solana"

# risk_score: 0 = parfait, 100 = danger (cf. donnees du site)
TIER_RANK = {"clean": 0, "caution": 1, "high": 2, "danger": 3}
STATUS_RANK = {"live": 3, "inactive": 2, "dead": 1, "rugged": 0}


TOKEN_SELECT = ("mint,symbol,name,deployer,risk_score,risk_tier,status,phase,"
                "liquidity_usd,real_liq_usd,peak_liq_usd,holders,top10_pct,"
                "top1_pct,mcap,volume_h24,buys,sells,price_usd,price_now,"
                "ath_price,metrics,momentum_score,lp_burned,mint_revoked,"
                "freeze_revoked,pool_created_at,socials")


def fetch_tokens(tiers=("clean", "caution"), statuses=("live", "inactive"),
                 phase=None, limit=500, min_liq=500):
    params = {
        "select": TOKEN_SELECT,
        "risk_tier": "in.(" + ",".join(tiers) + ")",
        "status": "in.(" + ",".join(statuses) + ")",
        "limit": limit,
    }
    if phase:
        params["phase"] = f"eq.{phase}"
    r = requests.get(f"{SUPABASE_URL}/tokens", params=params,
                     headers=HEADERS, timeout=30)
    r.raise_for_status()
    tokens = r.json()
    if min_liq:
        tokens = [t for t in tokens
                  if (t.get("real_liq_usd") or t.get("liquidity_usd") or 0) >= min_liq]
    return tokens


def momentum_score(t: dict) -> float:
    """Score de momentum 0-1 : ratio buys/sells, variation prix 24h, activite."""
    m = t.get("metrics") or {}
    pc = m.get("price_change") or {}
    buys = t.get("buys") or 0
    sells = t.get("sells") or 0
    vol = t.get("volume_h24") or 0
    liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0

    total = buys + sells
    s_buy = (buys / total) if total else 0.5      # > 0.5 = achats dominants

    ch24 = pc.get("24h") or 0
    s_trend = (max(-50.0, min(ch24, 50.0)) + 50) / 100  # -50%..+50% -> 0..1

    s_vol = min((vol / (liq * 2)), 1.0) if liq else 0  # activite vs liquidite

    ch4 = pc.get("4h") or 0
    s_4h = (max(-20.0, min(ch4, 20.0)) + 20) / 40

    return 0.30 * s_buy + 0.25 * s_trend + 0.20 * s_vol + 0.25 * s_4h


def pump_penalty(t: dict) -> float:
    """Penalite 0..10 pour pump recent extreme.

    Backtest : les tokens qui viennent de fortement monter sont les PIRES a
    +6h (mean reversion / pump-and-dump). Courir apres un pump = perdant.
    Seuil : +40% en 1h, +80% en 4h, ou +150% en 24h => penalite maximale.
    """
    pc = (t.get("metrics") or {}).get("price_change") or {}
    ch1 = pc.get("1h") or 0
    ch4 = pc.get("4h") or 0
    ch24 = pc.get("24h") or 0
    intensity = max(ch1 / 40.0, ch4 / 80.0, ch24 / 150.0, 0.0)
    return min(intensity, 1.0) * 10.0


def dump_penalty(t: dict) -> float:
    """Penalite 0..8 pour chute recente soutenue (couteau qui tombe).

    Le backtest montre que les 2 EXTREMES de momentum sous-performent :
    pas seulement les pumps, aussi les dumps. Un token qui chute fort
    continue souvent de chuter. Seuils : -10%/1h, -20%/4h, -35%/24h.
    """
    pc = (t.get("metrics") or {}).get("price_change") or {}
    ch1 = pc.get("1h") or 0
    ch4 = pc.get("4h") or 0
    ch24 = pc.get("24h") or 0
    parts = []
    if ch1 < -10:
        parts.append(-ch1 / 10.0)
    if ch4 < -20:
        parts.append(-ch4 / 20.0)
    if ch24 < -35:
        parts.append(-ch24 / 35.0)
    intensity = max(parts + [0.0])
    return min(intensity, 1.0) * 8.0


def ath_penalty(t: dict) -> float:
    """Penalite 0..15 selon la distance a l'ATH.

    Un token qui a deja perdu la moitie de son pic est statistiquement
    en declin structurel (cas Pilly -59%, SOLC -64%). Doux au-dela de
    -40%, dur en-dessous de -55%.
    """
    price = t.get("price_now") or t.get("price_usd") or 0
    ath = t.get("ath_price")
    if not ath or not price:
        return 0.0
    ratio = price / ath
    if ratio >= 0.6:
        return 0.0
    if ratio >= 0.45:
        return round((0.6 - ratio) / 0.15 * 6, 1)      # 0..6 pts
    return round(6 + (0.45 - ratio) / 0.45 * 9, 1)      # 6..15 pts


def fetch_dexscreener(mints: list) -> dict:
    """Donnees DexScreener par batch (30 mints max par appel).

    Retourne {mint: pair} — la paire la plus liquide pour chaque mint.
    """
    result = {}
    mints = [m for m in mints if m]
    for i in range(0, len(mints), 30):
        chunk = mints[i:i + 30]
        try:
            r = requests.get(f"{DEX_URL}/" + ",".join(chunk), timeout=25,
                             headers={"accept": "application/json"})
            if not r.ok:
                continue
            for pair in r.json():
                mint = (pair.get("baseToken") or {}).get("address")
                if not mint:
                    continue
                liq = (pair.get("liquidity") or {}).get("usd") or 0
                cur = result.get(mint)
                if cur is None or liq > cur.get("_liq", 0):
                    pair["_liq"] = liq
                    result[mint] = pair
        except requests.RequestException:
            continue
    return result


def dex_enrich(t: dict, pair: dict):
    """Extrait les criteres DexScreener utiles dans t['dex']."""
    pc = pair.get("priceChange") or {}
    vol = pair.get("volume") or {}
    tx = pair.get("txns") or {}
    h1t = tx.get("h1") or {}
    h24t = tx.get("h24") or {}
    created = pair.get("pairCreatedAt")
    age_days = (time.time() * 1000 - created) / 86400000 if created else None
    info = pair.get("info") or {}
    t["dex"] = {
        "ch_h1": pc.get("h1"), "ch_h6": pc.get("h6"), "ch_h24": pc.get("h24"),
        "vol_h1": vol.get("h1"), "vol_h6": vol.get("h6"),
        "vol_h24": vol.get("h24"),
        "buys_h1": h1t.get("buys"), "sells_h1": h1t.get("sells"),
        "buys_h24": h24t.get("buys"), "sells_h24": h24t.get("sells"),
        "fdv": pair.get("fdv"),
        "age_days": round(age_days, 1) if age_days else None,
        "socials": len(info.get("socials") or []) + len(info.get("websites") or []),
    }


def accumulation_signal(t: dict):
    """Signaux d'accumulation/distribution : holders, volume, transactions.

    - Croissance holders 24h : +3% ou plus = accumulation (+4..+8 pts),
      -2% ou moins = distribution (-4..-8)
    - Acceleration volume : rythme 6h vs rythme journalier (x1.5 = +4, x0.5 = -4)
    - Acceleration transactions : meme logique (+3/-3)
    Retourne (ajustement -10..+10, raisons).
    """
    d = t.get("dex") or {}
    reasons = []
    adj = 0.0

    hg = t.get("holders_growth")
    if hg is not None:
        if hg >= 0.03:
            pts = min(4 + (hg - 0.03) / 0.05 * 4, 8)
            adj += pts
            reasons.append(f"holders +{hg * 100:.1f}%/24h (accumulation)")
        elif hg <= -0.02:
            pts = min(4 + (-hg - 0.02) / 0.05 * 4, 8)
            adj -= pts
            reasons.append(f"holders {hg * 100:.1f}%/24h (distribution)")

    vol6, vol24 = d.get("vol_h6") or 0, d.get("vol_h24") or 0
    if vol24 > 0 and vol6:
        accel = (vol6 * 4) / vol24
        t["vol_acceleration"] = round(accel, 2)
        if accel >= 1.5:
            adj += 4
            reasons.append(f"volume x{accel:.1f} en acceleration")
        elif accel <= 0.5:
            adj -= 4
            reasons.append(f"volume en decroissance (x{accel:.1f})")

    t1 = (d.get("buys_h1") or 0) + (d.get("sells_h1") or 0)
    t24 = (d.get("buys_h24") or 0) + (d.get("sells_h24") or 0)
    if t24 >= 20 and t1:
        tacc = (t1 * 24) / t24
        t["txn_acceleration"] = round(tacc, 2)
        if tacc >= 1.5:
            adj += 3
            reasons.append(f"transactions x{tacc:.1f}")
        elif tacc <= 0.5:
            adj -= 3
            reasons.append(f"transactions en chute (x{tacc:.1f})")

    return max(-10.0, min(10.0, adj)), reasons


def dex_penalty(t: dict):
    """Penalite (0..12) + raisons, basee sur les criteres DexScreener."""
    d = t.get("dex")
    if not d:
        return 0.0, []
    pen = 0.0
    reasons = []
    liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
    vol = d.get("vol_h24") or 0
    if liq > 0 and vol and vol / liq < 0.01:
        pen += 5
        reasons.append("volume mort (<1% de la liquidite/jour)")
    b, s = d.get("buys_h24") or 0, d.get("sells_h24") or 0
    if b + s >= 20 and b / (b + s) < 0.35:
        pen += 5
        reasons.append("pression vendeuse dominante (achats <35%)")
    if (d.get("ch_h6") or 0) < -15 and (d.get("ch_h24") or 0) < -20:
        pen += 5
        reasons.append("baisse confirmee 6h ET 24h")
    if not t.get("socials") and not d.get("socials"):
        pen += 4
        reasons.append("aucun social ni site web")
    age = d.get("age_days")
    if age is not None and age < 2:
        pen += 3
        reasons.append(f"token tres jeune ({age:.0f} jour)")
    return min(pen, 12.0), reasons


def score_token(t: dict) -> float:
    """Score 0-100 : plus haut = meilleure crypto.

    Recalibre d'apres le backtest (86k points de decision) :
      - risque (35)   : valide (corr -0.115, bas=bon)
      - holders (25)  : signal le plus predictif (corr +0.139) — augmente
      - statut (15)   : securite (live vs rugged)
      - liquidite (15): securite (sortie possible)
      - concentration (10) : securite (top10, lp_burned...)
      - momentum : SUPPRIME du score (corr -0.047 = contre-productif),
        remplace par une penalite de pump extreme (0..10).
    """
    risk_score = t.get("risk_score")
    if risk_score is None:
        risk_score = 100  # non analyse = suspect
    s_risk = (1 - risk_score / 100) * 35          # 35 pts
    s_status = STATUS_RANK.get(t.get("status"), 0) / 3 * 15  # 15 pts

    liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
    s_liq = min(math.log1p(liq) / math.log(200_000), 1.0) * 15  # 15 pts

    holders = t.get("holders") or 0
    # echelle log pour bien repartir les tokens entre 0 et ~20k holders
    s_hold = min(math.log1p(holders) / math.log(20_000), 1.0) * 25  # 25 pts

    top10 = t.get("top10_pct")
    if top10 is None:
        s_conc = 0
    else:
        s_conc = max(0.0, 1 - top10 / 60) * 10    # 10 pts, 0 si top10 > 60%

    for flag, pts in (("lp_burned", 2), ("mint_revoked", 1.5), ("freeze_revoked", 1.5)):
        if t.get(flag):
            s_conc += pts / 3 * 10 / 3

    base = s_risk + s_status + s_liq + s_hold + min(s_conc, 10)
    pump = pump_penalty(t)                        # 0..10
    dump = dump_penalty(t)                        # 0..8
    ath = ath_penalty(t)                          # 0..15
    t["pump_penalty"] = round(pump, 1)
    t["dump_penalty"] = round(dump, 1)
    t["ath_penalty"] = ath
    return round(max(0.0, min(base - pump - dump - ath, 100.0)), 2)


def fetch_deployers(addresses: list) -> dict:
    """Recupere l'historique des deployers (batch de 50 adresses)."""
    result = {}
    addrs = sorted({a for a in addresses if a})
    for i in range(0, len(addrs), 50):
        chunk = addrs[i:i + 50]
        params = {
            "select": ("address,tokens_deployed,rugs_7d,runners,runner_rate,"
                       "is_serial,is_scam,last_rug_at"),
            "address": "in.(" + ",".join(chunk) + ")",
        }
        try:
            r = requests.get(f"{SUPABASE_URL}/deployers", params=params,
                             headers=HEADERS, timeout=30)
            r.raise_for_status()
            for d in r.json():
                result[d["address"]] = d
        except requests.RequestException:
            continue
    return result


def apply_deployer_check(tokens: list, deployers: dict):
    """Ajuste le score selon l'historique du createur du token."""
    for t in tokens:
        d = deployers.get(t.get("deployer") or "")
        t["deployer_warning"] = None
        t["deployer_bonus"] = 0
        if not d:
            continue
        deployed = d.get("tokens_deployed") or 0
        rugs = d.get("rugs_7d") or 0
        runners = d.get("runners") or 0

        if d.get("is_scam"):
            t["score"] = max(0, t["score"] - 25)
            t["deployer_warning"] = "createur marque SCAM par le scanner"
        elif rugs >= 3 or (d.get("is_serial") and rugs >= 1):
            t["score"] = max(0, t["score"] - 15)
            t["deployer_warning"] = f"createur seriel : {rugs} rugs sur 7j ({deployed} tokens deployed)"
        elif rugs >= 1:
            t["score"] = max(0, t["score"] - 8)
            t["deployer_warning"] = f"createur avec {rugs} rug(s) recent(s)"
        elif runners >= 2:
            rate = d.get("runner_rate")
            rate_txt = f" ({rate:.0%} de runners)" if rate is not None else ""
            t["deployer_bonus"] = 5
            t["score"] = min(100, t["score"] + 5)
            t["deployer_warning"] = f"createur avec historique : {runners} runners{rate_txt}"


STATE_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "state.json")


def load_state() -> dict:
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_state(top: list, extra: dict = None):
    state = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "tokens": {
            t.get("mint"): {
                "symbol": t.get("symbol"),
                "score": t["score"],
                "price": t.get("price_now") or t.get("price_usd"),
                "rank": i + 1,
            }
            for i, t in enumerate(top)
        },
    }
    if extra:
        state.update(extra)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def compare_with_state(top: list) -> list:
    """Compare le classement courant au precedent run."""
    prev = load_state().get("tokens", {})
    changes = []
    for i, t in enumerate(top):
        mint = t.get("mint")
        old = prev.get(mint)
        if old is None:
            changes.append(f"🆕 NOUVEAU : {t.get('symbol')} entre dans le top (#{i + 1})")
            continue
        rank_delta = old.get("rank", 99) - (i + 1)
        score_delta = t["score"] - (old.get("score") or 0)
        price = t.get("price_now") or t.get("price_usd")
        old_price = old.get("price")
        parts = []
        if rank_delta > 0:
            parts.append(f"▲{rank_delta}")
        elif rank_delta < 0:
            parts.append(f"▼{abs(rank_delta)}")
        if abs(score_delta) >= 1:
            parts.append(f"score {score_delta:+.1f}")
        if old_price and price:
            pchg = (price / old_price - 1) * 100
            if abs(pchg) >= 5:
                parts.append(f"prix {pchg:+.0f}%")
        if parts:
            changes.append(f"{t.get('symbol')} : " + ", ".join(parts))
    cur_mints = {t.get("mint") for t in top}
    for mint, old in prev.items():
        if mint not in cur_mints:
            changes.append(f"❌ SORTI du top : {old.get('symbol')} (etait #{old.get('rank')})")
    return changes


HISTORY_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "history.json")
MAX_REC_DAYS = 14  # cloture automatique apres 14 jours


def load_history() -> dict:
    if os.path.exists(HISTORY_PATH):
        try:
            with open(HISTORY_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {"recs": []}


def save_history(history: dict):
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)


def fetch_price_dexscreener(mint: str):
    """Prix courant via DexScreener (pour les tokens absents du scan)."""
    try:
        r = requests.get(f"https://api.dexscreener.com/tokens/v1/solana/{mint}",
                         timeout=15, headers={"accept": "application/json"})
        if r.ok:
            pairs = r.json()
            prices = [float(p["priceUsd"]) for p in pairs if p.get("priceUsd")]
            if prices:
                return max(prices)
    except (requests.RequestException, ValueError, KeyError):
        pass
    return None


def get_sol_market():
    """Prix SOL + variation 24h (CoinGecko, sans cle) pour l'alpha et le regime."""
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "solana", "vs_currencies": "usd",
                    "include_24hr_change": "true"}, timeout=15)
        if r.ok:
            d = r.json()["solana"]
            return d.get("usd"), d.get("usd_24h_change")
    except (requests.RequestException, KeyError, ValueError):
        pass
    return None, None


def fetch_snapshots_since(mint: str, since_iso: str) -> list:
    """Historique de prix du token depuis une date (table token_snapshots)."""
    params = {
        "select": "ts,price",
        "mint": f"eq.{mint}",
        "ts": f"gte.{since_iso}",
        "order": "ts.asc",
        "limit": 1000,
    }
    try:
        r = requests.get(f"{SUPABASE_URL}/token_snapshots", params=params,
                         headers=HEADERS, timeout=30)
        r.raise_for_status()
        return [(s["ts"], s["price"]) for s in r.json() if s.get("price")]
    except requests.RequestException:
        return []


def _close_rec(rec: dict, status: str, exit_price: float, sol_price=None):
    entry, sl = rec["entry_price"], rec["sl"]
    risk = entry - sl
    rec["closed"] = status
    rec["result_pct"] = round((exit_price / entry - 1) * 100, 1)
    rec["result_r"] = round((exit_price - entry) / risk, 2) if risk > 0 else None
    rec["exit_price"] = exit_price
    rec["closed_at"] = datetime.now(timezone.utc).isoformat()
    rec["sol_at_close"] = sol_price


# --- Paper trading : simulation de la position reelle (plan suivi a la lettre) ---

# Calibre par backtest grille (backtest_sl.py/backtest_tp.py) + signaux d'un
# groupe de reference (TP touches a +9/+14/+17/+33/+43%) :
SL_PCT = 20.0                                   # stop loss initial -20%
TP_LADDER = (1.18, 1.38, 1.80)                  # TP1 +18%, TP2 +38%, TP3 +80%
TRAIL_PCT = 15.0                                # stop suiveur : -15% du plus haut
                                                # (actif apres TP1 ; None = desactive)
# (fraction du capital, facteur de prix vs entree) — achats par tranches
BUY_PLAN = [(0.50, 1.00), (0.30, 0.94), (0.20, 0.88)]
# ventes partielles : fraction des unites courantes ; TP3/SL/timeout = solde
SELL_PLAN = [("TP1", 0.30), ("TP2", 0.40)]


def new_paper(entry_price: float) -> dict:
    return {"entry": entry_price, "buys": [], "sells": [],
            "units": 0.0, "units_bought": 0.0,
            "cash_in": 0.0, "cash_out": 0.0,
            "high": entry_price,
            "closed": None, "exit_price": None}


def paper_step(rec: dict, price: float, sol_price=None):
    """Avance la position simulee avec un nouveau prix.

    Idempotent : les niveaux sont des passages one-shot (limite d'ordre),
    rejouer la meme serie de prix ne compte rien en double.
    Regles conservatrices : les ordres s'executent a leur niveau limite,
    jamais a un meilleur prix.
    """
    p = rec.get("paper")
    if not p:
        p = rec["paper"] = new_paper(rec["entry_price"])
    if p["closed"]:
        return
    entry = p["entry"]
    p["high"] = max(p.get("high", entry), price)

    # 1) achats : tranche remplie si le prix touche ou passe sous sa limite
    for idx, (frac, factor) in enumerate(BUY_PLAN):
        if idx < len(p["buys"]):
            continue
        limit = entry * factor
        if price <= limit:
            p["buys"].append({"frac": frac, "price": limit})
            p["units"] += frac / limit
            p["units_bought"] += frac / limit
            p["cash_in"] += frac

    # 2) ventes aux TP (fraction des unites courantes)
    if p["units"] > 0:
        for label, frac in SELL_PLAN:
            level = rec.get(label.lower())
            already = any(s["label"] == label for s in p["sells"])
            if level and not already and price >= level:
                sold = p["units"] * frac
                p["units"] -= sold
                p["cash_out"] += sold * level
                p["sells"].append({"label": label, "price": level,
                                   "cash": sold * level})

    # 3) stop : fixe avant TP1, suiveur apres (verrouille les gains)
    if p["units"] > 0:
        if p["sells"] and TRAIL_PCT:
            # le stop suit le plus haut : ne descend jamais sous le SL initial
            trail = max(rec["sl"], p["high"] * (1 - TRAIL_PCT / 100))
            rec["trail_level"] = trail  # save for display
            if price <= trail:
                p["cash_out"] += p["units"] * trail
                p["sells"].append({"label": "TRAIL", "price": trail,
                                   "cash": p["units"] * trail})
                p["units"] = 0.0
                p["closed"] = "TRAIL"
                p["exit_price"] = trail
                return
        elif price <= rec["sl"]:
            rec["sl_exit_price"] = rec["sl"]  # save for display
            p["cash_out"] += p["units"] * rec["sl"]
            p["sells"].append({"label": "SL", "price": rec["sl"],
                               "cash": p["units"] * rec["sl"]})
            p["units"] = 0.0
            p["closed"] = "SL"
            p["exit_price"] = rec["sl"]
            return

    # 4) TP3 = sortie totale
    tp3 = rec.get("tp3")
    if tp3 and p["units"] > 0 and price >= tp3:
        p["cash_out"] += p["units"] * tp3
        p["sells"].append({"label": "TP3", "price": tp3, "cash": p["units"] * tp3})
        p["units"] = 0.0
        p["closed"] = "EXIT"
        p["exit_price"] = tp3


def paper_close_at(rec: dict, price: float, label: str = "TIMEOUT"):
    """Ferme la position simulee au prix courant (timeout)."""
    p = rec.get("paper")
    if not p or p["closed"]:
        return
    if p["units"] > 0:
        p["cash_out"] += p["units"] * price
        p["sells"].append({"label": label, "price": price,
                           "cash": p["units"] * price})
        p["units"] = 0.0
    p["closed"] = label
    p["exit_price"] = price


def paper_pnl(rec: dict, last_price=None):
    """P&L de la position simulee en % du capital engage (realise + valorise)."""
    p = rec.get("paper")
    if not p or not p.get("cash_in"):
        return None
    value = p["cash_out"] + p["units"] * (last_price or 0)
    return round((value / p["cash_in"] - 1) * 100, 1)


def _replay_snapshots(rec: dict, snapshots: list, sol_price=None) -> bool:
    """Rejoue les snapshots chronologiques : detecte TP/SL entre deux scans.

    Retourne True si la recommandation est cloturee.
    """
    entry, sl = rec["entry_price"], rec["sl"]
    for _ts, price in snapshots:
        rec["high"] = max(rec.get("high") or entry, price)
        rec["low"] = min(rec.get("low") or entry, price)
        paper_step(rec, price)
        p = rec.get("paper")
        if p and p.get("closed") == "TRAIL" and not rec.get("closed"):
            # sortie suiveuse : le tracker simple ne connait pas ce niveau
            _close_rec(rec, "TRAIL", p["exit_price"], sol_price)
            return True
        if price <= sl:
            _close_rec(rec, "SL", sl, sol_price)
            return True
        if rec.get("tp1") and price >= rec["tp1"]:
            rec["tp1_hit"] = True
        if rec.get("tp2") and price >= rec["tp2"]:
            rec["tp1_hit"] = rec["tp2_hit"] = True
        if rec.get("tp3") and price >= rec["tp3"]:
            rec["tp1_hit"] = rec["tp2_hit"] = rec["tp3_hit"] = True
            _close_rec(rec, "TP3", rec["tp3"], sol_price)
            return True
    return False


def entry_snapshot(pick: dict) -> dict:
    """Fige les signaux du moment du pick (pour autopsies gagnants/perdants)."""
    d = pick.get("dex") or {}
    price = pick.get("price_now") or pick.get("price_usd") or 0
    liq = pick.get("real_liq_usd") or pick.get("liquidity_usd") or 0
    ath = pick.get("ath_price")
    b, s = d.get("buys_h24") or 0, d.get("sells_h24") or 0
    return {
        "score": pick.get("score"),
        "risk_score": pick.get("risk_score"),
        "risk_tier": pick.get("risk_tier"),
        "price": price,
        "ath_drawdown_pct": round((1 - price / ath) * 100, 1) if ath and price else None,
        "liq": liq,
        "holders": pick.get("holders"),
        "top10_pct": pick.get("top10_pct"),
        "volume_h24": pick.get("volume_h24"),
        "buy_pressure": round(b / (b + s), 2) if (b + s) else None,
        "ch_h1": d.get("ch_h1"), "ch_h6": d.get("ch_h6"), "ch_h24": d.get("ch_h24"),
        "vol_h24": d.get("vol_h24"),
        "turnover": round(d["vol_h24"] / liq, 3) if liq and d.get("vol_h24") else None,
        "age_days": d.get("age_days"),
        "vol_amplitude": pick.get("vol_amplitude"),
        "holders_growth": pick.get("holders_growth"),
        "accumulation": pick.get("accumulation"),
        "vol_acceleration": pick.get("vol_acceleration"),
        "txn_acceleration": pick.get("txn_acceleration"),
        "pump_penalty": pick.get("pump_penalty"),
        "dump_penalty": pick.get("dump_penalty"),
        "ath_penalty": pick.get("ath_penalty"),
        "dex_penalty": pick.get("dex_penalty"),
    }


def record_recommendation(history: dict, picks, sol_price=None):
    """Enregistre TOUS les picks non deja suivis. Retourne la liste des nouveaux symboles."""
    if not picks:
        return []
    if isinstance(picks, dict):
        picks = [picks]
    new_syms = []
    for pick in picks:
        mint = pick.get("mint")
        if not mint or any(rec["mint"] == mint and not rec.get("closed")
                           for rec in history["recs"]):
            continue  # deja suivi avec position ouverte (fermee = re-entrance OK)
        price = pick.get("price_now") or pick.get("price_usd")
        if not price:
            continue
        # TP calcules en amont (calibres sur la volatilite) si presents
        if pick.get("tp1"):
            tps = {"TP1": pick["tp1"], "TP2": pick["tp2"], "TP3": pick["tp3"]}
        else:
            tps = dict(tp_levels(pick))
        rec = {
            "mint": mint,
            "symbol": pick.get("symbol"),
            "recommended_at": datetime.now(timezone.utc).isoformat(),
            "entry_price": price,
            "score": pick["score"],
            "tp1": tps.get("TP1"),
            "tp2": tps.get("TP2"),
            "tp3": tps.get("TP3"),
            "sl": price * (1 - SL_PCT / 100),
            "high": price,
            "low": price,
            "tp1_hit": False, "tp2_hit": False, "tp3_hit": False,
            "closed": None,
            "result_pct": None,
            "result_r": None,
            "sol_at_entry": sol_price,
            "last_checked": datetime.now(timezone.utc).isoformat(),
            "paper": new_paper(price),
            "vol_amplitude": pick.get("vol_amplitude"),
            "entry_dex": entry_snapshot(pick),
        }
        rec["entry_dex"]["sol_price"] = sol_price
        history["recs"].append(rec)
        paper_step(rec, price)  # la 1ere tranche s'execute a l'entree
        new_syms.append(pick.get("symbol"))
    return new_syms


def update_history(history: dict, price_map: dict, sol_price=None):
    """Met a jour les recommandations : replay des snapshots + prix courant."""
    now = datetime.now(timezone.utc)
    for rec in history["recs"]:
        if rec.get("closed"):
            continue
        rec["last_checked"] = now.isoformat()

        # migration : paper state pour les recos creees avant la fonctionnalite
        if "paper" not in rec:
            rec["paper"] = new_paper(rec["entry_price"])
            paper_step(rec, rec["entry_price"])  # 1ere tranche a l'entree

        # 1) replay chronologique des snapshots depuis la recommandation
        snapshots = fetch_snapshots_since(rec["mint"], rec["recommended_at"])
        if _replay_snapshots(rec, snapshots, sol_price):
            continue

        # 2) prix courant (scan ou DexScreener)
        price = price_map.get(rec["mint"])
        if price is None:
            price = fetch_price_dexscreener(rec["mint"])
        if price is None:
            continue
        rec["last_price"] = price
        rec["high"] = max(rec.get("high") or 0, price)
        rec["low"] = min(rec.get("low") or price, price)
        paper_step(rec, price)
        p = rec.get("paper")
        if p and p.get("closed") == "TRAIL" and not rec.get("closed"):
            # Stocke les infos de la clôture TRAIL pour l'affichage
            rec["trail_exit_price"] = p["exit_price"]
            rec["trail_high"] = p["high"]
            _close_rec(rec, "TRAIL", p["exit_price"], sol_price)

        if rec.get("tp1") and price >= rec["tp1"]:
            rec["tp1_hit"] = True
        if rec.get("tp2") and price >= rec["tp2"]:
            rec["tp1_hit"] = rec["tp2_hit"] = True
        if rec.get("tp3") and price >= rec["tp3"]:
            rec["tp1_hit"] = rec["tp2_hit"] = rec["tp3_hit"] = True
            _close_rec(rec, "TP3", rec["tp3"], sol_price)
            continue

        age_days = (now - datetime.fromisoformat(rec["recommended_at"])).days
        if price <= rec["sl"]:
            _close_rec(rec, "SL", rec["sl"], sol_price)
        elif age_days >= MAX_REC_DAYS:
            _close_rec(rec, "TIMEOUT", price, sol_price)
            paper_close_at(rec, price, "TIMEOUT")


SCORE_BUCKETS = [(60, 70), (70, 80), (80, 90), (90, 101)]


def history_stats(history: dict) -> dict:
    recs = history.get("recs", [])
    closed = [r for r in recs if r.get("closed")]
    open_recs = [r for r in recs if not r.get("closed")]
    n = len(recs)

    rs = [r["result_r"] for r in closed if r.get("result_r") is not None]
    alphas = []
    for r in closed:
        if r.get("sol_at_entry") and r.get("sol_at_close"):
            sol_chg = (r["sol_at_close"] / r["sol_at_entry"] - 1) * 100
            alphas.append(r["result_pct"] - sol_chg)

    buckets = {}
    for lo, hi in SCORE_BUCKETS:
        grp = [r for r in closed if lo <= (r.get("score") or 0) < hi]
        if grp:
            buckets[f"{lo}-{hi - 1 if hi < 101 else 100}"] = {
                "n": len(grp),
                "avg_pct": round(sum(r["result_pct"] for r in grp) / len(grp), 1),
                "win_rate": round(100 * sum(r["result_pct"] > 0 for r in grp) / len(grp)),
            }

    stats = {
        "total": n,
        "open": len(open_recs),
        "closed": len(closed),
        "tp1_rate": round(100 * sum(r["tp1_hit"] for r in recs) / n) if n else None,
        "tp2_rate": round(100 * sum(r["tp2_hit"] for r in recs) / n) if n else None,
        "tp3_rate": round(100 * sum(r["tp3_hit"] for r in recs) / n) if n else None,
        "sl_rate": round(100 * sum(r["closed"] == "SL" for r in recs) / n) if n else None,
        "avg_result": round(sum(r["result_pct"] for r in closed) / len(closed), 1) if closed else None,
        "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
        "avg_alpha": round(sum(alphas) / len(alphas), 1) if alphas else None,
        "buckets": buckets,
        "provisional": len(closed) < 5,
    }
    # paper trading : P&L de la strategie complete (realise si cloture,
    # valorise au dernier prix connu si ouverte)
    pnls = []
    for r in recs:
        pnl = paper_pnl(r, r.get("last_price"))
        if pnl is not None:
            pnls.append(pnl)
    stats["paper_avg"] = round(sum(pnls) / len(pnls), 1) if pnls else None
    stats["paper_win"] = round(100 * sum(p > 0 for p in pnls) / len(pnls)) if pnls else None
    return stats


def build_history_section(history: dict) -> str:
    stats = history_stats(history)
    if not stats["total"]:
        return ""
    lines = ["📈 <b>Suivi des recommandations</b>"]
    lines.append(
        f"   {stats['total']} picks | {stats['open']} en cours | {stats['closed']} clotures"
    )
    if stats["closed"]:
        lines.append(
            f"   🎯 TP1 touche: <b>{stats['tp1_rate']}%</b>"
            f" | TP2: {stats['tp2_rate']}% | TP3: {stats['tp3_rate']}%"
        )
        r_txt = f" | R moyen: <b>{stats['avg_r']:+.2f}R</b>" if stats["avg_r"] is not None else ""
        a_txt = f" | Alpha vs SOL: {stats['avg_alpha']:+.1f}%" if stats["avg_alpha"] is not None else ""
        lines.append(
            f"   🛑 SL touche: {stats['sl_rate']}% | Resultat moyen: "
            f"<b>{stats['avg_result']:+.1f}%</b>{r_txt}{a_txt}"
        )
        if stats.get("paper_avg") is not None:
            lines.append(
                f"   💰 <b>Plan simulé</b> (tranches réelles): "
                f"<b>{stats['paper_avg']:+.1f}%</b> moyen, {stats['paper_win']}% gagnants"
            )
        if stats["buckets"]:
            b = " | ".join(f"{k}: {v['avg_pct']:+.0f}% ({v['n']})"
                           for k, v in stats["buckets"].items())
            lines.append(f"   📊 Par score : {b}")
        if stats["provisional"]:
            lines.append("   <i>⚠ Echantillon faible — statistiques provisoires</i>")
    open_recs = [r for r in history["recs"] if not r.get("closed")][-3:]
    for r in open_recs:
        cur = r.get("last_price")
        if cur and r.get("entry_price"):
            pnl = (cur / r["entry_price"] - 1) * 100
            mae = r.get("low")
            mae_txt = ""
            if mae:
                mae_txt = f" | creux max {((mae / r['entry_price']) - 1) * 100:+.0f}%"
            # Infos trailing stop pour les positions ouvertes
            sl = r.get("sl", 0)
            trail_level = r.get("trail_level", None)
            if trail_level is not None:
                txt = f" | SL {sl:+.0f}% | Trail {trail_level:+.1f}%"
            else:
                txt = f" | SL {sl:+.0f}%"
            lines.append(f"   ⏳ {esc(r['symbol'])} : {pnl:+.0f}% depuis l'entree{mae_txt}{txt}")
    lines.append("")
    # Positions clôturées - montrer le SL et le résultat
    closed_recs = [r for r in history["recs"] if r.get("closed")][-5:]
    for r in closed_recs:
        clos = r.get("closed", "?")
        sl = r.get("sl", 0)
        result = r.get("result_pct", 0)
        # Vérifier si SL a été modifié après TP
        trail_high = r.get("trail_high", None)
        sl_change_txt = ""
        if trail_high is not None:
            # SL initial vs haut réalisé
            sl_change_txt = f" | SL initial {sl:+.0f}% | Haut {trail_high:+.1f}%"
        if clos == "TRAIL":
            exit_pct = ((r.get("trail_exit_price", sl) / r.get("entry_price", 1) - 1) * 100) if r.get("entry_price") else 0
            lines.append(f"   🛑 {esc(r['symbol'])} clôturé TRAIL : {result:+.1f}%{sl_change_txt} (sortie trail à {exit_pct:+.1f}%)")
        elif clos == "SL":
            lines.append(f"   🛑 {esc(r['symbol'])} clôturé SL : {result:+.1f}%{sl_change_txt}")
        elif clos == "TP3":
            lines.append(f"   ✅ {esc(r['symbol'])} clôturé TP3 : {result:+.1f}%{sl_change_txt}")
        elif clos == "TIMEOUT":
            lines.append(f"   ⏰ {esc(r['symbol'])} clôturé TIMEOUT : {result:+.1f}%{sl_change_txt}")
        else:
            lines.append(f"   📋 {esc(r['symbol'])} clôturé {clos} : {result:+.1f}%{sl_change_txt}")
    lines.append("")
    lines.append("")
    return "\n".join(lines)


def _fmt_ts(ts: str) -> str:
    if ts == "live":
        return "maintenant"
    try:
        return datetime.fromisoformat(ts).strftime("%d/%m %H:%M")
    except (ValueError, TypeError):
        return "?"


def _parse_ts(ts: str):
    try:
        return datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None


def audit_rec(rec: dict, live_price=None) -> dict:
    """Rejoue le vrai historique de prix depuis la reco et verifie la coherent."""
    entry = rec.get("entry_price") or 0
    snapshots = fetch_snapshots_since(rec["mint"], rec["recommended_at"])

    # La position n'existe qu'entre la reco et la cloture : les prix APRES
    # la cloture sont hors trade (informatif uniquement).
    cutoff = None
    if rec.get("closed") and rec.get("closed_at"):
        try:
            cutoff = datetime.fromisoformat(rec["closed_at"])
        except (ValueError, TypeError):
            cutoff = None

    true_high, true_low, current = entry, entry, entry
    post_high = None        # plus haut APRES la cloture (informatif)
    first_hit = {}          # "tp1"/"tp2"/"tp3" -> ts du premier atteinte
    hit_price = {}          # "tp1"/"tp2"/"tp3" -> prix au moment du hit
    sl_ts = None
    for ts, price in snapshots:
        ts_dt = _parse_ts(ts)
        if cutoff and ts_dt and ts_dt > cutoff:
            if post_high is None or price > post_high:
                post_high = price
            continue
        true_high = max(true_high, price)
        true_low = min(true_low, price)
        current = price
        if price <= rec["sl"] and sl_ts is None:
            sl_ts = ts
        for key in ("tp1", "tp2", "tp3"):
            lvl = rec.get(key)
            if lvl and price >= lvl and key not in first_hit:
                first_hit[key] = ts
                hit_price[key] = price

    # Prix courant = derniere observation (miroir de update_history)
    if live_price and not rec.get("closed"):
        current = live_price
        true_high = max(true_high, live_price)
        for key in ("tp1", "tp2", "tp3"):
            lvl = rec.get(key)
            if lvl and live_price >= lvl and key not in first_hit:
                first_hit[key] = "live"
                hit_price[key] = live_price

    # rec.high/rec.low = source autoritaire (snapshots ET prix live des scans).
    # Fusion : le vrai pic/trough est connu meme quand les snapshots manquent.
    rh, rl = rec.get("high"), rec.get("low")
    if rh:
        true_high = max(true_high, rh)
    if rl:
        true_low = min(true_low, rl)

    # --- Coherence : niveaux TP tries ? flags stockes vs realite ? ---
    issues = []
    tps = [rec[k] for k in ("tp1", "tp2", "tp3") if rec.get(k)]
    if tps != sorted(tps):
        issues.append("niveaux TP pas croissants (ancien bug tp_levels)")

    # atteint si snapshot OU si le vrai pic (rec.high) a depasse le niveau
    recomputed = {k: ((k in first_hit) or bool(rec.get(k) and rh and rh >= rec[k]))
                  for k in ("tp1", "tp2", "tp3")}
    for k in ("tp1_hit", "tp2_hit", "tp3_hit"):
        base = k.replace("_hit", "")
        stored = bool(rec.get(k))
        real = recomputed[base]
        if stored != real:
            if real and not stored:
                issues.append(f"{k}: les snapshots montrent {base.upper()} atteint "
                              f"{fmt_price(rec.get(base))} mais le tracker ne l'a pas note")
            else:
                issues.append(f"{k} stocke=True mais les snapshots ne le confirment pas "
                              f"(pic possible entre deux echantillons)")

    # Order of events : SL avant les TP ?
    event_order = []
    if sl_ts:
        event_order.append(("SL", sl_ts))
    for k, ts in first_hit.items():
        event_order.append((k.upper(), ts))
    event_order.sort(key=lambda x: x[1])

    return {
        "rec": rec,
        "true_high": true_high,
        "true_low": true_low,
        "current": current,
        "first_hit": first_hit,
        "hit_price": hit_price,
        "sl_ts": sl_ts,
        "recomputed": recomputed,
        "event_order": event_order,
        "pnl_pct": (current / entry - 1) * 100 if entry else None,
        "mfe_pct": (true_high / entry - 1) * 100 if entry else None,
        "mae_pct": (true_low / entry - 1) * 100 if entry else None,
        "post_high": post_high,
        "issues": issues,
        "n_snapshots": len(snapshots),
    }


def audit_history(history: dict, price_map: dict = None) -> list:
    price_map = price_map or {}
    audits = []
    for rec in history.get("recs", []):
        live = price_map.get(rec["mint"])
        if live is None and not rec.get("closed"):
            live = fetch_price_dexscreener(rec["mint"])
        audits.append(audit_rec(rec, live_price=live))
    return audits


def check_open_risk(history: dict, since_iso: str = None) -> list:
    """Alertes de risque sur les positions ouvertes via les events du site.

    Detecte les rug en cours et les passages en DANGER sur les tokens
    que l'on tient encore — avant que le SL soit touche.
    """
    open_recs = [r for r in history.get("recs", []) if not r.get("closed")]
    if not open_recs:
        return []
    now = datetime.now(timezone.utc)
    if not since_iso:
        since_iso = (now - timedelta(hours=26)).isoformat()
    sym_by_mint = {r["mint"]: r.get("symbol") for r in open_recs}
    mints = list(sym_by_mint)
    alerts = []
    seen = set()
    for i in range(0, len(mints), 50):
        chunk = mints[i:i + 50]
        params = {
            "select": "mint,type,created_at,payload",
            "mint": "in.(" + ",".join(chunk) + ")",
            "type": "in.(risk_upgrade,rug_in_progress)",
            "created_at": f"gte.{since_iso}",
            "order": "created_at.desc",
            "limit": 200,
        }
        try:
            r = requests.get(f"{SUPABASE_URL}/events", params=params,
                             headers=HEADERS, timeout=30)
            r.raise_for_status()
        except requests.RequestException:
            continue
        for e in r.json():
            mint = e.get("mint")
            key = (mint, e.get("type"))
            if key in seen:
                continue
            seen.add(key)
            sym = sym_by_mint.get(mint, "?")
            payload = e.get("payload") or {}
            if e.get("type") == "rug_in_progress":
                alerts.append(f"🚨 {sym} : RUG EN COURS ({payload.get('kind', '?')}) "
                              f"— sortir immédiatement")
            elif (e.get("type") == "risk_upgrade"
                  and payload.get("to") == "danger"):
                alerts.append(f"🚨 {sym} : risque passe en DANGER "
                              f"(score {payload.get('score')}) — réduire/sortir")
    return alerts


def format_audit_compact(audits: list, history: dict = None) -> str:
    """Audit compact : resume + problemes + clotures + ouvertes en une ligne.

    Le format detaille (bloc par bloc) reste dispo via --history-full.
    """
    n_total = len(audits)
    n_open_issues = sum(len(a["issues"]) for a in audits
                        if a["issues"] and not a["rec"].get("closed"))
    n_closed_issues = sum(len(a["issues"]) for a in audits
                          if a["issues"] and a["rec"].get("closed"))
    bits = []
    if n_open_issues:
        bits.append(f"⚠️ {n_open_issues} incoherence(s) a verifier")
    if n_closed_issues:
        bits.append(f"ⓘ {n_closed_issues} note(s)")
    header = " | ".join(bits) if bits else "✅ coherent"
    lines = [f"🔍 <b>AUDIT</b> — {n_total} recos | {header}", ""]

    # incoherences : open = actionnable (⚠️), close = note informative (ⓘ)
    # (ecarts sur recos fermees = snapshots arrives tard, sans impact pratique)
    open_issues = [(a, iss) for a in audits if a["issues"] and not a["rec"].get("closed")
                   for iss in a["issues"]]
    closed_issues = [(a, iss) for a in audits if a["issues"] and a["rec"].get("closed")
                     for iss in a["issues"]]
    if open_issues:
        lines.append("⚠️ <b>Incoherences (positions ouvertes)</b>")
        for a, iss in open_issues:
            lines.append(f"   • {esc(a['rec'].get('symbol'))} : {esc(iss)}")
        lines.append("   <i>(details : audit complet --history-full)</i>")
        lines.append("")
    if closed_issues:
        lines.append(f"ⓘ <b>Notes</b> ({len(closed_issues)} ecart(s) sur recos "
                     f"fermees — sans impact, snapshots arrives tard)")
        lines.append("")

    # clotures des 7 derniers jours
    now = datetime.now(timezone.utc)
    recent = []
    for r in history.get("recs", []) if history else []:
        if r.get("closed") and r.get("closed_at"):
            try:
                ca = datetime.fromisoformat(r["closed_at"])
                if (now - ca).days <= 7:
                    recent.append(r)
            except ValueError:
                pass
    recent.sort(key=lambda r: r.get("closed_at") or "", reverse=True)
    if recent:
        lines.append(f"❌ <b>Clotures recentes</b> ({len(recent)})")
        for r in recent[:8]:
            ca = (r.get("closed_at") or "?")[:10]
            lines.append(f"   {esc(r.get('symbol'))} — {r['closed']} "
                         f"{r.get('result_pct', 0):+.1f}% ({ca})")
        if len(recent) > 8:
            lines.append(f"   ... +{len(recent) - 8} plus anciennes")
        lines.append("")

    # positions ouvertes : compact, plusieurs par ligne
    open_audits = [a for a in audits if not a["rec"].get("closed")]
    if open_audits:
        bits = []
        for a in open_audits:
            r = a["rec"]
            warn = " ⚠" if a["issues"] else ""
            pnl = a["pnl_pct"]
            bits.append(f"{esc(r.get('symbol'))} {pnl:+.0f}%{warn}"
                        if pnl is not None else f"{esc(r.get('symbol'))}{warn}")
        lines.append(f"⏳ <b>Ouvertes</b> ({len(open_audits)}) : "
                     + " · ".join(bits))
        lines.append("")

    if history:
        perf = format_perf_report(history)
        if perf:
            lines.append(perf)
    return "\n".join(lines)


def cooldown_mints(history: dict, hours: float) -> set:
    """Mints clotures recemment : cooldown avant toute re-entree.

    Evite de racheter immediatement un token qu'on vient de se faire sortir
    (couteau qui tombe : le re-pick immédiat apres SL rachete la chute).
    """
    if hours <= 0:
        return set()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    mints = set()
    for r in history.get("recs", []):
        if r.get("closed") and r.get("closed_at"):
            try:
                ca = datetime.fromisoformat(r["closed_at"])
            except (ValueError, TypeError):
                continue
            if ca >= cutoff:
                mints.add(r["mint"])
    return mints


# (clé entry_dex, libellé, multiplicateur, type de format)
AUTOPSY_FEATURES = [
    ("buy_pressure", "🛒 pression achat", 100, "pct"),
    ("score", "⭐ score bot", 1, "int"),
    ("risk_score", "⚠️ risque site (bas=bon)", 1, "int"),
    ("ch_h1", "📈 mom. h1", 1, "spct"),
    ("ch_h6", "📈 mom. h6", 1, "spct"),
    ("ch_h24", "📈 mom. h24", 1, "spct"),
    ("age_days", "📅 âge", 1, "days"),
    ("vol_amplitude", "🌊 volatilité 24h", 100, "pct"),
    ("ath_drawdown_pct", "📉 drawdown ATH", 1, "spct"),
    ("turnover", "🔄 turnover vol/liq", 1, "num"),
    ("holders_growth", "👥 croiss. holders", 100, "spct"),
    ("accumulation", "⚡ accumulation", 1, "snum"),
    ("liq", "💧 liquidité", 1, "usd"),
    ("holders", "👥 holders", 1, "int"),
    ("top10_pct", "🏦 top10%", 1, "pct"),
]


def _fmt_autopsy(val, kind):
    if kind == "pct":
        return f"{val:.0f}%"
    if kind == "spct":
        return f"{val:+.0f}%"
    if kind == "int":
        return f"{val:.0f}"
    if kind == "usd":
        return fmt_usd(val)
    if kind == "days":
        return f"{val:.0f}j" if val >= 1 else f"{val * 24:.0f}h"
    if kind == "snum":
        return f"{val:+.1f}"
    return f"{val:.1f}"


def _autopsy_winrate(recs, key, threshold, above, mult=1):
    """Taux de réussite du groupe au-dessus (above=True) ou en dessous du seuil."""
    grp = [r for r in recs if r.get("entry_dex", {}).get(key) is not None
           and ((r["entry_dex"][key] * mult >= threshold) if above
                else (r["entry_dex"][key] * mult < threshold))]
    if not grp:
        return None, 0
    wr = 100 * sum(1 for r in grp if (r.get("result_pct") or 0) > 0) / len(grp)
    return wr, len(grp)


def run_autopsy(history=None) -> str:
    """Autopsie : compare les critères d'entrée (entry_dex) des trades
    gagnants vs perdants pour identifier ce qui prédit la réussite."""
    history = history or load_history()
    recs = [r for r in history.get("recs", [])
            if r.get("closed") and r.get("entry_dex")
            and r.get("result_pct") is not None]
    if len(recs) < 5:
        return (f"🔬 Autopsie : {len(recs)} trade(s) clôturé(s) avec données "
                f"d'entrée — il en faut au moins 5 pour être significatif.")

    winners = [r for r in recs if (r.get("result_pct") or 0) > 0]
    losers = [r for r in recs if (r.get("result_pct") or 0) <= 0]
    n = len(recs)
    win_rate = 100 * len(winners) / n

    lines = ["🔬 <b>AUTOPSIE DES TRADES</b> — entrée des gagnants vs perdants", ""]
    lines.append(f"   {n} clôturés | {len(winners)} gagnants ({win_rate:.0f}%) "
                 f"| {len(losers)} perdants")
    if n < 20:
        lines.append("   <i>⚠️ échantillon faible — résultats indicatifs</i>")
    lines.append("")

    # médianes gagnants vs perdants, triées par pouvoir discriminant
    rows = []
    for key, label, mult, kind in AUTOPSY_FEATURES:
        wv = [r["entry_dex"][key] * mult for r in winners
              if r["entry_dex"].get(key) is not None]
        lv = [r["entry_dex"][key] * mult for r in losers
              if r["entry_dex"].get(key) is not None]
        if len(wv) < 2 or len(lv) < 2:
            continue
        w_med, l_med = statistics.median(wv), statistics.median(lv)
        base = max(abs(w_med), abs(l_med), 1e-9)
        rows.append((label, w_med, l_med, kind, abs(w_med - l_med) / base))
    rows.sort(key=lambda x: x[4], reverse=True)

    lines.append("<b>Médiane gagnants vs perdants</b> (écart le plus discriminant d'abord) :")
    for label, w, l, kind, diff in rows:
        mark = "  ◀" if diff > 0.25 else ""
        lines.append(f"   {label} : {_fmt_autopsy(w, kind)} vs "
                     f"{_fmt_autopsy(l, kind)}{mark}")
    lines.append("")

    # analyse de seuils sur les critères clés
    lines.append("<b>Taux de réussite par seuil</b> :")
    for key, label, threshold, above, desc in [
        ("buy_pressure", "🛒 pression achat", 0.45, True, "≥ 45%"),
        ("score", "⭐ score bot", 75, True, "≥ 75"),
        ("age_days", "📅 âge", 7, False, "≤ 7 jours"),
        ("ath_drawdown_pct", "📉 drawdown ATH", -40, True, "≥ -40%"),
    ]:
        wr_a, n_a = _autopsy_winrate(recs, key, threshold, above)
        wr_b, n_b = _autopsy_winrate(recs, key, threshold, not above)
        if wr_a is not None and wr_b is not None and n_a and n_b:
            lines.append(f"   {label} {desc} : {wr_a:.0f}% ({n_a}) "
                         f"vs {wr_b:.0f}% ({n_b}) ailleurs")
    lines.append("")
    lines.append("<i>L'autopsie identifie ce qui prédit réellement la réussite "
                 "pour calibrer les filtres.</i>")
    return "\n".join(lines)


def fmt_age(days):
    """Formate un age en jours en version compacte (3j, 2m, 1a)."""
    if days is None:
        return "?"
    if days < 1:
        return "<1j"
    if days < 30:
        return f"{int(days)}j"
    if days < 365:
        return f"{int(days // 30)}m"
    return f"{int(days // 365)}a"


def build_universe_list() -> str:
    """Liste des tokens analysables (clean+caution), par score, avec age,
    holders, pression d'achat et distance a l'ATH."""
    tokens = fetch_tokens(tiers=("clean", "caution"),
                          statuses=("live", "inactive"), limit=500)
    for t in tokens:
        t["score"] = score_token(t)

    # enrichment DexScreener (pression d'achat + age de secours) — best effort
    dex = {}
    mints = [t.get("mint") for t in tokens if t.get("mint")]
    if mints:
        try:
            dex = fetch_dexscreener(mints)
        except Exception:
            dex = {}

    now = datetime.now(timezone.utc)
    for t in tokens:
        # age : pool_created_at (site) d'abord, sinon DexScreener pairCreatedAt
        age = None
        created = t.get("pool_created_at")
        if created:
            try:
                age = (now - datetime.fromisoformat(created)).total_seconds() / 86400
            except (ValueError, TypeError):
                age = None
        if age is None:
            pc = (dex.get(t.get("mint")) or {}).get("pairCreatedAt")
            if pc:
                age = (time.time() * 1000 - pc) / 86400000
        t["_age_days"] = age

    tokens.sort(key=lambda t: t["score"], reverse=True)

    lines = [f"📋 <b>UNIVERS CRYPTOPASSPORT</b> — {len(tokens)} tokens "
             f"analysables (clean + caution)",
             "<i>score | tier/risque | 💧liq 👥holders 📅âge 🛒achats% | vs ATH"
             " | 💤=inactif</i>", ""]
    for t in tokens:
        tier = t.get("risk_tier", "?")
        liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
        holders = t.get("holders") or 0
        ath = t.get("ath_price")
        price = t.get("price_now") or t.get("price_usd") or 0
        ath_txt = f" | {(price / ath - 1) * 100:+.0f}% ATH" if ath and price else ""
        # pression d'achat 24h (DexScreener, best effort)
        bp_txt = ""
        pair = dex.get(t.get("mint"))
        if pair:
            tx = ((pair.get("txns") or {}).get("h24")) or {}
            b, s = tx.get("buys") or 0, tx.get("sells") or 0
            if b + s:
                bp_txt = f" | 🛒{b / (b + s) * 100:.0f}%"
        inact = "" if t.get("status") == "live" else " 💤"
        lines.append(
            f"{TIER_EMOJI.get(tier, '⚪')} <b>{esc(t.get('symbol'))}</b> — "
            f"{t['score']:.0f} | {esc(tier)}/{t.get('risk_score')} | "
            f"💧{fmt_usd(liq)} | 👥{holders} | 📅{esc(fmt_age(t.get('_age_days')))}"
            f"{bp_txt}{ath_txt}{inact}")
    lines.append("")
    lines.append("💡 <i>audit &lt;SYMBOL&gt; : analyse détaillée (trades + plan "
                 "+ pourquoi pas recommandé)</i>")
    return "\n".join(lines)


def find_token_by_query(query: str):
    """Trouve un token par symbole (insensible a la casse) ou prefixe de mint.

    Cherche sur TOUS les tiers (clean/caution/high/danger). Si plusieurs
    tokens partagent le symbole, retourne le plus liquide.
    """
    q = (query or "").strip()
    if not q:
        return None
    try:
        r = requests.get(f"{SUPABASE_URL}/tokens",
                         params={"select": TOKEN_SELECT,
                                 "symbol": f"ilike.{q}", "limit": 10},
                         headers=HEADERS, timeout=30)
        results = r.json() if r.ok else []
        if not results:
            r = requests.get(f"{SUPABASE_URL}/tokens",
                             params={"select": TOKEN_SELECT,
                                     "mint": f"like.{q}%", "limit": 10},
                             headers=HEADERS, timeout=30)
            results = r.json() if r.ok else []
    except requests.RequestException:
        return None
    if not results:
        return None
    return max(results, key=lambda t: (t.get("real_liq_usd")
                                       or t.get("liquidity_usd") or 0))


def why_not_picked(t: dict, min_score: float, max_dd: float,
                   cooldown_h: float, confirm_scans: int,
                   sol_skip: float) -> list:
    """Raisons pour lesquelles ce token n'est pas (ou ne serait pas) pické."""
    reasons = []
    tier = t.get("risk_tier")
    if tier not in ("clean", "caution"):
        reasons.append(f"tier {str(tier).upper()} — seuls clean/caution sont eligibles")
    if t.get("status") != "live":
        reasons.append(f"statut {str(t.get('status')).upper()} — seuls les tokens "
                       f"live sont pickables")
    liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
    if liq < 5000:
        reasons.append(f"liquidite {fmt_usd(liq)} < 5k$ minimum")
    if not (t.get("volume_h24") or 0) > 0:
        reasons.append("aucun volume sur 24h")
    if (t.get("deployer_warning") or "").startswith("createur marque SCAM"):
        reasons.append("createur marque SCAM par le scanner")
    price = t.get("price_now") or t.get("price_usd") or 0
    ath = t.get("ath_price")
    if ath and price and (1 - price / ath) * 100 > max_dd:
        reasons.append(f"drawdown ATH {(1 - price / ath) * 100:.0f}% "
                       f"> {max_dd:.0f}% maximum")
    if (t.get("score") or 0) < min_score:
        pen = []
        for key, lbl in (("pump_penalty", "pump extreme"),
                         ("dump_penalty", "chute recente"),
                         ("ath_penalty", "distance ATH"),
                         ("dex_penalty", "criteres dex")):
            v = t.get(key)
            if v:
                pen.append(f"{lbl} -{v:.0f}")
        pen_txt = f" ({', '.join(pen)})" if pen else ""
        reasons.append(f"score {t.get('score', 0):.0f} < seuil {min_score:g}{pen_txt}")
    # filtre de demande
    d = t.get("dex")
    if d:
        b, s = d.get("buys_h24") or 0, d.get("sells_h24") or 0
        bp = b / (b + s) if (b + s) else 0.5
        ch1 = d.get("ch_h1") or 0
        ch6 = d.get("ch_h6") or 0
        if bp < 0.45:
            reasons.append(f"pression achats {bp * 100:.0f}% < 45% (filtre demande)")
        elif not (ch1 > 0 or ch6 > 0):
            reasons.append(f"momentum h1/h6 negatif ({ch1:+.0f}% / {ch6:+.0f}%) "
                           f"(filtre demande)")
    # historique : position ouverte ou cooldown
    for r in load_history().get("recs", []):
        if r.get("mint") != t.get("mint"):
            continue
        if not r.get("closed"):
            reasons.append("deja recommande — position ouverte en cours")
        elif r.get("closed_at"):
            try:
                ca = datetime.fromisoformat(r["closed_at"])
                age_h = (datetime.now(timezone.utc) - ca).total_seconds() / 3600
                if age_h < cooldown_h:
                    reasons.append(f"cooldown re-entree — "
                                   f"{cooldown_h - age_h:.0f}h restants")
            except (ValueError, TypeError):
                pass
        break
    # confirmation multi-scans
    streak = (load_state().get("candidates", {})
              .get(t.get("mint"), {}).get("count", 0))
    if streak < confirm_scans:
        reasons.append(f"confirmation multi-scans : {streak}/{confirm_scans} "
                       f"(N scans consecutifs requis)")
    # regime marche (global) — desactive si sol_skip est None
    if sol_skip is not None:
        try:
            _, sol_chg = get_sol_market()
        except Exception:
            sol_chg = None
        if sol_chg is not None and sol_chg < sol_skip:
            reasons.append(f"regime baissier actif (SOL {sol_chg:+.1f}%/24h, "
                           f"seuil {sol_skip:g}%) — aucun pick pour le moment")
    return reasons


def build_live_analysis(query: str) -> str:
    """Analyse live d'un token absent de l'historique (donnees du scan courant).

    Retourne le rapport HTML complet (meme rendu qu'un pick) + les raisons
    eventuelles de non-recommendation, ou None si le token est introuvable.
    """
    t = find_token_by_query(query)
    if not t:
        return None

    # pipeline d'analyse complet (identique aux picks)
    t["score"] = score_token(t)
    t["momentum"] = round(momentum_score(t), 3)
    deployers = fetch_deployers([t.get("deployer")])
    apply_deployer_check([t], deployers)
    dex_data = fetch_dexscreener([t.get("mint")])
    pair = dex_data.get(t.get("mint"))
    if pair:
        dex_enrich(t, pair)
    dp, reasons = dex_penalty(t)
    t["dex_penalty"] = round(dp, 1)
    t["dex_reasons"] = reasons
    if dp:
        t["score"] = round(max(0.0, min(t["score"] - dp, 100.0)), 2)
    t["holders_growth"] = holders_growth(t.get("mint"))
    acc, acc_reasons = accumulation_signal(t)
    t["accumulation"] = round(acc, 1)
    t["accumulation_reasons"] = acc_reasons
    t["score"] = round(max(0.0, min(t["score"] + acc, 100.0)), 2)
    amp = price_amplitude(t.get("mint"))
    t["vol_amplitude"] = amp
    for k, v in tp_levels_from(t.get("price_now") or t.get("price_usd"), amp):
        t[k.lower()] = v

    lines = ["🔎 <b>ANALYSE LIVE</b> — token pas encore recommande "
             "(pas d'historique de trade)", ""]
    lines.append(build_token_block(t, 1, label="🔎 <b>ANALYSE</b>"))

    # pourquoi ce token n'est-il pas (ou n'a-t-il pas ete) recommande ?
    sc = load_config().get("scanner", {})
    excluded = why_not_picked(
        t,
        min_score=sc.get("min_score", 75),
        max_dd=sc.get("max_ath_drawdown_pct", 60),
        cooldown_h=sc.get("reentry_cooldown_hours", 48),
        confirm_scans=sc.get("confirm_scans", 1),
        sol_skip=sc.get("sol_drop_skip_pct"),
    )
    lines.append("")
    if excluded:
        lines.append("🚫 <b>POURQUOI PAS RECOMMANDE :</b>")
        for r in excluded:
            lines.append(f"   • {esc(r)}")
    else:
        lines.append("✅ <b>Passe tous les filtres actuels</b> — n'etait pas dans "
                     "le top 3 du dernier scan (classement par score)")
    return "\n".join(lines)


def filter_audits_by_crypto(audits: list, query: str):
    """Filtre les audits par symbole (insensible a la casse) ou mint.

    Retourne (audits_filtres, None) si match.
    Sinon ([], symboles_disponibles, suggestions_proches) — coquilles tolerees
    (ex: 'magaret' -> suggestion MARGARET).
    """
    q = (query or "").strip().lower()
    if not q:
        return audits, None, []
    matched = [a for a in audits
               if (a["rec"].get("mint") or "").lower().startswith(q)
               or (a["rec"].get("symbol") or "").strip().lower() == q]
    if not matched:
        syms = sorted({(a["rec"].get("symbol") or "?").strip() for a in audits})
        close = difflib.get_close_matches(
            q.upper(), [s.upper() for s in syms], n=2, cutoff=0.6)
        return [], syms, close
    return matched, None, []


def format_perf_report(history: dict) -> str:
    """Performance reelle du bot : P&L du plan simule sur tout l'historique."""
    recs = history.get("recs", [])
    rows = []
    for r in recs:
        pnl = paper_pnl(r, r.get("last_price"))
        if pnl is not None:
            rows.append((r, pnl))
    if not rows:
        return ""
    vals = [p for _, p in rows]
    n = len(vals)
    cum = sum(vals)
    wins = sum(1 for v in vals if v > 0)

    lines = ["📊 <b>PERFORMANCE DU BOT</b> — plan suivi à la lettre", ""]
    lines.append(f"   {n} trades | 100$ chacun = {n * 100}$ engagés")
    lines.append(f"   💰 Résultat cumulé: <b>{cum:+.0f}$</b> "
                 f"| moyen: {cum / n:+.1f}% | médiane: {statistics.median(vals):+.1f}%")
    lines.append(f"   Gagnants: {wins}/{n} ({100 * wins / n:.0f}%)")

    groups = {}
    for r, pnl in rows:
        groups.setdefault(r.get("closed") or "ouvert", []).append(pnl)
    parts = []
    for key in ("SL", "TRAIL", "TP3", "TIMEOUT", "ouvert"):
        if key in groups:
            g = groups[key]
            parts.append(f"{key}: {len(g)} ({statistics.median(g):+.1f}%)")
    lines.append("   Par issue: " + " | ".join(parts))

    best = max(rows, key=lambda x: x[1])
    worst = min(rows, key=lambda x: x[1])
    lines.append(f"   ⭐ Meilleur: {esc(best[0].get('symbol'))} {best[1]:+.1f}% "
                 f"| 🩸 Pire: {esc(worst[0].get('symbol'))} {worst[1]:+.1f}%")

    buckets = {}
    for r, pnl in rows:
        sc = r.get("score") or 0
        for lo, hi in SCORE_BUCKETS:
            if lo <= sc < hi:
                buckets.setdefault(f"{lo}-{hi if hi < 101 else 100}", []).append(pnl)
    if buckets:
        lines.append("   Par score: " + " | ".join(
            f"{k}: {statistics.median(v):+.1f}% ({len(v)})"
            for k, v in buckets.items()))

    alphas = []
    for r, pnl in rows:
        if r.get("sol_at_entry") and r.get("sol_at_close"):
            alphas.append(pnl - (r["sol_at_close"] / r["sol_at_entry"] - 1) * 100)
    if alphas:
        lines.append(f"   Alpha vs SOL (clotures): {sum(alphas) / len(alphas):+.1f}%")
    lines.append("")
    return "\n".join(lines)


def format_audit_report(audits: list, history: dict = None) -> str:
    lines = ["🔍 <b>AUDIT DE L'HISTORIQUE</b> — verification reco par reco", ""]
    for a in audits:
        rec = a["rec"]
        status = rec.get("closed") or "OUVERT"
        pnl = a["pnl_pct"]
        lines.append(
            f"<b>{esc(rec.get('symbol'))}</b> — reco le "
            f"{_fmt_ts(rec['recommended_at'])} "
            f"| entree {fmt_price(rec['entry_price'])} | score {rec.get('score')}"
        )
        lines.append(
            f"   Statut: <b>{status}</b>"
            + (f" ({rec.get('result_pct'):+.0f}%, {rec.get('result_r')}R)" if rec.get("closed") else "")
            + (f" | maintenant {pnl:+.0f}%" if not rec.get("closed") and pnl is not None else "")
        )
        lines.append(
            f"   TP1 {fmt_price(rec.get('tp1'))} | TP2 {fmt_price(rec.get('tp2'))} "
            f"| TP3 {fmt_price(rec.get('tp3'))} | SL {fmt_price(rec.get('sl'))}"
        )
        lines.append(
            f"   Reel depuis entree: haut {fmt_price(a['true_high'])} ({a['mfe_pct']:+.0f}%) "
            f"| bas {fmt_price(a['true_low'])} ({a['mae_pct']:+.0f}%)"
            f" | {a['n_snapshots']} snapshots"
        )
        # Niveaux atteints : etat paper (autoritaire, suivi via prix live)
        # + timestamps snapshots quand disponibles. Les snapshots sont souvent
        # vides (retention ~2j) ; le paper state est le veritable enregistrement
        # de ce qui a ete declenche — d'ou la coherence avec Plan simule/Suiveur.
        entry_p = rec.get("entry_price") or 0
        paper_s = rec.get("paper") or {}
        sold_labels = [s.get("label") for s in paper_s.get("sells", [])
                       if s.get("label")]
        closed = rec.get("closed")
        touched = []
        for k in ("tp1", "tp2", "tp3"):
            ts = a["first_hit"].get(k)
            hp = a.get("hit_price", {}).get(k)
            pct_txt = ""
            if hp and entry_p:
                pct_txt = (f" à {fmt_price(hp)} "
                           f"({(hp / entry_p - 1) * 100:+.0f}%)")
            if ts:
                touched.append(f"{k.upper()} le {_fmt_ts(ts)}{pct_txt}")
            elif k.upper() in sold_labels or a["recomputed"].get(k):
                touched.append(f"{k.upper()} atteint{pct_txt}")
        # sortie finale (SL / TRAIL / TIMEOUT) — TP3 couvert par la boucle tp3
        if closed == "SL":
            if a["sl_ts"]:
                sl_lvl = rec.get("sl")
                sl_txt = (f" à {fmt_price(sl_lvl)} "
                          f"({(sl_lvl / entry_p - 1) * 100:+.0f}%)") if sl_lvl and entry_p else ""
                touched.append(f"SL le {_fmt_ts(a['sl_ts'])}{sl_txt}")
            else:
                touched.append("SL atteint")
        elif closed in ("TRAIL", "TIMEOUT"):
            touched.append(closed)
        lines.append("   Atteints: " + (", ".join(touched) if touched else "rien"))
        # plan simule (tranches d'achat/vente executees)
        p = rec.get("paper")
        if p and p.get("cash_in"):
            pnl = paper_pnl(rec, a.get("current") or rec.get("last_price"))
            ub = p.get("units_bought") or 0
            avg = p["cash_in"] / ub if ub else None
            avg_txt = ""
            if avg:
                avg_txt = (f" | prix moyen {fmt_price(avg)} "
                           f"({(avg / rec['entry_price'] - 1) * 100:+.0f}% vs entrée)")
            state_txt = f" ({p['closed']})" if p.get("closed") else " (en cours)"
            lines.append(
                f"   💰 Plan simulé: {len(p.get('buys') or [])}/3 tranches{avg_txt} "
                f"| P&L: <b>{pnl:+.1f}%</b>{state_txt}"
            )
            # cash-flow : engage, encaisse par vente, net final
            if p.get("cash_in"):
                invested = p["cash_in"] * 100
                recovered = p["cash_out"] * 100
                net = recovered - invested
                cf_pnl = (recovered / invested - 1) * 100
                nb_tr = len(p.get("buys") or [])
                tr_txt = f" ({nb_tr}/3 tranches)" if nb_tr < 3 else ""
                lines.append(
                    f"   💵 Cash-flow{tr_txt}: <b>{invested:.2f}$ engagés</b> → "
                    f"{recovered:.2f}$ encaisses = net <b>{net:+.2f}$</b> "
                    f"({cf_pnl:+.1f}%)")
                fracs = {"TP1": 0.30, "TP2": 0.40}
                units = p.get("units_bought") or 0
                details = []
                has_exit = any(s["label"] in ("SL", "TRAIL", "TP3", "TIMEOUT")
                               for s in p.get("sells", []))
                for s in p.get("sells", []):
                    amt = s.get("cash")
                    est = ""
                    if amt is None and units:
                        frac = fracs.get(s["label"], 1.0)
                        sold = units * frac
                        amt = sold * s["price"]
                        units -= sold
                        est = "≈"
                    if amt:
                        details.append(f"{s['label']} {est}{amt * 100:.2f}$")
                # sortie finale des recos anciennes (non enregistree dans sells)
                if p.get("exit_price") and units > 0 and not has_exit:
                    lbl = p.get("closed") or "Exit"
                    details.append(f"{lbl} ≈{units * p['exit_price'] * 100:.2f}$")
                if details:
                    lines.append("      " + " | ".join(details))
            if p.get("closed") == "TRAIL" and p.get("exit_price"):
                exit_p = p["exit_price"]
                hi = a["true_high"]
                ep = rec.get("entry_price") or 0
                exit_pct = f" ({(exit_p / ep - 1) * 100:+.0f}%)" if ep else ""
                trail_txt = ""
                if hi:
                    hi_pct = f" ({(hi / ep - 1) * 100:+.0f}%)" if ep else ""
                    trail_txt = (f" après un pic à {fmt_price(hi)}{hi_pct} "
                                 f"(-{TRAIL_PCT:.0f}% du pic)")
                lines.append(f"   🛡 Suiveur: sortie {fmt_price(exit_p)}{exit_pct}"
                             f"{trail_txt}")
        if a["n_snapshots"] == 0:
            lines.append("   ⚠️ Couverture snapshots nulle : le site n'a pas historise ce "
                         "token — verification limitee au prix courant uniquement.")
        elif a["n_snapshots"] < 5:
            lines.append(f"   ⚠️ Peu de snapshots ({a['n_snapshots']}) : replay approximatif.")
        if a["issues"]:
            for iss in a["issues"]:
                lines.append(f"   ⚠️ <b>Incoherence:</b> {esc(iss)}")
        else:
            lines.append("   ✅ coherent avec ce qui s'est passe")
        # info post-cloture : hors position, mais utile au contexte
        ph = a.get("post_high")
        if ph and rec.get("entry_price"):
            lines.append(f"   📌 Après clôture (hors position): haut "
                         f"{fmt_price(ph)} ({(ph / rec['entry_price'] - 1) * 100:+.0f}% "
                         f"vs entrée)")
        lines.append("")
    n_issues = sum(1 for a in audits if a["issues"])
    lines.append(f"Resume: {len(audits)} recos auditees, {n_issues} avec incoherence.")
    lines.append("")
    if history:
        perf = format_perf_report(history)
        if perf:
            lines.append(perf)
    return "\n".join(lines)


TIER_EMOJI = {"clean": "🟢", "caution": "🟡", "high": "🟠", "danger": "🔴"}


def potential(t: dict) -> str:
    """Estimation du potentiel basee sur prix vs ATH et momentum."""
    price = t.get("price_now") or t.get("price_usd") or 0
    ath = t.get("ath_price")
    if not ath or not price:
        return "n/a"
    from_ath = (price / ath - 1) * 100
    return f"{from_ath:+.0f}% vs ATH"


def fmt_price(v) -> str:
    """Format lisible pour les petits prix de memecoins."""
    if v is None or v == 0:
        return "n/a"
    if v >= 1:
        return f"{v:.4f}$"
    if v >= 0.001:
        return f"{v:.6f}$"
    s = f"{v:.12f}".rstrip("0").rstrip(".")
    return s + "$"


def price_amplitude(mint: str, hours: int = 24):
    """Volatilite recente : (max-min)/moyenne des prix sur les dernieres 24h.

    Source : token_snapshots du site (retention ~2 jours). None si pas
    assez de donnees.
    """
    now = datetime.now(timezone.utc)
    snaps = fetch_snapshots_since(mint, (now - timedelta(hours=hours)).isoformat())
    prices = [p for _ts, p in snaps if p]
    if len(prices) < 10:
        return None
    hi, lo = max(prices), min(prices)
    mean = sum(prices) / len(prices)
    if mean <= 0:
        return None
    return (hi - lo) / mean


def holders_growth(mint: str, hours: int = 24):
    """Croissance des holders sur la fenetre (fraction), depuis les snapshots.

    Ex: 0.03 = +3% de holders en 24h (accumulation). None si pas assez de donnees.
    """
    now = datetime.now(timezone.utc)
    params = {
        "select": "ts,holders",
        "mint": f"eq.{mint}",
        "ts": f"gte.{(now - timedelta(hours=hours)).isoformat()}",
        "order": "ts.asc",
        "limit": 1000,
    }
    try:
        r = requests.get(f"{SUPABASE_URL}/token_snapshots", params=params,
                         headers=HEADERS, timeout=30)
        r.raise_for_status()
        vals = [s["holders"] for s in r.json() if s.get("holders")]
        if len(vals) < 5 or vals[0] <= 0:
            return None
        return (vals[-1] - vals[0]) / vals[0]
    except requests.RequestException:
        return None


def tp_levels_from(price: float, amplitude=None):
    """TP adaptes a la volatilite du token, avec bornes de securite.

    amplitude = (max-min)/moyenne sur 24h. TP1 = 0.5x amplitude,
    TP2 = 1x, TP3 = 2x — bornes pour eviter les extremes.
    Fallback : echelle fixe +18/+38/+80 si amplitude inconnue.
    """
    if not price:
        return []
    if not amplitude or amplitude <= 0:
        return [(f"TP{i + 1}", round(price * f, 14))
                for i, f in enumerate(TP_LADDER)]
    f1 = min(max(0.5 * amplitude, 0.10), 0.40)
    f2 = min(max(1.0 * amplitude, 0.20), 0.80)
    f3 = min(max(2.0 * amplitude, 0.40), 2.00)
    f2 = max(f2, f1 * 1.3)   # garder l'ordre croissant
    f3 = max(f3, f2 * 1.6)
    return [(f"TP{i + 1}", round(price * (1 + f), 14))
            for i, f in enumerate((f1, f2, f3))]


def tp_levels(t: dict) -> list:
    """Take profits du token (volatilite si connue, sinon echelle fixe)."""
    price = t.get("price_now") or t.get("price_usd")
    if not price:
        return []
    return tp_levels_from(price, t.get("vol_amplitude"))


def selective_picks(tokens: list, min_score: float, n: int,
                    exclude_mints=None, max_dd: float = None,
                    funnel: dict = None, min_age_hours: float = 24,
                    max_pump_h24: float = 200):
    """Tokens 'sur' : critères de sécurité + score minimum, les mieux notés.

    exclude_mints : tokens deja recommandes (position ouverte) — on ne
    represeinte pas deux fois le meme token tant que la reco est active.
    max_dd : drawdown max vs ATH en % (ex: 60 = prix >= 40% de l'ATH).
    min_age_hours : age minimum du token (autopsie : les perdants etaient
                    des tokens de ~14h ; on evite les trop frais). None = off.
    max_pump_h24 : plafond dur de momentum h24 (autopsie : les perdants
                   etaient entres sur +466%/24h). None = off.
    funnel : dict rempli avec les compteurs de chaque filtre.
    """
    exclude_mints = exclude_mints or set()
    f = funnel if funnel is not None else {}
    f["pool"] = len(tokens)
    killed = {"status": 0, "tier": 0, "liq": 0, "volume": 0, "score": 0,
              "deja_reco": 0, "scam": 0, "dd": 0, "age": 0, "pump_cap": 0}
    now = datetime.now(timezone.utc)
    eligible = []
    for t in tokens:
        if t.get("status") != "live":
            killed["status"] += 1
            continue
        if t.get("risk_tier") not in ("clean", "caution"):
            killed["tier"] += 1
            continue
        if (t.get("real_liq_usd") or t.get("liquidity_usd") or 0) < 5000:
            killed["liq"] += 1
            continue
        if not (t.get("volume_h24") or 0) > 0:
            killed["volume"] += 1
            continue
        if t["score"] < min_score:
            killed["score"] += 1
            continue
        if t.get("mint") in exclude_mints:
            killed["deja_reco"] += 1
            continue
        if (t.get("deployer_warning") or "").startswith("createur marque SCAM"):
            killed["scam"] += 1
            continue
        if max_dd is not None:
            price = t.get("price_now") or t.get("price_usd") or 0
            ath = t.get("ath_price")
            if ath and price and (1 - price / ath) * 100 > max_dd:
                killed["dd"] += 1
                continue
        # age minimum : exclure les tokens trop frais (age inconnu = non exclue)
        if min_age_hours:
            created = t.get("pool_created_at")
            if created:
                try:
                    age_h = (now - datetime.fromisoformat(created)).total_seconds() / 3600
                    if age_h < min_age_hours:
                        killed["age"] += 1
                        continue
                except (ValueError, TypeError):
                    pass
        # plafond de pump dur : exclure les momentum h24 extremes
        if max_pump_h24 is not None:
            ch24 = ((t.get("metrics") or {}).get("price_change") or {}).get("24h")
            if ch24 is not None and ch24 > max_pump_h24:
                killed["pump_cap"] += 1
                continue
        eligible.append(t)
    f["eligibles"] = len(eligible)
    f["killed"] = killed
    return sorted(eligible, key=lambda t: t["score"], reverse=True)[:n]


def positive_factors(t: dict) -> list:
    """Points forts du token (pour la justification)."""
    f = []
    rs = t.get("risk_score")
    if rs is not None and rs <= 15:
        f.append(f"risque très faible ({rs}/100, tier {t.get('risk_tier')})")
    liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
    if liq >= 50_000:
        f.append(f"liquidité solide ({fmt_usd(liq)})")
    elif liq >= 15_000:
        f.append(f"liquidité correcte ({fmt_usd(liq)})")
    holders = t.get("holders") or 0
    if holders >= 1000:
        f.append(f"{holders} holders (communauté établie)")
    top10 = t.get("top10_pct")
    if top10 is not None and top10 < 25:
        f.append(f"supply bien réparti (top10 {top10:.0f}%)")
    if t.get("lp_burned"):
        f.append("LP brûlée (liquidité safe)")
    if t.get("mint_revoked") and t.get("freeze_revoked"):
        f.append("mint & freeze révoqués (supply fixe)")
    mom = t.get("momentum") or 0
    if mom >= 0.6:
        f.append(f"momentum positif ({mom:.2f})")
    pc = (t.get("metrics") or {}).get("price_change") or {}
    ch24 = pc.get("24h")
    if ch24 is not None and ch24 > 10:
        f.append(f"tendance 24h haussière (+{ch24:.0f}%)")
    if t.get("socials"):
        f.append("présence sociale (twitter/site)")
    if not t.get("deployer_warning"):
        f.append("déployeur sans historique négatif")
    return f


def risk_factors(t: dict) -> list:
    """Points de vigilance du token."""
    r = []
    if t.get("risk_tier") == "caution":
        r.append("tier CAUTION (signaux de prudence du scanner)")
    top10 = t.get("top10_pct")
    if top10 is not None and top10 > 30:
        r.append(f"concentration élevée (top10 {top10:.0f}%)")
    liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
    if liq < 25_000:
        r.append("liquidité modérée (slippage possible)")
    if t.get("deployer_warning"):
        r.append(t["deployer_warning"])
    m = t.get("metrics") or {}
    lvp = m.get("liq_vs_peak")
    if lvp is not None and lvp < -30:
        r.append(f"liquidité en baisse vs pic ({lvp:.0f}%)")
    price = t.get("price_now") or t.get("price_usd") or 0
    ath = t.get("ath_price")
    if price and ath and price < ath * 0.5:
        r.append(f"prix -{(1 - price / ath) * 100:.0f}% vs ATH (momentum passé)")
    pc = m.get("price_change") or {}
    ch1 = pc.get("1h") or 0
    ch4 = pc.get("4h") or 0
    if ch1 > 40 or ch4 > 80:
        r.append(f"pump récent (+{ch1:.0f}%/1h, +{ch4:.0f}%/4h) — risque de correction")
    if ch1 < -10 or ch4 < -20:
        r.append(f"chute récente ({ch1:+.0f}%/1h, {ch4:+.0f}%/4h) — couteau qui tombe")
    for reason in t.get("dex_reasons") or []:
        r.append(reason)
    return r


def build_justification(t: dict) -> str:
    pos = positive_factors(t)
    neg = risk_factors(t)
    lines = ["💬 <b>POURQUOI :</b>"]
    for x in pos[:4]:
        lines.append(f"   ✅ {esc(x)}")
    if not pos:
        lines.append("   ✅ score global élevé")
    for x in neg[:2]:
        lines.append(f"   ⚠️ {esc(x)}")
    return "\n".join(lines)


def build_trade_plan(t: dict) -> str:
    """Plan d'achat/vente par tranches (DCA + TP progressifs + SL)."""
    price = t.get("price_now") or t.get("price_usd")
    if not price:
        return ""
    sells = [30, 40, 30]
    levels = tp_levels(t)
    amp = t.get("vol_amplitude")
    lines = ["📋 <b>PLAN :</b>",
             f"   🟢 Achat 50% {fmt_price(price)} | 30% {fmt_price(price * 0.94)} (-6%) "
             f"| 20% {fmt_price(price * 0.88)} (-12%)"]
    if amp:
        lines.append(f"   📊 Volatilité 24h : {amp * 100:.0f}% — TPs calibrés dessus")
    for idx, (label, target) in enumerate(levels):
        pct = (target / price - 1) * 100
        last = idx == len(levels) - 1
        sell_txt = "le solde" if last else f"{sells[idx]}%"
        lines.append(f"   🎯 {label} {fmt_price(target)} ({pct:+.0f}%) → vendre {sell_txt}")
    sl = price * (1 - SL_PCT / 100)
    lines.append(f"   🛑 SL {fmt_price(sl)} (-{SL_PCT:.0f}%) → tout sortir")
    if levels and levels[0][1] > sl:
        rr = (levels[0][1] - price) / (price - sl)
        lines.append(f"   📐 R/R TP1 ≈ {rr:.1f} | risquer ≤ 1-2% du portefeuille")
    return "\n".join(lines)


def build_token_block(t: dict, rank: int, label: str = None) -> str:
    tier = t.get("risk_tier", "unknown")
    liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
    top10 = t.get("top10_pct")
    if label is None:
        label = ("🎯 <b>PICK #1 — MEILLEUR CHOIX</b>" if rank == 1
                 else f"🎯 <b>PICK #{rank}</b>")
    lines = [
        f"{label} {TIER_EMOJI.get(tier, '⚪')} <b>{esc(t.get('symbol'))}</b> "
        f"({esc(t.get('name') or t.get('symbol'))})",
        f"   Score <b>{t['score']}/100</b> | {esc(str(tier).upper())} "
        f"({t.get('risk_score')}/100) "
        f"| {esc(t.get('status'))} | 💧 {fmt_usd(liq)} | 👥 {t.get('holders') or 0} "
        f"| Top10 {f'{top10:.0f}%' if top10 is not None else 'n/a'} "
        f"| 📈 {potential(t)} | ⚡ {t.get('momentum', 'n/a')}",
    ]
    # criteres DexScreener
    d = t.get("dex")
    if d:
        age = d.get("age_days")
        vol = d.get("vol_h24") or 0
        turnover = vol / liq * 100 if liq else None
        b, s = d.get("buys_h24") or 0, d.get("sells_h24") or 0
        bp = b / (b + s) * 100 if b + s else None
        dex_txt = "   ⏳ "
        dex_txt += f"{age:.0f}j | " if age is not None else "?j | "
        dex_txt += f"vol/liq {turnover:.0f}% | " if turnover is not None else ""
        dex_txt += f"achats {bp:.0f}% (24h)" if bp is not None else ""
        lines.append(dex_txt)
    lines.append(build_justification(t))
    if t.get("accumulation_reasons"):
        icon = "📈" if (t.get("accumulation") or 0) >= 0 else "📉"
        lines.append(f"   {icon} "
                     + "; ".join(esc(r) for r in t["accumulation_reasons"]))
    lines.append(build_trade_plan(t))
    lines.append(f"   🔗 https://dexscreener.com/solana/{t.get('mint')}")
    lines.append("")
    return "\n".join(lines)


def fmt_usd(v) -> str:
    if v is None:
        return "n/a"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}M$"
    if v >= 1_000:
        return f"{v / 1_000:.1f}k$"
    return f"{v:.0f}$"


def build_telegram_message(picks: list, analyzed: int, min_score: float,
                           changes: list = None, history_section: str = "",
                           note: str = None, risk_alerts: list = None) -> str:
    now = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    lines = [
        "🛡 <b>CryptoPassport — Sélectif</b>",
        f"📅 {now} | {analyzed} analysés → <b>{len(picks)}</b> qualifiés (score ≥ {min_score:g})",
        "",
    ]
    if risk_alerts:
        lines.append("🚨 <b>ALERTES RISQUE — positions ouvertes</b>")
        for a in risk_alerts:
            lines.append(f"   {esc(a)}")
        lines.append("")
    if note:
        lines.append(note)
        lines.append("")
    if history_section:
        lines.append(history_section)
    if changes:
        lines.append("📊 <b>Vs dernier scan</b>")
        for c in changes[:5]:
            lines.append(f"   {esc(c)}")
        lines.append("")

    if not picks:
        lines.append(f"😶 Aucun token ne passe les filtres aujourd'hui "
                     f"(score ≥ {min_score:g} + critères de sécurité).")
        lines.append("   Prochain scan automatique dans 2h.")
    else:
        for i, t in enumerate(picks, 1):
            lines.append(build_token_block(t, i))
            if i < len(picks):
                lines.append("─" * 22)

    lines.append("⚠ <i>Ceci n'est pas un conseil financier. DYOR.</i>")
    return "\n".join(lines)


def send_telegram(text: str, config: dict, keyboard: dict = None):
    token = config.get("telegram", {}).get("bot_token") or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = config.get("telegram", {}).get("chat_id") or os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[!] bot_token / chat_id manquant dans config.json (ou variables d'env).")
        print(f"    Editez : {CONFIG_PATH}")
        return False

    # Telegram limite les messages a 4096 caracteres : on decoupe
    chunks, buf = [], ""
    for line in text.split("\n"):
        if len(buf) + len(line) + 1 > 3800:
            chunks.append(buf)
            buf = ""
        buf += line + "\n"
    if buf:
        chunks.append(buf)

    for idx, chunk in enumerate(chunks):
        payload = {"chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if keyboard and idx == len(chunks) - 1:
            payload["reply_markup"] = keyboard
        for attempt in range(3):
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload, timeout=30,
            )
            if r.ok:
                break
            if r.status_code == 429:  # rate limit : attendre et reessayer
                retry = r.json().get("parameters", {}).get("retry_after", 3)
                import time
                time.sleep(retry + 1)
                continue
            print(f"[!] Erreur Telegram: {r.text}")
            return False
        else:
            print("[!] Echec apres 3 tentatives (rate limit)")
            return False
    print(f"[+] Message Telegram envoye ({len(chunks)} partie(s))")
    return True


def build_pick_keyboard(mint: str) -> dict:
    """Boutons inline pour le meilleur choix."""
    return {"inline_keyboard": [[
        {"text": "📊 DexScreener", "url": f"https://dexscreener.com/solana/{mint}"},
        {"text": "🔍 Solscan", "url": f"https://solscan.io/token/{mint}"},
        {"text": "🛡 CryptoPassport", "url": f"https://cryptopassport.io/?token={mint}"},
    ]]}


def main():
    global TRAIL_PCT
    config = load_config()
    sc = config.get("scanner", {})
    TRAIL_PCT = sc.get("trail_pct", TRAIL_PCT)

    p = argparse.ArgumentParser(description="Detecteur de meilleures cryptos - CryptoPassport")
    p.add_argument("--tier", default=",".join(sc.get("tiers", ["clean", "caution"])),
                   help="tiers a inclure (clean,caution,high,danger)")
    p.add_argument("--phase", default=sc.get("phase"), help="migrated ou bonding_curve")
    p.add_argument("--min-liq", type=float, default=sc.get("min_liq_usd", 1000),
                   help="liquidite minimale en USD")
    p.add_argument("--top", type=int, default=sc.get("top_n", 3),
                   help="nombre de tokens selects a envoyer")
    p.add_argument("--min-score", type=float, default=sc.get("min_score", 75),
                   help="score minimum pour etre qualifie")
    p.add_argument("--max-dd", type=float, default=sc.get("max_ath_drawdown_pct", 60),
                   help="drawdown max vs ATH en %% (ex: 60 = prix >= 40%% de l'ATH)")
    p.add_argument("--min-age", type=float, default=sc.get("min_age_hours", 24),
                   help="age minimum du token en heures (autopsie) ; 0 = desactive")
    p.add_argument("--max-pump", type=float, default=sc.get("max_pump_h24_pct", 200),
                   help="plafond dur du momentum h24 en %% ; 0 = desactive")
    p.add_argument("--confirm-scans", type=int, default=sc.get("confirm_scans", 1),
                   help="scans consecutifs requis avant d'etre pickable "
                        "(1 = desactive)")
    p.add_argument("--reentry-cooldown", type=float,
                   default=sc.get("reentry_cooldown_hours", 48.0),
                   help="heures de cooldown avant re-entree sur un token cloture")
    p.add_argument("--no-require-demand", dest="require_demand", action="store_false",
                   default=sc.get("require_demand", True),
                   help="desactive le filtre de demande (pression achats/momentum)")
    p.add_argument("--sol-skip", type=float, default=sc.get("sol_drop_skip_pct"),
                   help="variation 24h du SOL sous laquelle on ne pick plus "
                        "(%%) — desactive par défaut (none)")
    p.add_argument("--export", default=os.path.join(
        os.path.dirname(CONFIG_PATH), config.get("export_file", "top_tokens.json")))
    p.add_argument("--send", action="store_true", help="envoyer le resultat au bot Telegram")
    p.add_argument("--history", action="store_true",
                   help="auditer l'historique des recommandations (coherence replay)")
    p.add_argument("--history-only", action="store_true",
                   help="audit de l'historique seul (sans scan ni envoi du selectif)")
    p.add_argument("--history-full", nargs="?", const="ALL", default=None,
                   metavar="CRYPTO",
                   help="audit detaille : tout, ou une crypto (--history-full MASK)")
    p.add_argument("--list", action="store_true",
                   help="liste des tokens analysables (univers CryptoPassport)")
    p.add_argument("--autopsy", action="store_true",
                   help="autopsie : critères d'entrée gagnants vs perdants")
    p.add_argument("--reset-history", action="store_true",
                   help="repart de zero : vide l'historique des recommandations")
    args = p.parse_args()

    # --history-full sans --history/--history-only => mode audit seul implicite
    if args.history_full and not args.history:
        args.history_only = True

    # Mode liste : univers complet des tokens analysables
    if args.list:
        report = build_universe_list()
        print(report)
        if args.send:
            send_telegram(report, config)
        return

    # Mode autopsie : critères d'entrée gagnants vs perdants
    if args.autopsy:
        report = run_autopsy()
        print(report)
        if args.send:
            send_telegram(report, config)
        return

    # Mode reset de l'historique (baseline propre avec le code corrige)
    if args.reset_history:
        history = load_history()
        n = len(history.get("recs", []))
        if n == 0:
            print("[i] Historique deja vide.")
            return
        confirm = os.environ.get("CONFIRM_RESET") == "1"
        if not confirm:
            print(f"[!] Cela va supprimer {n} recommandation(s).")
            print("    Relance avec la variable d'env CONFIRM_RESET=1 pour confirmer :")
            print("    $env:CONFIRM_RESET=1; python cryptopassport_tool.py --reset-history")
            return
        save_history({"recs": []})
        print(f"[+] Historique reinitialise ({n} recos supprimees).")
        return

    # Mode audit seul : pas de scan, juste verifier l'historique des recos
    if args.history_only:
        history = load_history()
        if not history.get("recs"):
            print("[i] Aucune recommandation enregistree pour l'instant.")
            if args.send:
                send_telegram("📭 Aucune recommandation a auditer pour l'instant.\n"
                              "Les picks apparaissent apres les premiers scans.", config)
            return
        audits = audit_history(history)
        if args.history_full:
            sel, missing, close = filter_audits_by_crypto(audits, args.history_full)
            if missing is not None:
                # pas dans l'historique : analyse live du token si visible
                live = build_live_analysis(args.history_full)
                if live:
                    print(live)
                    if args.send:
                        send_telegram(live, config)
                    return
                msg = f"❌ Aucune recommandation pour '{esc(args.history_full)}'."
                if close:
                    msg += (f"\n💡 Vouliez-vous dire : "
                            f"{', '.join(esc(c) for c in close)} ?")
                msg += f"\nSuivies : {', '.join(esc(m) for m in missing)}"
                print(msg)
                if args.send:
                    send_telegram(msg, config)
                return
            # perf limitee aux trades de cette crypto (pas tout l'historique)
            crypto_history = {"recs": [a["rec"] for a in sel]}
            report = format_audit_report(sel, crypto_history)
        else:
            report = format_audit_compact(audits, history)
        print(report)
        if args.send:
            send_telegram(report, config)
        return

    print("[*] Recuperation des tokens depuis l'API CryptoPassport...")
    tokens = fetch_tokens(
        tiers=tuple(args.tier.split(",")),
        phase=args.phase,
        min_liq=args.min_liq,
    )
    print(f"[+] {len(tokens)} tokens recuperes")

    for t in tokens:
        t["score"] = score_token(t)
        t["momentum"] = round(momentum_score(t), 3)

    deployers = fetch_deployers([t.get("deployer") for t in tokens])
    print(f"[+] Historique deployer : {len(deployers)} createurs trouves")
    apply_deployer_check(tokens, deployers)
    flagged = [t for t in tokens if t.get("deployer_warning")]
    if flagged:
        print(f"[!] {len(flagged)} tokens avec un historique createur problematique :")
        for t in flagged[:10]:
            print(f"    {t.get('symbol')}: {t['deployer_warning']}")

    ranked = sorted(tokens, key=lambda t: t["score"], reverse=True)

    # tokens deja recommandes avec position ouverte -> exclus des nouveaux picks
    history = load_history()
    open_mints = {r["mint"] for r in history.get("recs", []) if not r.get("closed")}
    # cooldown : cloture recente = pas de re-entree immediate (couteau qui tombe)
    cooldown = cooldown_mints(history, args.reentry_cooldown)
    excluded_mints = open_mints | cooldown

    sol_price, sol_chg = get_sol_market()

    # garde-fou regime marche : SOL en forte baisse = tout bleed, on ne prend rien
    regime_note = None
    candidates = []
    funnel = {}
    if args.sol_skip is not None and sol_chg is not None and sol_chg < args.sol_skip:
        regime_note = (f"🛑 Régime baissier : SOL {sol_chg:+.1f}%/24h "
                       f"(seuil {args.sol_skip}%) — pas de nouveaux picks")
        print(f"[!] {regime_note}")
    else:
        # pool elargi de candidats -> enrichissement DexScreener -> picks finaux
        funnel = {}
        candidates = selective_picks(tokens, args.min_score, 40,
                                     exclude_mints=excluded_mints, max_dd=args.max_dd,
                                     funnel=funnel, min_age_hours=args.min_age,
                                     max_pump_h24=args.max_pump or None)
        if open_mints:
            print(f"[-] {len(open_mints)} token(s) deja recommande(s) exclus des picks")
        in_cooldown = cooldown - open_mints
        if in_cooldown:
            print(f"[-] {len(in_cooldown)} token(s) en cooldown de re-entree "
                  f"({args.reentry_cooldown:.0f}h apres cloture)")

        if candidates:
            dex_data = fetch_dexscreener([t.get("mint") for t in candidates])
            print(f"[+] Enrichissement DexScreener : {len(dex_data)}/{len(candidates)} paires")
            for t in candidates:
                pair = dex_data.get(t.get("mint"))
                if pair:
                    dex_enrich(t, pair)
                dp, reasons = dex_penalty(t)
                t["dex_penalty"] = round(dp, 1)
                t["dex_reasons"] = reasons
                if dp:
                    t["score"] = round(max(0.0, min(t["score"] - dp, 100.0)), 2)

        # filtre de demande : uniquement des tokens avec de l'acheteur actuel
        if args.require_demand and candidates:
            kept = []
            for t in candidates:
                d = t.get("dex")
                if not d:
                    kept.append(t)  # pas de donnees -> neutre
                    continue
                b, s = d.get("buys_h24") or 0, d.get("sells_h24") or 0
                bp = b / (b + s) if (b + s) else 0.5
                ch1 = d.get("ch_h1") or 0
                ch6 = d.get("ch_h6") or 0
                if bp >= 0.45 and (ch1 > 0 or ch6 > 0):
                    kept.append(t)
            funnel["after_demand"] = len(kept)
            funnel["killed_demand"] = len(candidates) - len(kept)
            if funnel["killed_demand"]:
                print(f"[-] {funnel['killed_demand']} candidat(s) sans demande "
                      f"(pression achats >= 45% et momentum h1/h6 requis)")
            candidates = kept

    candidates = sorted(candidates, key=lambda t: t["score"], reverse=True)

    # confirmation multi-scans : un token doit rester qualifie N scans
    # consecutifs avant d'etre pickable (filtre les spikes ponctuels de score)
    state = load_state()
    streaks = state.get("candidates", {})
    now = datetime.now(timezone.utc)
    for mint in list(streaks):  # purge des candidats disparus depuis 48h
        try:
            last = datetime.fromisoformat(streaks[mint].get("last_seen")
                                          or now.isoformat())
        except ValueError:
            last = now
        if (now - last).total_seconds() > 48 * 3600:
            del streaks[mint]
    cur_mints = {t.get("mint") for t in candidates}
    for mint in cur_mints:
        e = streaks.get(mint) or {"count": 0}
        e["count"] = e.get("count", 0) + 1
        e["last_seen"] = now.isoformat()
        streaks[mint] = e
    for mint in list(streaks):  # serie interrompue pour les absents
        if mint not in cur_mints:
            streaks[mint]["count"] = 0

    waiting = [t for t in candidates
               if streaks.get(t.get("mint"), {}).get("count", 0) < args.confirm_scans]
    if waiting:
        print(f"[i] {len(waiting)} candidat(s) en confirmation "
              f"({args.confirm_scans} scans consecutifs requis)")

    picks = [t for t in candidates
             if streaks.get(t.get("mint"), {}).get("count", 0) >= args.confirm_scans]

    # signaux d'accumulation : croissance holders + acceleration volume/txns
    for t in picks:
        t["holders_growth"] = holders_growth(t.get("mint"))
        acc, acc_reasons = accumulation_signal(t)
        t["accumulation"] = round(acc, 1)
        t["accumulation_reasons"] = acc_reasons
        if acc:
            t["score"] = round(max(0.0, min(t["score"] + acc, 100.0)), 2)
    picks = sorted(picks, key=lambda t: t["score"], reverse=True)

    funnel["after_confirmation"] = len(picks)
    picks = picks[:args.top]

    # TP calibres sur la volatilite reelle de chaque pick (amplitude 24h)
    for t in picks:
        amp = price_amplitude(t.get("mint"))
        t["vol_amplitude"] = amp
        for k, v in tp_levels_from(t.get("price_now") or t.get("price_usd"), amp):
            t[k.lower()] = v
        if amp:
            print(f"[i] {t.get('symbol')} : volatilite 24h {amp * 100:.0f}% "
                  f"-> TP calibres sur cette amplitude")

    # entonnoir du pipeline : ou meurent les candidats
    if funnel:
        k = funnel.get("killed", {})
        killers = ", ".join(f"{key} {cnt}" for key, cnt in
                            sorted(k.items(), key=lambda x: -x[1]) if cnt)
        print(f"[-] Entonnoir : {funnel.get('pool', 0)} pool → "
              f"{funnel.get('eligibles', 0)} éligibles → "
              f"{funnel.get('after_demand', funnel.get('eligibles', 0))} demande → "
              f"{funnel.get('after_confirmation', 0)} confirmés → {len(picks)} picks "
              f"| exclus : {killers or 'aucun'}")
    pick = picks[0] if picks else None

    changes = compare_with_state(ranked)
    if changes:
        print("\n📊 Vs dernier scan :")
        for c in changes[:8]:
            print(f"   {c}")

    print(f"\n🎯 SÉLECTION (score ≥ {args.min_score:g}) : {len(picks)} token(s) qualifié(s)")
    for i, t in enumerate(picks, 1):
        liq = t.get("real_liq_usd") or t.get("liquidity_usd") or 0
        print(f"   #{i} {t.get('symbol')} — score {t['score']}/100 "
              f"({t.get('risk_tier')}/{t.get('risk_score')}) | liq {fmt_usd(liq)} "
              f"| {potential(t)} | mom {t.get('momentum')}")

    with open(args.export, "w", encoding="utf-8") as f:
        json.dump(picks, f, indent=2, ensure_ascii=False)
    print(f"\n[+] Export : {args.export}")

    # Suivi des recommandations (tous les picks, pas seulement le #1)
    new_recs = record_recommendation(history, picks, sol_price=sol_price)
    if new_recs:
        print(f"[+] {len(new_recs)} nouvelle(s) recommandation(s) enregistree(s) : "
              f"{', '.join(str(s) for s in new_recs)}")
    price_map = {t.get("mint"): (t.get("price_now") or t.get("price_usd"))
                 for t in tokens if (t.get("price_now") or t.get("price_usd"))}
    update_history(history, price_map, sol_price=sol_price)
    save_history(history)
    history_section = build_history_section(history)
    stats = history_stats(history)
    if stats["total"]:
        avg = f"{stats['avg_result']:+.1f}%" if stats["avg_result"] is not None else "n/a"
        avg_r = f"{stats['avg_r']:+.2f}R" if stats["avg_r"] is not None else "n/a"
        alpha = f"{stats['avg_alpha']:+.1f}%" if stats["avg_alpha"] is not None else "n/a"
        print(f"\n📈 Suivi : {stats['total']} picks | TP1 touche: {stats['tp1_rate']}% "
              f"| SL touche: {stats['sl_rate']}% | Resultat moyen: {avg} "
              f"| R moyen: {avg_r} | Alpha vs SOL: {alpha}")
        for name, b in stats["buckets"].items():
            print(f"   Score {name} : {b['n']} picks, {b['avg_pct']:+.1f}% moyen, "
                  f"{b['win_rate']}% gagnants")
        if stats.get("paper_avg") is not None:
            print(f"   💰 Plan simulé : {stats['paper_avg']:+.1f}% moyen, "
                  f"{stats['paper_win']}% gagnants")
        if stats["provisional"]:
            print("   ⚠ Echantillon faible — statistiques provisoires")

    # Alertes de risque sur les positions ouvertes (events du site)
    risk_alerts = check_open_risk(history, since_iso=state.get("updated_at"))
    if risk_alerts:
        print("\n🚨 ALERTES RISQUE (positions ouvertes) :")
        for a in risk_alerts:
            print(f"   {a}")

    # dedup Telegram : n'envoyer que si quelque chose a change
    # (nouveaux picks, changement de nombre de positions ouvertes, alertes, regime)
    fp = json.dumps({
        "picks": [t.get("mint") for t in picks],
        "open": sum(1 for r in history.get("recs", []) if not r.get("closed")),
        "alerts": risk_alerts or [],
        "regime": regime_note or "",
    }, sort_keys=True, ensure_ascii=False)
    prev_fp = state.get("last_msg_fp")
    skip_msg = bool(args.send) and fp == prev_fp
    if skip_msg:
        print("[-] Rien de nouveau depuis le dernier scan — message Telegram omis")

    # Audit optionnel de l'historique (flag --history)
    audit_report = None
    if args.history:
        audits = audit_history(history, price_map)
        if args.history_full:
            sel, missing, close = filter_audits_by_crypto(audits, args.history_full)
            if missing is not None:
                close_txt = (f" (vouliez-vous dire : "
                             f"{', '.join(esc(c) for c in close)} ?)") if close else ""
                print(f"[!] Aucune reco pour '{esc(args.history_full)}'{close_txt}. "
                      f"Suivies : {', '.join(esc(m) for m in missing)}")
            else:
                crypto_history = {"recs": [a["rec"] for a in sel]}
                audit_report = format_audit_report(sel, crypto_history)
                print("\n" + audit_report)
        else:
            audit_report = format_audit_compact(audits, history)
            print("\n" + audit_report)

    if args.send and not skip_msg:
        msg = build_telegram_message(picks, len(tokens), args.min_score,
                                     changes, history_section, note=regime_note,
                                     risk_alerts=risk_alerts)
        keyboard = None
        if pick:
            keyboard = build_pick_keyboard(pick.get("mint"))
        send_telegram(msg, config, keyboard=keyboard)
        msg_fp = fp
        if audit_report:
            send_telegram(audit_report, config)
    else:
        msg_fp = prev_fp

    save_state(ranked, extra={"candidates": streaks, "last_msg_fp": msg_fp})
    print(f"[+] Etat sauvegarde : {STATE_PATH}")


if __name__ == "__main__":
    main()
