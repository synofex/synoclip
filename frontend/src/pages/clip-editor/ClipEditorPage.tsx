import { clampClipTime } from "@/pages/clip-editor/trim";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { DialogShell } from "@/shared/components/DialogShell";
import { PlatformLogo } from "@/shared/components/PlatformLogo";
import { ClipTrimTrack } from "@/pages/clip-editor/ClipTrimTrack";
import { Thumb, useClipVotes } from "@/features/votes/useClipVotes";
import {
  CaptionLooks,
  type LooksResponse as CaptionCatalog,
  loadFonts,
} from "@/features/video-editor/CaptionLooks";

import { Icon } from "@/layout/Icon";
import { api } from "@/shared/api/client";
import { handle } from "@/shared/channelName";
import type { ClipSummary, JobSummary } from "@/shared/api/types";
import { useAppState } from "@/state/AppStateProvider";
import "@/pages/clip-editor/ClipEditorPage.css";
import { ask } from "@/shared/components/dialogs";

interface EditorWord {
  w: string;
  s: number;
  e: number;
}
interface EditorInfo {
  video: string | null;
  offset: number;
  min: number;
  max: number;
  words: EditorWord[];
  edits: Record<string, string>;
  bleep: boolean;
  keywords: string[];
  cap_y?: number | null;
  cap_size?: number;
  hook_y?: number | null;
  frames: Record<string, { as: string; fg_h: number; hook_y: number; cap_y: number }>;
}
interface CaptionLook {
  id: string;
  name: string;
  mine: boolean;
  text: string;
  spoken: string;
  keyword: string;
  outline: number;
  outline_color: string;
  upper: boolean;
  per: number;
  group?: string;
  blurb?: string;
}
interface LooksResponse {
  ready: CaptionLook[];
  mine: CaptionLook[];
  default: string;
}
interface TagsResponse {
  hashtags: string[];
  platforms: Record<string, string[]>;
  copy: Record<string, string>;
  max: number;
}
interface EditorDraft {
  start: number;
  end: number;
  hook: string;
  style: string;
  layout: string;
  title: string;
  description: string;
  cap_y: number | null;
  cap_size: number;
  hook_y: number | null;
  edits: Record<string, string>;
  bleep: boolean;
}
type EditorTab = "about" | "look" | "text" | "timing" | "publish";

