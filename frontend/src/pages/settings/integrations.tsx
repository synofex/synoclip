import { useQuery } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "@/shared/api/client";
import type { PublishingAccountSummary } from "@/shared/api/types";
import { useAppState } from "@/state/AppStateProvider";
import {
  buildTiles,
  CATEGORIES,
  CATEGORY_NOTE,
  filterTiles,
  type Tile,
} from "@/pages/settings/catalog";
import { AssistantsPanel } from "@/pages/settings/AssistantsPanel";
import { PublishingDrawer } from "@/pages/settings/PublishingDrawer";
import { LOGO } from "@/pages/settings/logos";
import { ask, confirmThen } from "@/shared/components/dialogs";

interface IntegrationSummary {
  admin: boolean;
  engine: boolean;
  own?: boolean;
  ai?: {
    ready: boolean;
    provider: string;
    model: string;
    providers?: Array<{ id: string; label: string }>;
  };
  speech?: {
    local?: { ready: boolean; model: string; provider?: string };
    cloud: {
      enabled: boolean;
      configured?: boolean;
      provider?: string;
      label: string;
      model: string;
    };
    providers?: Array<{ id: string; label: string }>;
  };
  alerts: { discord: boolean; telegram: boolean; telegram_chat?: string };
  keys: number;
  webhooks: number;
  public_url: string;
  assistants: number;
}
interface KeyItem {
  id: string;
  name: string;
  hint: string;
  created_at: number;
  last_used?: number;
}
interface HookItem {
  id: string;
  url: string;
  enabled: boolean;
  events: string[];
  deliveries: Array<{ t: number; event: string; ok: boolean; code?: number; note?: string }>;
}
interface HooksData {
  hooks: HookItem[];
  events: Record<string, string>;
  max: number;
}
interface SttProvider {
  id: string;
  label: string;
  needs_key?: boolean;
  models: string[];
  address?: string;
}
interface SttData {
  enabled: boolean;
  configured: boolean;
  provider: string;
  model: string;
  base_url: string;
  language: string;
  has_key: boolean;
  key_hint?: string;
  providers: SttProvider[];
  local?: { ready: boolean; model: string };
}

const when = (value?: number) => (value ? new Date(value * 1000).toLocaleString() : "never");

