// Cloudflare Worker (free plan): receives Telegram text and voice messages and starts the telegram-reply workflow.
// Variables (Worker > Settings > Variables, mark as Secret):
//   TG_SECRET  same value as the GitHub secret TELEGRAM_WEBHOOK_SECRET
//   CHAT_ID    same value as the GitHub secret TELEGRAM_CHAT_ID (only your chat is accepted)
//   GH_TOKEN   fine-grained GitHub token, repo uni-assistant only, permission Contents: read & write
export default {
  async fetch(req, env) {
    if (req.method !== "POST") return new Response("ok");
    if (!env.TG_SECRET || !env.CHAT_ID || !env.GH_TOKEN) {
      console.log("Missing Worker secret(s):", ["TG_SECRET", "CHAT_ID", "GH_TOKEN"].filter((k) => !env[k]).join(", "));
      return new Response("ok");
    }
    if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.TG_SECRET.trim()) {
      console.log("Rejected: TG_SECRET does not match the GitHub secret TELEGRAM_WEBHOOK_SECRET");
      return new Response("ok");
    }
    const update = await req.json().catch(() => ({}));
    const m = update.message;
    const voice = m && (m.voice || m.audio);
    if (m && String(m.chat.id) !== String(env.CHAT_ID).trim()) {
      console.log("Ignored: message from chat", m.chat.id, "but CHAT_ID is set to", String(env.CHAT_ID).trim());
    }
    if (m && (m.text || voice) && String(m.chat.id) === String(env.CHAT_ID).trim()) {
      const r = await fetch("https://api.github.com/repos/JakeLee111/uni-assistant/dispatches", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GH_TOKEN.trim()}`,
          Accept: "application/vnd.github+json",
          "User-Agent": "uni-assistant-bot",
        },
        body: JSON.stringify({ event_type: "telegram", client_payload: {
          text: (m.text || m.caption || "").slice(0, 4000),
          voice: voice ? voice.file_id : "",
          message_id: m.message_id,
        } }),
      });
      console.log(r.ok ? "Sent to GitHub" : `GitHub dispatch failed ${r.status} ${await r.text()}`);
    }
    return new Response("ok"); // always 200 so Telegram doesn't retry
  },
};
