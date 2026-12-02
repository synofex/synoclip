import {
  type ChangeEvent,
  type DragEvent,
  type FormEvent,
  useEffect,
  useRef,
  useState,
} from "react";
import { useNavigate } from "react-router-dom";

import { Icon } from "@/layout/Icon";
import { api } from "@/shared/api/client";
import type { JobSummary } from "@/shared/api/types";
import { useAppState } from "@/state/AppStateProvider";
import { SetupDialog } from "@/features/video-setup/SetupDialog";
import type {
  ClipOptions,
  DraftItem,
  VideoPreview,
  WebcamDrafts,
} from "@/features/video-setup/types";
import { CHANNEL_NOTE, classifyLink, INVALID_NOTE, lookUp } from "@/features/video-setup/linkInput";
import { uploadVideo } from "@/features/video-setup/upload";
import "@/features/video-setup/VideoComposer.css";

const svg = (children: React.ReactNode) => (
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="1.8"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    {children}
  </svg>
);
const COMPOSER_ICONS = {
  link: svg(
    <path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1" />,
  ),
  upload: svg(<path d="M12 16V4m0 0L7 9m5-5 5 5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3" />),
  user: svg(
    <>
      <circle cx="12" cy="12" r="9" />
      <circle cx="12" cy="10" r="3" />
      <path d="M6.5 18.5c1.2-2.2 3-3 5.5-3s4.3.8 5.5 3" />
    </>,
  ),
  down: svg(<path d="m6 9 6 6 6-6" />),
  plus: svg(<path d="M12 5v14M5 12h14" />),
  scissors: svg(
    <>
      <circle cx="6" cy="7" r="2.5" />
      <circle cx="6" cy="17" r="2.5" />
      <path d="M8 8.5 20 18M8 15.5 20 6" />
    </>,
  ),
};

const videoExtension = /\.(mp4|mov|mkv|webm|m4v|ts|flv)$/i;

function identifier() {
  return Math.random().toString(36).slice(2);
}

function fileSize(bytes: number) {
  return bytes >= 1_000_000_000
    ? `${(bytes / 1_000_000_000).toFixed(1)} GB`
    : `${Math.max(1, Math.round(bytes / 1_000_000))} MB`;
}