export function IntegrationsPanel() {
  const { snapshot, can } = useAppState();
  const summary = useQuery({
    queryKey: ["settings", "integrations"],
    queryFn: () => api<IntegrationSummary>("/api/integrations"),
  });
  const accounts = useQuery({
    queryKey: ["settings", "accounts"],
    queryFn: () => api<PublishingAccountSummary[]>("/api/accounts"),
  });
  // the AI assistants are listed in the page itself; the other panels open when their row's button is pressed
  const [section, setSection] = useState<Tile["section"] | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const [drawer, setDrawer] = useState("");
  const [picked, setPicked] = useState("");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("all");
  const detail = useRef<HTMLDivElement>(null);
  const tiles = useMemo(
    () =>
      summary.data && accounts.data
        ? buildTiles({
            admin: Boolean(snapshot.status?.user?.is_admin),
            can,
            connect: snapshot.status?.connect ?? {},
            accounts: accounts.data,
            summary: summary.data,
          })
        : [],
    [summary.data, accounts.data, snapshot.status, can],
  );
  if (!summary.data || !accounts.data) return <div className="settings-loading" />;
  const data = summary.data;
  const { list, counts } = filterTiles(tiles, query, category);
  const first = list.find((t) => t.st === "setup" || t.st === "ready")?.id;
  const open = (tile: Tile) => {
    if (!tile.section) return;
    if (tile.section === "publishing") {
      setDrawer(tile.id);
      return;
    }
    setSection(tile.section);
    setCollapsed(false);
    setPicked(tile.id);
    requestAnimationFrame(() =>
      detail.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }),
    );
  };
  return (
    <div className="settings-stack">
      <section className="ihub">
        <header className="ihub-head">
          <div>
            <h2>Connect Syno Clips to your stack</h2>
            <p>
              Publishing accounts, AI and speech engines, alerts and developer tools, all in one
              place.
            </p>
          </div>
          <label className="isearch">
            <span className="sr-only">Search integrations</span>
            <input
              type="search"
              placeholder="Search integrations"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              autoComplete="off"
            />
          </label>
        </header>
        <div className="ichips" role="group" aria-label="Categories">
          {CATEGORIES.map(([key, label]) => (
            <button
              type="button"
              key={key}
              className={`ichip${key === category ? " is-on" : ""}`}
              aria-pressed={key === category}
              onClick={() => setCategory(key)}
            >
              {label}
              <b>{counts[key]}</b>
            </button>
          ))}
        </div>
        {list.length ? (
          CATEGORIES.slice(1)
            .filter(([key]) => list.some((t) => t.cat === key))
            .map(([key, label]) => (
              <section className="igroup" key={key} aria-label={label}>
                <h3>
                  {label}
                  <small>{CATEGORY_NOTE[key]}</small>
                </h3>
                {key === "assistants" ? (
                  <AssistantsPanel />
                ) : (
                  <div className="igrid">
                    {list
                      .filter((t) => t.cat === key)
                      .map((tile) => (
                        <article
                          className={`itile${picked === tile.id ? " is-picked" : ""}`}
                          key={tile.id}
                        >
                          <Logo id={tile.id} />
                          <div className="itx">
                            <h4>{tile.name}</h4>
                            <p>{tile.desc}</p>
                          </div>
                          <span className={`ipill ${tile.st}`}>{tile.pill}</span>
                          <small className="imeta">{tile.meta || ""}</small>
                          {tile.to ? (
                            <Link
                              className={`button button--small${tile.id === first ? " button--primary" : ""}`}
                              to={tile.to}
                              aria-label={`${tile.btn}: ${tile.name}`}
                            >
                              {tile.btn}
                            </Link>
                          ) : tile.btn ? (
                            <button
                              type="button"
                              className={`button button--small${tile.id === first ? " button--primary" : ""}`}
                              onClick={() => open(tile)}
                              aria-label={`${tile.btn}: ${tile.name}`}
                            >
                              {tile.btn}
                            </button>
                          ) : (
                            <span />
                          )}
                        </article>
                      ))}
                  </div>
                )}
              </section>
            ))
        ) : (
          <div className="iempty">
            <b>Nothing matches{query ? ` "${query}"` : ""}</b>Try another word, or pick All.
          </div>
        )}
      </section>
      {drawer && (
        <PublishingDrawer
          platform={drawer}
          accounts={accounts.data}
          canConnect={Boolean(
            snapshot.status?.connect?.[drawer] ||
            (drawer === "instagram" && snapshot.status?.connect?.facebook),
          )}
          refresh={() => accounts.refetch()}
          onClose={() => setDrawer("")}
        />
      )}
      <div ref={detail}>
        {section && (
          <div className="ihub-detail-bar">
            <button
              type="button"
              className="ihub-fold"
              aria-expanded={!collapsed}
              onClick={() => setCollapsed((value) => !value)}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  d="m6 9 6 6 6-6"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
              {collapsed ? "Show" : "Hide"}
            </button>
          </div>
        )}
        {!collapsed && (
          <>
            {section === "alerts" && <Alerts summary={data} refresh={() => summary.refetch()} />}
            {section === "developer" && <DeveloperTools />}
          </>
        )}
      </div>
    </div>
  );
}

/** The brand logo of a tile. The markup is fixed text from logos.ts, never anything a person typed. */
function Logo({ id }: { id: string }) {
  const [background, markup, color] = LOGO[id] ?? LOGO["ai-custom"];
  return (
    <span
      className="ilogo"
      style={{ "--lg": background, color: color || "#fff" } as React.CSSProperties}
      dangerouslySetInnerHTML={{ __html: markup }}
    />
  );
}

