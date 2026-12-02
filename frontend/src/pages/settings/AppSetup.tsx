import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { OWN_GUIDE, SERVER_GUIDE } from "@/pages/settings/guides";
import { api } from "@/shared/api/client";
import { ConfirmModal } from "@/shared/components/Modal";
import { useAppState } from "@/state/AppStateProvider";

interface MyApp { own: boolean; id_hint: string; server: boolean; using: string; id_label: string; secret_label: string; console: string; redirect: string; https: boolean; scopes: string[]; checkable: boolean }
interface ServerApp { ready: boolean; id_label: string; secret_label: string; id_hint: string; redirect: string; https: boolean }

const NAMES: Array<[string, string]> = [["youtube", "YouTube"], ["instagram", "Instagram"], ["tiktok", "TikTok"], ["facebook", "Facebook"], ["bilibili", "Bilibili"]];

/** Guide steps are fixed text copied from the current app (guides.ts), never anything a person typed. */
function Steps({ items }: { items: string[] }) {
  return <ol className="app-steps">{items.map((item, index) => <li key={index} dangerouslySetInnerHTML={{ __html: item }} />)}</ol>;
}

function Redirect({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return <div className="app-redirect"><code>{value}</code><button type="button" className="settings-button" onClick={() => { void navigator.clipboard.writeText(value).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }); }}>{copied ? "Copied" : "Copy"}</button></div>;
}

/**
 * "Use your own app" for each publishing platform (any signed-in person), and "This server's app" for admins.
 * The id and secret go to /api/my-apps or /api/apps; the secret is never sent back, only a hint of the id.
 */
export function AppSetup({ only }: { only?: string } = {}) {
  const { snapshot, refreshStatus } = useAppState();
  const queryClient = useQueryClient();
  const admin = Boolean(snapshot.status?.user?.is_admin);
  const mine = useQuery({ queryKey: ["settings", "my-apps"], queryFn: () => api<Record<string, MyApp>>("/api/my-apps"), retry: 0 });
  const server = useQuery({ queryKey: ["settings", "server-apps"], queryFn: () => api<Record<string, ServerApp>>("/api/apps"), enabled: admin, retry: 0 });
  if (!mine.data) return null;
  const after = async () => {
    await Promise.all([mine.refetch(), admin ? server.refetch() : Promise.resolve(), refreshStatus(), queryClient.invalidateQueries({ queryKey: ["settings", "accounts"] })]);
  };
  const names = only ? NAMES.filter(([id]) => id === only) : NAMES;
  const list = <div className="app-list">
      {names.map(([id, name]) => <div key={id}>
        {admin && server.data?.[id] && <AppForm key={`server-${id}`} platform={id} name={name} kind="server" app={server.data[id]} done={after} />}
        {mine.data?.[id] && <AppForm key={`own-${id}`} platform={id} name={name} kind="own" app={mine.data[id]} done={after} />}
      </div>)}
    </div>;
  if (only) return list;
  return <section className="settings-section surface">
    <header>
      <h2>Your apps</h2>
      <p>Connect uses this server's app when it has one. You can register your own app with a platform instead, used only for your own accounts.</p>
    </header>
    {list}
  </section>;
}

