# ROADMAP — fait / en cours / à faire

> Snapshot de l'avancement. Le contexte technique est dans [`AGENTS.md`](../AGENTS.md),
> les procédures dans [`OPERATIONS.md`](OPERATIONS.md).
> **Priorité n°1 du projet : améliorer la performance du bot** (actuellement perdant).

---

## 📸 État des lieux

- **Performance** : le bot est **pérdant** (~-7% moyen par trade, ~20% de trades
  gagnants sur ~42 recommandations). La majorité des pertes = **SL touchés**.
- **Cap** : durcissement de la sélection (demande, ATH, accumulation, cooldown,
  trailing stop) pour remonter l'espérance. À valider dans les semaines à venir.
- **Boucle d'amélioration visée** : paper trading → autopsie (gagnants vs perdants)
  → recalibrage des filtres → itération. **L'autopsie est l'outil clé**, mais elle
  n'a de sens qu'avec ~50 trades clôturés (pas encore atteint).

---

## ✅ Fait

### Données & scoring
- [x] Fetch CryptoPassport (API Supabase découverte via les chunks JS du site)
- [x] Scoring multi-critères (risque, statut, liquidité, holders, concentration)
- [x] Vérique historique des **deployers** (détection SCAM / rugs)
- [x] Enrichissement **DexScreener** (momentum h1/h6/h24, volume, txns, âge, socials)
- [x] Pénalités : **pump**, **dump**, **distance ATH**, critères DexScreener
- [x] Signaux d'**accumulation** (croissance holders, accélération volume/transactions)
- [x] TP **calibrés sur la volatilité** (amplitude 24h) + échelle fixe de repli

### Sélection & trade
- [x] Mode sélectif (top N, score minimum)
- [x] Filtres : tier/statut/liquidité/volume/score/déjà-reco/cooldown/scam/drawdown ATH
- [x] **Filtre de demande** (pression achats ≥ 45% + momentum h1/h6) — *actif*
- [x] **Confirmation multi-scans** — *construite, désactivée (`confirm_scans: 1`)*
- [x] **Garde-fou régime SOL** — *construit, désactivé (`sol_drop_skip_pct: null`)*
- [x] Plan de trade : **DCA** (50/30/20) + TP progressifs + **SL** + **trailing stop**
- [x] **Cooldown de ré-entrée** (48h après clôture)
- [x] Ré-entrée autorisée après clôture (multi-entrées par mint, dedup par date)

### Paper trading & performance
- [x] Moteur paper **idempotent** (rejeu sans double comptage)
- [x] **Cash-flow par trade** (engagé, encaissé par TP/sortie, net)
- [x] Suivi : R-multiple, alpha vs SOL, MAE/MFE, par tranche de score, par issue
- [x] Issues : SL / TRAIL / TP3 (EXIT) / TIMEOUT (14 j)

### Audit & analyse
- [x] Audit **replay** des snapshots (détection TP/SL entre deux scans)
- [x] Audit **compact** + **détaillé par crypto** (`audit <CRYPTO>`)
- [x] **Analyse live** d'un token hors historique + section **« pourquoi pas recommandé »**
- [x] **Autopsie** (gagnants vs perdants sur `entry_dex`) — *outil prêt, données pas
  encore suffisantes*

### Telegram & infra
- [x] Bot Telegram : `go`, `audit`, `audit <CRYPTO>`, `liste`, `autopsy`
- [x] **Cloudflare Worker** (webhook Telegram → dispatch GitHub Actions)
- [x] Scheduling **cron Cloudflare `*/30` → 24/7** (heure Paris gérée côté outil)
- [x] GitHub Actions (scan + modes audit/list/autopsy)
- [x] Persistance **cache GitHub** + **archive git** de l'historique
- [x] **Dedup Telegram** (message seulement si changement)
- [x] **Échappement HTML** systématique (fix critique erreur 400)
- [x] Liste enrichie (âge, holders, pression d'achat, marqueur inactif)

### Qualité
- [x] Backtests : scoring, **SL** (−30% optimal), **TP** (peu d'impact), grille
- [x] Tests : `test_paper.py` (moteur paper), `test_verification.py` (audit)
- [x] Documentation (README, AGENTS, ROADMAP, OPERATIONS)

---

## 🔄 En cours / récent (à surveiller)

- **Durcissement de la sélection** (demande + ATH + accumulation + cooldown +
  trailing) déployé — **impact à mesurer** dans les prochains jours/semaines via
  la section performance et l'autopsie.
- **`confirm_scans` et régime SOL désactivés** — réactiver si trop de mauvais picks
  apparaissent (voir OPERATIONS pour les valeurs).

---

## 📋 À faire (backlog, par priorité)

### 🔴 Priorité haute — performance
1. **Attendre ~50 trades clôturés puis lancer l'autopsie** → identifier objectivement
   quels critères d'entrée prédisent la réussite → **recalibrer filtres/poids**.
   *(L'outil `autopsy` est prêt ; il manque les données.)*
2. **A/B test de stratégies** (pas encore construit) : simuler en parallèle 2-3
   variantes (trailing -10/-15/aucun ; SL -20/-25 ; TP fixes vs volatilité) sur les
   mêmes picks et comparer le P&L réalisé. → laisse la data choisir la config.
3. **Réactiver au besoin** `confirm_scans` (2) et/ou le régime SOL si les picks se
   dégradent.

### 🟠 Priorité moyenne — visibilité & confort
4. **Résumé hebdomadaire** (dimanche) : perf semaine, meilleur/pire, évolution TP1,
   alpha vs SOL.
5. **Dashboard web** (GitHub Pages) : courbe d'équité depuis `history.json`,
   historique des picks, taux de réussite. *(history.json déjà dans le repo.)*
6. **Watchlist personnelle** : commande `watch <MINT>` pour suivre un token précis
   et être alerté sur ses mouvements.

### 🟡 Priorité basse — raffinements
7. **Diversification deployer/cluster** : max 1 pick par deployer (jamais 2 tokens
   du même cluster d'insiders — `cluster_id` dispo dans la table `deployers`).
8. **Position sizing par score** : suggérer la taille de position (% portefeuille)
   selon score + liquidité.
9. **Archiver nos propres prix** par reco (échantillons dans history.json) pour que
   l'audit survive à la rétention ~2 j du site.
10. **Pivot éventuel : univers bonding curve** (tokens pré-hype, premières heures) —
    plus risqué mais seul où un edge « 100x » est plausible. *Spéculatif.*

---

## 📉 Journal de performance (repères)

| Période | Trades | Résultat cumulé | Moyen/trade | Gagnants |
|---|---|---|---|---|
| Avant durcissement | ~41 | ~-285 $ | ~-6.9 % | ~22 % |
| Après durcissement | _à mesurer_ | _à mesurer_ | _à mesurer_ | _à mesurer_ |

> Les chiffres évoluent à chaque scan. La référence fiable = la section
> **📊 PERFORMANCE** des rapports Telegram + `python cryptopassport_tool.py --autopsy`
> une fois assez de trades clôturés.

---

## 🧭 Principes directeurs (rappel)

- **Sécurité d'abord** : éviter les rugs/tokens morts avant de chercher l'alpha.
- **Le filtre de demande est le dernier garde-fou marché** — l'a garder actif ;
  ne pas le désactiver sans raison forte (acheter un token sans acheteurs = perte
  quasi certaine).
- **Mesurer avant d'optimiser** : ne pas recalibrer sur l'intuition, attendre les
  données de l'autopsie.
- **Peu de picks de qualité > beaucoup de picks mediocres** : en marché calme,
  l'absence de pick est un comportement sain, pas un bug.
