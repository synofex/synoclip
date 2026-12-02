import { useQuery } from "@tanstack/react-query";
import { type CSSProperties, type ReactNode, useState } from "react";

import { api } from "@/shared/api/client";
import { LOGO } from "@/pages/settings/logos";
import { confirmThen } from "@/shared/components/dialogs";
import "./AssistantsPanel.css";

interface AssistantData {
  allowed: boolean;
  mcp_url: string;
  calls_per_minute: number;
  apps: Array<{ id: string; name: string; created_at: number; last_used?: number }>;
  activity: Array<{ t: number; title: string; client: string; ok: boolean; note?: string }>;
}

const terminal = `<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 8 4 4-4 4"/><path d="M13 16h5"/></g></svg>`;
const openai = LOGO["ai-openai"]?.[1] ?? "";
const claude = LOGO["ai-anthropic"]?.[1] ?? "";

interface Assistant {
  id: "claude" | "code" | "chatgpt" | "codex";
  name: string;
  maker: string;
  how: string;
  /** Needs a key made here (Claude Code and Codex) instead of signing in. */
  key: boolean;
  logo: [string, string];
}
const ASSISTANTS: Assistant[] = [
  {
    id: "claude",
    name: "Claude",
    maker: "Anthropic · web and app",
    how: "Sign in and press Allow",
    key: false,
    logo: ["#D97757", claude],
  },
  {
    id: "code",
    name: "Claude Code",
    maker: "Anthropic · terminal",
    how: "Uses a key made here",
    key: true,
    logo: ["#1F1E1D", terminal],
  },
  {
    id: "chatgpt",
    name: "ChatGPT",
    maker: "OpenAI · web and app",
    how: "Sign in and press Allow",
    key: false,
    logo: ["#10A37F", openai],
  },
  {
    id: "codex",
    name: "Codex",
    maker: "OpenAI · CLI and IDE",
    how: "Uses a key made here",
    key: true,
    logo: ["#0D0D0D", terminal],
  },
];

function Logo({ logo }: { logo: [string, string] }) {
  return (
    <span
      className="asst-logo"
      aria-hidden="true"
      style={{ background: logo[0] } as CSSProperties}
      dangerouslySetInnerHTML={{ __html: logo[1] }}
    />
  );
}

/** A line to copy: the text in a box with a Copy button. */
function CodeLine({ text, block }: { text: string; block?: boolean }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className={`asst-code${block ? " asst-code--block" : ""}`}>
      <code>{text}</code>
      <button
        type="button"
        onClick={() => {
          void navigator.clipboard.writeText(text);
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1600);
        }}
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

function Steps({ title, children }: { title: string; children: ReactNode[] }) {
  return (
    <div className="asst-steps">
      <h4>{title}</h4>
      <ol>
        {children.map((step, index) => (
          <li key={index}>{step}</li>
        ))}
      </ol>
    </div>
  );
}

