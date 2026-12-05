import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { uploadProjectVideo } from "@/features/video-setup/upload";
import { Pager } from "@/shared/components/Pager";
import { PlatformLogo } from "@/shared/components/PlatformLogo";
import { api } from "@/shared/api/client";
import type { PublishingAccountSummary } from "@/shared/api/types";
import { useAppState } from "@/state/AppStateProvider";
import { handle, useHandle } from "@/shared/channelName";
import "@/pages/schedule/SchedulePage.css";
import { ask, tell } from "@/shared/components/dialogs";

/** Photos picked at once (the server limit is per request, so this only keeps the page tidy). */
const MAX_PHOTOS = 10;
type PostType = "video" | "photo" | "text";
interface SchedulePost {
  id: string;
  status: string;
  due_at: number;
  posted_at?: number;
  platform: string;
  /** The account it goes to. */
  account?: string;
  account_name: string;
  title: string;
  url?: string;
  error?: string;
  waiting?: boolean;
  hold?: boolean;
  cover?: string;
  upload?: boolean;
  post_type?: string;
  rights_hold?: boolean;
  text?: string;
}
interface ScheduleVideo {
  id: string;
  title: string;
  clip_title: string;
  duration: number;
  created: number;
  cover?: string;
  warnings: string[];
  posts: number;
}
interface ScheduleData {
  upcoming: SchedulePost[];
  recent: SchedulePost[];
  formats: Record<string, string[]>;
  videos: ScheduleVideo[];
}
interface PostVideo {
  id: string;
  title: string;
  duration?: number;
  clips: Array<{
    id: string;
    file: string;
    title: string;
    captions?: Record<string, PlatformCaption>;
    adult?: unknown;
  }>;
}
interface PlatformCaption {
  title?: string;
  text: string;
}

const PLATFORMS: Record<string, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
  tiktok: "TikTok",
  facebook: "Facebook",
  bilibili: "Bilibili",
};
/** The order the platform groups are shown in "Post to"; any other platform comes after these. */
const PLATFORM_ORDER = ["youtube", "instagram", "tiktok", "facebook", "bilibili"];

