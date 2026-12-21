import { spawn } from "node:child_process";

const SECOND = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/;

function config() {
  const required = [
    "CORTEX_ALLOW_CHANNEL",
    "CORTEX_ALLOW_ACCOUNT",
    "CORTEX_ALLOW_CONVERSATION",
    "CORTEX_DATA_DB",
    "CORTEX_HOOK_PATH",
  ];
  if (required.some((name) => !process.env[name])) return null;
  if (!process.env.CORTEX_HOOK_PATH.startsWith("/") || !process.env.CORTEX_DATA_DB.startsWith("/")) return null;
  return {
    channel: process.env.CORTEX_ALLOW_CHANNEL,
    account: process.env.CORTEX_ALLOW_ACCOUNT,
    conversation: process.env.CORTEX_ALLOW_CONVERSATION,
    database: process.env.CORTEX_DATA_DB,
    project: process.env.CORTEX_PROJECT || "sky",
    hook: process.env.CORTEX_HOOK_PATH,
  };
}

function contextOf(event) {
  return event && event.context && typeof event.context === "object" ? event.context : null;
}

function directConversation(context) {
  const metadata = context.metadata && typeof context.metadata === "object" ? context.metadata : {};
  return context.isGroup !== true && !context.groupId && !context.isChannel && !metadata.isGroup && !metadata.guildId && !metadata.groupId;
}

function wholeSecond(value) {
  const date = value === undefined || value === null ? new Date() : new Date(value);
  if (Number.isNaN(date.valueOf())) return null;
  return date.toISOString().replace(/\.\d{3}Z$/, "Z");
}

/** Convert one allowlisted OpenClaw message observation into a Cortex record. */
export function normalizeEvent(event, settings = config()) {
  if (!settings || !event || event.type !== "message") return null;
  if (event.action !== "received" && event.action !== "sent") return null;
  const context = contextOf(event);
  if (!context || !directConversation(context)) return null;
  if (context.channelId !== settings.channel || context.accountId !== settings.account) return null;
  if (context.conversationId !== settings.conversation) return null;
  if (event.action === "sent" && context.success !== true) return null;

  const text = typeof context.content === "string" ? context.content.trim() : "";
  const key = typeof context.messageId === "string" ? context.messageId.trim() : "";
  if (!text || !key) return null;
  const at = wholeSecond(context.timestamp ?? event.timestamp);
  if (!at || !SECOND.test(at)) return null;
  return {
    thread: settings.conversation,
    role: event.action === "received" ? "user" : "assistant",
    text,
    key,
    at,
  };
}

function runHost(record, settings) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      settings.hook,
      [settings.database, settings.project, "assistant", "generic"],
      { shell: false, stdio: ["pipe", "ignore", "ignore"] },
    );
    child.once("error", () => reject(new Error("Cortex launcher unavailable")));
    child.stdin.once("error", () => reject(new Error("Cortex input unavailable")));
    child.once("close", (code) => {
      if (code === 0) resolve();
      else reject(new Error("Cortex host hook failed"));
    });
    child.stdin.end(`${JSON.stringify(record)}\n`);
  });
}

export default async function handler(event) {
  const settings = config();
  const record = normalizeEvent(event, settings);
  if (!record) return;
  await runHost(record, settings);
}