export function AssistantsPanel() {
  const query = useQuery({
    queryKey: ["settings", "assistants"],
    queryFn: () => api<AssistantData>("/api/assistants"),
  });
  const [picked, setPicked] = useState<Assistant["id"] | null>(null);
  // the key just made, and which assistant it was made for (shown once)
  const [made, setMade] = useState<{ key: string; for: Assistant["id"] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!query.data)
    return (
      <section className="settings-section surface">
        <div className="settings-loading" />
      </section>
    );
  const data = query.data;
  const current = ASSISTANTS.find((item) => item.id === picked) ?? ASSISTANTS[0];
  const url = data.mcp_url;
  const mine = made?.for === current.id ? made.key : "";
  const secret = mine || "sk_syno_YOUR_KEY";
  const connected = (name: string) =>
    data.apps.some((app) => app.name.toLowerCase().includes(name.toLowerCase()));

  const makeKey = async () => {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ key: string }>("/api/keys", {
        method: "POST",
        body: JSON.stringify({ name: current.name }),
      });
      setMade({ key: result.key, for: current.id });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not create the key.");
    } finally {
      setBusy(false);
    }
  };

  const keyPart = current.key && (
    <div className={`asst-key${mine ? " is-made" : ""}`}>
      {mine ? (
        <>
          <b>Your key for {current.name}</b>
          <small>
            It is already in the steps below. Copy them now: the key is shown only once.
          </small>
          <CodeLine text={mine} />
          <button type="button" className="settings-button" onClick={() => setMade(null)}>
            I've saved it
          </button>
        </>
      ) : (
        <>
          <span>
            <b>{current.name} needs a key</b>
            <small>Made for {current.name} only. You can revoke it any time under API keys.</small>
          </span>
          <button
            type="button"
            className="button button--primary"
            disabled={busy}
            onClick={() => void makeKey()}
          >
            {busy ? "Creating…" : `Create a key for ${current.name}`}
          </button>
        </>
      )}
    </div>
  );

  const steps: Record<Assistant["id"], ReactNode> = {
    claude: (
      <Steps title="Claude on the web or the Claude app">
        {[
          <>
            Open <b>Settings, Connectors</b> and press <b>Add custom connector</b>.
          </>,
          <>
            Name it <b>Syno Clips</b> and paste this address:
            <CodeLine text={url} />
          </>,
          <>
            Press <b>Add</b>, then <b>Connect</b>. Sign in to Syno Clips if asked and press{" "}
            <b>Allow</b>.
          </>,
          <>
            In a chat, switch Syno Clips on from the tools menu and ask, for example:{" "}
            <i>clip this YouTube video into 5 shorts</i>.
          </>,
        ]}
      </Steps>
    ),
    code: (
      <Steps title="Claude Code">
        {[
          <>Create a key above (it is made for Claude Code and shown once).</>,
          <>
            Run this in a terminal:
            <CodeLine
              block
              text={`claude mcp add --transport http syno-clips ${url} --header "Authorization: Bearer ${secret}"`}
            />
          </>,
          <>
            Start Claude Code and type <b>/mcp</b> to see Syno Clips connected. Then ask:{" "}
            <i>how is my latest video doing?</i>
          </>,
        ]}
      </Steps>
    ),
    chatgpt: (
      <Steps title="ChatGPT">
        {[
          <>
            Open <b>Settings, Apps and Connectors</b>. Under <b>Advanced settings</b>, switch on{" "}
            <b>Developer mode</b>.
          </>,
          <>
            Press <b>Create</b> to add a connector. Name it <b>Syno Clips</b>, paste this address as
            the MCP server URL and choose <b>OAuth</b>:
            <CodeLine text={url} />
          </>,
          <>
            Sign in to Syno Clips when asked and press <b>Allow</b>.
          </>,
          <>
            In a chat, choose Syno Clips from the tools (+) menu and ask, for example:{" "}
            <i>schedule my best clip on YouTube tomorrow at 9</i>.
          </>,
        ]}
      </Steps>
    ),
    codex: (
      <Steps title="OpenAI Codex (CLI or IDE)">
        {[
          <>Create a key above (it is made for Codex and shown once).</>,
          <>
            Keep it in an environment variable:
            <CodeLine text={`export SYNO_CLIPS_KEY="${secret}"`} />
          </>,
          <>
            Add this to <b>~/.codex/config.toml</b>:
            <CodeLine
              block
              text={`[mcp_servers.syno-clips]\nurl = "${url}"\nbearer_token_env_var = "SYNO_CLIPS_KEY"`}
            />
          </>,
          <>
            Start Codex again and ask, for example: <i>list my clips that scored over 80</i>.
          </>,
        ]}
      </Steps>
    ),
  };
  const note: Record<Assistant["id"], string | null> = {
    claude:
      "On a Team or Enterprise plan, an owner adds the connector for the organization first. No key is needed: you sign in instead.",
    code: null,
    chatgpt:
      "ChatGPT renames these menus now and then. Look for Connectors or Apps, and Developer mode.",
    codex: null,
  };

  return (
    <div className="assistants">
      {!data.allowed ? (
        <>
          <div className="settings-notice settings-notice--warn">
            AI assistants aren't available on this account.
          </div>
        </>
      ) : (
        <>
          <div className="asst-list">
            {ASSISTANTS.map((item) => {
              const on = connected(item.name);
              const isOpen = picked === item.id;
              return (
                <div className="asst-item" key={item.id}>
                  <div className="asst-line">
                    <Logo logo={item.logo} />
                    <span className="asst-line__text">
                      <b>{item.name}</b>
                      <small>
                        {item.maker}. {item.how}.
                      </small>
                    </span>
                    <span className={`asst-status${on ? " is-on" : ""}`}>
                      {on ? "Connected" : item.key ? "Needs a key" : "Not connected"}
                    </span>
                    <button
                      type="button"
                      className="button"
                      aria-expanded={isOpen}
                      onClick={() => {
                        setPicked(isOpen ? null : item.id);
                        setError("");
                      }}
                    >
                      {isOpen ? "Close" : on ? "Manage" : "Set up"}
                    </button>
                  </div>
                  {isOpen && item.id === current.id && (
                    <div className="asst-panel">
                      {!current.key && (
                        <div className="asst-address">
                          <span>MCP server address</span>
                          <CodeLine text={url} />
                        </div>
                      )}
                      {keyPart}
                      {data.apps
                        .filter((app) =>
                          app.name.toLowerCase().includes(current.name.toLowerCase()),
                        )
                        .map((app) => (
                          <button
                            key={app.id}
                            type="button"
                            className="button"
                            onClick={() =>
                              void confirmThen(`Disconnect ${app.name}?`, () =>
                                api(`/api/assistants/apps/${app.id}`, { method: "DELETE" }).then(
                                  () => query.refetch(),
                                ),
                              )
                            }
                          >
                            Disconnect {app.name}
                          </button>
                        ))}
                      {error && <p className="settings-notice settings-notice--warn">{error}</p>}
                      {steps[current.id]}
                      {note[current.id] && <p className="asst-note">{note[current.id]}</p>}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