function localInput(seconds: number) {
  const date = new Date(seconds * 1000 - new Date().getTimezoneOffset() * 60000);
  return date.toISOString().slice(0, 16);
}
function fromLocal(value: string) {
  return Math.round(new Date(value).getTime() / 1000);
}
/** "Today, 3:30 PM", "Tomorrow, 9:00 AM", or "Mon, 2 Dec, 8:00 PM". */
function when(seconds: number) {
  const date = new Date(seconds * 1000);
  const dayStart = (value: Date) =>
    new Date(value.getFullYear(), value.getMonth(), value.getDate()).getTime();
  const diff = Math.round((dayStart(date) - dayStart(new Date())) / 86400000);
  const day =
    diff === 0
      ? "Today"
      : diff === 1
        ? "Tomorrow"
        : diff === -1
          ? "Yesterday"
          : date.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
  return `${day}, ${date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", hour12: true })}`;
}
function duration(value: number) {
  const seconds = Math.max(0, Math.round(value || 0));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
function requestId() {
  return (
    globalThis.crypto?.randomUUID?.() ||
    `${Date.now()}-${Math.random().toString(36).slice(2)}`.padEnd(20, "0").slice(0, 24)
  );
}

function PlatformMark({ platform }: { platform: string }) {
  return (
    <span className="platform-mark" title={PLATFORMS[platform] || platform}>
      <PlatformLogo platform={platform} />
    </span>
  );
}

/** The day and time field with quick choices and a plain line saying when it will post. */
function TimePicker({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const at = (hour: number, days = 0) => {
    const date = new Date();
    date.setDate(date.getDate() + days);
    date.setHours(hour, 0, 0, 0);
    return date;
  };
  const quick: Array<[string, Date]> = [
    ["In 1 hour", new Date(Date.now() + 3600000)],
    ["Today 8 PM", at(20)],
    ["Tomorrow 9 AM", at(9, 1)],
    ["Tomorrow 8 PM", at(20, 1)],
  ];
  const seconds = value ? fromLocal(value) : 0;
  return (
    <div className="time-picker">
      <label>
        <span className="field-label">Day and time</span>
        <input
          type="datetime-local"
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      </label>
      <div className="quick-times">
        {quick
          .filter(([, date]) => date.getTime() > Date.now() + 60000)
          .map(([label, date]) => (
            <button
              type="button"
              key={label}
              onClick={() => onChange(localInput(date.getTime() / 1000))}
            >
              {label}
            </button>
          ))}
      </div>
      {seconds > 0 && <p className="time-summary">Posts {when(seconds)}</p>}
    </div>
  );
}

/** "Post to": the connected accounts, grouped by platform. A group's own box picks or clears all of its accounts. */
export function AccountPicker({
  accounts,
  supported,
  selected,
  change,
}: {
  accounts: PublishingAccountSummary[];
  supported?: string[];
  selected: string[];
  change: (ids: string[]) => void;
}) {
  const platformOf = (account: PublishingAccountSummary) => String(account.platform || "").toLowerCase();
  const choices = accounts.filter((account) => !supported || supported.includes(platformOf(account)));
  const toggle = (id: string, on: boolean) =>
    change(on ? [...selected, id] : selected.filter((item) => item !== id));
  const toggleGroup = (ids: string[], on: boolean) =>
    change(on ? [...new Set([...selected, ...ids])] : selected.filter((item) => !ids.includes(item)));
  if (!choices.length)
    return (
      <div className="schedule-connect">
        No matching publishing accounts are connected.{" "}
        <Link to="/app/settings/integrations">Connect an account</Link>
      </div>
    );
  const platforms = [...new Set(choices.map(platformOf))].sort((x, y) => {
    const rank = (p: string) => (PLATFORM_ORDER.includes(p) ? PLATFORM_ORDER.indexOf(p) : PLATFORM_ORDER.length);
    return rank(x) - rank(y) || x.localeCompare(y);
  });
  return (
    <div className="schedule-account-groups">
      {platforms.map((platform) => {
        const group = choices.filter((account) => platformOf(account) === platform);
        const ids = group.map((account) => account.id);
        const picked = ids.filter((id) => selected.includes(id)).length;
        const name = PLATFORMS[platform] || platform;
        return (
          <fieldset className="schedule-account-group" key={platform}>
            <legend>
              <label className="schedule-group-head">
                <input
                  type="checkbox"
                  aria-label={`All ${name} accounts`}
                  checked={picked === ids.length}
                  ref={(box) => {
                    if (box) box.indeterminate = picked > 0 && picked < ids.length;
                  }}
                  onChange={(event) => toggleGroup(ids, event.target.checked)}
                />
                <PlatformMark platform={platform} />
                <b>{name}</b>
                <small>
                  {picked}/{ids.length}
                </small>
              </label>
            </legend>
            <div className="schedule-accounts">
              {group.map((account) => (
                <label key={account.id}>
                  <input
                    type="checkbox"
                    checked={selected.includes(account.id)}
                    onChange={(event) => toggle(account.id, event.target.checked)}
                  />
                  <span>
                    <b>{handle(account)}</b>
                    {account.label && account.label !== account.name && <small>{account.label}</small>}
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
        );
      })}
    </div>
  );
}

function VideoComposer({
  video,
  warnings,
  accounts,
  clear,
  complete,
}: {
  video: PostVideo;
  warnings: string[];
  accounts: PublishingAccountSummary[];
  clear: () => void;
  complete: () => Promise<void>;
}) {
  const clip = video.clips[0];
  const [title, setTitle] = useState(video.title || clip.title || "");
  const [caption, setCaption] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [captions, setCaptions] = useState<Record<string, PlatformCaption>>({
    ...(clip.captions || {}),
  });
  const [timeMode, setTimeMode] = useState<"now" | "at">("at");
  const [at, setAt] = useState(localInput(Date.now() / 1000 + 3600));
  const [gap, setGap] = useState(0);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const platforms = [
    ...new Set(
      accounts
        .filter((account) => selected.includes(account.id))
        .map((account) => String(account.platform || "").toLowerCase()),
    ),
  ];

  const writeCaptions = async () => {
    if (!selected.length) {
      setError("Choose at least one account first.");
      return;
    }
    setBusy("captions");
    setError("");
    try {
      const result = await api<{ captions: Record<string, PlatformCaption> }>(
        `/api/schedule/${video.id}/captions`,
        {
          method: "POST",
          body: JSON.stringify({ caption, title, platforms }),
        },
      );
      setCaptions(result.captions);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The post text could not be written.");
    } finally {
      setBusy("");
    }
  };
  const schedule = async () => {
    if (!selected.length) {
      setError("Choose at least one account.");
      return;
    }
    const base = timeMode === "now" ? 0 : fromLocal(at);
    if (timeMode === "at" && (!base || base < Date.now() / 1000 - 60)) {
      setError("Pick a time in the future.");
      return;
    }
    setBusy("schedule");
    setError("");
    const items = selected.map((accountId, index) => {
      const account = accounts.find((item) => item.id === accountId);
      const platform = String(account?.platform || "").toLowerCase();
      return {
        account: accountId,
        at: base ? base + index * gap * 60 : 0,
        text: captions[platform]?.text || caption,
        title: captions[platform]?.title || title,
      };
    });
    try {
      const result = await api<{ scheduled: number }>(`/api/schedule/${video.id}`, {
        method: "POST",
        body: JSON.stringify({ title, items }),
      });
      setError("");
      await complete();
      clear();
      void tell({
        title: "Scheduled",
        message: `Scheduled on ${result.scheduled} account${result.scheduled === 1 ? "" : "s"}.`,
      });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The video could not be scheduled.");
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="schedule-video-composer">
      <div className="schedule-video-preview">
        <video controls playsInline preload="metadata" src={`/media/${video.id}/${clip.file}`} />
        <button className="schedule-link-button" onClick={clear}>
          Use another video
        </button>
      </div>
      <div className="schedule-compose-form">
        {warnings.map((warning) => (
          <div className="schedule-warning" key={warning}>
            {warning}
          </div>
        ))}
        {error && <div className="schedule-error">{error}</div>}
        <label>
          Title
          <input maxLength={100} value={title} onChange={(event) => setTitle(event.target.value)} />
        </label>
        <label>
          Your caption
          <textarea
            rows={3}
            maxLength={2000}
            value={caption}
            onChange={(event) => setCaption(event.target.value)}
            placeholder="What this video is about, in your own words"
          />
        </label>
        <h3>Post to</h3>
        <AccountPicker accounts={accounts} selected={selected} change={setSelected} />
        <button
          className="button schedule-button"
          disabled={busy === "captions"}
          onClick={() => void writeCaptions()}
        >
          {busy === "captions"
            ? "Writing…"
            : Object.keys(captions).length
              ? "Write again with AI"
              : "Write platform text with AI"}
        </button>
        {Object.entries(captions).map(([platform, item]) => (
          <section className="platform-caption" key={platform}>
            <header>
              <PlatformMark platform={platform} />
              <b>{PLATFORMS[platform] || platform}</b>
            </header>
            {platform === "youtube" && (
              <label>
                Title
                <input
                  maxLength={100}
                  value={item.title || ""}
                  onChange={(event) =>
                    setCaptions({ ...captions, [platform]: { ...item, title: event.target.value } })
                  }
                />
              </label>
            )}
            <label>
              {platform === "youtube" ? "Description" : "Caption"}
              <textarea
                rows={4}
                value={item.text || ""}
                onChange={(event) =>
                  setCaptions({ ...captions, [platform]: { ...item, text: event.target.value } })
                }
              />
            </label>
          </section>
        ))}
        {selected.length > 1 && (
          <label>
            <span className="field-label">Between accounts</span>
            <select value={gap} onChange={(event) => setGap(Number(event.target.value))}>
              <option value={0}>All at the same time</option>
              <option value={15}>15 minutes apart</option>
              <option value={30}>30 minutes apart</option>
              <option value={60}>1 hour apart</option>
              <option value={120}>2 hours apart</option>
              <option value={360}>6 hours apart</option>
            </select>
          </label>
        )}
        <h3>When</h3>
        <div className="schedule-choice">
          <button aria-pressed={timeMode === "now"} onClick={() => setTimeMode("now")}>
            Now<small>Publish right away</small>
          </button>
          <button aria-pressed={timeMode === "at"} onClick={() => setTimeMode("at")}>
            At a time<small>Choose day and hour</small>
          </button>
        </div>
        {timeMode === "at" && <TimePicker value={at} onChange={setAt} />}
        <button
          className="button button--primary"
          disabled={busy === "schedule"}
          onClick={() => void schedule()}
        >
          {busy === "schedule"
            ? "Scheduling…"
            : timeMode === "now"
              ? "Publish now"
              : "Schedule video"}
        </button>
      </div>
    </div>
  );
}

function ContentComposer({
  type,
  accounts,
  formats,
  complete,
}: {
  type: "photo" | "text";
  accounts: PublishingAccountSummary[];
  formats: Record<string, string[]>;
  complete: () => Promise<void>;
}) {
  const [text, setText] = useState("");
  const [link, setLink] = useState("");
  const [photos, setPhotos] = useState<File[]>([]);
  const [permission, setPermission] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [at, setAt] = useState(localInput(Date.now() / 1000 + 3600));
  const [now, setNow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const supported = formats[type] || [];
  const previews = useMemo(() => photos.map((file) => URL.createObjectURL(file)), [photos]);
  useEffect(() => () => previews.forEach((url) => URL.revokeObjectURL(url)), [previews]);
  const addPhotos = (list: FileList | null) => {
    const picked = [...(list || [])];
    if (picked.some((file) => file.size > 8 * 1024 * 1024))
      setError("Each photo must be under 8 MB.");
    else setError("");
    setPhotos((current) =>
      [...current, ...picked.filter((file) => file.size <= 8 * 1024 * 1024)].slice(0, MAX_PHOTOS),
    );
  };
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!selected.length) {
      setError("Choose at least one account.");
      return;
    }
    if (type === "photo" && (!photos.length || !permission)) {
      setError("Choose at least one photo and confirm you may publish it.");
      return;
    }
    if (type === "text" && !(text.trim() || link.trim())) {
      setError("Write some text or add a link.");
      return;
    }
    setBusy(true);
    setError("");
    // The server takes one photo per post: several photos become several posts, each with the same text,
    // accounts and time. They go one after another, and a failure says how many were already scheduled.
    const queue = type === "photo" ? photos : [null];
    let done = 0;
    try {
      for (const photo of queue) {
        const body = new FormData();
        Object.entries({
          kind: type,
          request_id: requestId(),
          text,
          link,
          at: now ? "0" : String(fromLocal(at)),
          permission: String(permission),
        }).forEach(([key, value]) => body.set(key, value));
        selected.forEach((id) => body.append("targets", id));
        if (photo) body.set("photo", photo);
        await api("/api/schedule/content", { method: "POST", body });
        done += 1;
        if (photo) setPhotos((current) => current.filter((file) => file !== photo));
      }
      setText("");
      setLink("");
      setPermission(false);
      setSelected([]);
      await complete();
      if (queue.length > 1)
        void tell({
          title: "Scheduled",
          message: `${queue.length} photos were scheduled as separate posts.`,
        });
    } catch (reason) {
      const why = reason instanceof Error ? reason.message : "The post could not be scheduled.";
      setError(done ? `${why} ${done} of ${queue.length} photos were scheduled before this.` : why);
      if (done) await complete();
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="content-composer" onSubmit={(event) => void submit(event)}>
      {error && <div className="schedule-error content-composer__wide">{error}</div>}
      <div className="content-composer__main">
        {type === "photo" && (
          <div className="photo-field">
            <span className="field-label">
              Photos <small>up to {MAX_PHOTOS}, each becomes its own post</small>
            </span>
            {previews.length > 0 && (
              <div className="photo-grid">
                {previews.map((url, index) => (
                  <figure key={url}>
                    <img src={url} alt={`Photo ${index + 1}`} />
                    <button
                      type="button"
                      aria-label={`Remove photo ${index + 1}`}
                      onClick={() => setPhotos((current) => current.filter((_, i) => i !== index))}
                    >
                      ×
                    </button>
                  </figure>
                ))}
              </div>
            )}
            {photos.length < MAX_PHOTOS && (
              <label className="photo-drop">
                <span className="photo-drop__empty">
                  <b>{photos.length ? "Add more photos" : "Choose photos"}</b>
                  <small>JPG, PNG or WebP. Select several at once.</small>
                </span>
                <input
                  type="file"
                  multiple
                  accept="image/jpeg,image/png,image/webp"
                  hidden
                  onChange={(event) => {
                    addPhotos(event.target.files);
                    event.target.value = "";
                  }}
                />
              </label>
            )}
          </div>
        )}
        <label>
          <span className="field-label">{type === "photo" ? "Caption" : "Post text"}</span>
          <textarea
            rows={type === "photo" ? 4 : 7}
            maxLength={type === "photo" ? 2200 : 5000}
            value={text}
            placeholder={type === "photo" ? "Write a caption" : "What do you want to say?"}
            onChange={(event) => setText(event.target.value)}
          />
        </label>
        {type === "text" && (
          <label>
            <span className="field-label">
              Link <small>optional</small>
            </span>
            <input
              type="url"
              value={link}
              onChange={(event) => setLink(event.target.value)}
              placeholder="https://"
            />
          </label>
        )}
        {type === "photo" && (
          <label className="schedule-check">
            <input
              type="checkbox"
              checked={permission}
              onChange={(event) => setPermission(event.target.checked)}
            />
            I have permission to publish {photos.length > 1 ? "these photos" : "this photo"}
          </label>
        )}
      </div>
      <div className="content-composer__side">
        <h3>Post to</h3>
        <AccountPicker
          accounts={accounts}
          supported={supported}
          selected={selected}
          change={setSelected}
        />
        <h3>When</h3>
        <div className="schedule-choice">
          <button type="button" aria-pressed={now} onClick={() => setNow(true)}>
            Now<small>Publish right away</small>
          </button>
          <button type="button" aria-pressed={!now} onClick={() => setNow(false)}>
            At a time<small>Choose day and hour</small>
          </button>
        </div>
        {!now && <TimePicker value={at} onChange={setAt} />}
        <button className="button button--primary" disabled={busy}>
          {busy
            ? "Saving…"
            : `${now ? "Publish now" : "Schedule post"}${photos.length > 1 ? ` (${photos.length} photos)` : ""}`}
        </button>
      </div>
    </form>
  );
}

const STATUS_LABEL: Record<string, string> = {
  scheduled: "Scheduled",
  posted: "Posted",
  failed: "Failed",
  held: "On hold",
  cancelled: "Cancelled",
  posting: "Posting",
};

function PostRow({
  post,
  past,
  refresh,
}: {
  post: SchedulePost;
  past?: boolean;
  refresh: () => Promise<void>;
}) {
  const [moving, setMoving] = useState(false);
  const channel = useHandle();
  const [at, setAt] = useState(localInput(post.due_at));
  const [busy, setBusy] = useState(false);
  const action = async (name: "cancel" | "retry") => {
    if (
      name === "cancel" &&
      !(await ask({
        title: "Cancel this scheduled post?",
        message: "It will not be posted.",
        confirmLabel: "Cancel post",
        danger: true,
      }))
    )
      return;
    setBusy(true);
    try {
      await api(`/api/posts/${post.id}/${name}`, { method: "POST" });
      await refresh();
    } finally {
      setBusy(false);
    }
  };
  const move = async () => {
    setBusy(true);
    try {
      await api(`/api/posts/${post.id}/time`, {
        method: "PUT",
        body: JSON.stringify({ at: fromLocal(at) }),
      });
      setMoving(false);
      await refresh();
    } finally {
      setBusy(false);
    }
  };
  return (
    <article className="surface schedule-post-row">
      {post.cover ? (
        <img src={post.cover} alt="" />
      ) : (
        <div className="schedule-post-placeholder">
          <PlatformMark platform={post.platform} />
        </div>
      )}
      <div className="schedule-post-copy">
        <h3>{post.title || "Post"}</h3>
        <p>
          <PlatformMark platform={post.platform} />
          <b>{channel(post.account_name, post.account)}</b>
          <i>·</i>
          {post.post_type === "photo"
            ? "Photo post"
            : post.post_type === "text"
              ? "Text post"
              : post.upload
                ? "Scheduled video"
                : "Clip"}
        </p>
        {post.text && (
          <span>
            {post.text.slice(0, 160)}
            {post.text.length > 160 ? "…" : ""}
          </span>
        )}
        {post.error && <span className="schedule-error-text">{post.error}</span>}
        {moving && (
          <div className="move-post">
            <input
              type="datetime-local"
              value={at}
              onChange={(event) => setAt(event.target.value)}
            />
            <button onClick={() => void move()} disabled={busy}>
              Save
            </button>
            <button onClick={() => setMoving(false)}>Close</button>
          </div>
        )}
      </div>
      <div className="schedule-post-actions">
        <div className="post-when">
          <span className={`post-status post-status--${post.status}`}>
            {STATUS_LABEL[post.status] || post.status}
          </span>
          {post.status !== "held" && (
            <small>
              {post.hold
                ? "When the video is done"
                : when(post.status === "posted" ? (post.posted_at ?? post.due_at) : post.due_at)}
            </small>
          )}
        </div>
        <div className="schedule-post-buttons">
          {post.status === "scheduled" && (
            <>
              <button onClick={() => setMoving(true)}>Change time</button>
              <button className="is-danger" disabled={busy} onClick={() => void action("cancel")}>
                Cancel
              </button>
            </>
          )}
          {["failed", "held"].includes(post.status) && (
            <button disabled={busy} onClick={() => void action("retry")}>
              Retry
            </button>
          )}
          {past && post.url?.startsWith("http") && (
            <a href={post.url} target="_blank" rel="noreferrer">
              Open post
            </a>
          )}
        </div>
      </div>
    </article>
  );
}

/** Posts shown per page. */
const QUEUE_PAGE = 10;
const PLATFORM_NAMES: Record<string, string> = {
  facebook: "Facebook",
  instagram: "Instagram",
  youtube: "YouTube",
  tiktok: "TikTok",
  bilibili: "Bilibili",
};

/** One channel a post can go to: its account, or for a post whose account is gone, the name it was posted under. */
interface QueueChannel {
  key: string;
  platform: string;
  name: string;
  detail: string;
}
const channelOf = (post: SchedulePost) => post.account || `name:${post.account_name}`;
/** The posts of an opened channel, by what state they are in. */
const STATES: Array<[string, string]> = [
  ["all", "All"],
  ["held", "On hold"],
  ["scheduled", "Scheduled"],
  ["posted", "Posted"],
];
const stateOf = (post: SchedulePost) => (post.status === "posting" ? "scheduled" : post.status);
/** The scheduled posts at the top, then every other post; in both, the latest time first (posted at, or when it is due). */
const order = (a: SchedulePost, b: SchedulePost) =>
  Number(stateOf(b) === "scheduled") - Number(stateOf(a) === "scheduled") ||
  (b.posted_at || b.due_at) - (a.posted_at || a.due_at);

/** The posts by channel: a card for every channel, grouped by platform; a card opens its posts. */
function Queue({
  data,
  error,
  refresh,
  accounts,
}: {
  accounts: PublishingAccountSummary[];
  data: ScheduleData | null;
  error: string;
  refresh: () => Promise<void>;
}) {
  const [page, setPage] = useState(1);
  /** The platforms ticked (none: all of them), and the channel opened (none: the cards). */
  const [platforms, setPlatforms] = useState<string[]>([]);
  const [opened, setOpened] = useState("");
  const [state, setState] = useState("all");
  const every = useMemo(() => {
    const seen = new Set<string>();
    return [...(data?.upcoming ?? []), ...(data?.recent ?? [])].filter((post) => {
      if (seen.has(post.id)) return false;
      seen.add(post.id);
      return true;
    });
  }, [data]);
  const channels = useMemo(() => {
    const out = new Map<string, QueueChannel>();
    for (const account of accounts)
      out.set(account.id, {
        key: account.id,
        platform: String(account.platform || ""),
        name: handle(account),
        detail: String(account.detail || ""),
      });
    for (const post of every)
      if (!out.has(channelOf(post)))
        out.set(channelOf(post), {
          key: channelOf(post),
          platform: post.platform,
          name: post.account_name,
          detail: "",
        });
    return [...out.values()];
  }, [accounts, every]);
  const platformList = [...new Set(channels.map((channel) => channel.platform))].filter(Boolean);
  const channel = channels.find((item) => item.key === opened);
  const postsOf = (key: string) => every.filter((post) => channelOf(post) === key);
  const onPlatform = (platform: string) =>
    every.filter((post) => post.platform === platform).length;
  const shownPlatforms = platforms.length ? platforms : platformList;
  const ofChannel = channel ? [...postsOf(channel.key)].sort(order) : [];
  const inState = (key: string) =>
    key === "all" ? ofChannel : ofChannel.filter((post) => stateOf(post) === key);
  const list = inState(state);
  const pages = Math.max(1, Math.ceil(list.length / QUEUE_PAGE));
  const current = Math.min(page, pages);
  const go = (key: string) => {
    setOpened(key);
    setState("all");
    setPage(1);
  };
  return (
    <section className="schedule-section">
      <header>
        <div>
          <p className="eyebrow">Queue</p>
          <h2>Your posts</h2>
        </div>
        <span>{data?.upcoming.length || 0} waiting</span>
      </header>
      <div className="queue-tabs" role="tablist" aria-label="Posts">
        <button
          type="button"
          role="tab"
          aria-selected={!platforms.length}
          className="queue-tab queue-tab--all"
          onClick={() => {
            setPlatforms([]);
            go("");
          }}
        >
          All
          <b>{every.length}</b>
        </button>
        {platformList.map((platform) => (
          <label
            key={platform}
            className={`queue-tab queue-tab--platform${platforms.includes(platform) ? " is-on" : ""}`}
          >
            <input
              type="checkbox"
              checked={platforms.includes(platform)}
              onChange={(event) => {
                const on = event.target.checked;
                setPlatforms((old) =>
                  on ? [...old, platform] : old.filter((item) => item !== platform),
                );
                go("");
              }}
            />
            <PlatformLogo platform={platform} />
            {PLATFORM_NAMES[platform] || platform}
            <b>{onPlatform(platform)}</b>
          </label>
        ))}
      </div>
      {!opened && (
        <div className="queue-groups">
          {shownPlatforms.map((platform) => (
            <div className="queue-group" key={platform}>
              <h3>
                <PlatformLogo platform={platform} />
                {PLATFORM_NAMES[platform] || platform}
              </h3>
              <div className="queue-cards">
                {channels
                  .filter((item) => item.platform === platform)
                  .map((item) => {
                    const count = postsOf(item.key).length;
                    return (
                      <button
                        type="button"
                        className="queue-card"
                        key={item.key}
                        onClick={() => go(item.key)}
                      >
                        <PlatformLogo platform={item.platform} />
                        <span>
                          <b>{item.name}</b>
                          {item.detail && <small>{item.detail}</small>}
                          <em>
                            {count ? `${count} post${count === 1 ? "" : "s"}` : "No posts yet"}
                          </em>
                        </span>
                      </button>
                    );
                  })}
              </div>
            </div>
          ))}
          {!data && !error && <div className="schedule-empty">Loading schedule…</div>}
          {data && !shownPlatforms.length && (
            <div className="schedule-empty">
              <b>No channels yet</b>
              <span>Connect an account on the Integrations page to post to it.</span>
            </div>
          )}
        </div>
      )}
      {opened && (
        <>
          <div className="queue-opened">
            <button type="button" className="button button--small" onClick={() => go("")}>
              ← All channels
            </button>
            {channel && <PlatformLogo platform={channel.platform} />}
            <span>
              <b>{channel?.name}</b>
              {channel?.detail && <small>{channel.detail}</small>}
            </span>
          </div>
          <div className="queue-tabs queue-tabs--states" role="tablist" aria-label="Posts by state">
            {STATES.map(([key, name]) => (
              <button
                type="button"
                role="tab"
                key={key}
                aria-selected={state === key}
                className={`queue-tab queue-tab--${key}`}
                onClick={() => {
                  setState(key);
                  setPage(1);
                }}
              >
                {name}
                <b>{inState(key).length}</b>
              </button>
            ))}
          </div>
          <div className="schedule-post-list">
            {list.slice((current - 1) * QUEUE_PAGE, current * QUEUE_PAGE).map((post) => (
              <PostRow
                post={post}
                past={post.status === "posted" || post.status === "cancelled"}
                refresh={refresh}
                key={post.id}
              />
            ))}
            {data && !list.length && (
              <div className="schedule-empty">
                <b>
                  {state === "all"
                    ? "No posts on this channel yet"
                    : `Nothing ${(STATES.find(([key]) => key === state)?.[1] || "").toLowerCase()} here`}
                </b>
                <span>Create a post above or schedule a finished clip from the Library.</span>
              </div>
            )}
          </div>
          <Pager
            page={current}
            pages={pages}
            total={list.length}
            size={QUEUE_PAGE}
            label="Posts"
            onPage={setPage}
          />
        </>
      )}
    </section>
  );
}

export function SchedulePage() {
  const { snapshot } = useAppState();
  const accounts = snapshot.publishingAccounts;
  const picker = useRef<HTMLInputElement>(null);
  const [data, setData] = useState<ScheduleData | null>(null);
  const [type, setType] = useState<PostType>("video");
  const [video, setVideo] = useState<PostVideo | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [upload, setUpload] = useState<{ name: string; progress: number } | null>(null);
  const [error, setError] = useState("");
  const refresh = async () => {
    try {
      setData(await api<ScheduleData>("/api/schedule"));
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The schedule could not be loaded.");
    }
  };
  useEffect(() => {
    void refresh();
  }, []);
  const openVideo = async (id: string) => {
    try {
      const result = await api<{ post_video: PostVideo; warnings: string[] }>(
        `/api/schedule/${id}`,
      );
      setVideo(result.post_video);
      setWarnings(result.warnings || []);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The video could not be opened.");
    }
  };
  const addVideo = async (file?: File) => {
    if (!file) return;
    setUpload({ name: file.name, progress: 0 });
    setError("");
    try {
      const result = await uploadProjectVideo<{ post_video: PostVideo; warnings: string[] }>(
        file,
        "schedule",
        (progress) => setUpload({ name: file.name, progress }),
      );
      setVideo(result.post_video);
      setWarnings(result.warnings || []);
      setUpload(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The upload failed.");
      setUpload(null);
    }
  };

  return (
    <div className="schedule-page">
      <section className="surface schedule-composer">
        <header>
          <div>
            <p className="eyebrow">Publishing</p>
            <h2>New scheduled post</h2>
            <p>
              Publish a video, photo, text or link to every connected account at the time you
              choose.
            </p>
          </div>
        </header>
        <div className="schedule-type-choice">
          {(["video", "photo", "text"] as PostType[]).map((item) => (
            <button aria-pressed={type === item} onClick={() => setType(item)} key={item}>
              {item === "text" ? "Text or link" : item[0].toUpperCase() + item.slice(1)}
            </button>
          ))}
        </div>
        {error && <div className="schedule-error">{error}</div>}
        {type === "video" ? (
          video ? (
            <VideoComposer
              video={video}
              warnings={warnings}
              accounts={accounts}
              clear={() => setVideo(null)}
              complete={refresh}
            />
          ) : (
            <>
              <div className="schedule-drop">
                <button className="button button--primary" onClick={() => picker.current?.click()}>
                  Choose a video
                </button>
                <span>Upload one finished video at a time.</span>
                <input
                  ref={picker}
                  type="file"
                  accept="video/*,.mp4,.mov,.webm,.mkv,.m4v"
                  hidden
                  onChange={(event) => void addVideo(event.target.files?.[0])}
                />
              </div>
              {upload && (
                <div className="schedule-upload">
                  <span>
                    <b>{upload.name}</b>
                    <small>{upload.progress < 100 ? "Uploading" : "Preparing video"}</small>
                  </span>
                  <strong>{upload.progress}%</strong>
                  <i>
                    <b style={{ width: `${upload.progress}%` }} />
                  </i>
                </div>
              )}
              {data?.videos.length ? (
                <details className="recent-uploads">
                  <summary>Open a recent upload</summary>
                  <div>
                    {data.videos.slice(0, 20).map((item) => (
                      <button onClick={() => void openVideo(item.id)} key={item.id}>
                        {item.cover ? <img src={item.cover} alt="" /> : <span>Video</span>}
                        <b>{item.clip_title || item.title}</b>
                        <small>
                          {duration(item.duration)} · {item.posts} posts
                        </small>
                      </button>
                    ))}
                  </div>
                </details>
              ) : null}
            </>
          )
        ) : (
          <ContentComposer
            type={type}
            accounts={accounts}
            formats={data?.formats || {}}
            complete={refresh}
          />
        )}
      </section>
      <Queue data={data} error={error} refresh={refresh} accounts={accounts} />
    </div>
  );
}