function Alerts({
  summary,
  refresh,
}: {
  summary: IntegrationSummary;
  refresh: () => Promise<unknown>;
}) {
  const [discord, setDiscord] = useState("");
  const [token, setToken] = useState("");
  const [chat, setChat] = useState(summary.alerts.telegram_chat || "");
  const [notice, setNotice] = useState("");
  const save = async (kind: "discord" | "telegram") => {
    const body =
      kind === "discord"
        ? { discord_webhook: discord }
        : { telegram_token: token, telegram_chat: chat };
    await api("/api/settings", { method: "PUT", body: JSON.stringify(body) });
    setDiscord("");
    setToken("");
    setNotice("Saved. Send a test message to make sure it arrives.");
    await refresh();
  };
  const disconnect = async (kind: "discord" | "telegram") => {
    if (
      !(await ask({
        title: `Disconnect ${kind}?`,
        message: "Alerts stop until you connect it again.",
        confirmLabel: "Disconnect",
        danger: true,
      }))
    )
      return;
    await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify(
        kind === "discord"
          ? { discord_webhook: null }
          : { telegram_token: null, telegram_chat: null },
      ),
    });
    await refresh();
  };
  const test = async () => {
    await api("/api/alerts/test", { method: "POST", body: "{}" });
    setNotice("Test message sent.");
  };
  return (
    <section className="settings-section surface">
      <header>
        <h2>Alerts</h2>
        <p>Receive capture, publishing failure and daily summary messages.</p>
      </header>
      <div className="settings-form">
        <h3>Discord</h3>
        <label className="settings-field">
          Webhook link
          <input
            type="password"
            value={discord}
            onChange={(event) => setDiscord(event.target.value)}
            placeholder={
              summary.alerts.discord
                ? "Saved. Paste a new link to replace it"
                : "https://discord.com/api/webhooks/..."
            }
          />
        </label>
        <div className="settings-actions">
          <button
            className="settings-button"
            disabled={!discord}
            onClick={() => void save("discord")}
          >
            Save Discord
          </button>
          {summary.alerts.discord && (
            <button
              className="settings-button settings-button--danger"
              onClick={() => void disconnect("discord")}
            >
              Disconnect
            </button>
          )}
        </div>
        <h3>Telegram</h3>
        <label className="settings-field">
          Bot token
          <input
            type="password"
            value={token}
            onChange={(event) => setToken(event.target.value)}
            placeholder={
              summary.alerts.telegram
                ? "Saved. Paste a new token to replace it"
                : "Token from @BotFather"
            }
          />
        </label>
        <label className="settings-field">
          Chat ID
          <input value={chat} onChange={(event) => setChat(event.target.value)} />
        </label>
        <div className="settings-actions">
          <button
            className="settings-button"
            disabled={!chat || (!token && !summary.alerts.telegram)}
            onClick={() => void save("telegram")}
          >
            Save Telegram
          </button>
          {summary.alerts.telegram && (
            <button
              className="settings-button settings-button--danger"
              onClick={() => void disconnect("telegram")}
            >
              Disconnect
            </button>
          )}
        </div>
        {(summary.alerts.discord || summary.alerts.telegram) && (
          <button className="button button--primary" onClick={() => void test()}>
            Send test message
          </button>
        )}
      </div>
      {notice && <div className="settings-notice">{notice}</div>}
    </section>
  );
}