function AppForm({ platform, name, kind, app, done }: { platform: string; name: string; kind: "own" | "server"; app: MyApp | ServerApp; done: () => Promise<void> }) {
  const own = kind === "own";
  const mine = app as MyApp;
  const theirs = app as ServerApp;
  const saved = own ? mine.own : theirs.ready;
  const hint = own ? mine.id_hint : theirs.id_hint;
  const [id, setId] = useState("");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null);
  const [removing, setRemoving] = useState(false);
  const guideLink = own ? OWN_GUIDE[platform]?.[0] : SERVER_GUIDE[platform]?.[0];
  const steps = own ? OWN_GUIDE[platform]?.[1] : SERVER_GUIDE[platform]?.[2];
  const note = own ? OWN_GUIDE[platform]?.[2] : SERVER_GUIDE[platform]?.[3];
  const base = own ? `/api/my-apps/${platform}` : "/api/apps";
  const label = own ? `Use your own ${name} app` : `This server's ${name} app`;
  const state = saved ? (own ? "Using your own app" : "Set up") : own ? (mine.server ? "Using this server's app" : "Not set up") : "Not set up";

  const run = async (what: string, job: () => Promise<void>) => {
    setBusy(what);
    setMessage(null);
    try { await job(); } catch (caught) { setMessage({ text: caught instanceof Error ? caught.message : "That did not work.", bad: true }); } finally { setBusy(""); }
  };
  const save = () => run("save", async () => {
    await api(base, { method: "PUT", body: JSON.stringify(own ? { client_id: id, client_secret: secret } : { platform, client_id: id, client_secret: secret }) });
    setId(""); setSecret("");
    await done();
    setMessage({ text: own ? "Saved. Connect now uses your own app." : "Saved. Accounts can be linked now." });
  });
  const check = () => run("check", async () => {
    const result = await api<{ ok?: boolean; message: string }>(`${base}/test`, { method: "POST", body: "{}" });
    setMessage({ text: result.message, bad: result.ok === false });
  });
  const remove = () => run("remove", async () => {
    const result = await api<{ reconnect?: number }>(base, { method: "DELETE" });
    setRemoving(false);
    await done();
    setMessage({ text: result.reconnect ? `Removed. ${result.reconnect === 1 ? "One account needs" : `${result.reconnect} accounts need`} connecting again.` : "Removed." });
  });

  return <details className="app-form">
    <summary>
      <span>{label}</span>
      <span className={`settings-pill${saved ? " settings-pill--ok" : ""}`}>{state}</span>
    </summary>
    <div className="app-form__body">
      {own && mine.own && <p className="settings-help">{mine.id_label} <b>{hint}</b>, secret saved. Connect and posting use your app, for your accounts only.</p>}
      {guideLink && <p className="settings-help">Register it once with <a href={guideLink} target="_blank" rel="noopener noreferrer">{own ? mine.console : SERVER_GUIDE[platform]?.[1]}</a>. It takes about ten minutes.</p>}
      {steps && <Steps items={steps} />}
      <div className="app-field"><span>Redirect address, paste it exactly</span><Redirect value={app.redirect} /></div>
      {!app.https && platform !== "youtube" && platform !== "facebook" && <p className="settings-notice settings-notice--warn">{name} only accepts https addresses, and this site isn't on https yet.</p>}
      {own && mine.scopes.length > 0 && <div className="app-field"><span>Permissions to ask for</span><div className="app-scopes">{mine.scopes.map((scope) => <code key={scope}>{scope}</code>)}</div></div>}
      <div className="settings-form">
        <label className="settings-field">{app.id_label}<input value={id} onChange={(event) => setId(event.target.value)} autoComplete="off" spellCheck={false} placeholder={saved ? `Saved: ${hint}. Paste a new one to replace it` : ""} /></label>
        <label className="settings-field">{app.secret_label}<input type="password" value={secret} onChange={(event) => setSecret(event.target.value)} autoComplete="new-password" spellCheck={false} placeholder={saved ? "Saved. Leave empty to keep it" : ""} /></label>
      </div>
      {note && <p className="settings-help">{note} Your secret is kept on the server and never shown again.</p>}
      <div className="settings-actions">
        <button type="button" className="button button--primary" disabled={Boolean(busy) || (!id.trim() && !secret.trim())} onClick={() => void save()}>{busy === "save" ? "Saving…" : "Save"}</button>
        {own && mine.own && mine.checkable && <button type="button" className="settings-button" disabled={Boolean(busy)} onClick={() => void check()}>{busy === "check" ? "Checking…" : "Check keys"}</button>}
        {own && mine.own && <button type="button" className="settings-button settings-button--danger" disabled={Boolean(busy)} onClick={() => setRemoving(true)}>Remove</button>}
      </div>
      {message && <div className={`settings-notice${message.bad ? " settings-notice--bad" : ""}`} role={message.bad ? "alert" : "status"}>{message.text}</div>}
    </div>
    {removing && <ConfirmModal
      title={`Remove your own ${name} app?`}
      message="Its id and secret are deleted from Syno Clips. Accounts you connected through it will need to be connected again."
      confirmLabel="Remove" danger busy={busy === "remove"} onConfirm={() => void remove()} onClose={() => setRemoving(false)} />}
  </details>;
}