function seconds(value: number) {
  const total = Math.max(0, Math.round(value));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function media(jobId: string, file?: string, version = 0) {
  return file ? `/media/${encodeURIComponent(jobId)}/${encodeURIComponent(file)}?v=${version}` : "";
}

function wordKey(word: EditorWord, edits: Record<string, string>) {
  return (
    Object.keys(edits).find((key) => Math.abs(Number(key) - word.s) <= 0.06) || word.s.toFixed(2)
  );
}

/** What a score is made of, with the letter the current app gives each part. */
const SCORE_PARTS: Array<[string, string]> = [
  ["hook_strength", "Hook"],
  ["emotion", "Feeling"],
  ["payoff", "Value"],
  ["shareability", "Trend"],
  ["standalone", "Clarity"],
];
const CATEGORIES: Record<string, string> = {
  funny: "Funny moment",
  fail: "Fail",
  clutch: "Clutch play",
  rage: "Rage",
  shock: "Shock",
  take: "Strong opinion",
  story: "Story",
  insight: "Insight",
  tip: "Tip",
};
function grade(value: number): [string, "g" | "m" | "b"] {
  return value >= 9
    ? ["A+", "g"]
    : value >= 8
      ? ["A", "g"]
      : value >= 7
        ? ["B+", "g"]
        : value >= 6
          ? ["B", "m"]
          : value >= 5
            ? ["C", "m"]
            : ["D", "b"];
}

function AboutTab({
  job,
  clip,
  words,
  onTab,
  onVideoEditor,
  downloadHref,
  vote,
  onRate,
}: {
  job: JobSummary;
  clip: ClipSummary;
  words: EditorWord[];
  onTab: (tab: EditorTab) => void;
  onVideoEditor: (dub: boolean) => void;
  downloadHref: string;
  vote: number;
  onRate: (value: 1 | -1) => void;
}) {
  const ranks = [...(job.clips || [])]
    .filter((item) => item.kind !== "reel" && item.score)
    .sort((a, b) => (b.score || 0) - (a.score || 0));
  const rank = clip.score ? ranks.findIndex((item) => item.id === clip.id) + 1 : 0;
  const transcript =
    clip.kind === "reel"
      ? ""
      : words
          .filter((word) => word.s >= (clip.start || 0) - 0.05 && word.s < (clip.end || 0))
          .map((word) => word.w)
          .join(" ");
  const virality = clip.virality ?? {};
  const parts = SCORE_PARTS.filter(([key]) => typeof virality[key] === "number");
  const done = clip.status === "done" && Boolean(clip.file);
  return (
    <div className="editor-sections">
      <section>
        <div className="ab-top">
          <div className="ab-score">
            <b>{clip.score || "–"}</b>
            <span>/100</span>
          </div>
          <div className="ab-tx">
            <b>
              {clip.score ? "Viral score" : "Clipped by hand"}
              {rank ? ` · #${rank} of ${ranks.length} in this video` : ""}
            </b>
            <span>
              {clip.category && CATEGORIES[clip.category] ? `${CATEGORIES[clip.category]} · ` : ""}
              {clip.kind === "reel"
                ? "Highlight reel"
                : `${seconds(clip.start || 0)} to ${seconds(clip.end || 0)} in the video`}
            </span>
          </div>
          {done && clip.kind !== "reel" && (
            <span className="ab-votes" role="group" aria-label="Rate this clip">
              <button
                type="button"
                className={vote === 1 ? "is-on is-up" : ""}
                aria-pressed={vote === 1}
                aria-label="Good clip"
                title="Good clip"
                onClick={() => onRate(1)}
              >
                <Thumb />
              </button>
              <button
                type="button"
                className={vote === -1 ? "is-on is-down" : ""}
                aria-pressed={vote === -1}
                aria-label="Not a good clip"
                title={vote === -1 ? "Marked as not good" : "Not a good clip"}
                onClick={() => onRate(-1)}
              >
                <Thumb down />
              </button>
            </span>
          )}
        </div>
        {parts.length > 0 && (
          <div className="ab-grades" role="group" aria-label="What the score is made of">
            {parts.map(([key, label]) => {
              const value = virality[key];
              const [letter, tone] = grade(value);
              return (
                <div className={`ab-grade ab-grade--${tone}`} key={key}>
                  <b>{letter}</b>
                  <span>{label}</span>
                  <i>
                    <em style={{ width: `${Math.max(6, Math.min(100, value * 10))}%` }} />
                  </i>
                </div>
              );
            })}
          </div>
        )}
        {clip.description && <p className="editor-reason">{clip.description}</p>}
      </section>
      {transcript && (
        <section>
          <h3>What is said</h3>
          <p className="editor-transcript">{transcript}</p>
          <small>
            To fix a word in the captions, open the{" "}
            <button type="button" className="library-text-button" onClick={() => onTab("text")}>
              Text
            </button>{" "}
            tab.
          </small>
        </section>
      )}
      {done && (
        <section>
          <h3>Do something with it</h3>
          <div className="ab-acts">
            <button
              type="button"
              className="button button--primary ab-acts__wide"
              onClick={() => onTab("publish")}
            >
              Publish
            </button>
            <a className="button" href={downloadHref}>
              Download HD
            </a>
            <button type="button" className="button" onClick={() => onTab("look")}>
              Change the look
            </button>
            <button type="button" className="button" onClick={() => onVideoEditor(false)}>
              Video editor
            </button>
            <button type="button" className="button" onClick={() => onVideoEditor(true)}>
              Dub
            </button>
          </div>
        </section>
      )}
    </div>
  );
}

function LookTab({
  draft,
  catalog,
  statusStyles,
  statusLayouts,
  change,
}: {
  draft: EditorDraft;
  catalog: LooksResponse | null;
  statusStyles: Record<string, string>;
  statusLayouts: unknown[] | Record<string, unknown>;
  change: <K extends keyof EditorDraft>(key: K, value: EditorDraft[K]) => void;
}) {
  const layouts = Array.isArray(statusLayouts) ? [] : Object.entries(statusLayouts);
  return (
    <div className="editor-sections">
      <section>
        <h3>Caption look</h3>
        {catalog && (
          <CaptionLooks
            data={catalog as unknown as CaptionCatalog}
            value={draft.style}
            onChange={(id) => change("style", id)}
          />
        )}
        {!catalog && (
          <label className="editor-field">
            Caption style
            <select value={draft.style} onChange={(event) => change("style", event.target.value)}>
              {Object.entries(statusStyles).map(([id, name]) => (
                <option value={id} key={id}>
                  {name}
                </option>
              ))}
            </select>
          </label>
        )}
      </section>
      <section>
        <h3>Framing</h3>
        <div className="frame-grid">
          {layouts.map(([id, name]) => (
            <button
              type="button"
              aria-pressed={draft.layout === id}
              onClick={() => change("layout", id)}
              key={id}
            >
              <span className={`frame-icon frame-icon--${id}`}>
                <i />
                <i />
              </span>
              <strong>{String(name)}</strong>
            </button>
          ))}
        </div>
      </section>
      <section>
        <h3>Caption size and position</h3>
        <label className="editor-field">
          Size <span>{draft.cap_size}%</span>
          <input
            type="range"
            min="60"
            max="150"
            value={draft.cap_size}
            onChange={(event) => change("cap_size", Number(event.target.value))}
          />
        </label>
        <label className="editor-field">
          Captions vertical position
          <input
            type="range"
            min="110"
            max="1810"
            value={draft.cap_y ?? 1300}
            onChange={(event) => change("cap_y", Number(event.target.value))}
          />
        </label>
        {draft.hook.trim() && (
          <label className="editor-field">
            Heading vertical position
            <input
              type="range"
              min="110"
              max="1810"
              value={draft.hook_y ?? 190}
              onChange={(event) => change("hook_y", Number(event.target.value))}
            />
          </label>
        )}
        <button
          className="button button--small"
          type="button"
          onClick={() => {
            change("cap_y", null);
            change("hook_y", null);
          }}
        >
          Reset positions
        </button>
      </section>
    </div>
  );
}

function TextTab({
  draft,
  info,
  tags,
  change,
  saveTags,
}: {
  draft: EditorDraft;
  info: EditorInfo;
  tags: TagsResponse | null;
  change: <K extends keyof EditorDraft>(key: K, value: EditorDraft[K]) => void;
  saveTags: (tags: string[]) => Promise<void>;
}) {
  const [tag, setTag] = useState("");
  const words = info.words.filter((word) => word.s >= draft.start - 0.05 && word.s < draft.end);
  const editWord = (word: EditorWord, text: string) => {
    const key = wordKey(word, draft.edits);
    const next = { ...draft.edits };
    if (text === word.w) delete next[key];
    else next[key] = text.slice(0, 40);
    change("edits", next);
  };
  return (
    <div className="editor-sections">
      <section>
        <h3>Heading</h3>
        <label className="editor-field">
          Heading
          <input
            value={draft.hook}
            maxLength={100}
            onChange={(event) => change("hook", event.target.value)}
            placeholder="Optional heading on the video"
          />
        </label>
      </section>
      <section>
        <h3>Captions</h3>
        <p className="editor-help">
          Edit a word, or empty it to remove it from the captions. Timing stays unchanged.
        </p>
        <div className="caption-words">
          {words.map((word) => {
            const key = wordKey(word, draft.edits);
            return (
              <input
                aria-label={`Caption word ${word.w}`}
                value={key in draft.edits ? draft.edits[key] : word.w}
                onChange={(event) => editWord(word, event.target.value)}
                key={`${word.s}:${word.w}`}
              />
            );
          })}
        </div>
        <label className="editor-check">
          <input
            type="checkbox"
            checked={draft.bleep}
            onChange={(event) => change("bleep", event.target.checked)}
          />
          Beep bad words
        </label>
      </section>
      <section>
        <h3>Post text</h3>
        <label className="editor-field">
          Title
          <input
            value={draft.title}
            maxLength={100}
            onChange={(event) => change("title", event.target.value)}
          />
        </label>
        <label className="editor-field">
          Description
          <textarea
            rows={4}
            maxLength={2000}
            value={draft.description}
            onChange={(event) => change("description", event.target.value)}
          />
        </label>
      </section>
      <section>
        <h3>Hashtags</h3>
        {tags ? (
          <>
            <div className="editor-tags">
              {tags.hashtags.map((value, index) => (
                <span key={`${value}:${index}`}>
                  #{value}
                  <button
                    type="button"
                    onClick={() => void saveTags(tags.hashtags.filter((_, item) => item !== index))}
                    aria-label={`Remove #${value}`}
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
            {tags.hashtags.length < tags.max && (
              <form
                className="tag-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (tag.trim())
                    void saveTags([...tags.hashtags, tag.trim()]).then(() => setTag(""));
                }}
              >
                <input
                  value={tag}
                  onChange={(event) => setTag(event.target.value)}
                  placeholder="Add a tag"
                />
                <button className="button button--small" type="submit">
                  Add
                </button>
              </form>
            )}
          </>
        ) : (
          <p className="editor-help">Loading hashtags…</p>
        )}
      </section>
    </div>
  );
}

function TimingTab({
  draft,
  info,
  change,
  seek,
}: {
  draft: EditorDraft;
  info: EditorInfo;
  change: <K extends keyof EditorDraft>(key: K, value: EditorDraft[K]) => void;
  seek: (value: number) => void;
}) {
  const setTime = (key: "start" | "end", value: number) => {
    const safe = clampClipTime(key, value, draft.start, draft.end, info.min, info.max);
    change(key, safe);
    seek(key === "start" ? safe : safe - 0.5);
  };
  return (
    <div className="editor-sections">
      <section>
        <h3>Where the clip starts and ends</h3>
        {(["start", "end"] as const).map((key) => (
          <div className="timing-row" key={key}>
            <strong>{key === "start" ? "Start" : "End"}</strong>
            <button type="button" onClick={() => setTime(key, draft[key] - 0.5)}>
              −0.5s
            </button>
            <input
              type="number"
              min={info.min}
              max={info.max}
              step="0.1"
              value={draft[key]}
              onChange={(event) => setTime(key, Number(event.target.value))}
            />
            <button type="button" onClick={() => setTime(key, draft[key] + 0.5)}>
              +0.5s
            </button>
          </div>
        ))}
        <div className="trim-visual">
          <input
            aria-label="Clip start"
            type="range"
            min={info.min}
            max={info.max}
            step="0.1"
            value={draft.start}
            onChange={(event) => setTime("start", Number(event.target.value))}
          />
          <input
            aria-label="Clip end"
            type="range"
            min={info.min}
            max={info.max}
            step="0.1"
            value={draft.end}
            onChange={(event) => setTime("end", Number(event.target.value))}
          />
          <i
            style={{
              left: `${((draft.start - info.min) / (info.max - info.min)) * 100}%`,
              right: `${100 - ((draft.end - info.min) / (info.max - info.min)) * 100}%`,
            }}
          />
        </div>
        <p className="editor-help">
          Clip length <b>{(draft.end - draft.start).toFixed(1)} seconds</b>. At least 3 seconds, up
          to 3 minutes.
        </p>
      </section>
    </div>
  );
}

/** The original's rule: only a flagged or high-scoring review blocks publishing (a clean review still carries a note). */
const adultOn = (clip: ClipSummary) => Boolean(clip.adult?.flag) || Number(clip.adult?.score) >= 50;

const PLATFORM_NAME: Record<string, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
  tiktok: "TikTok",
  facebook: "Facebook",
  bilibili: "Bilibili",
};

interface PublishState {
  /** Accounts ticked; null until the person ticks one (then the streamer's own accounts are used). */
  accounts: string[] | null;
  when: string;
  busy: boolean;
  message: string;
}

function PublishTab({
  clip,
  dirty,
  state,
  accounts,
  onChange,
}: {
  clip: ClipSummary;
  dirty: boolean;
  state: PublishState;
  accounts: string[];
  onChange: (patch: Partial<PublishState>) => void;
}) {
  const { snapshot } = useAppState();
  // one card per platform, as the original does
  const byPlatform = new Map<string, typeof snapshot.publishingAccounts>();
  for (const account of snapshot.publishingAccounts) {
    const key = account.platform ?? "other";
    byPlatform.set(key, [...(byPlatform.get(key) ?? []), account]);
  }
  const groups = [...byPlatform];
  return (
    <div className="editor-sections">
      <section>
        <h3>Publish</h3>
        {dirty && <p className="editor-warning">Save your changes before publishing.</p>}
        {adultOn(clip) && (
          <p className="editor-warning">
            Publishing blocked: {clip.adult?.why || "The visual review flagged this clip as 18+."}
          </p>
        )}
        {snapshot.publishingAccounts.length ? (
          <>
            {groups.map(([platform, list]) => {
              const ticked = list.filter((account) => accounts.includes(account.id)).length;
              const all = ticked === list.length;
              return (
                <div className="publish-group" key={platform}>
                  <header>
                    <PlatformLogo platform={platform} />
                    <strong>{PLATFORM_NAME[platform] || platform}</strong>
                    <span>
                      {ticked} of {list.length} ticked
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        const ids = new Set(list.map((account) => account.id));
                        onChange({
                          accounts: all
                            ? accounts.filter((id) => !ids.has(id))
                            : [...new Set([...accounts, ...ids])],
                        });
                      }}
                    >
                      {all ? "None" : "All"}
                    </button>
                  </header>
                  <div className="publish-accounts">
                    {list.map((account) => (
                      <label
                        key={account.id}
                        className={accounts.includes(account.id) ? "is-on" : ""}
                        title={handle(account)}
                      >
                        <input
                          type="checkbox"
                          checked={accounts.includes(account.id)}
                          onChange={(event) =>
                            onChange({
                              accounts: event.target.checked
                                ? [...accounts, account.id]
                                : accounts.filter((id) => id !== account.id),
                            })
                          }
                        />
                        <span>{handle(account)}</span>
                      </label>
                    ))}
                  </div>
                </div>
              );
            })}
            <label className="editor-field">
              Schedule time
              <input
                type="datetime-local"
                value={state.when}
                onChange={(event) => onChange({ when: event.target.value })}
              />
            </label>
            <p className="editor-help">
              {state.when
                ? "Press Publish below to post it at this time."
                : "Leave the time empty and Publish below posts it right away."}
            </p>
          </>
        ) : (
          <p className="editor-help">Connect a publishing account in Integrations first.</p>
        )}
        {state.message && (
          <p className="editor-message" role="status">
            {state.message}
          </p>
        )}
      </section>
    </div>
  );
}

