import { TranscriptEditor, wordKey } from "@/features/video-editor/TranscriptEditor";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "@/shared/api/client";
import type {
  DubQuote,
  EditorIndex,
  EditorProject,
  TextOverlay,
} from "@/features/video-editor/types";
import { CaptionLooks } from "@/features/video-editor/CaptionLooks";
import { EditorTimeline } from "@/features/video-editor/EditorTimeline";
import { keptSeconds, skipTarget, splitAt, trimEdge } from "@/features/video-editor/timeline";
import { Modal } from "@/shared/components/Modal";
import "@/features/video-editor/VideoEditor.css";

type Tab =
  "cut" | "captions" | "crop" | "text" | "audio" | "look" | "dub" | "export";

const TABS: Array<[Tab, string]> = [
  ["cut", "Edit"],
  ["captions", "Captions"],
  ["text", "Text"],
  ["audio", "Audio"],
  ["look", "Look"],
  ["crop", "Crop"],
  ["dub", "Dub"],
  ["export", "Export"],
];

function clock(value: number) {
  const seconds = Math.max(0, Math.round(value || 0));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** The settings "Remember these settings" keeps for the next project: how it looks and sounds, never its content. */
function rememberable(edit: Partial<EditorProject["edit"]>) {
  const out: Record<string, unknown> = {};
  if (edit.crop) {
    const { aspect, follow, pos } = edit.crop;
    out.crop = { aspect, ...(follow === undefined ? {} : { follow }), ...(pos ? { pos } : {}) };
  }
  if (edit.captions) {
    const { on, look, pos, x, size, bleep, offset } = edit.captions;
    out.captions = {
      on,
      look,
      pos,
      x,
      size,
      ...(bleep === undefined ? {} : { bleep }),
      offset: offset ?? 0,
    };
  }
  for (const key of ["speed", "picture", "fade", "sound"] as const)
    if (edit[key] !== undefined) out[key] = edit[key];
  return out;
}

function Range({
  label,
  value,
  min,
  max,
  step = 1,
  suffix = "",
  onCommit,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  suffix?: string;
  onCommit: (value: number) => void;
}) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  return (
    <label className="editor-range">
      <span>
        {label}
        <b>
          {draft}
          {suffix}
        </b>
      </span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={draft}
        onChange={(event) => setDraft(Number(event.target.value))}
        onPointerUp={() => onCommit(draft)}
        onKeyUp={() => onCommit(draft)}
      />
    </label>
  );
}

