/**
 * Cloudflare Worker — pont Telegram -> GitHub Actions + scheduler
 *
 * 1) Webhook Telegram : declenche le workflow GitHub Actions "scan.yml"
 *    quand l'utilisateur envoie "go". Le rapport est envoye a Telegram
 *    par l'Action elle-meme.
 *
 * 2) Cron Trigger (configurer "0 * * * *" dans Cloudflare) : le worker
 *    decide lui-meme s'il faut scanner, en calculant l'heure de Paris
 *    (heure d'ete/hiver gerees automatiquement). Scan toutes les 2h
 *    entre 8h et 24h heure de Paris.
 *
 * Variables/Secrets a configurer dans le Worker (Cloudflare):
 *   TELEGRAM_WEBHOOK_SECRET  (secret)  — token partage avec Telegram (setWebhook secret_token)
 *   TELEGRAM_BOT_TOKEN       (secret)  — pour confirmer le lancement sur Telegram
 *   TELEGRAM_ALLOWED_CHAT_ID (plain)   — ton chat ID autorise
 *   GITHUB_TOKEN             (secret)  — fine-grained PAT, permission Actions: write
 *   GITHUB_REPO              (plain)   — ex: wbentaala/alertes-cryptopassport
 *   GITHUB_WORKFLOW          (plain)   — nom du fichier workflow (defaut: scan.yml)
 *   GITHUB_REF               (plain)   — branche (defaut: main)
 */

const COMMANDS = new Set(["go", "/go", "scan", "/scan", "start"]);
const AUDIT_COMMANDS = new Set(["audit", "/audit", "histo", "/histo", "verif", "/verif"]);
const LIST_COMMANDS = new Set(["liste", "/liste", "list", "/list", "cryptos", "/cryptos", "universe"]);
const AUTOPSY_COMMANDS = new Set(["autopsy", "/autopsy", "autopsie", "/autopsie", "auto", "/auto"]);

// Heures de Paris ou scanner (toutes les 2h de 8h a 24h ; 24h = 0h du jour suivant)
const SCAN_HOURS_PARIS = new Set([0, 8, 10, 12, 14, 16, 18, 20, 22]);

function parisHourMinute(date) {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Paris",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(date);
  const h = Number(parts.find((p) => p.type === "hour").value) % 24;
  const m = Number(parts.find((p) => p.type === "minute").value);
  return { h, m };
}

export default {
  // Cron Trigger Cloudflare (configurer "0 * * * *" = toutes les heures)
  // Le worker decide s'il scanne selon l'heure de Paris (gere l'ete/hiver).
  async scheduled(controller, env, ctx) {
    const { h, m } = parisHourMinute(new Date());
    const testAll = env.CRON_TEST_ALL === "1";

    // Ne scanner qu'a la première minute de l'heure cible (evite les doublons)
    // Mode test : variable CRON_TEST_ALL = "1" -> scan a chaque invocation
    if (!testAll && (m > 1 || !SCAN_HOURS_PARIS.has(h))) {
      console.log(`skip: ${h}h${String(m).padStart(2, "0")} Paris (hors créneau)`);
      return;
    }

    const ok = await triggerGitHub(env);
    console.log(`Scheduled scan ${h}h${String(m).padStart(2, "0")} Paris: ${ok ? "OK" : "ECHEC"}`);
    if (!ok) {
      await notifyTelegram(
        env.TELEGRAM_BOT_TOKEN,
        env.TELEGRAM_ALLOWED_CHAT_ID,
        "⚠️ Le scan planifié n'a pas pu être lancé (voir logs Worker)"
      );
    }
  },

  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("Method not allowed", { status: 405 });
    }

    // 1) Verifier que le webhook vient bien de Telegram (secret partage)
    const secret = request.headers.get("x-telegram-bot-api-secret-token");
    if (!env.TELEGRAM_WEBHOOK_SECRET || secret !== env.TELEGRAM_WEBHOOK_SECRET) {
      return new Response("Unauthorized", { status: 401 });
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("Bad request", { status: 400 });
    }

    const msg = update.message || update.edited_message;
    if (!msg || !msg.text) {
      return new Response("OK", { status: 200 });
    }

    // 2) Verifier que l'expediteur est autorise
    const chatId = String(msg.chat.id);
    if (chatId !== String(env.TELEGRAM_ALLOWED_CHAT_ID)) {
      return new Response("OK", { status: 200 }); // ignorer silencieusement
    }

    const text = msg.text.trim().toLowerCase();

    // 3) Commandes -> declencher GitHub Actions
    if (COMMANDS.has(text)) {
      const ok = await triggerGitHub(env, { mode: "scan" });
      await notifyTelegram(env.TELEGRAM_BOT_TOKEN, chatId, ok
        ? "🚀 Scan GitHub Actions lance, rapport dans ~1 minute..."
        : "❌ Erreur au lancement du scan (voir logs Worker)");
    } else if (AUDIT_COMMANDS.has(text) || text.startsWith("audit ")) {
      // "audit" ou "audit MASK" (crypto specifique)
      const crypto = text.startsWith("audit ") ? text.slice(6).trim() : "";
      const mode = crypto ? `audit:${crypto}` : "audit";
      const ok = await triggerGitHub(env, { mode });
      await notifyTelegram(env.TELEGRAM_BOT_TOKEN, chatId, ok
        ? (crypto
           ? `🔍 Audit detaille de ${crypto.toUpperCase()} lance, rapport dans ~1 minute...`
           : "🔍 Audit de l'historique lance, rapport dans ~1 minute...")
        : "❌ Erreur au lancement de l'audit (voir logs Worker)");
    } else if (LIST_COMMANDS.has(text)) {
      const ok = await triggerGitHub(env, { mode: "list" });
      await notifyTelegram(env.TELEGRAM_BOT_TOKEN, chatId, ok
        ? "📋 Liste des cryptos en cours, rapport dans ~1 minute..."
        : "❌ Erreur au lancement de la liste (voir logs Worker)");
    } else if (AUTOPSY_COMMANDS.has(text)) {
      const ok = await triggerGitHub(env, { mode: "autopsy" });
      await notifyTelegram(env.TELEGRAM_BOT_TOKEN, chatId, ok
        ? "🔬 Autopsie des trades en cours, rapport dans ~1 minute..."
        : "❌ Erreur au lancement de l'autopsie (voir logs Worker)");
    } else {
      await notifyTelegram(
        env.TELEGRAM_BOT_TOKEN, chatId,
        "Commandes :\n• go — lancer un scan\n"
        + "• audit — verifier l'historique des recos\n"
        + "• audit <CRYPTO> — audit/analyse d'un token\n"
        + "• liste — voir tous les cryptos analysables\n"
        + "• autopsy — gagnants vs perdants (calibrage)"
      );
    }

    // Telegram attend 200 rapidement
    return new Response("OK", { status: 200 });
  },
};

async function triggerGitHub(env, inputs) {
  const workflow = env.GITHUB_WORKFLOW || "scan.yml";
  const ref = env.GITHUB_REF || "main";
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${workflow}/dispatches`;
  try {
    const r = await fetch(url, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "cryptopassport-worker",
      },
      body: JSON.stringify({ ref, inputs: inputs || {} }),
    });
    return r.status === 204;
  } catch {
    return false;
  }
}

async function notifyTelegram(botToken, chatId, text) {
  if (!botToken) return;
  try {
    await fetch(`https://api.telegram.org/bot${botToken}/sendMessage`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: chatId, text }),
    });
  } catch {
    // silencieux
  }
}
