import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";

import { api } from "@/shared/api/client";
import { confirmThen } from "@/shared/components/dialogs";
import { Pill } from "@/pages/settings/ModelsPanel";

type Row = Record<string, unknown>;

/** Loads one settings address and gives a `run` that saves, shows a short notice and loads it again. */
function useSetup<T>(path: string) {
  const client = useQueryClient();
  const query = useQuery({ queryKey: ["setup", path], queryFn: () => api<T>(path) });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [bad, setBad] = useState(false);
  const run = async <R,>(to: string, body?: unknown, method = "POST", success = "Saved"): Promise<R | null> => {
    setBusy(true);
    setBad(false);
    setNotice("");
    try {
      const out = await api<R>(to, {
        method,
        body: body === undefined ? undefined : body instanceof FormData ? body : JSON.stringify(body),
      });
      setNotice(success);
      await client.invalidateQueries({ queryKey: ["setup", path] });
      return out;
    } catch (error) {
      setBad(true);
      setNotice(error instanceof Error ? error.message : "That did not work.");
      return null;
    } finally {
      setBusy(false);
    }
  };
  const message = notice ? (
    <div className={`settings-notice${bad ? " settings-notice--bad" : ""}`} role="status">
      {notice}
    </div>
  ) : null;
  return { query, busy, run, message, setNotice };
}

function Section({ eyebrow, title, intro, children }: { eyebrow?: string; title: string; intro?: ReactNode; children: ReactNode }) {
  return (
    <section className="settings-section surface">
      <header>
        {eyebrow && <p className="eyebrow">{eyebrow}</p>}
        <h2>{title}</h2>
        {intro && <p>{intro}</p>}
      </header>
      {children}
    </section>
  );
}

function Loading({ error }: { error: Error | null }) {
  return error ? <div className="settings-notice settings-notice--bad">{error.message}</div> : <div className="settings-loading" />;
}

// ================================================================ Proxies
interface YouTubeProxies {
  proxies: Array<{ address: string; resting: number }>;
  always: boolean;
  saved_here: boolean;
  from_env: boolean;
  direct_resting: number;
  blocked: boolean;
}
interface CountryProxy {
  id: string;
  country: string;
  host: string;
  kind: string;
  source: string;
  resting: number;
}