export function EditorWorkspace({ initialTab }: { initialTab?: Tab }) {
  const { projectId = "" } = useParams();
  const videoRef = useRef<HTMLVideoElement>(null);
  const [project, setProject] = useState<EditorProject | null>(null);
  const [settings, setSettings] = useState<EditorIndex["settings"] | null>(null);
  const [dragCrop, setDragCrop] = useState<{ x: number; y: number } | null>(null);
  const [tab, setTab] = useState<Tab>(initialTab || "cut");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [position, setPosition] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [keysOpen, setKeysOpen] = useState(false);
  const [quote, setQuote] = useState<DubQuote | null>(null);
  const [dubLang, setDubLang] = useState("");
  const [dubKind, setDubKind] = useState<"premium" | "fast">("premium");
  const [voice, setVoice] = useState("");
  const [history, setHistory] = useState<{
    past: EditorProject["edit"][];
    future: EditorProject["edit"][];
  }>({ past: [], future: [] });

  const load = async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const [full, index] = await Promise.all([
        api<EditorProject>(`/api/editor/${encodeURIComponent(projectId)}?words=1`),
        settings ? Promise.resolve(null) : api<EditorIndex>("/api/editor"),
      ]);
      setProject(full);
      if (index) setSettings(index.settings);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The project could not be loaded.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [projectId]);
  useEffect(() => {
    if (
      !project ||
      !(
        ["fetching", "transcribing"].includes(project.status) ||
        project.export.status === "rendering" ||
        Object.values(project.dubs || {}).some((dub) => ["queued", "dubbing"].includes(dub.status))
      )
    )
      return;
    const timer = window.setInterval(() => void load(true), 3000);
    return () => window.clearInterval(timer);
  }, [project?.status, project?.export.status, project?.dubs]);

  const [remember, setRemember] = useState(false);
  const [rememberError, setRememberError] = useState("");
  useEffect(() => {
    api<{ remembered: boolean }>("/api/editor-defaults")
      .then((value) => setRemember(value.remembered))
      .catch(() => undefined);
  }, []);
  const keepSettings = async (edit: Partial<EditorProject["edit"]>) => {
    const picked = rememberable(edit);
    if (!Object.keys(picked).length) return;
    try {
      await api("/api/editor-defaults", { method: "PUT", body: JSON.stringify({ edit: picked }) });
      setRememberError("");
    } catch (reason) {
      setRememberError(
        reason instanceof Error ? reason.message : "Your settings could not be remembered.",
      );
    }
  };
  const toggleRemember = async (on: boolean) => {
    setRemember(on);
    if (!on) {
      setRememberError("");
      await api("/api/editor-defaults", { method: "DELETE" }).catch(() => undefined);
    } else if (project) await keepSettings(project.edit);
  };
  const save = async (edit: Partial<EditorProject["edit"]>, title?: string) => {
    if (!project) return;
    setSaving(true);
    setError("");
    try {
      const updated = await api<EditorProject>(`/api/editor/${encodeURIComponent(project.id)}`, {
        method: "PUT",
        body: JSON.stringify({ ...(title !== undefined ? { title } : {}), edit }),
      });
      setProject((current) =>
        current ? { ...current, ...updated, edit: { ...current.edit, ...updated.edit } } : updated,
      );
      if (remember) void keepSettings(edit);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The change could not be saved.");
    } finally {
      setSaving(false);
    }
  };
  const replaceEdit = <K extends keyof EditorProject["edit"]>(
    key: K,
    value: EditorProject["edit"][K],
  ) => {
    if (project)
      setHistory((current) => ({
        past: [...current.past.slice(-49), structuredClone(project.edit)],
        future: [],
      }));
    setProject((current) =>
      current ? { ...current, edit: { ...current.edit, [key]: value } } : current,
    );
    void save({ [key]: value });
  };
  const moveHistory = (redo = false) => {
    if (!project) return;
    const from = redo ? history.future : history.past;
    if (!from.length) return;
    const restored = structuredClone(from[from.length - 1]);
    setHistory({
      past: redo ? [...history.past, structuredClone(project.edit)] : history.past.slice(0, -1),
      future: redo
        ? history.future.slice(0, -1)
        : [...history.future, structuredClone(project.edit)],
    });
    setProject({ ...project, edit: restored });
    void save(restored);
  };

  useEffect(() => {
    const shortcuts = (event: KeyboardEvent) => {
      if ((event.target as HTMLElement)?.matches("input,textarea,select")) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
        event.preventDefault();
        moveHistory(event.shiftKey);
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y") {
        event.preventDefault();
        moveHistory(true);
        return;
      }
      if (event.code === "Space" || event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (videoRef.current?.paused) void videoRef.current.play();
        else videoRef.current?.pause();
      } else if (event.key.toLowerCase() === "s") {
        event.preventDefault();
        split();
      } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const next = Math.max(
          0,
          Math.min(
            project?.duration || 0,
            position + (event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? 5 : 1),
          ),
        );
        setPosition(next);
        if (videoRef.current) videoRef.current.currentTime = next;
      }
    };
    window.addEventListener("keydown", shortcuts);
    return () => window.removeEventListener("keydown", shortcuts);
  }, [project, position, history]);

  const currentSegment = useMemo(
    () =>
      project?.edit.segments.findIndex(([start, end]) => position >= start && position <= end) ??
      -1,
    [project?.edit.segments, position],
  );
  const split = () => {
    if (!project) return;
    const next = splitAt(project.edit.segments, position);
    if (next) replaceEdit("segments", next);
  };
  const seek = (time: number) => {
    setPosition(time);
    if (videoRef.current) videoRef.current.currentTime = time;
  };
  const togglePlay = () => {
    const video = videoRef.current;
    if (!video || !project) return;
    if (!video.paused) return video.pause();
    const last = project.edit.segments[project.edit.segments.length - 1];
    if (last && video.currentTime >= last[1] - 0.1) video.currentTime = project.edit.segments[0][0];
    void video.play();
  };
  // playing skips the cut gaps, and stops at the end of the last kept part
  const whilePlaying = (video: HTMLVideoElement) => {
    setPosition(video.currentTime);
    if (!project || video.paused) return;
    const target = skipTarget(project.edit.segments, video.currentTime);
    if (target === null) video.pause();
    else if (target !== undefined) video.currentTime = target;
  };
  useEffect(() => {
    if (videoRef.current && project) videoRef.current.playbackRate = project.edit.speed || 1;
  }, [project?.edit.speed, project?.status]);
  const removeSegment = (index: number) => {
    if (!project || project.edit.segments.length <= 1) return;
    replaceEdit(
      "segments",
      project.edit.segments.filter((_, item) => item !== index),
    );
  };
  const updateSegment = (index: number, edge: 0 | 1, value: number) => {
    if (!project) return;
    replaceEdit("segments", trimEdge(project.edit.segments, index, edge, value, project.duration));
  };
  const removeSilences = async () => {
    if (!project) return;
    setSaving(true);
    setNotice("");
    try {
      const updated = await api<EditorProject & { removed_sec?: number }>(
        `/api/editor/${project.id}/silences`,
        { method: "POST", body: "{}" },
      );
      setProject(updated);
      setNotice(
        updated.removed_sec
          ? `Removed ${clock(updated.removed_sec)} of silence.`
          : "No long silences were found.",
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Silences could not be removed.");
    } finally {
      setSaving(false);
    }
  };
  const setScript = async (script: string) => {
    if (!project) return;
    setSaving(true);
    try {
      setProject(
        await api<EditorProject>(`/api/editor/${project.id}/script`, {
          method: "POST",
          body: JSON.stringify({ script }),
        }),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Captions could not be changed.");
    } finally {
      setSaving(false);
    }
  };
  const uploadAsset = async (kind: "logo" | "music", file?: File) => {
    if (!project || !file) return;
    setSaving(true);
    try {
      setProject(
        await api<EditorProject>(`/api/editor/${project.id}/${kind}`, {
          method: "POST",
          headers:
            kind === "music"
              ? { "X-File-Name": file.name, "Content-Type": "application/octet-stream" }
              : { "Content-Type": file.type || "application/octet-stream" },
          body: file,
        }),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : `The ${kind} could not be added.`);
    } finally {
      setSaving(false);
    }
  };
  const addText = () => {
    if (!project) return;
    const text: TextOverlay = {
      id: Math.random().toString(36).slice(2, 10),
      text: "Your text",
      s: position,
      e: Math.min(project.duration, position + 3),
      x: 50,
      y: 20,
      size: 90,
      color: "#FFFFFF",
      font: "Poppins ExtraBold",
      style: "outline",
    };
    replaceEdit("texts", [...project.edit.texts, text]);
  };
  const updateText = (index: number, part: Partial<TextOverlay>) => {
    if (!project) return;
    const texts = project.edit.texts.map((text, item) =>
      item === index ? { ...text, ...part } : text,
    );
    setProject({ ...project, edit: { ...project.edit, texts } });
  };
  const commitTexts = () => project && void save({ texts: project.edit.texts });

  const loadQuote = async () => {
    if (!project || !dubLang) return;
    setQuote(null);
    setError("");
    try {
      setQuote(
        await api<DubQuote>(
          `/api/editor/${project.id}/dub/quote?lang=${encodeURIComponent(dubLang)}`,
        ),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The price could not be loaded.");
    }
  };
  const startDub = async () => {
    if (!project || !dubLang) return;
    setSaving(true);
    try {
      setProject(
        await api<EditorProject>(`/api/editor/${project.id}/dub`, {
          method: "POST",
          body: JSON.stringify({ lang: dubLang, kind: dubKind, voice }),
        }),
      );
      setNotice("Dubbing started. You can leave this page while it runs.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Dubbing could not start.");
    } finally {
      setSaving(false);
    }
  };
  const exportVideo = async () => {
    if (!project) return;
    setSaving(true);
    try {
      setProject(
        await api<EditorProject>(`/api/editor/${project.id}/export`, {
          method: "POST",
          body: JSON.stringify({ what: "mp4" }),
        }),
      );
      setNotice("Your MP4 is rendering.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The export could not start.");
    } finally {
      setSaving(false);
    }
  };

  if (loading) return <div className="editor-empty">Loading editor…</div>;
  if (!project)
    return (
      <div className="editor-empty editor-error">
        <b>Could not open this project</b>
        <span>{error}</span>
      </div>
    );
  if (project.status !== "ready")
    return (
      <div className="surface project-preparing">
        <Link to="/app/editor">← All projects</Link>
        <p className="eyebrow">Preparing project</p>
        <h2>{project.title}</h2>
        <div className="editor-progress">
          <span>
            <b>
              {project.status === "fetching" ? "Getting the video" : "Writing down what is said"}
            </b>
            <small>You can safely leave this page.</small>
          </span>
          <strong>{Math.round((project.progress || 0) * 100)}%</strong>
          <i>
            <b style={{ width: `${Math.round((project.progress || 0) * 100)}%` }} />
          </i>
        </div>
        {project.error && <p className="editor-error">{project.error}</p>}
      </div>
    );

  const captions = project.edit.captions;
  // Crop tab: show the whole picture with the frame the export keeps on it, and let the frame be dragged
  const cropAspect: Record<string, number> = {
    "9:16": 9 / 16,
    "1:1": 1,
    "4:5": 4 / 5,
    "16:9": 16 / 9,
  };
  const frameShape = cropAspect[project.edit.crop.aspect];
  const sourceShape = project.width && project.height ? project.width / project.height : 0;
  const cropView =
    tab === "crop" &&
    Boolean(frameShape && sourceShape) &&
    Math.abs(sourceShape - frameShape) > 0.01 &&
    !project.edit.crop.follow &&
    !project.edit.picture.rotate;
  const frameWide = sourceShape > frameShape;
  const boxW = frameWide ? frameShape / sourceShape : 1;
  const boxH = frameWide ? 1 : sourceShape / frameShape;
  const shownCrop = dragCrop ?? { x: project.edit.crop.x, y: project.edit.crop.y };
  const dragFrame = (event: React.PointerEvent<HTMLDivElement>) => {
    const stage = event.currentTarget.parentElement?.getBoundingClientRect();
    if (!stage) return;
    event.preventDefault();
    const start = { x: event.clientX, y: event.clientY, x0: shownCrop.x, y0: shownCrop.y };
    const room = { x: stage.width * (1 - boxW), y: stage.height * (1 - boxH) };
    const clamp = (value: number) => Math.round(Math.max(0, Math.min(1, value)) * 1000) / 1000;
    const place = (move: PointerEvent) => ({
      x: room.x > 1 ? clamp(start.x0 + (move.clientX - start.x) / room.x) : shownCrop.x,
      y: room.y > 1 ? clamp(start.y0 + (move.clientY - start.y) / room.y) : shownCrop.y,
    });
    const target = event.currentTarget;
    target.setPointerCapture(event.pointerId);
    let last = shownCrop;
    const onMove = (move: PointerEvent) => {
      last = place(move);
      setDragCrop(last);
    };
    const onUp = () => {
      target.removeEventListener("pointermove", onMove);
      setDragCrop(null);
      if (last.x !== project.edit.crop.x || last.y !== project.edit.crop.y)
        replaceEdit("crop", { ...project.edit.crop, ...last });
    };
    target.addEventListener("pointermove", onMove);
    target.addEventListener("pointerup", onUp, { once: true });
    target.addEventListener("pointercancel", onUp, { once: true });
  };
  const picture = project.edit.picture;
  const sound = project.edit.sound;
  const activeQuote = quote?.[dubKind];
  const editorTabs = TABS;
  const kept = keptSeconds(project.edit.segments);
  const parts = project.edit.segments.length;
  return (
    <div className="xed-page">
      <header className="xhead">
        <div>
          <input
            aria-label="Project name"
            defaultValue={project.title}
            onBlur={(event) =>
              event.target.value !== project.title && void save({}, event.target.value)
            }
          />
          <small>
            {clock(project.duration)} long, {clock(kept / (project.edit.speed || 1))} after your
            edits
            {" · "}
            {project.out?.w || project.width} × {project.out?.h || project.height}
          </small>
        </div>
        <label
          className="xremember"
          title="Keep the look, captions, picture and sound you chose here for the next videos you edit"
        >
          <input
            type="checkbox"
            checked={remember}
            onChange={(event) => void toggleRemember(event.target.checked)}
          />
          Remember these settings
        </label>
        {rememberError && (
          <small className="xremember__error" role="alert">
            {rememberError}
          </small>
        )}
        <Link className="button" to="/app/editor">
          All projects
        </Link>
      </header>
      <div className="xed">
        <div className="xmain">
          <div className="xstage">
            <div
              className={`video-stage video-stage--${cropView ? "original" : project.edit.crop.aspect}`}
              style={{
                ...(cropView ? { aspectRatio: String(sourceShape) } : {}),
                filter: `brightness(${100 + picture.brightness}%) contrast(${100 + picture.contrast}%) saturate(${100 + picture.saturation}%)`,
              }}
            >
              <video
                ref={videoRef}
                src={project.video || `/media/edit/${project.id}/source`}
                playsInline
                preload="auto"
                onClick={togglePlay}
                onPlay={() => setPlaying(true)}
                onPause={() => setPlaying(false)}
                onTimeUpdate={(event) => whilePlaying(event.currentTarget)}
                style={{
                  transform: `${picture.flip ? "scaleX(-1) " : ""}rotate(${picture.rotate}deg)`,
                  objectPosition: `${project.edit.crop.x * 100}% ${project.edit.crop.y * 100}%`,
                }}
              />
              {cropView && (
                <div
                  className="crop-frame"
                  role="slider"
                  aria-label="Part of the picture the video keeps. Drag to move."
                  tabIndex={0}
                  onPointerDown={dragFrame}
                  style={{
                    width: `${boxW * 100}%`,
                    height: `${boxH * 100}%`,
                    left: `${shownCrop.x * (1 - boxW) * 100}%`,
                    top: `${shownCrop.y * (1 - boxH) * 100}%`,
                  }}
                />
              )}
              {captions.on && !cropView && (
                <div
                  className="full-preview-caption"
                  style={{
                    left: `${captions.x}%`,
                    top: `${captions.pos}%`,
                    fontSize: `${captions.size}%`,
                  }}
                >
                  {project.words
                    .filter((word) => position >= word.s - 0.05 && position <= word.e + 1.3)
                    .slice(0, 8)
                    .map((word) => captions.edits[wordKey(word.s)] ?? word.w)
                    .filter(Boolean)
                    .join(" ")}
                </div>
              )}
              {!cropView &&
                project.edit.texts
                  .filter((text) => position >= text.s && position <= text.e)
                  .map((text) => (
                    <div
                      className={`preview-text preview-text--${text.style}`}
                      key={text.id}
                      style={{
                        left: `${text.x}%`,
                        top: `${text.y}%`,
                        fontSize: `${text.size / 10}px`,
                        color: text.color,
                      }}
                    >
                      {text.text}
                    </div>
                  ))}
            </div>
            {!playing && (
              <button type="button" className="xplay-big" aria-label="Play" onClick={togglePlay}>
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path
                    fill="currentColor"
                    d="M8 5.5v13a1 1 0 0 0 1.5.86l10.5-6.5a1 1 0 0 0 0-1.72L9.5 4.64A1 1 0 0 0 8 5.5z"
                  />
                </svg>
              </button>
            )}
          </div>
          <div className="xbar">
            <button
              type="button"
              className="xicon"
              aria-label={playing ? "Pause" : "Play"}
              title="Play or pause (Space)"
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
            <span className="xtime">
              {clock(position)} / {clock(project.duration)}
            </span>
            <button
              type="button"
              className="xicon xicon--ghost"
              aria-label="Undo"
              title="Undo (Ctrl+Z)"
              disabled={!history.past.length}
              onClick={() => moveHistory()}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  d="M9 14 4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3"
                />
              </svg>
            </button>
            <button
              type="button"
              className="xicon xicon--ghost"
              aria-label="Redo"
              title="Redo (Ctrl+Shift+Z)"
              disabled={!history.future.length}
              onClick={() => moveHistory(true)}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  d="m15 14 5-5-5-5M20 9H10a6 6 0 0 0 0 12h3"
                />
              </svg>
            </button>
            <span className="grow" />
            <span className="ed-state" aria-live="polite">
              {saving ? "Saving…" : "All changes saved"}
            </span>
            <button
              type="button"
              className="button button--small"
              onClick={() => setKeysOpen(true)}
            >
              Shortcuts
            </button>
          </div>
          <EditorTimeline
            segments={project.edit.segments}
            duration={project.duration}
            position={position}
            onSeek={seek}
            onTrim={(segments) => replaceEdit("segments", segments)}
          />
          <div className="xtools">
            <button
              type="button"
              className="button"
              title="Split at the playhead (S)"
              onClick={split}
            >
              Split at playhead
            </button>
            <button
              type="button"
              className="button"
              title="Delete the part under the playhead"
              disabled={currentSegment < 0 || parts <= 1}
              onClick={() => removeSegment(currentSegment)}
            >
              Delete this part
            </button>
            <button
              type="button"
              className="button"
              onClick={() => replaceEdit("segments", [[0, project.duration]])}
            >
              Restore all
            </button>
            <span className="grow" />
            <button
              type="button"
              className="button"
              disabled={saving}
              onClick={() => void removeSilences()}
            >
              Remove silences
            </button>
          </div>
          <p className="xhelp">
            Keeping {clock(kept)} of {clock(project.duration)}
            {parts > 1 ? ` in ${parts} parts` : ""}. Blue parts are kept; the gaps are cut and
            skipped when it plays. Click the bar to move the playhead, drag the ends of a part to
            trim it.
          </p>
        </div>
        <aside className="xpanel" aria-label="Edit">
          <nav className="xtabs" role="tablist" aria-label="Editor tools">
            {editorTabs.map(([id, label]) => (
              <button
                type="button"
                role="tab"
                aria-selected={tab === id}
                onClick={() => setTab(id)}
                key={id}
              >
                {label}
              </button>
            ))}
          </nav>
          {(error || notice) && (
            <div className={error ? "editor-alert editor-error" : "editor-alert"} role="status">
              {error || notice}
              <button
                type="button"
                aria-label="Dismiss"
                onClick={() => {
                  setError("");
                  setNotice("");
                }}
              >
                ×
              </button>
            </div>
          )}
          <div className="full-editor__tools">
            {tab === "cut" && (
              <div className="tool-sections">
                <section>
                  <h3>Exact times</h3>
                  <p>
                    The parts you keep, to the hundredth of a second. You can also drag the ends of
                    a part on the bar under the video.
                  </p>
                  <div className="segment-list">
                    {project.edit.segments.map(([start, end], index) => (
                      <div
                        className={currentSegment === index ? "is-current" : ""}
                        key={`${start}-${end}-${index}`}
                      >
                        <button
                          onClick={() => {
                            setPosition(start);
                            if (videoRef.current) videoRef.current.currentTime = start;
                          }}
                        >
                          {index + 1}
                        </button>
                        <label>
                          Start
                          <input
                            type="number"
                            min={0}
                            max={end - 0.05}
                            step="0.05"
                            value={start}
                            onChange={(event) =>
                              updateSegment(index, 0, Number(event.target.value))
                            }
                          />
                        </label>
                        <label>
                          End
                          <input
                            type="number"
                            min={start + 0.05}
                            max={project.duration}
                            step="0.05"
                            value={end}
                            onChange={(event) =>
                              updateSegment(index, 1, Number(event.target.value))
                            }
                          />
                        </label>
                        <span>{clock(end - start)}</span>
                        <button
                          aria-label={`Remove part ${index + 1}`}
                          onClick={() => removeSegment(index)}
                        >
                          ×
                        </button>
                      </div>
                    ))}
                  </div>
                </section>
                <section>
                  <h3>Playback speed</h3>
                  <div className="choice-row">
                    {[1, 1.1, 1.25, 1.5].map((speed) => (
                      <button
                        aria-pressed={project.edit.speed === speed}
                        onClick={() => replaceEdit("speed", speed)}
                        key={speed}
                      >
                        {speed}×
                      </button>
                    ))}
                  </div>
                </section>
              </div>
            )}
            {tab === "captions" && (
              <div className="tool-sections">
                <section>
                  <label className="switch">
                    <input
                      type="checkbox"
                      checked={captions.on}
                      onChange={(event) =>
                        replaceEdit("captions", { ...captions, on: event.target.checked })
                      }
                    />
                    Show captions on the video
                  </label>
                  <label className="switch">
                    <input
                      type="checkbox"
                      checked={captions.bleep !== false}
                      onChange={(event) =>
                        replaceEdit("captions", { ...captions, bleep: event.target.checked })
                      }
                    />
                    Beep bad words
                  </label>
                  <p>
                    {captions.bleep !== false
                      ? "Swearing gets a short, soft beep in the export and shows as c***** in the captions. Click a word below to beep or un-beep it."
                      : "Bad words are left as they are."}
                  </p>
                </section>
                <section>
                  <h3>Writing</h3>
                  <div className="seg" role="group" aria-label="How the words are written">
                    {[
                      ["roman", "Roman", "Hinglish / Roman Urdu"],
                      ["original", "As spoken", "The script it was said in"],
                      ["english", "English", "Translated by AI"],
                    ].map(([id, label, note]) => (
                      <button
                        type="button"
                        key={id}
                        aria-pressed={captions.script === id}
                        disabled={saving}
                        onClick={() => void setScript(id)}
                      >
                        {label}
                        <small>{note}</small>
                      </button>
                    ))}
                  </div>
                </section>
                <section>
                  <h3>Look</h3>
                  <CaptionLooks
                    value={captions.look}
                    onChange={(look) => replaceEdit("captions", { ...captions, look })}
                  />
                </section>
                <section>
                  <h3>Size and place</h3>
                  <Range
                    label="Height on the video"
                    value={captions.pos}
                    min={5}
                    max={95}
                    suffix="%"
                    onCommit={(value) => replaceEdit("captions", { ...captions, pos: value })}
                  />
                  <Range
                    label="Left or right"
                    value={captions.x}
                    min={5}
                    max={95}
                    suffix="%"
                    onCommit={(value) => replaceEdit("captions", { ...captions, x: value })}
                  />
                  <Range
                    label="Size"
                    value={captions.size}
                    min={50}
                    max={200}
                    suffix="%"
                    onCommit={(value) => replaceEdit("captions", { ...captions, size: value })}
                  />
                </section>
                <section>
                  <h3>Timing of every caption</h3>
                  <Range
                    label="Earlier or later"
                    value={Math.round((captions.offset ?? 0) * 100)}
                    min={-100}
                    max={100}
                    suffix="/100 s"
                    onCommit={(value) =>
                      replaceEdit("captions", { ...captions, offset: value / 100 })
                    }
                  />
                  <p>
                    Moves all the captions at once, up to a second. Use it when the words show a
                    little too early or too late.
                    {captions.offset ? (
                      <>
                        {" "}
                        <button
                          type="button"
                          className="link-button"
                          onClick={() => replaceEdit("captions", { ...captions, offset: 0 })}
                        >
                          Back to 0
                        </button>
                      </>
                    ) : null}
                  </p>
                </section>
                <section>
                  <h3>Transcript</h3>
                  <p>
                    Every caption line, as it shows on the video. Click a time to play it, click a
                    word to change it: type over it, or empty it to take it out.
                  </p>
                  <TranscriptEditor
                    words={project.words}
                    captions={captions}
                    onChange={(next) => replaceEdit("captions", next)}
                    onSeek={(seconds) => {
                      setPosition(seconds);
                      if (videoRef.current) videoRef.current.currentTime = seconds;
                    }}
                  />
                </section>
              </div>
            )}
            {tab === "crop" && (
              <div className="tool-sections">
                <section>
                  <h3>Shape</h3>
                  <div className="aspect-grid">
                    {[
                      ["original", "Original"],
                      ["9:16", "Vertical"],
                      ["1:1", "Square"],
                      ["4:5", "Portrait"],
                      ["16:9", "Wide"],
                      ["split", "Facecam split"],
                    ].map(([id, label]) => (
                      <button
                        aria-pressed={project.edit.crop.aspect === id}
                        onClick={() => replaceEdit("crop", { ...project.edit.crop, aspect: id })}
                        key={id}
                      >
                        <i className={`aspect-${id.replace(":", "-")}`} />
                        <b>{label}</b>
                      </button>
                    ))}
                  </div>
                </section>
                <section>
                  <h3>Frame the picture</h3>
                  <Range
                    label="Across"
                    value={Math.round(project.edit.crop.x * 100)}
                    min={0}
                    max={100}
                    suffix="%"
                    onCommit={(value) =>
                      replaceEdit("crop", { ...project.edit.crop, x: value / 100 })
                    }
                  />
                  <Range
                    label="Up and down"
                    value={Math.round(project.edit.crop.y * 100)}
                    min={0}
                    max={100}
                    suffix="%"
                    onCommit={(value) =>
                      replaceEdit("crop", { ...project.edit.crop, y: value / 100 })
                    }
                  />
                  {project.edit.crop.aspect === "9:16" && (
                    <label className="switch">
                      <input
                        type="checkbox"
                        checked={!!project.edit.crop.follow}
                        onChange={(event) =>
                          replaceEdit("crop", {
                            ...project.edit.crop,
                            follow: event.target.checked,
                          })
                        }
                      />
                      Follow the speaker
                    </label>
                  )}
                </section>
              </div>
            )}
            {tab === "text" && (
              <div className="tool-sections">
                <section>
                  <div className="section-title">
                    <div>
                      <h3>Titles and text</h3>
                      <p>Place text over a chosen part of the video.</p>
                    </div>
                    <button className="button editor-button" onClick={addText}>
                      Add text
                    </button>
                  </div>
                  {project.edit.texts.map((text, index) => (
                    <div className="text-editor" key={text.id}>
                      <textarea
                        value={text.text}
                        maxLength={160}
                        onChange={(event) => updateText(index, { text: event.target.value })}
                        onBlur={commitTexts}
                      />
                      <div className="field-grid">
                        <label>
                          From
                          <input
                            type="number"
                            value={text.s}
                            step="0.1"
                            onChange={(event) =>
                              updateText(index, { s: Number(event.target.value) })
                            }
                            onBlur={commitTexts}
                          />
                        </label>
                        <label>
                          To
                          <input
                            type="number"
                            value={text.e}
                            step="0.1"
                            onChange={(event) =>
                              updateText(index, { e: Number(event.target.value) })
                            }
                            onBlur={commitTexts}
                          />
                        </label>
                        <label>
                          Style
                          <select
                            value={text.style}
                            onChange={(event) => {
                              updateText(index, {
                                style: event.target.value as TextOverlay["style"],
                              });
                              window.setTimeout(commitTexts);
                            }}
                          >
                            <option value="outline">Outline</option>
                            <option value="box">Box</option>
                            <option value="plain">Plain</option>
                          </select>
                        </label>
                        <label>
                          Colour
                          <input
                            type="color"
                            value={text.color}
                            onChange={(event) => updateText(index, { color: event.target.value })}
                            onBlur={commitTexts}
                          />
                        </label>
                      </div>
                      <Range
                        label="Size"
                        value={text.size}
                        min={24}
                        max={300}
                        onCommit={(value) => {
                          updateText(index, { size: value });
                          window.setTimeout(commitTexts);
                        }}
                      />
                      <button
                        className="text-danger"
                        onClick={() =>
                          replaceEdit(
                            "texts",
                            project.edit.texts.filter((_, item) => item !== index),
                          )
                        }
                      >
                        Remove text
                      </button>
                    </div>
                  ))}
                  {!project.edit.texts.length && (
                    <p className="editor-empty">No text overlays yet.</p>
                  )}
                </section>
              </div>
            )}
            {tab === "audio" && (
              <div className="tool-sections">
                <section>
                  <h3>Voice and sound</h3>
                  <label className="editor-field">
                    Voice
                    <select
                      value={project.edit.audio}
                      onChange={(event) => replaceEdit("audio", event.target.value)}
                    >
                      <option value="original">Original voice</option>
                      {Object.entries(project.dubs || {})
                        .filter(([, dub]) => dub.status === "ready")
                        .map(([lang, dub]) => (
                          <option value={`dub:${lang}`} key={lang}>
                            {dub.name || lang} dub
                          </option>
                        ))}
                    </select>
                  </label>
                  <Range
                    label="Volume"
                    value={sound.volume}
                    min={0}
                    max={200}
                    suffix="%"
                    onCommit={(value) => replaceEdit("sound", { ...sound, volume: value })}
                  />
                  <label className="switch">
                    <input
                      type="checkbox"
                      checked={sound.clean}
                      onChange={(event) =>
                        replaceEdit("sound", { ...sound, clean: event.target.checked })
                      }
                    />
                    Clean up the sound
                  </label>
                  <Range
                    label="Sound fade in"
                    value={sound.fade_in}
                    min={0}
                    max={5}
                    step={0.1}
                    suffix="s"
                    onCommit={(value) => replaceEdit("sound", { ...sound, fade_in: value })}
                  />
                  <Range
                    label="Sound fade out"
                    value={sound.fade_out}
                    min={0}
                    max={5}
                    step={0.1}
                    suffix="s"
                    onCommit={(value) => replaceEdit("sound", { ...sound, fade_out: value })}
                  />
                </section>
                <section>
                  <h3>Background music</h3>
                  <input
                    type="file"
                    accept="audio/*,video/*"
                    onChange={(event) => void uploadAsset("music", event.target.files?.[0])}
                  />
                  {project.assets?.music && (
                    <>
                      <label className="switch">
                        <input
                          type="checkbox"
                          checked={project.edit.music.on}
                          onChange={(event) =>
                            replaceEdit("music", {
                              ...project.edit.music,
                              on: event.target.checked,
                            })
                          }
                        />
                        Use {project.edit.music.name || "music"}
                      </label>
                      <Range
                        label="Music volume"
                        value={project.edit.music.volume}
                        min={0}
                        max={100}
                        suffix="%"
                        onCommit={(value) =>
                          replaceEdit("music", { ...project.edit.music, volume: value })
                        }
                      />
                      <label className="switch">
                        <input
                          type="checkbox"
                          checked={project.edit.music.duck}
                          onChange={(event) =>
                            replaceEdit("music", {
                              ...project.edit.music,
                              duck: event.target.checked,
                            })
                          }
                        />
                        Dip under speech
                      </label>
                    </>
                  )}
                </section>
              </div>
            )}
            {tab === "look" && (
              <div className="tool-sections">
                <section>
                  <h3>Picture</h3>
                  <Range
                    label="Brightness"
                    value={picture.brightness}
                    min={-100}
                    max={100}
                    onCommit={(value) => replaceEdit("picture", { ...picture, brightness: value })}
                  />
                  <Range
                    label="Contrast"
                    value={picture.contrast}
                    min={-100}
                    max={100}
                    onCommit={(value) => replaceEdit("picture", { ...picture, contrast: value })}
                  />
                  <Range
                    label="Colour"
                    value={picture.saturation}
                    min={-100}
                    max={100}
                    onCommit={(value) => replaceEdit("picture", { ...picture, saturation: value })}
                  />
                  <label className="switch">
                    <input
                      type="checkbox"
                      checked={picture.flip}
                      onChange={(event) =>
                        replaceEdit("picture", { ...picture, flip: event.target.checked })
                      }
                    />
                    Mirror picture
                  </label>
                  <label className="editor-field">
                    Turn
                    <select
                      value={picture.rotate}
                      onChange={(event) =>
                        replaceEdit("picture", { ...picture, rotate: Number(event.target.value) })
                      }
                    >
                      <option value={0}>No turn</option>
                      <option value={90}>90°</option>
                      <option value={180}>180°</option>
                      <option value={270}>270°</option>
                    </select>
                  </label>
                  <Range
                    label="Fade in"
                    value={project.edit.fade.in}
                    min={0}
                    max={5}
                    step={0.1}
                    suffix="s"
                    onCommit={(value) => replaceEdit("fade", { ...project.edit.fade, in: value })}
                  />
                  <Range
                    label="Fade out"
                    value={project.edit.fade.out}
                    min={0}
                    max={5}
                    step={0.1}
                    suffix="s"
                    onCommit={(value) => replaceEdit("fade", { ...project.edit.fade, out: value })}
                  />
                </section>
                <section>
                  <h3>Logo or watermark</h3>
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    onChange={(event) => void uploadAsset("logo", event.target.files?.[0])}
                  />
                  {project.assets?.logo && (
                    <>
                      <label className="switch">
                        <input
                          type="checkbox"
                          checked={project.edit.logo.on}
                          onChange={(event) =>
                            replaceEdit("logo", { ...project.edit.logo, on: event.target.checked })
                          }
                        />
                        Show logo
                      </label>
                      <label className="editor-field">
                        Corner
                        <select
                          value={project.edit.logo.corner}
                          onChange={(event) =>
                            replaceEdit("logo", {
                              ...project.edit.logo,
                              corner: event.target.value,
                            })
                          }
                        >
                          <option value="tl">Top left</option>
                          <option value="tr">Top right</option>
                          <option value="bl">Bottom left</option>
                          <option value="br">Bottom right</option>
                        </select>
                      </label>
                      <Range
                        label="Logo size"
                        value={project.edit.logo.size}
                        min={5}
                        max={40}
                        suffix="%"
                        onCommit={(value) =>
                          replaceEdit("logo", { ...project.edit.logo, size: value })
                        }
                      />
                      <Range
                        label="Opacity"
                        value={project.edit.logo.opacity}
                        min={10}
                        max={100}
                        suffix="%"
                        onCommit={(value) =>
                          replaceEdit("logo", { ...project.edit.logo, opacity: value })
                        }
                      />
                    </>
                  )}
                </section>
              </div>
            )}
            {tab === "dub" && (
              <div className="tool-sections">
                <section>
                  <h3>Dub this video</h3>
                  {!settings?.can_dub ? (
                    <p className="editor-note">
                      {settings?.why_dub || "Dubbing is not available."}
                    </p>
                  ) : (
                    <>
                      <p>Choose a language and voice. The price is shown before anything starts.</p>
                      <label className="editor-field">
                        Language
                        <select
                          value={dubLang}
                          onChange={(event) => {
                            setDubLang(event.target.value);
                            setQuote(null);
                          }}
                        >
                          <option value="">Choose language…</option>
                          {settings.languages
                            .filter((language) => language.code !== project.lang)
                            .map((language) => (
                              <option value={language.code} key={language.code}>
                                {language.name}
                              </option>
                            ))}
                        </select>
                      </label>
                      <div className="choice-row">
                        {settings.can_premium && (
                          <button
                            aria-pressed={dubKind === "premium"}
                            onClick={() => setDubKind("premium")}
                          >
                            Premium · speaker’s voice
                          </button>
                        )}
                        {settings.can_fast && (
                          <button
                            aria-pressed={dubKind === "fast"}
                            onClick={() => setDubKind("fast")}
                          >
                            Fast · AI voice
                          </button>
                        )}
                      </div>
                      {dubKind === "fast" && (
                        <label className="editor-field">
                          Voice
                          <select value={voice} onChange={(event) => setVoice(event.target.value)}>
                            <option value="">Choose voice…</option>
                            {settings.voices.map((item) => (
                              <option value={item.id} key={item.id}>
                                {item.name}
                              </option>
                            ))}
                          </select>
                        </label>
                      )}
                      <button
                        className="button editor-button"
                        onClick={() => void loadQuote()}
                        disabled={!dubLang}
                      >
                        Check length
                      </button>
                      {activeQuote && (
                        <div className="quote-card">
                          <b>{activeQuote.minutes.toFixed(1)} edited minutes</b>
                          <button
                            className="button button--primary"
                            disabled={saving || (dubKind === "fast" && !voice)}
                            onClick={() => void startDub()}
                          >
                            Start dubbing
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </section>
                <section>
                  <h3>Dubs of this video</h3>
                  <div className="dub-list">
                    {Object.entries(project.dubs || {}).map(([lang, dub]) => (
                      <div key={lang}>
                        <span>
                          <b>{dub.name || lang}</b>
                          <small>
                            {dub.kind === "fast" ? "Fast voice" : "Premium voice"} · {dub.status}
                          </small>
                          {dub.error && <small className="editor-error">{dub.error}</small>}
                        </span>
                        {dub.status === "ready" && (
                          <>
                            <audio
                              controls
                              src={dub.audio || `/media/edit/${project.id}/dub-${lang}`}
                            />
                            <a
                              className="button editor-button"
                              href={`${dub.audio || `/media/edit/${project.id}/dub-${lang}`}?download=1`}
                              download
                            >
                              Download
                            </a>
                          </>
                        )}
                      </div>
                    ))}
                    {!Object.keys(project.dubs || {}).length && <p>No dubs yet.</p>}
                  </div>
                </section>
              </div>
            )}
            {tab === "export" && (
              <div className="tool-sections">
                <section>
                  <h3>Your video</h3>
                  <dl className="export-summary">
                    <div>
                      <dt>Length</dt>
                      <dd>{clock(project.length)}</dd>
                    </div>
                    <div>
                      <dt>Shape</dt>
                      <dd>{project.edit.crop.aspect}</dd>
                    </div>
                    <div>
                      <dt>Captions</dt>
                      <dd>{captions.on ? "On" : "Off"}</dd>
                    </div>
                    <div>
                      <dt>Voice</dt>
                      <dd>{project.edit.audio === "original" ? "Original" : "Dubbed"}</dd>
                    </div>
                  </dl>
                </section>
                <section>
                  <h3>MP4 video</h3>
                  {project.export.status === "rendering" ? (
                    <div className="editor-progress">
                      <span>
                        <b>Making the MP4</b>
                        <small>You can leave this page.</small>
                      </span>
                      <strong>{Math.round((project.export.progress || 0) * 100)}%</strong>
                      <i>
                        <b
                          style={{ width: `${Math.round((project.export.progress || 0) * 100)}%` }}
                        />
                      </i>
                    </div>
                  ) : project.export.status === "ready" && !project.export.stale ? (
                    <div className="editor-actions">
                      <a
                        className="button button--primary"
                        href={`${project.export.url || `/media/edit/${project.id}/export`}?download=1`}
                        download
                      >
                        Download MP4
                      </a>
                      <button
                        className="button editor-button"
                        onClick={() =>
                          void api(`/api/editor/${project.id}/save-clip`, {
                            method: "POST",
                            body: JSON.stringify({ export_at: project.export.t }),
                          }).then(() => setNotice("Saved as a new Library clip."))
                        }
                      >
                        Save to Library
                      </button>
                    </div>
                  ) : (
                    <button
                      className="button button--primary"
                      disabled={saving}
                      onClick={() => void exportVideo()}
                    >
                      Make MP4
                    </button>
                  )}
                  {project.export.error && <p className="editor-error">{project.export.error}</p>}
                </section>
                <section>
                  <h3>Captions file</h3>
                  <a
                    className="button editor-button"
                    href={`/api/editor/${project.id}/export-srt`}
                    onClick={async (event) => {
                      event.preventDefault();
                      const response = await fetch(`/api/editor/${project.id}/export`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        credentials: "same-origin",
                        body: JSON.stringify({ what: "srt" }),
                      });
                      const blob = await response.blob();
                      const anchor = document.createElement("a");
                      anchor.href = URL.createObjectURL(blob);
                      anchor.download = `${project.title}.srt`;
                      anchor.click();
                      window.setTimeout(() => URL.revokeObjectURL(anchor.href), 1000);
                    }}
                  >
                    Download SRT
                  </a>
                </section>
              </div>
            )}
          </div>
        </aside>
      </div>
      {keysOpen && (
        <Modal
          title="Keyboard shortcuts"
          onClose={() => setKeysOpen(false)}
          footer={
            <button
              className="button button--primary"
              type="button"
              data-autofocus
              onClick={() => setKeysOpen(false)}
            >
              Done
            </button>
          }
        >
          <dl className="xkeys">
            <dt>Space or K</dt>
            <dd>Play or pause</dd>
            <dt>S</dt>
            <dd>Split at the playhead</dd>
            <dt>Left or right arrow</dt>
            <dd>Back or forward 1 second (5 with Shift)</dd>
            <dt>Ctrl+Z</dt>
            <dd>Undo</dd>
            <dt>Ctrl+Shift+Z or Ctrl+Y</dt>
            <dd>Redo</dd>
          </dl>
        </Modal>
      )}
    </div>
  );
}
