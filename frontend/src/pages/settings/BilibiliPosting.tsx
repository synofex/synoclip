import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/shared/api/client";
import type { PublishingAccountSummary } from "@/shared/api/types";

interface BiliInfo {
  categories: Array<{ id: number; name: string }>;
  official: boolean;
  no_app: string;
  cookie: boolean;
  cookie_warning: string;
  limits: { title: number; tags: number; tag_len: number; desc: number };
}
interface BiliAccountData { method?: string; tid?: number; copyright?: string; cookie_saved?: number; last_used?: number }

const day = (t?: number) => (t ? new Date(t * 1000).toLocaleDateString() : "never");

/** Bilibili's own posting choices (category, original or repost) per account, and the cookie way to connect. */
export function BilibiliPosting({ accounts, refresh }: { accounts: PublishingAccountSummary[]; refresh: () => Promise<unknown> }) {
  const info = useQuery({ queryKey: ["settings", "bilibili"], queryFn: () => api<BiliInfo>("/api/accounts/bilibili"), retry: 0 });
  const mine = accounts.filter((account) => String(account.platform) === "bilibili");
  if (!info.data) return null;
  const data = info.data;
  return <section className="settings-section surface">
    <header>
      <h2>Bilibili posting</h2>
      {!data.official && <p>{data.no_app}</p>}
    </header>
    {mine.length > 0 && <>
      <p className="settings-help">Titles are cut to {data.limits.title} characters and up to {data.limits.tags} tags of {data.limits.tag_len} characters are sent. Bilibili reviews each video before it is public.</p>
      <div className="app-list">{mine.map((account) => <Choices key={account.id} account={account} categories={data.categories} refresh={refresh} />)}</div>
    </>}
    {data.cookie && <CookieForm warning={data.cookie_warning} refresh={refresh} />}
  </section>;
}

function Choices({ account, categories, refresh }: { account: PublishingAccountSummary; categories: BiliInfo["categories"]; refresh: () => Promise<unknown> }) {
  const x = (account.bilibili ?? {}) as BiliAccountData;
  const [tid, setTid] = useState(String(x.tid ?? 0));
  const [copyright, setCopyright] = useState(x.copyright === "original" ? "original" : "auto");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null);
  const save = async () => {
    setBusy(true);
    setMessage(null);
    try {
      await api(`/api/accounts/${encodeURIComponent(account.id)}/bilibili`, { method: "PUT", body: JSON.stringify({ tid: Number(tid), copyright }) });
      await refresh();
      setMessage({ text: "Saved." });
    } catch (caught) {
      setMessage({ text: caught instanceof Error ? caught.message : "Could not save.", bad: true });
    } finally {
      setBusy(false);
    }
  };
  return <div className="app-form__body app-card">
    <div>
      <strong>{account.name || account.label || "Bilibili account"}</strong>
      <p className="settings-help">
        {x.method === "cookie"
          ? <><span className="settings-pill settings-pill--warn">Unofficial</span> Cookie saved {day(x.cookie_saved)} · last used {day(x.last_used)}</>
          : "Official (Bilibili Open Platform)"}
      </p>
    </div>
    {x.method === "cookie" && account.reconnect ? <p className="settings-notice settings-notice--warn">Bilibili signed this cookie out. Paste a new SESSDATA and bili_jct below, then press Retry on the post.</p> : null}
    <div className="settings-form">
      <label className="settings-field">Category
        <select value={tid} onChange={(event) => setTid(event.target.value)}>
          <option value="0">Picked from the streamer's niche</option>
          {categories.map((category) => <option key={category.id} value={category.id}>{category.name}</option>)}
        </select>
      </label>
      <label className="settings-field">Clips from someone else's stream
        <select value={copyright} onChange={(event) => setCopyright(event.target.value)}>
          <option value="auto">Mark as repost, with the source link</option>
          <option value="original">Mark as original (my own streams)</option>
        </select>
      </label>
    </div>
    <div className="settings-actions"><button type="button" className="settings-button" disabled={busy} onClick={() => void save()}>{busy ? "Saving…" : "Save"}</button></div>
    {message && <div className={`settings-notice${message.bad ? " settings-notice--bad" : ""}`} role={message.bad ? "alert" : "status"}>{message.text}</div>}
  </div>;
}

function CookieForm({ warning, refresh }: { warning: string; refresh: () => Promise<unknown> }) {
  const [sess, setSess] = useState("");
  const [jct, setJct] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null);
  const save = async () => {
    setBusy(true);
    setMessage(null);
    try {
      await api("/api/accounts/bilibili/cookie", { method: "POST", body: JSON.stringify({ sessdata: sess, bili_jct: jct }) });
      setSess("");
      setJct("");
      await refresh();
      setMessage({ text: "Bilibili account saved. The cookie is never shown again." });
    } catch (caught) {
      setMessage({ text: caught instanceof Error ? caught.message : "Could not save the cookie.", bad: true });
    } finally {
      setBusy(false);
    }
  };
  return <details className="app-form">
    <summary><span>Or post with your own Bilibili cookie</span></summary>
    <div className="app-form__body">
      <p className="settings-notice settings-notice--warn">{warning}</p>
      <ol className="app-steps">
        <li>Sign in to bilibili.com in your browser.</li>
        <li>Open the developer tools, then <b>Application</b> (or <b>Storage</b>), <b>Cookies</b>, bilibili.com.</li>
        <li>Copy the values of <b>SESSDATA</b> and <b>bili_jct</b> into the boxes below.</li>
      </ol>
      <div className="settings-form">
        <label className="settings-field">SESSDATA<input type="password" value={sess} onChange={(event) => setSess(event.target.value)} autoComplete="off" spellCheck={false} placeholder="Never shown again once saved" /></label>
        <label className="settings-field">bili_jct<input type="password" value={jct} onChange={(event) => setJct(event.target.value)} autoComplete="off" spellCheck={false} placeholder="32 letters and numbers" /></label>
      </div>
      <div className="settings-actions"><button type="button" className="button button--primary" disabled={busy || !sess.trim() || !jct.trim()} onClick={() => void save()}>{busy ? "Saving…" : "Save cookie"}</button></div>
      {message && <div className={`settings-notice${message.bad ? " settings-notice--bad" : ""}`} role={message.bad ? "alert" : "status"}>{message.text}</div>}
    </div>
  </details>;
}
