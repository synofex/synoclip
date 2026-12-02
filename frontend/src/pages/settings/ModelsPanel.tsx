import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";

import { api } from "@/shared/api/client";
import { AiPanel, CopyrightPanel } from "@/pages/settings/ai";
import { Speech } from "@/pages/settings/integrations";

interface LocalEngine {
  id: "parakeet" | "whisper";
  label: string;
  installed: boolean;
  downloaded: boolean;
  command: string;
}
interface LocalStt {
  engine: "" | "parakeet" | "whisper";
  whisper_model: string;
  ready: boolean;
  label: string;
  engines: LocalEngine[];
  whisper_sizes: string[];
  parakeet_languages: string[];
}
interface SttState {
  enabled: boolean;
  label?: string;
  model?: string;
}
interface AiState {
  provider: string;
  models: string[];
  base_url: string;
  ready: boolean;
  label: string;
}

/** A command the person copies into a terminal, with a Copy button. */
export function Command({ children }: { children: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="lc-cmd">
      <code>{children}</code>
      <button
        type="button"
        className="settings-button"
        onClick={() =>
          void navigator.clipboard?.writeText(children).then(() => {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
          })
        }
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

export function Pill({ ok, text }: { ok: boolean; text: string }) {
  return <span className={`settings-pill settings-pill--${ok ? "ok" : "warn"} lc-pill`}>{text}</span>;
}

/** One choice of a section: a radio button, its name and what it does, a status on the right, and its steps or
 * form underneath when it is picked. */
function Choice({
  name,
  value,
  current,
  title,
  note,
  status,
  onPick,
  children,
}: {
  name: string;
  value: string;
  current: string;
  title: string;
  note: string;
  status?: ReactNode;
  onPick: () => void;
  children?: ReactNode;
}) {
  const on = current === value;
  return (
    <div className={`lc-choice${on ? " is-on" : ""}`}>
      <label className="lc-choice__head">
        <input type="radio" name={name} checked={on} onChange={onPick} />
        <span className="lc-choice__text">
          <strong>{title}</strong>
          <small>{note}</small>
        </span>
        {status}
      </label>
      {on && children && <div className="lc-choice__body">{children}</div>}
    </div>
  );
}

function Now({ ok, children }: { ok: boolean; children: ReactNode }) {
  return (
    <div className="settings-status">
      <Pill ok={ok} text={ok ? "In use" : "Not set"} />
      <span>{children}</span>
    </div>
  );
}

function SpeechSection() {
  const client = useQueryClient();
  const local = useQuery({ queryKey: ["setup", "local-stt"], queryFn: () => api<LocalStt>("/api/setup/local-stt") });
  const cloud = useQuery({ queryKey: ["settings", "speech"], queryFn: () => api<SttState>("/api/stt") });
  const [mode, setMode] = useState("");
  const [size, setSize] = useState("small");
  const [notice, setNotice] = useState("");
  const [bad, setBad] = useState(false);
  useEffect(() => {
    if (!local.data || !cloud.data) return;
    setMode(cloud.data.enabled ? "own" : local.data.engine || "");
    setSize(local.data.whisper_model);
  }, [local.data, cloud.data]);
  if (!local.data || !cloud.data) return <div className="settings-loading" />;
  const data = local.data;
  const engine = (id: string) => data.engines.find((item) => item.id === id);
  const choose = async (next: "parakeet" | "whisper", whisper = size) => {
    setMode(next);
    setBad(false);
    try {
      await api("/api/setup/local-stt", {
        method: "PUT",
        body: JSON.stringify({ engine: next, whisper_model: whisper }),
      });
      setNotice(`${next === "parakeet" ? "Parakeet" : "Whisper"} chosen. Videos are heard on this computer.`);
      await client.invalidateQueries({ queryKey: ["setup", "local-stt"] });
      await client.invalidateQueries({ queryKey: ["settings", "speech"] });
    } catch (error) {
      setBad(true);
      setNotice(error instanceof Error ? error.message : "Could not save.");
    }
  };
  const status = (id: "parakeet" | "whisper") => {
    const e = engine(id);
    if (!e) return null;
    return e.installed && e.downloaded ? (
      <Pill ok text="Ready" />
    ) : (
      <Pill ok={false} text={e.installed ? "Not downloaded" : "Not installed"} />
    );
  };
  const inUse = cloud.data.enabled
    ? `Your own key: ${cloud.data.label || "cloud service"}${cloud.data.model ? ` · ${cloud.data.model}` : ""}`
    : data.engine
      ? `${data.label}${data.ready ? "" : " (not ready yet: follow its steps below)"}`
      : "No speech model yet. YouTube videos still work (their own captions are read); uploads and streams need one.";
  return (
    <section className="settings-section surface">
      <header>
        <p className="eyebrow">Captions</p>
        <h2>Speech to text model</h2>
        <p>What turns the speech in your videos and streams into words, with the time of each word.</p>
      </header>
      <Now ok={cloud.data.enabled || data.ready}>{inUse}</Now>
      {notice && (
        <div className={`settings-notice${bad ? " settings-notice--bad" : ""}`} role="status">
          {notice}
        </div>
      )}
      <div className="lc-choices">
        <Choice
          name="stt"
          value="parakeet"
          current={mode}
          title="Parakeet (free, on this computer)"
          note="NVIDIA Parakeet TDT 0.6B v3. English and 24 European languages. Not Hindi or Urdu."
          status={status("parakeet")}
          onPick={() => void choose("parakeet")}
        >
          <ol className="lc-steps">
            <li>
              Download the model once (about 670 MB). In the Syno Clips folder:
              <Command>python -m studio.local_asr fetch parakeet</Command>
              With Docker:
              <Command>docker compose -f docker-compose.local.yml exec app python -m studio.local_asr fetch parakeet</Command>
            </li>
            <li>Come back here. When it says Ready, videos are heard by Parakeet.</li>
          </ol>
          <p className="settings-help">
            Languages: {data.parakeet_languages.join(", ")}. For Hindi, Urdu and others choose Whisper.
          </p>
        </Choice>
        <Choice
          name="stt"
          value="whisper"
          current={mode}
          title="Whisper (free, on this computer)"
          note="OpenAI Whisper through faster-whisper. About 100 languages, Hindi and Urdu too. Slower on a processor."
          status={status("whisper")}
          onPick={() => void choose("whisper")}
        >
          <label className="settings-field lc-narrow">
            Size
            <select
              value={size}
              onChange={(event) => {
                setSize(event.target.value);
                void choose("whisper", event.target.value);
              }}
            >
              {data.whisper_sizes.map((item) => (
                <option value={item} key={item}>
                  {item}
                </option>
              ))}
            </select>
            <small>
              Bigger hears better and runs slower: tiny and base are quick, small is a good start, medium and
              large-v3-turbo need a strong computer.
            </small>
          </label>
          <ol className="lc-steps">
            <li>
              Install it and download the model, in the Syno Clips folder:
              <Command>pip install faster-whisper</Command>
              <Command>{`python -m studio.local_asr fetch whisper ${size}`}</Command>
            </li>
            <li>
              With Docker, build the image with Whisper, start it, then download the model:
              <Command>docker compose -f docker-compose.local.yml build --build-arg WITH_WHISPER=1</Command>
              <Command>docker compose -f docker-compose.local.yml up -d</Command>
              <Command>{`docker compose -f docker-compose.local.yml exec app python -m studio.local_asr fetch whisper ${size}`}</Command>
            </li>
            <li>Come back here. When it says Ready, videos are heard by Whisper.</li>
          </ol>
        </Choice>
        <Choice
          name="stt"
          value="own"
          current={mode}
          title="Your own provider key"
          note="A cloud speech service (Groq, OpenAI or xAI): fast, and paid to that service."
          status={cloud.data.enabled ? <Pill ok text="On" /> : undefined}
          onPick={() => setMode("own")}
        >
          <Speech embedded />
        </Choice>
      </div>
    </section>
  );
}

function EventsSection() {
  const client = useQueryClient();
  const query = useQuery({ queryKey: ["settings", "ai"], queryFn: () => api<AiState>("/api/ai") });
  const [mode, setMode] = useState("");
  const [model, setModel] = useState("llama3.1");
  const [address, setAddress] = useState("http://127.0.0.1:11434/v1");
  const [notice, setNotice] = useState("");
  const [bad, setBad] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!query.data) return;
    const p = query.data.provider;
    setMode(!p || p === "off" ? "auto" : p === "ollama" ? "ollama" : "own");
    if (p === "ollama") {
      setModel(query.data.models[0] || "llama3.1");
      setAddress(query.data.base_url || "http://127.0.0.1:11434/v1");
    }
  }, [query.data]);
  if (!query.data) return <div className="settings-loading" />;
  const run = async (what: () => Promise<string>) => {
    setBusy(true);
    setBad(false);
    try {
      setNotice(await what());
      await client.invalidateQueries({ queryKey: ["settings", "ai"] });
    } catch (error) {
      setBad(true);
      setNotice(error instanceof Error ? error.message : "That did not work.");
    } finally {
      setBusy(false);
    }
  };
  const auto = () =>
    run(async () => {
      setMode("auto");
      await api("/api/ai/off", { method: "POST", body: "{}" });
      return "Moments are now found without AI.";
    });
  const saveOllama = () =>
    run(async () => {
      await api("/api/ai", {
        method: "PUT",
        body: JSON.stringify({ provider: "ollama", models: model, base_url: address, key: "" }),
      });
      return `Ollama saved: ${model}.`;
    });
  const testAi = () =>
    run(async () => {
      const result = await api<{ model: string; ms: number }>("/api/ai/test", { method: "POST", body: "{}" });
      return `${result.model} answered in ${result.ms.toLocaleString()} ms.`;
    });
  const p = query.data.provider;
  const inUse =
    !p || p === "off"
      ? "Auto without AI: moments by loudness, pace, key phrases and strong openings."
      : p === "ollama"
        ? `Ollama on this computer · ${query.data.models[0] || "no model"}${query.data.ready ? "" : " (not set up yet)"}`
        : `Your own key: ${query.data.label}${query.data.models[0] ? ` · ${query.data.models[0]}` : ""}${query.data.ready ? "" : " (not set up yet)"}`;
  return (
    <section className="settings-section surface">
      <header>
        <p className="eyebrow">Clips</p>
        <h2>Events finding</h2>
        <p>How the best moments of a video or stream are found, and who writes their hooks and titles.</p>
      </header>
      <Now ok={!p || p === "off" || query.data.ready}>{inUse}</Now>
      {notice && (
        <div className={`settings-notice${bad ? " settings-notice--bad" : ""}`} role="status">
          {notice}
        </div>
      )}
      <div className="lc-choices">
        <Choice
          name="events"
          value="auto"
          current={mode}
          title="Auto without AI (free)"
          note="Moments are picked by loudness, speaking pace, key phrases and strong openings. Titles are the first sentence."
          onPick={() => void auto()}
        />
        <Choice
          name="events"
          value="ollama"
          current={mode}
          title="Ollama on this computer (free)"
          note="A language model running on your own computer. Nothing is sent anywhere."
          status={p === "ollama" ? <Pill ok={query.data.ready} text={query.data.ready ? "On" : "Not set up"} /> : undefined}
          onPick={() => setMode("ollama")}
        >
          <ol className="lc-steps">
            <li>
              Install Ollama from{" "}
              <a href="https://ollama.com/download" target="_blank" rel="noreferrer">
                ollama.com/download
              </a>{" "}
              and start it.
            </li>
            <li>
              Download a model (llama3.1 needs about 5 GB of disk and 8 GB of memory; qwen2.5:3b is smaller):
              <Command>{`ollama pull ${model || "llama3.1"}`}</Command>
            </li>
            <li>
              Type the model below and press Save, then Test. If Syno Clips runs in Docker, use the address{" "}
              <code className="lc-code">http://host.docker.internal:11434/v1</code>
            </li>
          </ol>
          <div className="settings-form">
            <label className="settings-field">
              Model id
              <input value={model} onChange={(event) => setModel(event.target.value)} placeholder="llama3.1" />
            </label>
            <label className="settings-field">
              Address
              <input value={address} onChange={(event) => setAddress(event.target.value)} />
            </label>
          </div>
          <div className="settings-actions">
            <button className="button button--primary" disabled={busy || !model.trim()} onClick={() => void saveOllama()}>
              Save
            </button>
            <button className="settings-button" disabled={busy || p !== "ollama"} onClick={() => void testAi()}>
              Test
            </button>
          </div>
        </Choice>
        <Choice
          name="events"
          value="own"
          current={mode}
          title="Your own provider key"
          note="Gemini, OpenAI, Grok, Groq, OpenRouter, Claude or any OpenAI-compatible service: paid to that service."
          status={p && p !== "off" && p !== "ollama" && query.data.ready ? <Pill ok text="On" /> : undefined}
          onPick={() => setMode("own")}
        >
          <AiPanel embedded />
        </Choice>
      </div>
    </section>
  );
}

/** Settings, Models: the speech-to-text model and how events (the moments worth clipping) are found. */
export function ModelsPanel() {
  return (
    <div className="settings-stack">
      <SpeechSection />
      <EventsSection />
      <CopyrightPanel />
    </div>
  );
}