function length(seconds = 0) {
  const value = Math.round(seconds);
  const hours = Math.floor(value / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  const rest = String(value % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
}

async function videoDuration(file: File) {
  return new Promise<number>((resolve) => {
    const source = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.preload = "metadata";
    video.onloadedmetadata = () => {
      const value = Number.isFinite(video.duration) ? video.duration : 0;
      URL.revokeObjectURL(source);
      resolve(value);
    };
    video.onerror = () => {
      URL.revokeObjectURL(source);
      resolve(0);
    };
    video.src = source;
  });
}

export function VideoComposer({ compact = false }: { compact?: boolean }) {
  const { snapshot, refreshSync } = useAppState();
  const navigate = useNavigate();
  const fileInput = useRef<HTMLInputElement>(null);
  const [link, setLink] = useState("");
  const [creator, setCreator] = useState("");
  const [items, setItems] = useState<DraftItem[]>([]);
  // links the server is still looking up, and links it could not open (each says why)
  const [lookups, setLookups] = useState<
    Array<{ id: string; url: string; state: "checking" | "bad"; message?: string }>
  >([]);
  const dropped = useRef(new Set<string>());
  const typing = useRef(0);
  const linkInput = useRef<HTMLInputElement>(null);
  useEffect(() => () => window.clearTimeout(typing.current), []);
  const [setup, setSetup] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [dragging, setDragging] = useState(false);
  const status = snapshot.status;
  const maxItems = status?.max_batch || 5;

  /**
   * Takes a link at once, like the current app: a row shows "checking" straight away, the box is free for the next
   * link, and the title, uploader and length fill in when the server answers.
   */
  const takeLink = (value: string) => {
    window.clearTimeout(typing.current);
    const checking = lookups.filter((entry) => entry.state === "checking").length;
    if (
      items.some((item) => item.kind === "link" && item.url === value) ||
      lookups.some((entry) => entry.url === value && entry.state !== "bad")
    ) {
      setLink("");
      return;
    }
    if (items.length + checking >= maxItems)
      return setError(`You can send up to ${maxItems} videos at a time. Remove one first.`);
    const id = identifier();
    setLookups((current) => [...current, { id, url: value, state: "checking" }]);
    setLink("");
    setError("");
    setNotice("");
    lookUp((path) => api<VideoPreview>(path), value).then(
      (preview) => {
        if (dropped.current.delete(id)) return;
        setLookups((current) => current.filter((entry) => entry.id !== id));
        setItems((current) => [
          ...current,
          { id, kind: "link", url: value, preview, state: "ready" },
        ]);
      },
      (caught: unknown) => {
        if (dropped.current.delete(id)) return;
        const message = caught instanceof Error ? caught.message : "Could not open that video.";
        setLookups((current) =>
          current.map((entry) => (entry.id === id ? { ...entry, state: "bad", message } : entry)),
        );
      },
    );
  };
  const removeLookup = (id: string) => {
    dropped.current.add(id);
    setLookups((current) => current.filter((entry) => entry.id !== id));
  };
  // a complete video link is taken the moment it is pasted; any other supported link once typing stops
  const typed = (value: string) => {
    window.clearTimeout(typing.current);
    setLink(value);
    const text = value.trim();
    if (!text) return setError("");
    const kind = classifyLink(text);
    if (kind === "channel") return setError(CHANNEL_NOTE);
    if (kind === "invalid") return setError(text.length > 10 ? INVALID_NOTE : "");
    setError("");
    if (kind === "full") return takeLink(text);
    typing.current = window.setTimeout(() => {
      if (linkInput.current?.value.trim() === text) takeLink(text);
    }, 900);
  };
  const addLink = (event: FormEvent) => {
    event.preventDefault();
    const value = link.trim();
    if (!value) return;
    const kind = classifyLink(value);
    if (kind === "channel") return setError(CHANNEL_NOTE);
    if (kind === "invalid") return setError(INVALID_NOTE);
    takeLink(value);
  };

  const addFiles = async (files: FileList | File[]) => {
    if (!status) return;
    setError("");
    setNotice("");
    const current = [...items];
    for (const file of Array.from(files)) {
      if (current.length >= maxItems) {
        setError(`You can send up to ${maxItems} videos at a time.`);
        break;
      }
      if (!(file.type.startsWith("video/") || videoExtension.test(file.name))) {
        setError(`${file.name} is not a video file.`);
        continue;
      }
      if (file.size > status.max_upload_mb * 1_048_576) {
        setError(`${file.name} is over the ${status.max_upload_mb} MB limit.`);
        continue;
      }
      if (
        current.some(
          (item) =>
            item.kind === "file" && item.file.name === file.name && item.file.size === file.size,
        )
      )
        continue;
      current.push({
        id: identifier(),
        kind: "file",
        file,
        duration: await videoDuration(file),
        state: "ready",
        progress: 0,
      });
    }
    setItems(current);
  };

  const chooseFiles = (event: ChangeEvent<HTMLInputElement>) => {
    if (event.target.files) void addFiles(event.target.files);
    event.target.value = "";
  };
  const drop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    void addFiles(event.dataTransfer.files);
  };
  const ready = items.filter((item) => item.state !== "error");

  const start = async (options: ClipOptions, webcams: WebcamDrafts = {}) => {
    if (!status) return;
    let started = 0;
    const failures: string[] = [];
    for (const item of ready) {
      setItems((current) =>
        current.map((value) =>
          value.id === item.id
            ? ({
                ...value,
                state: "sending",
                ...(value.kind === "file" ? { progress: 0 } : {}),
              } as DraftItem)
            : value,
        ),
      );
      try {
        if (item.kind === "link") {
          await api<JobSummary>("/api/jobs", {
            method: "POST",
            body: JSON.stringify({
              url: item.url,
              options,
              creator,
              ...(webcams[item.id] ? { webcam: webcams[item.id] } : {}),
            }),
          });
        } else {
          await uploadVideo(
            item.file,
            options,
            creator,
            status.upload_part_mb,
            (progress) =>
              setItems((current) =>
                current.map((value) =>
                  value.id === item.id && value.kind === "file" ? { ...value, progress } : value,
                ),
              ),
            webcams[item.id],
          );
        }
        started += 1;
        setItems((current) => current.filter((value) => value.id !== item.id));
      } catch (caught) {
        const message = caught instanceof Error ? caught.message : "Could not start this video.";
        failures.push(message);
        setItems((current) =>
          current.map((value) =>
            value.id === item.id
              ? ({ ...value, state: "error", error: message } as DraftItem)
              : value,
          ),
        );
      }
    }
    if (!started) throw new Error(failures[0] || "Nothing was started.");
    setSetup(false);
    setNotice(
      started === 1
        ? "Your video is now being processed."
        : `${started} videos are now being processed.`,
    );
    await refreshSync();
    navigate("/app/videos");
  };

  const generate = (
    <button
      className="button button--primary composer-generate"
      type="button"
      disabled={
        !ready.length ||
        ready.some((item) => item.state === "sending") ||
        lookups.some((entry) => entry.state === "checking")
      }
      onClick={() => setSetup(true)}
    >
      {COMPOSER_ICONS.scissors} Generate clips{ready.length > 1 ? ` (${ready.length})` : ""}
    </button>
  );
  const tools = (
    <div className="composer-tools">
      <input
        ref={fileInput}
        className="sr-only"
        type="file"
        accept="video/*,.mp4,.mov,.mkv,.webm,.m4v"
        multiple
        onChange={chooseFiles}
      />
      <button type="button" className="composer-pill" onClick={() => fileInput.current?.click()}>
        {COMPOSER_ICONS.upload} Add file
      </button>
      <label className="composer-pill composer-pill--select">
        {COMPOSER_ICONS.user}
        <span className="sr-only">Streamer</span>
        <select value={creator} onChange={(event) => setCreator(event.target.value)}>
          <option value="">No streamer</option>
          {snapshot.creators.map((value) => (
            <option value={value.id} key={value.id}>
              {value.name || "Streamer"}
            </option>
          ))}
        </select>
        {COMPOSER_ICONS.down}
      </label>
      {compact && generate}
    </div>
  );
  return (
    <section
      className={`video-composer${compact ? " video-composer--compact" : ""}`}
      aria-label="Make clips from a video"
      onDragOver={(event) => {
        event.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={drop}
    >
      {!compact && <h2 id="video-composer-title">Make clips from a video</h2>}
      <div className={`composer-card${dragging ? " is-dragging" : ""}`}>
        <div className="composer-bar">
          <form className="composer-link" onSubmit={(event) => void addLink(event)} noValidate>
            <span aria-hidden="true">{COMPOSER_ICONS.link}</span>
            <label className="sr-only" htmlFor="composer-video-link">
              Video link
            </label>
            <input
              id="composer-video-link"
              type="url"
              value={link}
              ref={linkInput}
              onChange={(event) => typed(event.target.value)}
              placeholder={
                items.length + lookups.length
                  ? "Paste another link"
                  : "Paste a YouTube, Twitch, Kick or Bilibili link"
              }
            />
          </form>
          {compact && tools}
        </div>
        {items.length + lookups.length > 0 && (
          <div className="composer-items">
            {lookups.map((entry) =>
              entry.state === "checking" ? (
                <article className="composer-item is-checking" key={entry.id} aria-busy="true">
                  <span className="composer-item__thumb" />
                  <span className="composer-item__text">
                    <i className="composer-skel" style={{ width: "62%" }} />
                    <i className="composer-skel" style={{ width: "34%" }} />
                  </span>
                  <span className="composer-state">Checking</span>
                  <button
                    type="button"
                    className="composer-remove"
                    aria-label="Remove this link"
                    onClick={() => removeLookup(entry.id)}
                  >
                    ×
                  </button>
                </article>
              ) : (
                <article className="composer-item is-error" key={entry.id}>
                  <span className="composer-item__thumb" aria-hidden="true">
                    !
                  </span>
                  <span className="composer-item__text">
                    <strong>{entry.url}</strong>
                    <small>{entry.message}</small>
                  </span>
                  <span className="composer-state composer-state--error">Failed</span>
                  <button
                    type="button"
                    className="composer-remove"
                    aria-label={`Remove ${entry.url}`}
                    onClick={() => removeLookup(entry.id)}
                  >
                    ×
                  </button>
                </article>
              ),
            )}
            {items.map((item) => (
              <article
                className={`composer-item${item.state === "error" ? " is-error" : ""}`}
                key={item.id}
              >
                {item.kind === "link" ? (
                  <span className="composer-item__thumb">
                    {item.preview.thumb ? (
                      <img src={item.preview.thumb} alt="" />
                    ) : (
                      <Icon name="commercial" />
                    )}
                    {item.preview.duration && !item.preview.is_live ? (
                      <small>{length(item.preview.duration)}</small>
                    ) : null}
                  </span>
                ) : (
                  <span className="composer-item__thumb">
                    <Icon name="library" />
                    {item.duration ? <small>{length(item.duration)}</small> : null}
                  </span>
                )}
                <span className="composer-item__text">
                  <strong>{item.kind === "link" ? item.preview.title : item.file.name}</strong>
                  <small>
                    {item.error ||
                      (item.kind === "link"
                        ? item.preview.uploader || "Video link"
                        : `${fileSize(item.file.size)} · uploaded file`)}
                  </small>
                  {item.kind === "file" && item.state === "sending" && (
                    <i>
                      <b style={{ width: `${item.progress}%` }} />
                    </i>
                  )}
                </span>
                <span className={`composer-state composer-state--${item.state}`}>
                  {item.state === "sending"
                    ? item.kind === "file"
                      ? `${item.progress}%`
                      : "Starting"
                    : item.state === "error"
                      ? "Failed"
                      : item.kind === "link" && item.preview.is_live
                        ? "Live"
                        : "Ready"}
                </span>
                {item.state !== "sending" && (
                  <button
                    type="button"
                    className="composer-remove"
                    aria-label={`Remove ${item.kind === "link" ? item.preview.title : item.file.name}`}
                    onClick={() =>
                      setItems((current) => current.filter((value) => value.id !== item.id))
                    }
                  >
                    ×
                  </button>
                )}
              </article>
            ))}
          </div>
        )}
        {error && (
          <p className="composer-message composer-message--error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="composer-message composer-message--ok" role="status">
            {notice}
          </p>
        )}
        {!compact && items.length + lookups.length > 0 && (
          <button
            type="button"
            className="composer-more"
            onClick={() => linkInput.current?.focus()}
          >
            <span>{COMPOSER_ICONS.plus} Add one more</span>
            <small>
              {items.length + lookups.length} of {maxItems}
            </small>
          </button>
        )}
        {!compact && (
          <div className="composer-foot">
            {tools}
            <span className="composer-drop-note">or drop files onto this box</span>
            {generate}
          </div>
        )}
      </div>
      {setup && status && (
        <SetupDialog
          items={ready}
          creator={creator}
          status={status}
          accounts={snapshot.publishingAccounts}
          onClose={() => setSetup(false)}
          onCreate={start}
        />
      )}
    </section>
  );
}
