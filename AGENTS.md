# AGENTS.md — Contexte pour reprendre le travail

> **Lire ce fichier en premier.** Il donne tout l'état du projet pour reprendre
> le travail (humain ou agent). Complété par `README.md` (vue humaine),
> `docs/ROADMAP.md` (fait / à faire) et `docs/OPERATIONS.md` (procédures).

---

## 1. Identité du projet

**`alertes-cryptopassort`** — bot Telegram qui scanne les memecoins Solana, les
note, recommande les meilleurs avec un **plan d'achat/vente**, simule le trade
(paper trading), suit la **performance réelle** et envoie des rapports Telegram.

- **Repo GitHub** : `wbentaala/alertes-cryptopassport` (public)
- **Bot Telegram** : `AiCryptalerts` (token + chat ID dans `config.json`, gitignoré)
- **Objectif utilisateur** : atteindre la **meilleure performance possible avec le
  temps**. Le bot est actuellement **pérdant** (~-7% moyen par trade, ~20% de trades
  gagnants) — l'amélioration de la performance est la priorité n°1.

## 2. État actuel (au dernier commit)

**Ce qui fonctionne :**
- Scan toutes les **30 min, 24/7** (cron Cloudflare → GitHub Actions)
- Sélection : top 3 tokens (score ≥ 75) avec plan DCA + TP/SL + trailing
- Paper trading fidèle + cash-flow par trade + suivi de performance
- Commandes Telegram : `go`, `audit`, `audit <CRYPTO>`, `liste`, `autopsy`
- Audit compact + détaillé par crypto + analyse live + "pourquoi pas recommandé"
- Persistance : cache GitHub + archive git de `history.json`/`state.json`

**Filtres volontairement DÉSACTIVÉS (réactivables) :**
- `confirm_scans: 1` → confirmation multi-scans désactivée (était 2)
- `sol_drop_skip_pct: null` → garde-fou régime SOL désactivé (était -3)
- `require_demand: true` → **filtre de demande ACTIF** (le seul garde-fou marché restant)

**Performance (volatile, voir `docs/ROADMAP.md`) :** ~42 recommandations, en
perte (~-7% moyen). Les durcissements récents (demande, ATH, accumulation,
cooldown, trailing) sont censés inverser la tendance — à valider avec le temps.

## 3. Architecture

```
Telegram ("go") ──▶ Cloudflare Worker (worker/worker.js)
                         │  webhook + cron */30
                         ▼
                   GitHub API (workflow_dispatch, mode=scan/audit/list/autopsy)
                         ▼
                   GitHub Actions (.github/workflows/scan.yml)
                         ▼
                   cryptopassport_tool.py  ──▶  rapport Telegram
                         │
        ┌────────────────┼─────────────────┐
        ▼                ▼                 ▼
  CryptoPassport    DexScreener        CoinGecko
  (Supabase)        (batch /30)        (prix SOL)
```

**Sources de données :**
- **CryptoPassport** : Supabase/PostgREST `https://realtime.demoinvest.llc/rest/v1`
  (clé anon dans le code). Tables : `tokens`, `deployers`, `token_snapshots`,
  `events`, `signals`. ⚠️ `token_snapshots` ne conserve que **~2 jours** (rotatif).
- **DexScreener** : `https://api.dexscreener.com/tokens/v1/solana/{m1,m2,...}`
  (batch de 30 mints). Donne momentum h1/h6/h24, volume, txns, âge, socials.
- **CoinGecko** : prix SOL (`simple/price`) pour l'alpha et (autrefois) le régime.

**Fichiers clés :**
| Fichier | Rôle |
|---|---|
| `cryptopassport_tool.py` | Cœur : fetch, score, filtres, picks, paper trading, historique, audit, rapports |
| `worker/worker.js` | Worker Cloudflare : webhook Telegram → dispatch GitHub Actions |
| `.github/workflows/scan.yml` | Action : exécute le scan, persiste l'état (cache + git) |
| `telegram_listener.py` | Listener long-polling local (optionnel/legacy, remplacé par le Worker) |
| `backtest.py`, `backtest_sl.py`, `backtest_tp.py` | Backtests scoring / SL / TP |
| `test_paper.py`, `test_verification.py` | Tests du moteur paper et de l'audit |
| `config.json` | Config locale (gitignorée, contient les secrets) |

## 4. Scoring & filtres (le cœur métier)

**`score_token(t)`** — score base 100 puis pénalités :
- Base : risque site (35) + statut (15) + liquidité (15) + holders (25, log) + concentration (10)
- Pénalités : **pump** (0-10), **dump** (0-8), **distance ATH** (0-15), **DexScreener** (0-12)
- **Accumulation** (±10) : croissance holders + accélération volume/transactions
- Score final borné 0-100. `risk_score` du site : 0=parfait, 100=danger.