/** A cloud speech service with your own key. `embedded`: inside Settings, Models, without its own card. */
export function Speech({ embedded = false }: { embedded?: boolean } = {}) {
  const query = useQuery({
    queryKey: ["settings", "speech"],
    queryFn: () => api<SttData>("/api/stt"),
  });
  const [provider, setProvider] = useState("");
  const [model, setModel] = useState("");
  const [base, setBase] = useState("");
  const [key, setKey] = useState("");
  const [language, setLanguage] = useState("");
  const [notice, setNotice] = useState("");
  if (!query.data)
    return (
      <section className="settings-section surface">
        <p className="settings-help">Speech settings are managed by the server owner.</p>
      </section>
    );
  const data = query.data;
  const chosen = provider || data.provider;
  const selected = data.providers.find((item) => item.id === chosen);
  const save = async () => {
    const result = await api<SttData>("/api/stt", {
      method: "PUT",
      body: JSON.stringify({
        provider: chosen,
        model: model || data.model || selected?.models[0],
        base_url: base || data.base_url,
        key,
        language: language || data.language,
      }),
    });
    setKey("");
    setNotice(`${result.model} saved.`);
    await query.refetch();
  };
  const test = async () => {
    const result = await api<{ model: string; ms: number }>("/api/stt/test", {
      method: "POST",
      body: "{}",
    });
    setNotice(`${result.model} answered in ${result.ms.toLocaleString()} ms.`);
  };
  const body = (
    <>
      <div className="settings-status">
        <span className={`settings-pill settings-pill--${data.enabled ? "ok" : "warn"}`}>
          {data.enabled ? "On" : "Not set up"}
        </span>
        <span>
          {data.enabled
            ? `${data.provider} · ${data.model}`
            : "Choose a service, paste its key and the model, then Save."}
        </span>
      </div>
      <div className="settings-form">
        <label className="settings-field">
          Provider
          <select
            value={chosen}
            onChange={(event) => {
              setProvider(event.target.value);
              setModel("");
            }}
          >
            <option value="">Choose</option>
            {data.providers.map((item) => (
              <option value={item.id} key={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label className="settings-field">
          Key
          <input
            type="password"
            value={key}
            onChange={(event) => setKey(event.target.value)}
            placeholder={
              data.has_key && chosen === data.provider
                ? "Saved. Paste a new key to replace it"
                : selected?.needs_key
                  ? "Paste key"
                  : "Optional"
            }
          />
        </label>
        <label className="settings-field">
          Model
          <input
            value={model || (chosen === data.provider ? data.model : selected?.models[0] || "")}
            onChange={(event) => setModel(event.target.value)}
          />
        </label>
        {chosen === "custom" && (
          <label className="settings-field">
            Address
            <input
              value={base || data.base_url}
              onChange={(event) => setBase(event.target.value)}
              placeholder={selected?.address}
            />
          </label>
        )}
        <label className="settings-field">
          Language hint
          <input
            value={language || data.language}
            onChange={(event) => setLanguage(event.target.value)}
            placeholder="Detect automatically"
          />
        </label>
      </div>
      <div className="settings-actions">
        <button className="button button--primary" onClick={() => void save()}>
          Save and switch on
        </button>
        {data.configured && (
          <button className="settings-button" onClick={() => void test()}>
            Send test
          </button>
        )}
        {data.enabled && (
          <button
            className="settings-button settings-button--danger"
            onClick={() =>
              void api("/api/stt/disable", { method: "POST", body: "{}" }).then(() =>
                query.refetch(),
              )
            }
          >
            Switch off
          </button>
        )}
      </div>
      {notice && <div className="settings-notice">{notice}</div>}
    </>
  );
  if (embedded) return <div className="lc-embed">{body}</div>;
  return (
    <section className="settings-section surface">
      <header>
        <h2>Speech-to-text</h2>
        <p>Audio is sent in pieces and comes back with word timing for captions.</p>
      </header>
      {body}
    </section>
  );
}

function DeveloperTools() {
  const keys = useQuery({
    queryKey: ["settings", "keys"],
    queryFn: () => api<KeyItem[]>("/api/keys"),
  });
  const hooks = useQuery({
    queryKey: ["settings", "hooks"],
    queryFn: () => api<HooksData>("/api/webhooks"),
  });
  const [name, setName] = useState("");
  const [newKey, setNewKey] = useState("");
  const [url, setUrl] = useState("");
  const [newSecret, setNewSecret] = useState("");
  const [notice, setNotice] = useState("");
  const addKey = async () => {
    const result = await api<{ key: string }>("/api/keys", {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    setNewKey(result.key);
    setName("");
    await keys.refetch();
  };
  const addHook = async () => {
    const result = await api<HookItem & { secret: string }>("/api/webhooks", {
      method: "POST",
      body: JSON.stringify({ url, events: [] }),
    });
    setNewSecret(result.secret);
    setUrl("");
    await hooks.refetch();
  };
  return (
    <div className="settings-stack">
      <section className="settings-section surface">
        <header>
          <h2>API keys</h2>
          <p>
            Use Syno Clips from scripts and automations. A key has your account access, so store it
            like a password.
          </p>
        </header>
        {newKey && <div className="one-time">Copy this key now: {newKey}</div>}
        <div className="settings-form">
          <label className="settings-field">
            Key name
            <input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Zapier, home server…"
            />
          </label>
        </div>
        <div className="settings-actions">
          <button
            className="button button--primary"
            disabled={!name.trim()}
            onClick={() => void addKey()}
          >
            Create key
          </button>
        </div>
        {keys.data?.length ? (
          <div className="simple-list">
            {keys.data.map((item) => (
              <div className="simple-row" key={item.id}>
                <span>
                  <strong>{item.name}</strong>
                  <small>
                    sk_syno_••••{item.hint} · made {when(item.created_at)} · last used{" "}
                    {when(item.last_used)}
                  </small>
                </span>
                <button
                  className="settings-button settings-button--danger"
                  onClick={() =>
                    void confirmThen(`Remove the key ${item.name}?`, () =>
                      api(`/api/keys/${item.id}`, { method: "DELETE" }).then(() => keys.refetch()),
                    )
                  }
                >
                  Revoke
                </button>
              </div>
            ))}
          </div>
        ) : (
          <p className="settings-help">No keys yet.</p>
        )}
      </section>
      <section className="settings-section surface">
        <header>
          <h2>Webhooks</h2>
          <p>Send signed JSON events to your own HTTPS endpoint when clips and posts change.</p>
        </header>
        {newSecret && <div className="one-time">Copy this signing secret now: {newSecret}</div>}
        <div className="settings-form">
          <label className="settings-field">
            Endpoint address
            <input
              type="url"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              placeholder="https://example.com/hooks/syno-clips"
            />
          </label>
        </div>
        <div className="settings-actions">
          <button
            className="button button--primary"
            disabled={!url || (hooks.data?.hooks.length || 0) >= (hooks.data?.max || 0)}
            onClick={() => void addHook()}
          >
            Add endpoint
          </button>
        </div>
        {hooks.data?.hooks.length ? (
          <div className="simple-list">
            {hooks.data.hooks.map((hook) => (
              <div className="simple-row" key={hook.id}>
                <span>
                  <strong>{hook.url}</strong>
                  <small>
                    {hook.enabled ? "Active" : "Paused"} ·{" "}
                    {hook.events.length ? hook.events.join(", ") : "Every event"}
                  </small>
                </span>
                <span className="settings-actions">
                  <button
                    className="settings-button"
                    onClick={() =>
                      void api<{ ok: boolean; code?: number; note?: string }>(
                        `/api/webhooks/${hook.id}/test`,
                        { method: "POST", body: "{}" },
                      ).then((result) =>
                        setNotice(
                          result.ok
                            ? `Delivered (${result.code}).`
                            : result.note || "Not delivered.",
                        ),
                      )
                    }
                  >
                    Test
                  </button>
                  <button
                    className="settings-button settings-button--danger"
                    onClick={() =>
                      void confirmThen("Remove this endpoint?", () =>
                        api(`/api/webhooks/${hook.id}`, { method: "DELETE" }).then(() =>
                          hooks.refetch(),
                        ),
                      )
                    }
                  >
                    Remove
                  </button>
                </span>
              </div>
            ))}
          </div>
        ) : (
          <p className="settings-help">No endpoints yet.</p>
        )}
        {notice && <div className="settings-notice">{notice}</div>}
      </section>
    </div>
  );
}
