# OPERATIONS — procédures & dépannage

> Manuel opérationnel. Contexte technique : [`AGENTS.md`](../AGENTS.md).
> Roadmap : [`ROADMAP.md`](ROADMAP.md).

---

## 1. Commandes Telegram

| Commande | Effet | Mode GitHub |
|---|---|---|
| `go` / `scan` / `start` | Scan complet + rapport sélectif | `mode=scan` |
| `audit` / `histo` / `verif` | Audit compact de l'historique | `mode=audit` |
| `audit <CRYPTO>` | Audit détaillé d'un token (ou analyse live) | `mode=audit:<CRYPTO>` |
| `liste` / `list` / `cryptos` | Liste des cryptos analysables | `mode=list` |
| `autopsy` / `autopsie` / `auto` | Autopsie gagnants vs perdants | `mode=autopsy` |

Le Worker vérifie que le message vient du `TELEGRAM_ALLOWED_CHAT_ID` autorisé ;
les autres sont ignorés. Un message inconnu → réponse avec la liste des commandes.

---

## 2. Déploiement

### 2.1 GitHub
- Repo : `wbentaala/alertes-cryptopassport`
- **Secrets** (Settings → Secrets and variables → Actions) :
  - `TELEGRAM_BOT_TOKEN`
  - `TELEGRAM_CHAT_ID`
- Le workflow `.github/workflows/scan.yml` se déclenche en `workflow_dispatch`
  (le cron est côté Cloudflare, pas côté GitHub).

### 2.2 Cloudflare Worker (`cryptopassport-bridge`)
- URL : `https://cryptopassport-bridge.wassim-bentaala.workers.dev/`
- Code : coller le contenu de [`worker/worker.js`](../worker/worker.js)
- **Variables/Secrets** (Settings → Variables and Secrets) :

| Nom | Type | Valeur |
|---|---|---|
| `TELEGRAM_WEBHOOK_SECRET` | Secret | (token partagé avec Telegram) |
| `TELEGRAM_BOT_TOKEN` | Secret | token du bot |
| `TELEGRAM_ALLOWED_CHAT_ID` | Plaintext | chat ID autorisé |
| `GITHUB_TOKEN` | Secret | PAT fine-grained, permission **Actions: Read and write** sur le repo |
| `GITHUB_REPO` | Plaintext | `wbentaala/alertes-cryptopassport` |
| `GITHUB_WORKFLOW` | Plaintext | `scan.yml` |
| `GITHUB_REF` | Plaintext | `main` |

- **Cron Trigger** (Settings → Triggers) : `*/30 * * * *` (toutes les 30 min, 24/7).
  L'outil gère lui-même les heures/filtres ; le Worker déclenche un scan à chaque cron.

### 2.3 Webhook Telegram
Enregistrer le Worker comme webhook (une fois) :
```
https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://cryptopassport-bridge.wassim-bentaala.workers.dev/&secret_token=<TELEGRAM_WEBHOOK_SECRET>
```
Vérifier : `https://api.telegram.org/bot<TOKEN>/getWebhookInfo`.

---

## 3. ⚠️ Config locale vs GitHub (piège important)

`config.json` est **gitignoré** (secrets) → **il n'existe pas sur GitHub**.
- **En local** : l'outil lit `config.json` (scanner + telegram).
- **Sur GitHub** : `load_config()` renvoie `{}` → l'outil utilise les **défauts du
  code** (`sc.get(..., défaut)`).

