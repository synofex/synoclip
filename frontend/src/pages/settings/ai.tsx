import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { api } from "@/shared/api/client";

interface Provider {
  id: string;
  label: string;
  needs_key: boolean;
  key_url?: string;
  example?: string;
  address?: string;
}
interface AiSettings {
  ready: boolean;
  own: boolean;
  label: string;
  provider: string;
  models: string[];
  base_url: string;
  has_key: boolean;
  key_hint?: string;
  providers: Provider[];
}

/** The AI service with your own key. `embedded`: shown inside Settings, Models, without its own card and heading,
 * and without Ollama (which has its own choice there). */
export function AiPanel({ embedded = false }: { embedded?: boolean } = {}) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["settings", "ai"],
    queryFn: () => api<AiSettings>("/api/ai"),
  });
  const [provider, setProvider] = useState("");
  const [models, setModels] = useState("");
  const [base, setBase] = useState("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [bad, setBad] = useState(false);
  const [modelList, setModelList] = useState<string[]>([]);
  useEffect(() => {
    if (!query.data) return;
    const other = ["off", "ollama"].includes(query.data.provider);
    setProvider(embedded && other ? "" : query.data.provider);
    setModels(embedded && other ? "" : query.data.models.join(", "));
    setBase(embedded && other ? "" : query.data.base_url || "");
  }, [query.data, embedded]);
  if (query.isPending) return <div className="settings-loading" />;
  if (!query.data)
    return <div className="settings-notice settings-notice--bad">Could not load AI settings.</div>;
  const data = query.data;
  const selected = data.providers.find((item) => item.id === provider) ?? data.providers[0];
  const run = async (kind: "save" | "test" | "models") => {
    setBusy(kind);
    setMessage("");
    setBad(false);
    try {
      if (kind === "save") {
        await api("/api/ai", {
          method: "PUT",
          body: JSON.stringify({ provider, models, base_url: base, key }),
        });
        setKey("");
        await queryClient.invalidateQueries({ queryKey: ["settings", "ai"] });
        setMessage("AI engine saved and verified.");
      }
      if (kind === "test") {
        const result = await api<{ model: string; ms: number }>("/api/ai/test", {
          method: "POST",
          body: "{}",
        });
        setMessage(`${result.model} answered in ${result.ms.toLocaleString()} ms.`);
      }
      if (kind === "models") {
        const result = await api<{ models: string[] }>("/api/ai/models", {
          method: "POST",
          body: JSON.stringify({ provider, base_url: base, key }),
        });
        setModelList(result.models);
        setMessage(`${result.models.length} models found.`);
      }
    } catch (error) {
      setBad(true);
      setMessage(error instanceof Error ? error.message : "The AI service did not answer.");
    } finally {
      setBusy("");
    }
  };
  const ready = data.ready && !(embedded && ["off", "ollama"].includes(data.provider));
  const body = (
    <>
        <div className="settings-status">
          <span className={`settings-pill settings-pill--${ready ? "ok" : "warn"}`}>
            {ready ? "Ready" : "Not set up"}
          </span>
          <span>
            {ready
              ? `${data.label} · ${data.models[0] || "model ready"}`
              : "Choose a provider, paste its key and the model, then Save."}
          </span>
        </div>
        {message && (
          <div className={`settings-notice${bad ? " settings-notice--bad" : ""}`} role="status">
            {message}
          </div>
        )}
        <div className="settings-form">
          <label className="settings-field">
            Provider
            <select
              value={provider}
              onChange={(event) => {
                setProvider(event.target.value);
                setModels("");
                setBase("");
              }}
            >
              <option value="">Choose</option>
              {data.providers
                .filter((item) => !(data.own || embedded) || item.id !== "ollama")
                .map((item) => (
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
              autoComplete="off"
              value={key}
              onChange={(event) => setKey(event.target.value)}
              placeholder={
                data.has_key && provider === data.provider
                  ? `Saved${data.key_hint ? `, ends in ${data.key_hint}` : ""}. Paste a new key to replace it`
                  : selected?.needs_key
                    ? "Paste your key"
                    : "Not needed"
              }
            />
            <small>
              {selected?.key_url ? (
                <>
                  Get a key at{" "}
                  <a href={selected.key_url} target="_blank" rel="noreferrer">
                    {selected.key_url.replace("https://", "")}
                  </a>
                  .{" "}
                </>
              ) : null}
              The key is stored securely.
            </small>
          </label>
          {(provider === "custom" || (provider === data.provider && data.base_url)) && (
            <label className="settings-field">
              Address
              <input
                value={base}
                onChange={(event) => setBase(event.target.value)}
                placeholder={selected?.address || "http://127.0.0.1:1234/v1"}
              />
            </label>
          )}
          <label className="settings-field">
            Model
            <input
              list="settings-ai-models"
              value={models}
              onChange={(event) => setModels(event.target.value)}
              placeholder={selected?.example || "Model id"}
            />
            <datalist id="settings-ai-models">
              {modelList.map((model) => (
                <option value={model} key={model} />
              ))}
            </datalist>
            <small>Add a second model after a comma to use it as a fallback.</small>
          </label>
        </div>
        <div className="settings-actions">
          <button
            className="button button--primary"
            disabled={!!busy}
            onClick={() => void run("save")}
          >
            Save and verify
          </button>
          <button className="settings-button" disabled={!!busy} onClick={() => void run("models")}>
            List models
          </button>
          {ready && (
            <button className="settings-button" disabled={!!busy} onClick={() => void run("test")}>
              Test
            </button>
          )}
        </div>
    </>
  );
  if (embedded) return <div className="lc-embed">{body}</div>;
  return (
    <div className="settings-stack">
      <section className="settings-section surface">
        <header>
          <p className="eyebrow">Server intelligence</p>
          <h2>{data.own ? "Your AI key" : "AI engine"}</h2>
          <p>
            The engine chooses strong moments and writes hooks, titles and captions. Keys stay on
            this server and are never shown again.
          </p>
        </header>
        {body}
      </section>
      <CopyrightPanel />
    </div>
  );
}

export function CopyrightPanel() {
  const query = useQuery({
    queryKey: ["settings", "general"],
    queryFn: () => api<{ copyright_scan?: boolean }>("/api/settings"),
  });
  const [checked, setChecked] = useState(false);
  const [saved, setSaved] = useState("");
  useEffect(() => {
    if (query.data) setChecked(!!query.data.copyright_scan);
  }, [query.data]);
  return (
    <section className="settings-section surface">
      <header>
        <h2>Copyright risk screening</h2>
        <p>
          Sampled frames are reviewed for signs of reused footage. Publishing continues as
          scheduled.
        </p>
      </header>
      <label className="settings-switch">
        <input
          type="checkbox"
          checked={checked}
          disabled={!query.data}
          onChange={(event) => setChecked(event.target.checked)}
        />
        <span>
          Check clips for possible copyright risk
          <small>A completed check costs 40% of the normal review rate for that clip.</small>
        </span>
      </label>
      <div className="settings-actions">
        <button
          className="settings-button"
          onClick={() =>
            void api("/api/settings", {
              method: "PUT",
              body: JSON.stringify({ copyright_scan: checked }),
            }).then(() => setSaved("Screening preference saved."))
          }
        >
          Save preference
        </button>
      </div>
      {saved && (
        <p className="settings-help" role="status">
          {saved}
        </p>
      )}
    </section>
  );
}