function YouTubeProxy() {
  const { query, busy, run, message } = useSetup<YouTubeProxies>("/api/setup/youtube");
  const [text, setText] = useState("");
  const [always, setAlways] = useState(false);
  const [results, setResults] = useState<Array<{ route: string; ok: boolean; error: string }>>([]);
  useEffect(() => {
    if (!query.data) return;
    setText(query.data.proxies.map((p) => p.address).join("\n"));
    setAlways(query.data.always);
  }, [query.data]);
  if (!query.data) return <Loading error={query.error} />;
  const d = query.data;
  const save = () =>
    run(
      "/api/setup/youtube/settings",
      { proxies: text.split("\n").map((line) => line.trim()).filter(Boolean), always },
      "POST",
      "Proxies saved",
    );
  const test = async () => {
    const out = await run<{ results: Array<{ route: string; ok: boolean; error: string }> }>(
      "/api/setup/youtube/test",
      undefined,
      "POST",
      "Tested",
    );
    if (out) setResults(out.results);
  };
  return (
    <Section
      eyebrow="Network"
      title="YouTube proxy"
      intro="When YouTube refuses this computer (it asks to sign in or says it is a bot), its requests can go through a proxy instead."
    >
      <div className="settings-status">
        <Pill ok={!d.blocked} text={d.blocked ? "YouTube is refusing" : "YouTube answers"} />
        <span>
          {d.proxies.length
            ? `${d.proxies.length} ${d.proxies.length === 1 ? "proxy" : "proxies"} saved${d.always ? ", used for every YouTube request" : ", used only when YouTube refuses this computer"}.`
            : d.from_env
              ? "Using the proxy set in .env."
              : "No proxy saved: YouTube is reached directly."}
          {d.direct_resting > 0 ? ` This computer rests for ${Math.ceil(d.direct_resting / 60)} min after YouTube refused it.` : ""}
        </span>
      </div>
      {message}
      <label className="settings-field">
        Proxy addresses, one per line
        <textarea
          rows={4}
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder={"http://name:password@host:port\nsocks5://host:1080"}
        />
        <small>Saved passwords are never shown again: a line with a hidden password keeps the saved one.</small>
      </label>
      <label className="settings-switch">
        <input type="checkbox" checked={always} onChange={(event) => setAlways(event.target.checked)} />
        <span>
          Always use a proxy for YouTube
          <small>Off: YouTube is reached directly, and a proxy is used only after YouTube refuses this computer.</small>
        </span>
      </label>
      <div className="settings-actions">
        <button className="button button--primary" disabled={busy} onClick={() => void save()}>
          Save
        </button>
        <button className="settings-button" disabled={busy} onClick={() => void test()}>
          Test
        </button>
        {d.saved_here && (
          <button
            className="settings-button settings-button--danger"
            disabled={busy}
            onClick={() =>
              void confirmThen("Remove the saved proxies?", () =>
                run("/api/setup/youtube/forget", undefined, "POST", "Saved proxies removed"),
              )
            }
          >
            Remove saved
          </button>
        )}
      </div>
      {results.length > 0 && (
        <ul className="lc-results">
          {results.map((r) => (
            <li key={r.route || "direct"}>
              <Pill ok={r.ok} text={r.ok ? "Works" : "Failed"} />
              <span>
                {r.route || "This computer, directly"}
                {r.error ? ` · ${r.error}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function CountryProxies() {
  const { query, busy, run, message } = useSetup<{ proxies: CountryProxy[]; server_country: string }>("/api/setup/geo");
  const [country, setCountry] = useState("");
  const [url, setUrl] = useState("");
  const [tests, setTests] = useState<Record<string, { ok: boolean; country: string; error: string; seconds: number }>>({});
  if (!query.data) return <Loading error={query.error} />;
  const d = query.data;
  const add = async () => {
    const out = await run("/api/setup/geo", { country, url }, "POST", "Country proxy added");
    if (out) {
      setCountry("");
      setUrl("");
    }
  };
  const test = async (id: string) => {
    const out = await run<{ result: { ok: boolean; country: string; error: string; seconds: number } }>(
      `/api/setup/geo/${encodeURIComponent(id)}/test`,
      undefined,
      "POST",
      "Tested",
    );
    if (out) setTests({ ...tests, [id]: out.result });
  };
  return (
    <Section
      title="Country proxies"
      intro={`Some channels are blocked by YouTube in ${d.server_country || "this computer's country"}. A proxy in another country lets Syno Clips reach them.`}
    >
      {message}
      <div className="lc-list">
        {d.proxies.length ? (
          d.proxies.map((p) => {
            const t = tests[p.id];
            return (
              <div className="lc-row" key={p.id}>
                <span>
                  <b>{p.country}</b> · {p.host}
                  <small>
                    {" "}
                    {p.kind}
                    {p.source === "env" ? " · from .env" : ""}
                    {p.resting > 0 ? ` · resting ${Math.ceil(p.resting / 60)} min` : ""}
                  </small>
                  {t && (
                    <small>
                      {" "}
                      · {t.ok ? `works, seen from ${t.country || "?"} (${t.seconds} s)` : t.error}
                    </small>
                  )}
                </span>
                <span className="settings-actions">
                  <button className="settings-button" disabled={busy} onClick={() => void test(p.id)}>
                    Test
                  </button>
                  {p.source !== "env" && (
                    <button
                      className="settings-button settings-button--danger"
                      disabled={busy}
                      onClick={() =>
                        void confirmThen(`Remove the ${p.country} proxy?`, () =>
                          run(`/api/setup/geo/${encodeURIComponent(p.id)}`, undefined, "DELETE", "Country proxy removed"),
                        )
                      }
                    >
                      Remove
                    </button>
                  )}
                </span>
              </div>
            );
          })
        ) : (
          <p className="settings-help">No country proxies yet.</p>
        )}
      </div>
      <div className="settings-form">
        <label className="settings-field">
          Country
          <input value={country} maxLength={2} onChange={(event) => setCountry(event.target.value.toUpperCase())} placeholder="US" />
          <small>Two letters, such as US, GB or AE.</small>
        </label>
        <label className="settings-field">
          Proxy address
          <input value={url} onChange={(event) => setUrl(event.target.value)} placeholder="http://name:password@host:port" />
        </label>
      </div>
      <div className="settings-actions">
        <button className="button button--primary" disabled={busy || !country || !url} onClick={() => void add()}>
          Add country proxy
        </button>
      </div>
    </Section>
  );
}

/** Settings, Proxies: one proxy for every YouTube request, and proxies in other countries for blocked channels. */
export function ProxiesPanel() {
  return (
    <div className="settings-stack">
      <YouTubeProxy />
      <CountryProxies />
    </div>
  );
}

// ================================================================ Dubbing
interface DubSettings {
  dubbing: boolean;
  fast_dub: boolean;
  faithful: boolean;
  max_minutes_paid: number;
  tts_base_url: string;
  tts_model: string;
  tts_voices: Array<{ id: string; gender?: string }>;
  key_set: boolean;
  key_hint: string;
  tts_key_set: boolean;
  tts_key_hint: string;
  fast_ready: boolean;
}

/** Settings, Dubbing: ElevenLabs for the speaker's own voice, a voice service for the fast dub, and free voices that
 * run on this computer. */
export function DubbingPanel() {
  const { query, busy, run, message } = useSetup<{ settings: DubSettings }>("/api/setup/editor");
  const [eleven, setEleven] = useState("");
  const [base, setBase] = useState("");
  const [model, setModel] = useState("");
  const [ttsKey, setTtsKey] = useState("");
  const [voices, setVoices] = useState("");
  const [minutes, setMinutes] = useState("180");
  useEffect(() => {
    const s = query.data?.settings;
    if (!s) return;
    setBase(s.tts_base_url);
    setModel(s.tts_model);
    setVoices(s.tts_voices.map((v) => (v.gender ? `${v.id}:${v.gender}` : v.id)).join(", "));
    setMinutes(String(s.max_minutes_paid));
  }, [query.data]);
  if (!query.data) return <Loading error={query.error} />;
  const s = query.data.settings;
  const save = (body: Row, success: string) => run("/api/setup/editor", body, "PUT", success);
  return (
    <div className="settings-stack">
      <Section
        eyebrow="Other languages"
        title="Dubbing"
        intro="The premium dub speaks in the speaker's own voice through ElevenLabs. The fast dub translates the captions and reads them with a voice service: a paid one with its key, or a free voice on this computer."
      >
        {message}
        <label className="settings-switch">
          <input type="checkbox" checked={s.dubbing} disabled={busy} onChange={(e) => void save({ dubbing: e.target.checked }, "Saved")} />
          <span>
            Premium dub (ElevenLabs)
            <small>The speaker's own voice, in another language. Needs an ElevenLabs key below.</small>
          </span>
        </label>
        <label className="settings-switch">
          <input type="checkbox" checked={s.fast_dub} disabled={busy} onChange={(e) => void save({ fast_dub: e.target.checked }, "Saved")} />
          <span>
            Fast dub (a voice service)
            <small>The captions translated and read by a voice. Needs a voice service below.</small>
          </span>
        </label>
        <label className="settings-switch">
          <input type="checkbox" checked={s.faithful} disabled={busy} onChange={(e) => void save({ faithful: e.target.checked }, "Saved")} />
          <span>
            Our own faithful translation for the premium dub
            <small>Off: ElevenLabs translates by itself.</small>
          </span>
        </label>
        <div className="settings-form">
          <label className="settings-field lc-narrow">
            Longest video to dub (minutes)
            <input type="number" min={1} max={1440} value={minutes} onChange={(e) => setMinutes(e.target.value)} />
          </label>
        </div>
        <div className="settings-actions">
          <button className="settings-button" disabled={busy} onClick={() => void save({ max_minutes_paid: Number(minutes) }, "Saved")}>
            Save length
          </button>
        </div>
      </Section>

      <Section title="ElevenLabs key" intro="For the premium dub. Get a key at elevenlabs.io (Developers, API keys).">
        <div className="settings-status">
          <Pill ok={s.key_set} text={s.key_set ? "Saved" : "No key"} />
          <span>{s.key_set ? `A key is saved${s.key_hint ? `, ending in ${s.key_hint}` : ""}.` : "Paste your ElevenLabs key."}</span>
        </div>
        <label className="settings-field">
          Key
          <input type="password" autoComplete="off" value={eleven} onChange={(e) => setEleven(e.target.value)} placeholder={s.key_set ? "Paste a new key to replace it" : "Paste your key"} />
        </label>
        <div className="settings-actions">
          <button
            className="button button--primary"
            disabled={busy || !eleven.trim()}
            onClick={() => void save({ api_key: eleven.trim() }, "ElevenLabs key saved").then(() => setEleven(""))}
          >
            Save
          </button>
          {s.key_set && (
            <>
              <button className="settings-button" disabled={busy} onClick={() => void run("/api/setup/editor/test", undefined, "POST", "ElevenLabs answered")}>
                Test
              </button>
              <button
                className="settings-button settings-button--danger"
                disabled={busy}
                onClick={() => void confirmThen("Remove the ElevenLabs key?", () => run("/api/setup/editor/key", undefined, "DELETE", "Key removed"))}
              >
                Remove
              </button>
            </>
          )}
        </div>
      </Section>

      <Section
        title="Voice service for the fast dub"
        intro="Any service that speaks OpenAI's /audio/speech: OpenAI itself with a key, or a free voice on this computer (no key)."
      >
        <div className="settings-status">
          <Pill ok={s.fast_ready} text={s.fast_ready ? "Ready" : "Not ready"} />
          <span>
            {s.fast_ready
              ? `${s.tts_model} at ${s.tts_base_url}`
              : "Fill in the address, model and voices (and the key for a paid service), then switch Fast dub on."}
          </span>
        </div>
        <div className="settings-form">
          <label className="settings-field">
            Address
            <input value={base} onChange={(e) => setBase(e.target.value)} placeholder="https://api.openai.com/v1" />
          </label>
          <label className="settings-field">
            Model
            <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="tts-1" />
          </label>
          <label className="settings-field">
            Key
            <input
              type="password"
              autoComplete="off"
              value={ttsKey}
              onChange={(e) => setTtsKey(e.target.value)}
              placeholder={s.tts_key_set ? `Saved${s.tts_key_hint ? `, ends in ${s.tts_key_hint}` : ""}. Paste to replace` : "Leave empty for a voice on this computer"}
            />
          </label>
          <label className="settings-field">
            Voices
            <input value={voices} onChange={(e) => setVoices(e.target.value)} placeholder="onyx:male, nova:female" />
            <small>The voice ids, each with :male or :female.</small>
          </label>
        </div>
        <div className="settings-actions">
          <button
            className="button button--primary"
            disabled={busy}
            onClick={() =>
              void save(
                { tts_base_url: base.trim(), tts_model: model.trim(), tts_voices: voices, ...(ttsKey.trim() ? { tts_key: ttsKey.trim() } : {}) },
                "Voice service saved",
              ).then(() => setTtsKey(""))
            }
          >
            Save
          </button>
          <button className="settings-button" disabled={busy} onClick={() => void run("/api/setup/editor/tts-test", undefined, "POST", "The voice service answered")}>
            Test
          </button>
          {s.tts_key_set && (
            <button
              className="settings-button settings-button--danger"
              disabled={busy}
              onClick={() => void confirmThen("Remove the voice service key?", () => run("/api/setup/editor/tts-key", undefined, "DELETE", "Key removed"))}
            >
              Remove key
            </button>
          )}
        </div>
      </Section>

      <Section title="Free voices on this computer" intro="Run one of these, then put its address in the voice service above and leave the key empty.">
        <div className="lc-choices">
          <div className="lc-choice">
            <div className="lc-choice__text">
              <strong>Kokoro (light, works on a normal processor)</strong>
              <small>Apache-2.0. Ready-made voices; it does not copy the speaker's voice.</small>
            </div>
            <ol className="lc-steps" style={{ marginTop: 12 }}>
              <li>
                Install Docker, then start Kokoro:
                <code className="lc-code">docker run -d --name kokoro -p 8880:8880 ghcr.io/remsky/kokoro-fastapi-cpu:latest</code>
              </li>
              <li>
                Address <code className="lc-code">http://127.0.0.1:8880/v1</code> (Syno Clips in Docker:{" "}
                <code className="lc-code">http://host.docker.internal:8880/v1</code>), model <code className="lc-code">kokoro</code>.
              </li>
              <li>Voices: for example af_bella, am_adam (English), hf_alpha, hm_omega (Hindi), ef_dora (Spanish). Press Test.</li>
            </ol>
          </div>
          <div className="lc-choice">
            <div className="lc-choice__text">
              <strong>Chatterbox (copies a voice, needs a strong computer)</strong>
              <small>
                The model is MIT; the Chatterbox TTS API program is AGPL-3.0 and runs as its own program. 23 languages, Hindi
                among them (not Urdu); slow without a graphics card.
              </small>
            </div>
            <ol className="lc-steps" style={{ marginTop: 12 }}>
              <li>
                Start it with Docker:
                <code className="lc-code">git clone https://github.com/travisvn/chatterbox-tts-api</code>
                <code className="lc-code">cd chatterbox-tts-api && cp .env.example.docker .env</code>
                <code className="lc-code">docker compose -f docker/docker-compose.cpu.yml up -d</code>
              </li>
              <li>
                Address <code className="lc-code">http://127.0.0.1:4123/v1</code> (Syno Clips in Docker:{" "}
                <code className="lc-code">http://host.docker.internal:4123/v1</code>), model <code className="lc-code">tts-1</code>.
              </li>
              <li>Upload a short recording of the voice to copy in Chatterbox (its /voices page) and use that voice's name here.</li>
            </ol>
          </div>
        </div>
      </Section>
    </div>
  );
}

// ================================================================ Sounds
interface Library {
  ready: boolean;
  making?: boolean;
  error?: string | null;
  files?: Record<string, number[]>;
  have?: Record<string, number>;
  auto?: string[];
  kinds?: Array<{ id: string; about: string }>;
  moods?: Array<{ id: string; name: string; about: string }>;
  min?: number;
  max?: number;
}

function SoundLibrary({ kind }: { kind: "sfx" | "music" }) {
  const base = `/api/setup/${kind}`;
  const { query, busy, run, message } = useSetup<Library>(base);
  const [playing, setPlaying] = useState<{ url: string; label: string } | null>(null);
  if (!query.data) return <Loading error={query.error} />;
  const d = query.data;
  const groups = kind === "sfx" ? (d.kinds ?? []).map((k) => ({ id: k.id, name: k.id[0].toUpperCase() + k.id.slice(1), about: k.about })) : d.moods ?? [];
  const auto = new Set(d.auto ?? []);
  const upload = (group: string, file?: File) => {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    void run(`${base}/${encodeURIComponent(group)}`, form, "POST", kind === "sfx" ? "Sound added" : "Track added");
  };
  return (
    <Section
      eyebrow={kind === "sfx" ? "Clips" : undefined}
      title={kind === "sfx" ? "Sound effects" : "Music"}
      intro={
        kind === "sfx"
          ? "The whooshes, pops and hits clips may use on titles and cuts. Add your own files, or make the missing ones with ElevenLabs (needs its key in Dubbing)."
          : `Background music by mood. Tracks must be ${d.min ?? 10} seconds to ${Math.round((d.max ?? 240) / 60)} minutes long.`
      }
    >
      <div className="settings-status">
        <Pill ok={d.ready} text={d.ready ? "Ready" : "Not ready"} />
        <span>
          {d.ready ? "Ready for clips to use." : kind === "sfx" ? "Add at least one whoosh and one pop." : "Clips are made without music until a track is added."}
        </span>
      </div>
      {message}
      {d.error && <div className="settings-notice settings-notice--bad">{d.error}</div>}
      {playing && (
        <div className="lc-audio">
          <b>{playing.label}</b>
          <audio key={playing.url} src={playing.url} controls autoPlay />
        </div>
      )}
      <div className="lc-list">
        {groups.map((g) => {
          const files = d.files?.[g.id] ?? Array.from({ length: d.have?.[g.id] ?? 0 }, (_, i) => i + 1);
          return (
            <div className="lc-row" key={g.id}>
              <span>
                <b>{g.name}</b>
                {auto.has(g.id) && <small> · used on its own</small>}
                <br />
                <small>{g.about}</small>
              </span>
              <span className="lc-files">
                {files.map((n) => {
                  const url = `${base}/${encodeURIComponent(g.id)}/${n}`;
                  return (
                    <span className="lc-file" key={n}>
                      <button type="button" onClick={() => setPlaying({ url, label: `${g.name} ${n}` })}>
                        ▶ {n}
                      </button>
                      <button
                        type="button"
                        className="lc-x"
                        aria-label={`Remove ${g.name} ${n}`}
                        onClick={() => void confirmThen(`Remove ${g.name} ${n}?`, () => run(url, undefined, "DELETE", "Removed"))}
                      >
                        ×
                      </button>
                    </span>
                  );
                })}
                <label className="settings-button">
                  Add file
                  <input
                    type="file"
                    hidden
                    accept={kind === "sfx" ? "audio/*,.mp3,.wav,.m4a,.ogg" : "audio/*,.mp3,.wav,.m4a"}
                    onChange={(event) => {
                      upload(g.id, event.target.files?.[0]);
                      event.target.value = "";
                    }}
                  />
                </label>
              </span>
            </div>
          );
        })}
      </div>
      <div className="settings-actions">
        <button
          className="settings-button"
          disabled={busy || Boolean(d.making)}
          onClick={() => void run(`${base}/make`, undefined, "POST", "Making the missing files…")}
        >
          {d.making ? "Making files…" : kind === "sfx" ? "Make missing sounds" : "Make missing tracks"}
        </button>
      </div>
    </Section>
  );
}

/** Settings, Sounds: the sound effects and music clips may use. */
export function SoundsPanel() {
  return (
    <div className="settings-stack">
      <SoundLibrary kind="sfx" />
      <SoundLibrary kind="music" />
    </div>
  );
}

// ================================================================ Stream highlights
/** Settings, Stream highlights: how a stream's replay is scored, trimmed and kept. */
export function HighlightsPanel() {
  const { query, busy, run, message } = useSetup<{ pass_score: number; keep_min: number; keep_days: number }>("/api/setup/highlights");
  const [score, setScore] = useState("60");
  const [keepMin, setKeepMin] = useState("30");
  const [keepDays, setKeepDays] = useState("7");
  useEffect(() => {
    if (!query.data) return;
    setScore(String(query.data.pass_score));
    setKeepMin(String(query.data.keep_min));
    setKeepDays(String(query.data.keep_days));
  }, [query.data]);
  if (!query.data) return <Loading error={query.error} />;
  return (
    <div className="settings-stack">
      <Section
        eyebrow="Live streams"
        title="Stream highlights"
        intro="After a live stream, its replay is kept for a while with a timeline of its best parts, so you can clip any of them later."
      >
        {message}
        <div className="settings-form">
          <label className="settings-field">
            Pass score (30 to 95)
            <input type="number" min={30} max={95} value={score} onChange={(e) => setScore(e.target.value)} />
            <small>Parts that score at least this are marked as highlights.</small>
          </label>
          <label className="settings-field">
            Minutes kept per stream (5 to 120)
            <input type="number" min={5} max={120} value={keepMin} onChange={(e) => setKeepMin(e.target.value)} />
            <small>Only the best parts are kept, up to this many minutes of each stream.</small>
          </label>
          <label className="settings-field">
            Days the replay is kept (1 to 30)
            <input type="number" min={1} max={30} value={keepDays} onChange={(e) => setKeepDays(e.target.value)} />
            <small>Clips made from it stay after it is deleted.</small>
          </label>
        </div>
        <div className="settings-actions">
          <button
            className="button button--primary"
            disabled={busy}
            onClick={() =>
              void run(
                "/api/setup/highlights",
                { pass_score: Number(score), keep_min: Number(keepMin), keep_days: Number(keepDays) },
                "PUT",
                "Highlight rules saved",
              )
            }
          >
            Save
          </button>
        </div>
      </Section>
    </div>
  );
}