👉 **Conséquence** : modifier `config.json` n'affecte **que les runs locaux**. Pour
changer le comportement des scans GitHub (cron), il faut modifier **les défauts dans
le code** (`cryptopassport_tool.py`) et pousser. Les secrets Telegram viennent des
**secrets GitHub** en CI (variables d'env), pas de config.json.

---

## 4. Tâches courantes

### 4.1 Mettre à jour le Worker (après modif de `worker/worker.js`)
Le Worker **n'est pas auto-déployé**. À chaque modification de `worker.js` :
1. workers.cloudflare.com → `cryptopassport-bridge` → **Edit code**
2. Remplacer par le contenu de `worker/worker.js` (GitHub → Copy raw file)
3. **Deploy**
4. Re-tester la commande concernée sur Telegram.

### 4.2 Résoudre un conflit git (history.json / state.json)
Le bot committe `history.json`/`state.json` toutes les 30 min → conflits fréquents
quand on pousse du code. Procedure :
```bash
git pull --rebase origin main
# Conflit sur history.json : FUSIONNER (union dédupliquée par (mint, recommended_at))
#   -> script python lisant :2: (bot) et :3: (local), union, tri par recommended_at
# Conflit sur state.json : prendre la version du bot (production)
#   -> git checkout --ours state.json   (pendant un rebase, --ours = upstream/bot)
git add history.json state.json
git -c core.editor=true rebase --continue
git push
```
**Ne jamais** dédupliquer `history.json` par mint seul (on perdrait les ré-entrées).

### 4.3 Réactiver un filtre désactivé
- **Confirmation multi-scans** : code `confirm_scans` défaut `1` → `2`
  (et/ou `config.json` `"confirm_scans": 2` pour le local).
- **Garde-fou régime SOL** : code `sol_drop_skip_pct` défaut `None` → `-3.0`
  (et/ou `config.json` `"sol_drop_skip_pct": -3.0`).
- Pousser le code pour que GitHub tienne compte du changement.

### 4.4 Lancer un scan / backtest manuellement
```bash
python cryptopassport_tool.py --top 3            # scan local (affiche)
python cryptopassport_tool.py --top 3 --send     # scan + envoi Telegram
python backtest_sl.py                            # backtest du SL
python backtest_tp.py                            # backtest des TP
python backtest.py                               # backtest du scoring
```
Ou via GitHub : Actions → Scan CryptoPassport → **Run workflow** (choisir le `mode`).

### 4.5 Tests
```bash
python test_paper.py          # moteur paper trading (scénarios SL/TP/TRAIL/timeout)
python test_verification.py   # audit / replay
node --check worker/worker.js # syntaxe Worker
```

---

## 5. Dépannage

| Symptôme | Cause probable | Solution |
|---|---|---|
| `Bad Request: can't parse entities` (erreur 400 Telegram) | `<` ou `&` brut dans le message | Tout contenu dynamique doit passer par `esc()`. Vérifier les nouvelles chaînes injectées. |
| Message Telegram jamais reçu mais job GitHub ✅ | Erreur Telegram affichée mais job non échoué | Regarder les **logs du run GitHub** (ligne `[!] Erreur Telegram`). |
| Nouvelle commande Telegram ignorée | Worker Cloudflare pas à jour | Recopier `worker.js` + Deploy (§4.1). |
| `download-artifact` ne récupère pas l'état | v4 ne lit que le run courant | Utiliser `actions/cache` (déjà en place). |
| Audit : « couverture snapshots nulle » | Rétention `token_snapshots` ~2 j | Normal pour les vieux trades ; l'audit le signale. |
| Autopsie « pas assez de trades » | `entry_dex` archivé depuis peu | Laisser tourner ~1-2 semaines (≥50 trades clôturés). |
| Picks = 0 alors que le marché bouge | Filtres trop stricts (demande/ATH/score) | Normal en marché calme ; vérifier l'entonnoir dans les logs du scan. |
| Conflit git à chaque push | Bot committe les data toutes les 30 min | §4.2 (fusion history / state du bot). |

---

## 6. Référence config (`config.json`, local uniquement)

```jsonc
{
  "telegram": { "bot_token": "...", "chat_id": "..." },
  "github":   { "token": "", "repo": "", "branch": "main" },
  "scanner": {
    "tiers": ["clean", "caution"],   // tiers inclus
    "phase": null,                    // ou "migrated"/"bonding_curve"
    "min_liq_usd": 1000,              // liquidité min au fetch
    "top_n": 3,                       // nb de picks envoyés
    "min_score": 75,                  // score minimum pour être qualifié
    "max_ath_drawdown_pct": 60,       // drawdown ATH max (60 = prix >= 40% ATH)
    "confirm_scans": 1,               // 1 = désactivé ; 2 = confirmation activée
    "require_demand": true,           // filtre de demande actif
    "sol_drop_skip_pct": null,        // null = désactivé ; -3 = garde-fou SOL
    "trail_pct": 15.0,                // trailing stop (-15% du pic) ; null = off
    "reentry_cooldown_hours": 48      // cooldown avant ré-entrée
  },
  "export_file": "top_tokens.json"
}
```
> ⚠️ Ces valeurs ne s'appliquent **qu'en local**. Sur GitHub, ce sont les défauts
> du code qui gouvernent (voir §3).

---

## 7. Contacts / ressources

- Repo : https://github.com/wbentaala/alertes-cryptopassport
- Worker : https://cryptopassport-bridge.wassim-bentaala.workers.dev/
- Site source des données : https://cryptopassport.io (API Supabase `realtime.demoinvest.llc`)
- DexScreener API : https://api.dexscreener.io (batch `/tokens/v1/solana/`)
