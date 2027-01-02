# Alertes CryptoPassport 🛡

Bot Telegram qui scanne les memecoins Solana, les note, recommande les meilleurs
avec un **plan d'achat/vente**, simule le trade et suit la **performance réelle**.

> **Tu reprends le travail (toi ou un agent) ?** Lis d'abord [`AGENTS.md`](AGENTS.md)
> (état du projet, architecture, conventions, gotchas), puis [`docs/ROADMAP.md`](docs/ROADMAP.md)
> (fait / à faire) et [`docs/OPERATIONS.md`](docs/OPERATIONS.md) (procédures).

## Ce que ça fait

- **Scan** toutes les 30 min (24/7) via un cron Cloudflare → GitHub Actions
- **Sélection** des meilleurs tokens (score, risque, liquidité, holders, demande,
  drawdown ATH, accumulation…) → top 3 recommandés
- **Plan de trade** par token : achat échelonné (DCA), take-profits calibrés sur la
  volatilité, stop-loss + **trailing stop**
- **Paper trading** fidèle + cash-flow par trade + suivi de performance (R-multiple,
  alpha vs SOL, taux de réussite)
- **Rapports Telegram** : scan, audit de l'historique, analyse d'un token, liste des
  cryptos, autopsie gagnants/perdants

## Commandes Telegram

| Commande | Action |
|---|---|
| `go` / `scan` | Lance un scan + rapport sélectif |
| `audit` | Audit compact de l'historique des trades |
| `audit <CRYPTO>` | Audit détaillé d'un token (trades ou analyse live + pourquoi pas recommandé) |
| `liste` / `list` | Liste de tous les cryptos analysables (avec âge, holders, pression d'achat) |
| `autopsy` / `auto` | Autopsie : critères d'entrée gagnants vs perdants |

## Architecture (résumé)

```
Telegram ──▶ Cloudflare Worker ──▶ GitHub Actions ──▶ cryptopassport_tool.py ──▶ Telegram
              (webhook + cron)      (scan + état)        (score/filtres/paper)
```

- **Données** : CryptoPassport (Supabase) + DexScreener + CoinGecko
- **Worker** : [`worker/worker.js`](worker/worker.js) — pont Telegram → GitHub
- **Outil** : [`cryptopassport_tool.py`](cryptopassport_tool.py) — tout le métier
- **Action** : [`.github/workflows/scan.yml`](.github/workflows/scan.yml)

Détails complets dans [`AGENTS.md`](AGENTS.md).

## Démarrage rapide (local)

```bash
pip install -r requirements.txt

# Config : copier et remplir config.json (bot_token, chat_id) — voir AGENTS.md §4
# (config.json est gitignoré, ne jamais le committer)

python cryptopassport_tool.py --top 3            # scan (affiche seulement)
python cryptopassport_tool.py --top 3 --send     # scan + envoi Telegram
python cryptopassport_tool.py --list             # liste des tokens
python cryptopassport_tool.py --autopsy          # autopsie
python test_paper.py                             # tests
```

## Déploiement (résumé)

1. **GitHub** : repo `wbentaala/alertes-cryptopassport`, secrets
   `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`
2. **Cloudflare Worker** `cryptopassport-bridge` : coller `worker/worker.js`,
   définir les variables/secrets, Cron Trigger `*/30 * * * *`
3. **Webhook Telegram** pointing vers le Worker (avec `secret_token`)

Procédure détaillée : [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

## Structure du repo

```
├── cryptopassport_tool.py    # cœur du bot
├── worker/worker.js          # Worker Cloudflare
├── .github/workflows/scan.yml
├── telegram_listener.py      # listener local (legacy/optionnel)
├── backtest*.py              # backtests scoring/SL/TP
├── test_*.py                 # tests
├── config.json               # config locale (gitignorée)
├── AGENTS.md                 # contexte agent  ← commencer ici
├── docs/ROADMAP.md           # fait / à faire
└── docs/OPERATIONS.md        # procédures
```

---
*Pas de conseil financier. DYOR. Le bot est un outil d'aide à la décision — il est
actuellement en phase d'amélioration de sa performance (voir ROADMAP).*