export function ClipEditorPage() {
  const { jobId = "", clipId = "" } = useParams();
  const { snapshot, refreshSync } = useAppState();
  const navigate = useNavigate();
  const videoRef = useRef<HTMLVideoElement>(null);
  const [job, setJob] = useState<JobSummary | null>(
    () => snapshot.jobs.find((item) => item.id === jobId) || null,
  );
  const clip = job?.clips?.find((item) => item.id === clipId) || null;
  const [info, setInfo] = useState<EditorInfo | null>(null);
  const [looks, setLooks] = useState<LooksResponse | null>(null);
  const [tags, setTags] = useState<TagsResponse | null>(null);
  const [draft, setDraft] = useState<EditorDraft | null>(null);
  const [tab, setTab] = useState<EditorTab>("about");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [playhead, setPlayhead] = useState(0);
  const [finishedView, setFinishedView] = useState(false);
  const [playing, setPlaying] = useState(true);
  const [notice, setNotice] = useState("");
  const [pub, setPub] = useState<PublishState>({
    accounts: null,
    when: "",
    busy: false,
    message: "",
  });
  // "Remember these settings": the caption look, framing and bad-word beeping become what the next clips start with
  const [remember, setRemember] = useState(false);
  const keepSettings = async (value: EditorDraft) => {
    try {
      await api("/api/recipe", {
        method: "PUT",
        body: JSON.stringify({
          options: { style: value.style, layout: value.layout, bleep: Boolean(value.bleep) },
        }),
      });
      setNotice("These settings will be used for the next clips you make.");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Your settings could not be remembered.");
    }
  };
  const { votes, rate, dialog: voteDialog } = useClipVotes({ onNotice: setNotice });
  useEffect(() => {
    let live = true;
    const current = snapshot.jobs.find((item) => item.id === jobId);
    const jobRequest = current
      ? Promise.resolve(current)
      : api<JobSummary>(`/api/jobs/${encodeURIComponent(jobId)}`);
    Promise.all([
      jobRequest,
      api<EditorInfo>(
        `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}/editor`,
      ),
      api<LooksResponse>("/api/looks"),
      api<TagsResponse>(
        `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}/hashtags`,
      ),
    ])
      .then(([jobValue, editor, catalog, tagValue]) => {
        if (!live) return;
        const clipValue = jobValue.clips?.find((item) => item.id === clipId);
        if (!clipValue) throw new Error("This clip was not found.");
        setJob(jobValue);
        setInfo(editor);
        setLooks(catalog);
        loadFonts((catalog as { fonts?: Array<{ name: string; file: string }> }).fonts);
        setTags(tagValue);
        setDraft({
          start: clipValue.start || 0,
          end: clipValue.end || clipValue.length || 0,
          hook: clipValue.hook || "",
          style: clipValue.style || catalog.default,
          layout: clipValue.layout || "blur",
          title: clipValue.title || "",
          description: clipValue.description || "",
          cap_y: editor.cap_y ?? null,
          cap_size: editor.cap_size ?? 100,
          hook_y: editor.hook_y ?? null,
          edits: { ...editor.edits },
          bleep: editor.bleep !== false,
        });
        setPlayhead(clipValue.start || 0);
      })
      .catch(
        (caught) =>
          live && setError(caught instanceof Error ? caught.message : "Could not open this clip."),
      );
    return () => {
      live = false;
    };
  }, [clipId, jobId]);
  useEffect(() => {
    const updated = snapshot.jobs.find((item) => item.id === jobId);
    if (updated) setJob(updated);
  }, [jobId, snapshot.jobs]);
  const change = <K extends keyof EditorDraft>(key: K, value: EditorDraft[K]) => {
    setDraft((current) => (current ? { ...current, [key]: value } : current));
    setDirty(true);
  };
  const seek = (time: number) => {
    if (videoRef.current && info) videoRef.current.currentTime = Math.max(0, time - info.offset);
    setPlayhead(time);
  };
  const trim = (key: "start" | "end", time: number) => {
    if (!draft || !info) return;
    const safe = clampClipTime(key, time, draft.start, draft.end, info.min, info.max);
    change(key, safe);
    seek(key === "start" ? safe : Math.max(info.min, safe - 0.5));
  };
  const togglePlay = () => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) void video.play();
    else video.pause();
  };
  const openInVideoEditor = async (dub: boolean) => {
    try {
      const result = await api<{ project: { id: string } }>("/api/editor/from-clip", {
        method: "POST",
        body: JSON.stringify({ job: jobId, clip: clipId }),
      });
      navigate(`/app/${dub ? "dubbing" : "editor"}/${result.project.id}`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not open the clip as a project.");
    }
  };
  const activeWords = useMemo(() => {
    if (!draft || !info) return [];
    const within = info.words.filter((word) => word.s >= draft.start && word.s < draft.end);
    const current = within.findIndex((word) => playhead >= word.s && playhead < word.e + 0.25);
    const start = Math.max(0, current < 0 ? 0 : current - 1);
    return within.slice(start, start + 4).map((word) => ({
      ...word,
      text: draft.edits[wordKey(word, draft.edits)] ?? word.w,
      active: playhead >= word.s && playhead < word.e + 0.1,
    }));
  }, [draft, info, playhead]);
  const save = async () => {
    if (!draft || !clip) return;
    setSaving(true);
    setError("");
    try {
      const updated = await api<JobSummary>(
        `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}/render`,
        {
          method: "POST",
          body: JSON.stringify({
            start: draft.start,
            end: draft.end,
            hook: draft.hook,
            style: draft.style,
            layout: draft.layout,
            title: draft.title,
            description: draft.description,
            cap_y: draft.cap_y,
            cap_size: draft.cap_size,
            hook_y: draft.hook_y,
            caption_edits: draft.edits,
            bleep: draft.bleep,
          }),
        },
      );
      setJob(updated);
      setDirty(false);
      if (remember) void keepSettings(draft);
      await refreshSync();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not save this clip.");
    } finally {
      setSaving(false);
    }
  };
  const saveTags = async (values: string[]) => {
    const value = await api<TagsResponse>(
      `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}/hashtags`,
      { method: "PUT", body: JSON.stringify({ hashtags: values }) },
    );
    setTags(value);
  };
  const close = async () => {
    if (
      !dirty ||
      (await ask({
        title: "Close without saving?",
        message: "Your changes to this clip will be lost.",
        confirmLabel: "Close without saving",
        danger: true,
      }))
    )
      navigate("/app/videos");
  };
  const leave = () => navigate("/app/videos");
  if (error && !draft)
    return (
      <DialogShell label="Clip editor" onClose={leave} small>
        <div className="editor-load">
          <strong>Could not open the clip</strong>
          <p>{error}</p>
          <Link className="button button--small" to="/app/videos">
            Back to Library
          </Link>
        </div>
      </DialogShell>
    );
  if (!job || !clip || !info || !draft)
    return (
      <DialogShell label="Clip editor" onClose={leave} small>
        <div className="editor-load" aria-busy="true">
          Opening the clip editor…
        </div>
      </DialogShell>
    );
  const allLooks = [...(looks?.ready || []), ...(looks?.mine || [])];
  const selectedLook = allLooks.find((look) => look.id === draft.style);
  const livePreview = Boolean(info.video) && !finishedView;
  const busyClip = ["queued", "rendering"].includes(clip.status || "");
  const adultBlocked = adultOn(clip);
  const pubAccounts =
    pub.accounts ?? snapshot.creators.find((creator) => creator.id === job.creator)?.accounts ?? [];
  const patchPub = (patch: Partial<PublishState>) =>
    setPub((current) => ({ ...current, ...patch }));
  // The footer's Publish: a time is set, so it is scheduled for then; no time, so it is posted now
  const publish = async () => {
    const at = pub.when ? new Date(pub.when).getTime() / 1000 : 0;
    if (at && at < Date.now() / 1000 - 60)
      return patchPub({ message: "Pick a time in the future." });
    patchPub({ busy: true, message: "" });
    try {
      const result = await api<{ queued: number; warning?: string }>("/api/posts", {
        method: "POST",
        body: JSON.stringify({
          job: job.id,
          clip: clip.id,
          accounts: pubAccounts,
          now: !at,
          ...(at ? { at } : {}),
        }),
      });
      patchPub({
        message: `${result.queued} post${result.queued === 1 ? "" : "s"} ${at ? "scheduled" : "queued"}.${result.warning ? ` ${result.warning}` : ""}`,
      });
      await refreshSync();
    } catch (caught) {
      patchPub({
        message: caught instanceof Error ? caught.message : "Could not publish this clip.",
      });
    } finally {
      patchPub({ busy: false });
    }
  };
  const onPublishTab = tab === "publish";
  return (
    <DialogShell label="Edit clip" onClose={close}>
      <div className="clip-editor">
        <section className="editor-preview">
          <header>
            <div className="preview-toggle" role="group" aria-label="What the preview shows">
              <button
                type="button"
                aria-pressed={livePreview}
                disabled={!info.video}
                onClick={() => setFinishedView(false)}
              >
                Live preview
              </button>
              <button
                type="button"
                aria-pressed={!livePreview}
                disabled={!clip.file}
                onClick={() => setFinishedView(true)}
              >
                Finished clip
              </button>
            </div>
          </header>
          <div className="preview-stage">
            <div
              className={`phone-preview phone-preview--${draft.layout}`}
              style={{
                backgroundImage: clip.cover
                  ? `url(${media(jobId, clip.cover, clip.version)})`
                  : undefined,
              }}
            >
              {livePreview ? (
                <video
                  ref={videoRef}
                  onPlay={() => setPlaying(true)}
                  onPause={() => setPlaying(false)}
                  src={info.video || ""}
                  autoPlay
                  muted
                  playsInline
                  onTimeUpdate={(event) => {
                    const time = event.currentTarget.currentTime + info.offset;
                    setPlayhead(time);
                    if (time >= draft.end)
                      event.currentTarget.currentTime = Math.max(0, draft.start - info.offset);
                  }}
                />
              ) : clip.file ? (
                <video
                  ref={videoRef}
                  onPlay={() => setPlaying(true)}
                  onPause={() => setPlaying(false)}
                  src={media(jobId, clip.file, clip.version)}
                  controls
                  autoPlay
                  playsInline
                />
              ) : (
                <span>Preview unavailable</span>
              )}
              {livePreview && (
                <>
                  <div
                    className="preview-heading"
                    style={{
                      top: `${draft.hook_y == null ? 10 : (draft.hook_y / 1920) * 100}%`,
                    }}
                  >
                    {draft.hook}
                  </div>
                  <div
                    className="preview-captions"
                    style={{
                      top: `${draft.cap_y == null ? 68 : (draft.cap_y / 1920) * 100}%`,
                      fontSize: `${draft.cap_size / 100}em`,
                      color: selectedLook?.text || "white",
                      WebkitTextStroke: `${Math.min(2, selectedLook?.outline || 1)}px ${selectedLook?.outline_color || "#000"}`,
                    }}
                  >
                    {activeWords
                      .filter((word) => word.text)
                      .map((word) => (
                        <span
                          className={word.active ? "is-active" : ""}
                          style={
                            word.active ? { color: selectedLook?.spoken || "#fff000" } : undefined
                          }
                          key={`${word.s}:${word.text}`}
                        >
                          {selectedLook?.upper ? word.text.toUpperCase() : word.text}
                        </span>
                      ))}
                  </div>
                </>
              )}
            </div>
          </div>
          {livePreview ? (
            <div className="clip-control">
              <button
                type="button"
                className="clip-play"
                aria-label={playing ? "Pause" : "Play"}
                onClick={togglePlay}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path
                    fill="currentColor"
                    d={
                      playing
                        ? "M7 5h3.5v14H7zM13.5 5H17v14h-3.5z"
                        : "M8 5.5v13a1 1 0 0 0 1.5.86l10.5-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5z"
                    }
                  />
                </svg>
              </button>
              <ClipTrimTrack
                min={info.min}
                max={info.max}
                start={draft.start}
                end={draft.end}
                playhead={playhead}
                onTrim={trim}
                onSeek={seek}
              />
              <span className="clip-time">
                {seconds(Math.max(0, playhead - draft.start))} / {seconds(draft.end - draft.start)}
              </span>
            </div>
          ) : null}
          <p className="clip-hint">
            {livePreview
              ? "Drag the blue ends to trim. The grey parts are the video around the clip."
              : "This is the finished clip. Switch to Live preview to change it."}
          </p>
        </section>
        <section className="editor-panel">
          <header>
            <div>
              <span className="editor-score-pill">
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M13 2.5 5 13.5h6l-1 8 8-11h-6z"
                  />
                </svg>
                {clip.score ? `Score ${clip.score}` : "Your clip"}
              </span>
              <small>{clip.reason || job.title || job.source?.name}</small>
            </div>
            <button type="button" onClick={close} aria-label="Close editor">
              <Icon name="close" />
            </button>
          </header>
          <nav role="tablist" aria-label="Clip editor sections">
            {(
              [
                "about",
                "look",
                "text",
                ...(clip.kind === "reel" ? [] : ["timing"]),
                "publish",
              ] as EditorTab[]
            ).map((value) => (
              <button
                type="button"
                role="tab"
                aria-selected={tab === value}
                onClick={() => setTab(value)}
                key={value}
              >
                {value === "timing" ? "Timing" : value.charAt(0).toUpperCase() + value.slice(1)}
              </button>
            ))}
          </nav>
          <div className="editor-body">
            {tab === "about" ? (
              <AboutTab
                job={job}
                clip={clip}
                words={info.words}
                onTab={setTab}
                onVideoEditor={(dub) => void openInVideoEditor(dub)}
                vote={votes[`${jobId}:${clipId}`]?.vote ?? 0}
                onRate={(value) => rate(job, clip, value)}
                downloadHref={
                  clip.file ? `${media(jobId, clip.file, clip.version)}&download=1` : "#"
                }
              />
            ) : tab === "look" ? (
              <LookTab
                draft={draft}
                catalog={looks}
                statusStyles={snapshot.status?.styles || {}}
                statusLayouts={snapshot.status?.layouts || {}}
                change={change}
              />
            ) : tab === "text" ? (
              <TextTab draft={draft} info={info} tags={tags} change={change} saveTags={saveTags} />
            ) : tab === "timing" ? (
              <TimingTab draft={draft} info={info} change={change} seek={seek} />
            ) : (
              <PublishTab
                clip={clip}
                dirty={dirty}
                state={pub}
                accounts={pubAccounts}
                onChange={patchPub}
              />
            )}
          </div>
          <footer>
            {onPublishTab && (
              <>
                <div className="footer-meta">
                  <span className={dirty ? "is-dirty" : ""}>
                    {busyClip
                      ? "Rebuilding the clip…"
                      : dirty
                        ? "Changes not saved yet"
                        : "Finished clip is up to date"}
                  </span>
                </div>
                <label
                  className="footer-remember"
                  title="Use this caption look, framing and bad-word setting for the clips and reels you make next"
                >
                  <input
                    type="checkbox"
                    checked={remember}
                    onChange={(event) => {
                      setRemember(event.target.checked);
                      if (event.target.checked && draft) void keepSettings(draft);
                    }}
                  />
                  Remember these settings
                </label>
                {clip.status === "done" && clip.file && (
                  <div className="footer-actions">
                    <a
                      className="button"
                      href={`${media(jobId, clip.file, clip.version)}&download=1`}
                    >
                      Download
                    </a>
                    {onPublishTab && (
                      <button
                        className="button"
                        type="button"
                        disabled={pub.busy || dirty || adultBlocked || !pubAccounts.length}
                        title={
                          dirty
                            ? "Save your changes first"
                            : adultBlocked
                              ? "Publishing is blocked for this clip"
                              : !pubAccounts.length
                                ? "Tick at least one account"
                                : undefined
                        }
                        onClick={() => void publish()}
                      >
                        {pub.busy ? "Working…" : pub.when ? "Schedule" : "Publish"}
                      </button>
                    )}
                  </div>
                )}
              </>
            )}
            <button
              className="button button--primary footer-save"
              type="button"
              disabled={!dirty || saving || busyClip}
              onClick={() => void save()}
            >
              {saving ? "Saving…" : "Save changes"}
            </button>
          </footer>
          {notice && (
            <p className="editor-message" role="status">
              {notice}
            </p>
          )}
          {error && (
            <p className="editor-error" role="alert">
              {error}
            </p>
          )}
        </section>
      </div>
      {voteDialog}
    </DialogShell>
  );
}
