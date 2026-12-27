import os
import sys
import json
import time
import subprocess
import requests

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
TOOL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cryptopassport_tool.py")

COMMANDS = {"go", "/go", "scan", "/scan", "start"}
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
            timeout=15,
        )
    except requests.RequestException as e:
        print(f"[!] Erreur envoi message: {e}")


def run_scan():
    print("[*] Lancement du scan...")
    result = subprocess.run(
        [sys.executable, TOOL_PATH, "--send"],
        capture_output=True, text=True, timeout=600,
    )
    if result.returncode == 0:
        print("[+] Scan termine, rapport envoye")
        return True
    print(f"[!] Erreur scan: {result.stderr[-500:]}")
    return False


def run_scan_github(gh_token: str, gh_repo: str, gh_branch: str = "main") -> bool:
    """Declenche le workflow GitHub Actions a la place du scan local."""
    url = f"https://api.github.com/repos/{gh_repo}/actions/workflows/scan.yml/dispatches"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        r = requests.post(url, headers=headers,
                          json={"ref": gh_branch}, timeout=30)
        if r.status_code == 204:
            print(f"[+] Workflow declenche sur {gh_repo}")
            return True
        print(f"[!] Erreur GitHub API: {r.status_code} {r.text[:300]}")
    except requests.RequestException as e:
        print(f"[!] Erreur reseau GitHub: {e}")
    return False


def watch_github_run(gh_token: str, gh_repo: str, timeout_s: int = 600):
    """Attend la fin du dernier run et renvoie sa conclusion."""
    url = f"https://api.github.com/repos/{gh_repo}/actions/runs?per_page=1"
    headers = {"Authorization": f"Bearer {gh_token}",
               "Accept": "application/vnd.github+json"}
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = requests.get(url, headers=headers, timeout=30)
            runs = r.json().get("workflow_runs", [])
            if runs:
                run = runs[0]
                status = run.get("status")
                if status == "completed":
                    return run.get("conclusion")  # success / failure / ...
        except requests.RequestException:
            pass
        time.sleep(10)
    return "timeout"


def load_github_config():
    """Config GitHub optionnelle : declenchement Actions au lieu du scan local."""
    gh_token = gh_repo = gh_branch = None
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        gh = cfg.get("github", {})
        gh_token, gh_repo, gh_branch = (gh.get("token"), gh.get("repo"),
                                        gh.get("branch", "main"))
    gh_token = gh_token or os.environ.get("GH_TOKEN")
    gh_repo = gh_repo or os.environ.get("GH_REPO")
    if gh_token and gh_repo:
        return gh_token, gh_repo, gh_branch or "main"
    return None, None, None


def main():
    token, chat_id = load_credentials()
    gh_token, gh_repo, gh_branch = load_github_config()
    mode = f"github ({gh_repo})" if gh_repo else "local"
    print("[*] Ecoute des commandes Telegram... (Ctrl+C pour arreter)")
    print(f"    Mode scan : {mode}")
    print(f"    Commandes : {', '.join(sorted(COMMANDS))}")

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
                    if gh_repo:
                        send_message(token, chat_id,
                                     "🚀 Scan GitHub Actions lance, rapport dans ~1 minute...")
                        ok = run_scan_github(gh_token, gh_repo, gh_branch)
                        if ok:
                            conclusion = watch_github_run(gh_token, gh_repo)
                            if conclusion == "success":
                                send_message(token, chat_id, "✅ Workflow termine avec succes")
                            else:
                                send_message(token, chat_id,
                                             f"⚠ Workflow termine : {conclusion}")
                        else:
                            send_message(token, chat_id,
                                         "❌ Impossible de lancer le workflow GitHub")
                    else:
                        send_message(token, chat_id,
                                     "🚀 Scan lance, rapport dans quelques secondes...")
                        ok = run_scan()
                        if not ok:
                            send_message(token, chat_id,
                                         "❌ Erreur pendant le scan, voir les logs")
                        else:
                            send_message(token, chat_id,
                                         "✅ Scan termine, aucun token qualifie cette fois-ci.")
                    scanning = False

                elif text in STOP_WORDS:
                    send_message(token, chat_id, "👋 Listener arrete.")
                    break

                else:
                    send_message(
                        token, chat_id,
                        "Commandes disponibles :\n"
                        "• go — lancer un scan complet\n"
                        "• stop — arreter le listener",
                    )

        except requests.RequestException as e:
            print(f"[!] Erreur reseau: {e}, nouvelle tentative dans 10s")
            time.sleep(10)
        except KeyboardInterrupt:
            print("\n[*] Arret du listener")
            break


if __name__ == "__main__":
    main()