**Filtres de sélection (`selective_picks` + pipeline `main`) :**
tier clean/caution · statut live · liq ≥ 5k$ · volume > 0 · score ≥ min_score ·
pas de position ouverte · pas de cooldown 48h · deployer pas SCAM ·
drawdown ATH ≤ max_dd · **demande** (achats ≥ 45% ET momentum h1/h6 > 0) ·
confirmation (désactivée) · régime SOL (désactivé) · top N par score.

**Constantes (haut de `cryptopassport_tool.py`) :**
```python
SL_PCT = 20.0                      # stop loss -20%
TP_LADDER = (1.18, 1.38, 1.80)     # TP fixe de repli (+18/+38/+80)
TRAIL_PCT = 15.0                   # trailing -15% du pic (actif après TP1)
BUY_PLAN = [(0.50,1.00),(0.30,0.94),(0.20,0.88)]   # DCA entrée/-6%/-12%
SELL_PLAN = [("TP1",0.30),("TP2",0.40)]            # ventes 30%/40%/solde
MAX_REC_DAYS = 14                  # timeout d'une reco
```
Les TP sont **calibrés sur la volatilité** (`price_amplitude` 24h) avec repli sur
`TP_LADDER`. Config via `config.json` → `scanner` (min_score, max_ath_drawdown_pct,
confirm_scans, require_demand, sol_drop_skip_pct, trail_pct, reentry_cooldown_hours).

## 5. Conventions de code (IMPORTANT)

- **Toujours échapper le HTML** : Telegram utilise `parse_mode=HTML`. Tout contenu
  dynamique (symbole, nom, raison, âge…) passe par **`esc()`**. Un `<` ou `&` brut
  → erreur 400 et message rejeté (silencieux côté job). **N'jamais** injecter de
  donnée brute dans un message.
- **Moteur paper idempotent** : `paper_step` ne compte jamais deux fois un niveau
  (ordres one-shot). Rejouer la même série de prix est sans effet.
- **Dedup historique** : par `(mint, recommended_at)` — un mint peut avoir
  **plusieurs entrées** (ré-entrée après clôture). Ne pas dédupliquer par mint seul.
- **Fusions git** : en cas de conflit sur `history.json`, fusionner en **union
  dédupliquée par (mint, recommended_at)** ; pour `state.json`, prendre la version
  du bot (production). Voir `docs/OPERATIONS.md`.

## 6. Gotchas critique (appris à la dure)

1. **`download-artifact@v4` ne lit que le run courant** → utiliser `actions/cache`
   pour la persistance inter-runs (déjà en place).
2. **Rétention `token_snapshots` ~2 jours** → les vieux trades ne sont pas
   rejouables intégralement ; l'audit le signale ("couverture snapshots nulle").
3. **Conflits git fréquents** : le bot committe `history.json`/`state.json` toutes
   les 30 min. Avant de push du code : `git pull --rebase` puis résoudre (fusion
   historique / state du bot). Voir OPERATIONS.
4. **Le Worker Cloudflare n'est PAS auto-déployé** : toute modif de `worker/worker.js`
   doit être **recopiée à la main** dans workers.cloudflare.com → Deploy. Sinon les
   nouvelles commandes Telegram ne marchent pas.
5. **`entry_dex` archivé depuis récemment** → l'autopsie n'a de sens qu'avec ~50
   trades clôturés (pas avant ~1-2 semaines).
6. **Symboles multiples** : plusieurs tokens peuvent partager un symbole (ex. SOLC×3).
   `find_token_by_query` prend le plus liquide.
7. **PowerShell** casse les `python -c "..."` avec quotes/imbrications → passer par
   des fichiers scripts temporaires pour les tests one-shot.

## 7. Comment travailler ici (run / test / commit)

```bash
# Syntaxe
python -c "import ast; ast.parse(open('cryptopassport_tool.py',encoding='utf-8').read())"
node --check worker/worker.js

# Tests
python test_paper.py          # moteur paper trading
python test_verification.py   # audit / replay

# Exécutions locales (sans envoyer)
python cryptopassport_tool.py --top 3          # scan
python cryptopassport_tool.py --list           # liste des tokens
python cryptopassport_tool.py --autopsy        # autopsie
python cryptopassport_tool.py --history-only   # audit compact
python cryptopassport_tool.py --history-full MASK  # audit détaillé d'un token
# Ajouter --send pour envoyer sur Telegram (utilise config.json local)

# Commit (Toujours pull --rebase avant push ; gérer conflits data)
git add <fichiers>
git commit -m "message"
git pull --rebase origin main   # résoudre conflits history/state si besoin
git push
```

**Ne jamais committer `config.json`** (secrets Telegram/GitHub) — il est gitignoré.

## 8. Reprendre le travail

→ Voir **`docs/ROADMAP.md`** pour la liste détaillée **fait / en cours / à faire**
et les prochaines étapes recommandées. La priorité est l'**amélioration de la
performance** (autopsie → recalibrage, A/B test de stratégies).
