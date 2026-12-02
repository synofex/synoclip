/** The tiles of the Integrations catalog, built from what the server reports. Pure, so it can be tested. */
export type Status = "ok" | "ready" | "setup" | "";
export interface Tile {
  id: string;
  cat: string;
  name: string;
  desc: string;
  st: Status;
  pill: string;
  btn: string;
  /** The panel below the catalog that this tile opens (none: nothing to set up). */
  section?: "publishing" | "alerts" | "speech" | "developer" | "assistants";
  /** A page in Settings to go to instead. */
  to?: string;
  meta?: string;
  /** How many the tile stands for in the counts (the AI assistants tile is four assistants). */
  weight?: number;
}
export interface CatalogInput {
  admin: boolean;
  /** Plan features that are switched off are false; missing means allowed. */
  can: (feature: string) => boolean;
  connect: Record<string, boolean>;
  accounts: Array<{ platform?: unknown; label?: unknown; reconnect?: unknown }>;
  summary: {
    ai?: { ready: boolean; provider: string; model: string; providers?: Array<{ id: string; label: string }> };
    speech?: {
      local?: { ready: boolean; provider?: string };
      cloud: { enabled: boolean; configured?: boolean; provider?: string; model: string };
      providers?: Array<{ id: string; label: string }>;
    };
    alerts: { discord: boolean; telegram: boolean };
    keys: number;
    webhooks: number;
    assistants: number;
    own?: boolean;
  };
}

export const CATEGORIES: Array<[string, string]> = [
  ["all", "All"], ["assistants", "AI assistants"], ["publishing", "Publishing"], ["ai", "AI models"],
  ["speech", "Speech-to-text"], ["alerts", "Alerts"], ["dev", "Developer"],
];
export const CATEGORY_NOTE: Record<string, string> = {
  assistants: "Ask Claude, ChatGPT or Codex to make and post clips for you",
  publishing: "Where finished clips go",
  ai: "The engine that picks moments and writes captions",
  speech: "How speech becomes captions",
  alerts: "Messages to your phone",
  dev: "Run Syno Clips from your own tools",
};

