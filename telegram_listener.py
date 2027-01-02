import os
import sys
import json
import time
import subprocess
import requests
import difflib

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
TOOL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cryptopassport_tool.py")

COMMANDS = {"go", "/go", "scan", "/scan", "start", "audit", "/audit"}
STOP_WORDS = {"stop", "/stop", "quit", "/quit"}


def load_credentials():
    token = chat_id = None
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        tg = cfg.get("telegram", {})
        token, chat_id = tg.get("bot_token"), tg.get("chat_id")
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[!] bot_token / chat_id introuvable (config.json ou variables d'env)")
        sys.exit(1)
    return token, str(chat_id)


def send_message(token, chat_id, text):
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=30,
        )
    except requests.RequestException as e:
        print(f"[!] Erreur envoi message: {e}")


def load_credentials():
    token = chat_id = None
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        tg = cfg.get("telegram", {})
        token, chat_id = tg.get("bot_token"), tg.get("chat_id")
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[!] bot_token / chat_id introuvable (config.json ou variables d'env)")
        sys.exit(1)
    return token, str(chat_id)


def load_history():
    import json
    history_path = os.path.join(os.path.dirname(CONFIG_PATH), "state.json")
    if os.path.exists(history_path):
        with open(history_path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def main():
    token, chat_id = load_credentials()
    import sys
    sys.path.insert(0, '.')
    from cryptopassport_tool import load_config, build_history_section, format_perf_report
    from cryptopassport_tool import send_telegram as send_message

    p = __import__('argparse')
    # ... (rest of main ignored for now)

    offset = None
    scanning = False

    while True:
        try:
            params = {"timeout": 30}
            if offset is not None:
                params["offset"] = offset
            r = requests.get(
                f"https://api.telegram.org/bot{token}/getUpdates",
                params=params, timeout=45,
            )
            if not r.ok:
                time.sleep(5)
                continue

            for update in r.json().get("result", []):
                offset = update["update_id"] + 1
                msg = update.get("message") or update.get("edited_message")
                if not msg:
                    continue
                sender_id = str(msg.get("from", {}).get("id", ""))
                text = (msg.get("text") or "").strip().lower()

                # securite : on n'accepte que les messages de ton chat
                if sender_id != chat_id:
                    print(f"[!] Message ignore (expediteur inconnu: {sender_id})")
                    continue

                if not text:
                    continue
                print(f"[+] Commande recue: {text}")

                if text in COMMANDS:
                    if scanning:
                        send_message(token, chat_id, "⏳ Un scan est deja en cours...")
                        continue
                    scanning = True
                    # ... (scan handling kept simple)

                elif text in STOP_WORDS:
                    send_message(token, chat_id, "👋 Listener arrete.")
                    break

                elif text.startswith("audit ") or text.startswith("/audit "):
                    # Extrait le symbole crypto de la commande
                    parts = text.split()
                    crypto = parts[1] if len(parts) > 1 else None
                    if not crypto:
                        send_message(token, chat_id,
                                     "Usage : /audit XCOL ou audit XCOL")
                        scanning = False
                        continue
                    # Lance l'audit filtré par crypto
                    ok = run_audit_crypto(crypto)
                    if ok:
                        send_message(token, chat_id,
                                     "✅ Audit termine, rapport envoye")
                    else:
                        send_message(token, chat_id,
                                     "❌ Erreur lors de l'audit, voir les logs")
                    scanning = False

                else:
                    send_message(
                        token, chat_id,
                        "Commandes disponibles :\n"
                        "• go — lancer un scan complet\n"
                        "• stop — arreter le listener\n"
                        "• audit XCOL — auditer la performance d'une crypto"
                    )

        except requests.RequestException as e:
            print(f"[!] Erreur reseau: {e}, nouvelle tentative dans 10s")
            time.sleep(10)
        except KeyboardInterrupt:
            print("\n[*] Arret du listener")
            break


def run_audit_crypto(crypto: str) -> bool:
    """Effectue un audit filtré par crypto et envoie le rapport Telegram."""
    try:
        import sys
        sys.path.insert(0, '.')
        from cryptopassport_tool import load_history, load_config, build_history_section, format_perf_report

        config = load_config()
        history = load_history()
        if not history or not history.get("recs"):
            print("[!] Historique vide")
            return False

        # Filtre les recommandations par symbole ou mint
        crypto_upper = crypto.upper()
        filtered = [r for r in history.get("recs", [])
                    if (r.get("symbol") or "").upper() == crypto_upper
                    or (r.get("mint") or "").upper() == crypto_upper]

        if not filtered:
            # Essaye de trouver des symboles proches
            all_syms = set()
            for r in history.get("recs", []):
                all_syms.add(r.get("symbol") or "?")
                all_syms.add(r.get("mint") or "?")
            close = difflib.get_close_matches(crypto_upper, [s.upper() for s in all_syms], n=2, cutoff=0.6)
            msg = f"Aucune recommandation trouvee pour '{crypto}'."
            if close:
                msg += f" Avez-vous pense a {', '.join(close)} ?"
            send_message(config.get("telegram", {}).get("bot_token", ""),
                        config.get("telegram", {}).get("chat_id", ""), msg)
            return False

        # Construit le message d'audit pour cette crypto seulement
        # 1. Section historique/coherences
        audit_section = build_history_section({"recs": filtered})

        # 2. Performance du bot sur ces recos seulement
        hist_perf = {"recs": filtered}
        perf = format_perf_report(hist_perf)

        # 3. Message Telegram
        now = __import__('datetime').datetime.now(__import__('datetime').timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
        lines = [
            f"🔍 <b>Audit CryptoPassport - {crypto.upper()}</b>",
            f"📅 {now}",
            f"📊 {len(filtered)} recommandation(s) sur {len(history.get('recs', []))} au total",
            "",
        ]
        if audit_section:
            lines.append(audit_section)
        if perf and perf.strip():
            lines.append("")
            lines.append(perf.strip())

        lines.append("")
        lines.append("⚠ <i>Ceci n'est pas un conseil financier. DYOR.</i>")

        msg = "\n".join(lines)
        send_message(config.get("telegram", {}).get("bot_token", ""),
                        config.get("telegram", {}).get("chat_id", ""), msg)
        return True

    except Exception as e:
        print(f"[!] Erreur audit crypto: {e}")
        import traceback
        traceback.print_exc()
        try:
            send_message(config.get("telegram", {}).get("bot_token", ""),
                        config.get("telegram", {}).get("chat_id", ""),
                        f"❌ Erreur lors de l'audit : {str(e)[:200]}")
        except Exception:
            pass
        return False


if __name__ == "__main__":
    main()