const PUBLISHING: Array<[string, string, string]> = [
  ["youtube", "YouTube", "Publish as Shorts on your channel."],
  ["instagram", "Instagram", "Publish as Reels. Needs a Creator or Business account."],
  ["tiktok", "TikTok", "Publish straight to your TikTok profile."],
  ["facebook", "Facebook", "Publish as Reels on your Facebook Pages."],
  ["bilibili", "Bilibili", "Publish videos to your Bilibili channel. Bilibili reviews each one before it shows."],
];
const AI_INFO: Record<string, [string, string]> = {
  gemini: ["Gemini", "Google's fast multimodal models. A solid default."],
  openai: ["OpenAI", "GPT models from OpenAI."],
  xai: ["Grok", "Grok models from xAI."],
  groq: ["Groq", "Open models served at very high speed."],
  openrouter: ["OpenRouter", "One key for hundreds of models."],
  anthropic: ["Claude", "Claude models from Anthropic."],
  ollama: ["Ollama", "Models running on this machine. No key needed."],
  custom: ["Custom", "Any service that speaks the OpenAI chat format."],
};
const STT_INFO: Record<string, [string, string]> = {
  groq: ["Groq Whisper", "Whisper large v3 in the cloud, far faster than real time."],
  openai: ["OpenAI Whisper", "The original Whisper model, hosted by OpenAI."],
  custom: ["Custom endpoint", "Your own server with an OpenAI-style transcription address."],
};
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function buildTiles({ admin, can, connect, accounts, summary }: CatalogInput): Tile[] {
  const tiles: Tile[] = [];
  const of = (platform: string) => accounts.filter((a) => String(a.platform || a.label || "").toLowerCase().includes(platform));

  for (const [id, name, desc] of PUBLISHING) {
    const mine = of(id);
    const stale = mine.filter((a) => a.reconnect).length;
    const base = { id, cat: "publishing", name, desc, section: "publishing" as const };
    if (stale) tiles.push({ ...base, st: "setup", pill: "Reconnect needed", btn: "Reconnect", meta: plural(mine.length, "account") });
    else if (mine.length) tiles.push({ ...base, st: "ok", pill: "Connected", btn: "Manage", meta: plural(mine.length, "account") });
    else if (connect[id] || (id === "instagram" && connect.facebook)) tiles.push({ ...base, st: "ready", pill: "Ready to connect", btn: "Connect" });
    else tiles.push({ ...base, st: "setup", pill: admin ? "Needs setup" : "Add your app", btn: admin ? "Set up" : "Add app" });
  }

  const ai = summary.ai;
  const engine = admin || !!summary.own;
  for (const p of ai?.providers ?? []) {
    if (summary.own && p.id === "ollama") continue;
    const [name, desc] = AI_INFO[p.id] ?? [p.label, "An AI service."];
    const mine = ai?.provider === p.id;
    const on = mine && ai.ready;
    tiles.push({
      id: `ai-${p.id}`, cat: "ai", name, desc,
      st: on ? "ok" : mine && engine ? "setup" : "",
      pill: on ? "Active" : mine && engine ? "Needs setup" : "Available",
      btn: engine ? (on ? "Change" : "Use this") : "Details",
      to: "/app/settings/models", meta: on ? ai.model : "",
    });
  }

  const speech = summary.speech;
  const local = speech?.local;
  const cloud = speech?.cloud;
  if (local && cloud) {
    tiles.push({
      id: "stt-local", cat: "speech", name: "On this computer",
      desc: "Private and free: the speech model runs on your own hardware.",
      st: !local.ready ? "setup" : cloud.enabled ? "ready" : "ok",
      pill: !local.ready ? "Needs setup" : cloud.enabled ? "Standby" : "Active",
      btn: "Details", to: "/app/settings/models",
      meta: local.provider === "cpu" ? "Runs on the CPU" : local.provider ? `Runs on the GPU (${local.provider.toUpperCase()})` : "",
    });
  }
  for (const p of speech?.providers ?? []) {
    if (!cloud) break;
    const [name, desc] = STT_INFO[p.id] ?? [p.label, "A cloud speech service."];
    const mine = cloud.provider === p.id;
    const on = mine && cloud.enabled;
    tiles.push({
      id: `stt-${p.id}`, cat: "speech", name, desc, to: "/app/settings/models",
      st: on ? "ok" : mine && cloud.configured ? "ready" : engine ? "setup" : "",
      pill: on ? "Active" : mine && cloud.configured ? "Ready to connect" : engine ? "Needs setup" : "Not enabled",
      btn: engine ? (on ? "Manage" : mine && cloud.configured ? "Switch on" : "Set up") : "Details",
      meta: on ? cloud.model : "",
    });
  }

  const { discord, telegram } = summary.alerts;
  tiles.push({ id: "discord", cat: "alerts", name: "Discord", desc: "Captures, failures and a daily summary in a channel.", section: "alerts",
    st: discord ? "ok" : "ready", pill: discord ? "Connected" : "Ready to connect", btn: discord ? "Manage" : "Connect" });
  tiles.push({ id: "telegram", cat: "alerts", name: "Telegram", desc: "The same alerts, sent by your own Telegram bot.", section: "alerts",
    st: telegram ? "ok" : "ready", pill: telegram ? "Connected" : "Ready to connect", btn: telegram ? "Manage" : "Connect" });

  const assistants = { id: "assistants", cat: "assistants", name: "AI assistants", section: "assistants" as const,
    desc: "Use Syno Clips from Claude, ChatGPT, Claude Code or Codex, in plain words." };
  tiles.push(can("assistants")
    ? { ...assistants, weight: 4, st: summary.assistants ? "ok" : "ready", pill: summary.assistants ? "Connected" : "Ready to connect",
        btn: summary.assistants ? "Manage" : "Connect", meta: summary.assistants ? plural(summary.assistants, "app") : "" }
    : { ...assistants, st: "", pill: "Not available", btn: "Details" });

  if (can("api")) {
    tiles.push({ id: "webhooks", cat: "dev", name: "Webhooks", desc: "Signed events sent to your own address when clips are ready.", section: "developer",
      st: summary.webhooks ? "ok" : "ready", pill: summary.webhooks ? "Connected" : "Ready to connect",
      btn: summary.webhooks ? "Manage" : "Add endpoint", meta: summary.webhooks ? plural(summary.webhooks, "endpoint") : "" });
    tiles.push({ id: "keys", cat: "dev", name: "API keys", desc: "Start videos and fetch clips from scripts and automations.", section: "developer",
      st: summary.keys ? "ok" : "ready", pill: summary.keys ? "Connected" : "Ready to connect",
      btn: summary.keys ? "Manage" : "Create key", meta: summary.keys ? plural(summary.keys, "key") : "" });
  }
  return tiles;
}

/** Search looks at the name, the description, the group and the status, like the current app. */
export function filterTiles(tiles: Tile[], query: string, category: string) {
  const q = query.trim().toLowerCase();
  const label = Object.fromEntries(CATEGORIES);
  const hit = (t: Tile) => !q || `${t.name} ${t.desc} ${label[t.cat]} ${t.pill}`.toLowerCase().includes(q);
  return {
    list: tiles.filter((t) => hit(t) && (category === "all" || t.cat === category)),
    counts: Object.fromEntries(CATEGORIES.map(([k]) => [k, tiles.filter((t) => hit(t) && (k === "all" || t.cat === k)).reduce((sum, t) => sum + (t.weight ?? 1), 0)])) as Record<string, number>,
  };
}
