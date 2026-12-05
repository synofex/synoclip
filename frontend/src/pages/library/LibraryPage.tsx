import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { Outlet, useNavigate } from "react-router-dom";

import { VideoComposer } from "@/features/video-setup/VideoComposer";
import { Icon } from "@/layout/Icon";
import {
  badWordCounts,
  clipKey,
  jobKey,
  selectedClips,
  splitSelection,
  zipIds,
} from "@/pages/library/selection";
import { api } from "@/shared/api/client";
import type { ClipSummary, JobSummary } from "@/shared/api/types";
import { SetupDialog } from "@/features/video-setup/SetupDialog";
import type { ClipOptions, DraftItem, WebcamDrafts } from "@/features/video-setup/types";
import { ConfirmModal, Modal } from "@/shared/components/Modal";
import { Thumb, useClipVotes, type Vote } from "@/features/votes/useClipVotes";
import { PlatformLogo } from "@/shared/components/PlatformLogo";
import { Pager } from "@/shared/components/Pager";
import { useAppState } from "@/state/AppStateProvider";
import { useHandle } from "@/shared/channelName";
import "@/pages/library/LibraryPage.css";

type Filter = "all" | "working" | "ready" | "failed";

/** Videos shown on one page of the Library. */
const PAGE_SIZE = 5;

function duration(seconds = 0) {
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = String(total % 60).padStart(2, "0");
  return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
}

function working(job: JobSummary) {
  return ["queued", "running", "cancelling"].includes(job.status || "");
}

function clipBusy(clip: ClipSummary) {
  return ["queued", "rendering"].includes(clip.status || "");
}

function clipUrl(job: JobSummary, clip: ClipSummary, download = false) {
  return `/media/${encodeURIComponent(job.id)}/${encodeURIComponent(clip.file || "")}${download ? "?download=1" : `?v=${clip.version || 0}`}`;
}

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

const POST_WORD: Record<string, string> = {
  posted: "Posted",
  scheduled: "Scheduled",
  posting: "Posting…",
  failed: "Failed",
  held: "On hold",
};

/** Under a clip: each account it was posted (or is waiting to be posted) to, with the platform's logo. */
function ClipPosts({ clip }: { clip: ClipSummary }) {
  const channel = useHandle();
  const posts = Object.entries(clip.posts ?? {}).filter(([, post]) => post.status !== "cancelled");
  if (!posts.length) return null;
  return (
    <ul className="library-posts" aria-label="Posted to">
      {posts.map(([id, post]) => {
        const status = post.status || "scheduled";
        const label = channel(post.account_name) || post.platform || "Account";
        const inner = (
          <>
            <PlatformLogo platform={post.platform || ""} />
            <span>{label}</span>
            <small>{POST_WORD[status] || status}</small>
          </>
        );
        return (
          <li key={id} className={`is-${status}`}>
            {status === "posted" && post.url && /^https?:\/\//i.test(post.url) ? (
              <a
                href={post.url}
                target="_blank"
                rel="noopener noreferrer"
                title={`Open on ${label}`}
              >
                {inner}
              </a>
            ) : (
              <div title={`${label} · ${POST_WORD[status] || status}`}>{inner}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function ToolIcon({ d }: { d: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={d} />
    </svg>
  );
}

function ClipCard({
  job,
  clip,
  onDelete,
  onEdit,
  selecting,
  checked,
  inherited,
  onToggle,
  vote,
  onVote,
}: {
  job: JobSummary;
  clip: ClipSummary;
  onDelete: () => void;
  onEdit: () => void;
  selecting: boolean;
  checked: boolean;
  /** The whole video is ticked, so this clip is covered already. */
  inherited: boolean;
  onToggle: () => void;
  vote: number;
  onVote: (value: 1 | -1) => void;
}) {
  const busy = clipBusy(clip);
  const seconds = clip.length ?? Math.max(0, (clip.end || 0) - (clip.start || 0));
  const name = clip.title || clip.hook || "clip";
  return (
    <article
      className={`library-clip${clip.kind === "reel" ? " is-reel" : ""}${checked || inherited ? " is-selected" : ""}`}
    >
      {selecting && (
        <label className="library-check library-check--clip">
          <input
            type="checkbox"
            checked={checked || inherited}
            disabled={busy || inherited}
            onChange={onToggle}
            aria-label={`Select ${name}`}
          />
        </label>
      )}
      <button
        className="library-clip__shot"
        type="button"
        onClick={onEdit}
        disabled={clip.status !== "done"}
        aria-label={`Preview ${name}`}
      >
        {clip.status === "done" && clip.cover ? (
          <img
            src={`/media/${encodeURIComponent(job.id)}/${encodeURIComponent(clip.cover)}?v=${clip.version || 0}`}
            alt=""
            loading="lazy"
          />
        ) : (
          <span className={`library-clip__making${clip.status === "error" ? " is-error" : ""}`}>
            {clip.status === "error"
              ? "Could not make this clip"
              : busy
                ? clip.bleep_job
                  ? "Adding beeps…"
                  : clip.status === "rendering"
                    ? "Making this clip…"
                    : "Waiting its turn"
                : "Clip preview"}
          </span>
        )}
        {clip.score ? <b className="library-clip__score">{clip.score}</b> : null}
        <b className="library-clip__time">{duration(seconds)}</b>
        {clip.kind === "reel" && <span className="library-clip__reel">Reel</span>}
      </button>
      <div className="library-clip__body">
        <strong>{clip.title || clip.hook || "Untitled clip"}</strong>
        {clip.error && <small className="library-error">{clip.error}</small>}
        <ClipPosts clip={clip} />
        <div>
          {clip.status === "done" && clip.file && (
            <a
              className="library-icon"
              href={clipUrl(job, clip, true)}
              title="Download"
              aria-label={`Download ${name}`}
            >
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.9"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M12 4v11m0 0-4-4m4 4 4-4M5 19h14" />
              </svg>
            </a>
          )}
          <span />
          {clip.status === "done" && clip.kind !== "reel" && (
            <span className="library-votes" role="group" aria-label="Rate this clip">
              <button
                type="button"
                className={vote === 1 ? "is-on is-up" : ""}
                aria-pressed={vote === 1}
                title="Good clip"
                aria-label="Good clip"
                onClick={() => onVote(1)}
              >
                <Thumb />
              </button>
              <button
                type="button"
                className={vote === -1 ? "is-on is-down" : ""}
                aria-pressed={vote === -1}
                title={vote === -1 ? "Marked as not good" : "Not a good clip"}
                aria-label="Not a good clip"
                onClick={() => onVote(-1)}
              >
                <Thumb down />
              </button>
            </span>
          )}
          {!busy && (
            <button
              type="button"
              className="library-icon is-danger"
              onClick={onDelete}
              title="Delete clip"
              aria-label={`Delete ${name}`}
            >
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.9"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M4 7h16M10 11v6m4-6v6M6 7l1 12a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1l1-12M9 7V4h6v3" />
              </svg>
            </button>
          )}
        </div>
      </div>
    </article>
  );
}

function JobCard({
  job,
  creatorName,
  onChanged,
  selecting,
  selected,
  onToggle,
  votes,
  onVote,
  canReel,
  onNotice,
}: {
  job: JobSummary;
  creatorName: string;
  onChanged: () => Promise<void>;
  selecting: boolean;
  selected: Set<string>;
  onToggle: (key: string) => void;
  votes: Record<string, Vote>;
  onVote: (job: JobSummary, clip: ClipSummary, value: 1 | -1) => void;
  canReel: boolean;
  onNotice: (text: string) => void;
}) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [confirm, setConfirm] = useState<
    null | { kind: "video" } | { kind: "clip"; clip: ClipSummary }
  >(null);
  const [reelOpen, setReelOpen] = useState(false);
  const [reelLength, setReelLength] = useState("30");
  const percent = Math.max(0, Math.min(100, Math.round((job.progress || 0) * 100)));
  const readyClips = (job.clips || []).filter((clip) => clip.status === "done" && clip.file);
  const reelSources = (job.clips || []).filter(
    (clip) => clip.status === "done" && clip.kind !== "reel",
  );
  const title = job.title || job.source?.name || "Video";
  const videoTicked = selected.has(jobKey(job.id));
  const cancel = async () => {
    setBusy("cancel");
    setError("");
    try {
      await api(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: "POST", body: "{}" });
      await onChanged();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not cancel this video.");
    } finally {
      setBusy("");
    }
  };
  const remove = async () => {
    if (!confirm) return;
    const target = confirm;
    setBusy("delete");
    setError("");
    try {
      await api(
        target.kind === "video"
          ? `/api/jobs/${encodeURIComponent(job.id)}`
          : `/api/jobs/${encodeURIComponent(job.id)}/clips/${encodeURIComponent(target.clip.id)}`,
        { method: "DELETE" },
      );
      setConfirm(null);
      await onChanged();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not delete this.");
      setConfirm(null);
    } finally {
      setBusy("");
    }
  };
  // "Regenerate" opens the same setup form as a newly pasted video, already filled with the choices this video was
  // made with, so they can be changed before it starts again as a new video. (An uploaded file is not kept for this.)
  const { snapshot } = useAppState();
  const [setupOpen, setSetupOpen] = useState(false);
  const link = job.source?.type === "url" ? job.source.url : "";
  const canRegenerate = Boolean(link);
  const again: DraftItem | null = link
    ? {
        id: job.id,
        kind: "link",
        url: link,
        state: "ready",
        preview: {
          title,
          uploader: job.uploader,
          thumb: job.thumb ? `/media/${encodeURIComponent(job.id)}/thumb.jpg` : undefined,
          duration: job.duration,
          is_live: false,
        },
      }
    : null;
  const startAgain = async (options: ClipOptions, webcams: WebcamDrafts) => {
    // a webcam box marked now, or the one this video was made with
    const webcam = webcams[job.id] ?? job.webcam;
    await api("/api/jobs", {
      method: "POST",
      body: JSON.stringify({
        url: link,
        options,
        creator: job.creator || "",
        ...(webcam ? { webcam } : {}),
      }),
    });
    setSetupOpen(false);
    onNotice("Making it again. The new video appears at the top of this list.");
    await onChanged();
  };
  const makeReel = async () => {
    setBusy("reel");
    setError("");
    try {
      await api(`/api/jobs/${encodeURIComponent(job.id)}/reel`, {
        method: "POST",
        body: JSON.stringify({ length: Number(reelLength) }),
      });
      setReelOpen(false);
      onNotice("Making the reel. It appears first in this video's clips.");
      await onChanged();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not start the reel.");
      setReelOpen(false);
    } finally {
      setBusy("");
    }
  };
  const downloadAll = () => {
    const ids = readyClips.map((clip) => `${job.id}.${clip.id}`);
    if (ids.length)
      window.location.assign(`/api/clips.zip?ids=${encodeURIComponent(ids.join(","))}`);
  };
  return (
    <section className={`library-job surface${videoTicked ? " is-selected" : ""}`}>
      <header className={`library-job__head${selecting ? " is-selecting" : ""}`}>
        {selecting && (
          <label className="library-check">
            <input
              type="checkbox"
              checked={videoTicked}
              disabled={working(job)}
              onChange={() => onToggle(jobKey(job.id))}
              aria-label={`Select ${title}`}
            />
          </label>
        )}
        <span className="library-job__thumb">
          {job.thumb ? (
            <img src={`/media/${encodeURIComponent(job.id)}/thumb.jpg`} alt="" loading="lazy" />
          ) : (
            <Icon name={job.source?.type === "file" ? "library" : "commercial"} />
          )}
          {job.duration ? <small>{duration(job.duration)}</small> : null}
        </span>
        <div className="library-job__title">
          <h2>{title}</h2>
          <p>
            {[
              creatorName,
              job.uploader,
              job.duration ? `${duration(job.duration)} long` : "",
              job.clips?.length
                ? `${job.clips.length} clip${job.clips.length === 1 ? "" : "s"}`
                : "",
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </div>
        <div className="library-job__actions">
          {working(job) ? (
            <>
              <span className="status-pill status-pill--run">
                {job.status === "queued"
                  ? "Queued"
                  : job.status === "cancelling"
                    ? "Cancelling"
                    : "Processing"}
              </span>
              {job.status !== "cancelling" && (
                <button
                  className="button button--small"
                  type="button"
                  disabled={busy === "cancel"}
                  onClick={() => void cancel()}
                >
                  Cancel
                </button>
              )}
            </>
          ) : (
            <>
              {job.status === "cancelled" && <span className="status-pill">Cancelled</span>}
              {canReel && reelSources.length >= 2 && (
                <button
                  className="library-tool"
                  type="button"
                  data-tip="Make reel"
                  aria-label="Make reel"
                  title="Join the best seconds of the best clips into one reel"
                  onClick={() => setReelOpen(true)}
                >
                  <ToolIcon d="M4 5h16v14H4zM4 9h16M4 15h16M9 5v14M15 5v14" />
                </button>
              )}
              {job.status !== "live" && (
                <button
                  className="library-tool"
                  type="button"
                  data-tip="Regenerate"
                  aria-label="Regenerate"
                  disabled={!canRegenerate}
                  title={
                    canRegenerate
                      ? "Set up this video again, from the same link"
                      : "An uploaded file can't be set up again here. Upload it again to start a new one."
                  }
                  onClick={() => setSetupOpen(true)}
                >
                  <ToolIcon d="M20 11a8 8 0 0 0-14.5-4M4 5v4h4M4 13a8 8 0 0 0 14.5 4M20 19v-4h-4" />
                </button>
              )}
              {readyClips.length > 0 && (
                <button
                  className="library-tool"
                  type="button"
                  data-tip="Download all"
                  aria-label="Download all"
                  onClick={downloadAll}
                >
                  <ToolIcon d="M12 4v11m0 0-4-4m4 4 4-4M5 19h14" />
                </button>
              )}
              <button
                className="library-tool is-danger"
                type="button"
                data-tip="Delete"
                disabled={busy === "delete"}
                onClick={() => setConfirm({ kind: "video" })}
                aria-label={`Delete ${title}`}
              >
                <ToolIcon d="M4 7h16M10 11v6m4-6v6M6 7l1 12a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1l1-12M9 7V4h6v3" />
              </button>
            </>
          )}
        </div>
      </header>
      {working(job) && (
        <div className="library-progress">
          <div>
            <i style={{ width: `${percent}%` }} />
          </div>
          <p>
            <span>{job.stage || "Processing video"}</span>
            <b>{percent}%</b>
          </p>
        </div>
      )}
      {job.status === "done" && !job.clips?.length && (
        <p className="library-note">
          {job.stage || "Done, but no clip-worthy moments were found."}
        </p>
      )}
      {job.error && (
        <p className="library-alert" role="alert">
          {job.error}
        </p>
      )}
      {job.ai?.note && <p className="library-note">{job.ai.note}</p>}
      {error && (
        <p className="library-alert" role="alert">
          {error}
        </p>
      )}
      {!!job.clips?.length && (
        <div className="library-clips">
          {job.clips.map((clip) => (
            <ClipCard
              job={job}
              clip={clip}
              key={clip.id}
              selecting={selecting}
              checked={selected.has(clipKey(job.id, clip.id))}
              inherited={videoTicked}
              onToggle={() => onToggle(clipKey(job.id, clip.id))}
              vote={votes[`${job.id}:${clip.id}`]?.vote ?? 0}
              onVote={(value) => onVote(job, clip, value)}
              onEdit={() =>
                navigate(
                  `/app/videos/${encodeURIComponent(job.id)}/clips/${encodeURIComponent(clip.id)}`,
                )
              }
              onDelete={() => setConfirm({ kind: "clip", clip })}
            />
          ))}
        </div>
      )}
      {confirm && (
        <ConfirmModal
          title={confirm.kind === "video" ? "Delete this video?" : "Delete this clip?"}
          message={
            confirm.kind === "video" ? (
              <>“{title}” and all of its clips are removed for good. This cannot be undone.</>
            ) : (
              <>
                “{confirm.clip.title || confirm.clip.hook || "This clip"}” is removed for good. The
                video and its other clips stay.
              </>
            )
          }
          confirmLabel={confirm.kind === "video" ? "Delete video" : "Delete clip"}
          danger
          busy={busy === "delete"}
          onConfirm={() => void remove()}
          onClose={() => setConfirm(null)}
        />
      )}
      {setupOpen && again && snapshot.status && (
        <SetupDialog
          items={[again]}
          creator={job.creator || ""}
          status={snapshot.status}
          accounts={snapshot.publishingAccounts}
          initial={job.options as Record<string, unknown> | undefined}
          onClose={() => setSetupOpen(false)}
          onCreate={startAgain}
        />
      )}
      {reelOpen && (
        <Modal
          title="Make a highlight reel"
          description="The best seconds of this video's best clips, joined into one reel. The strongest moment opens it, the rest follow in order, and one heading runs across the whole reel."
          busy={busy === "reel"}
          onClose={() => setReelOpen(false)}
          footer={
            <>
              <button
                className="button"
                type="button"
                onClick={() => setReelOpen(false)}
                disabled={busy === "reel"}
              >
                Cancel
              </button>
              <button
                className="button button--primary"
                type="button"
                data-autofocus
                onClick={() => void makeReel()}
                disabled={busy === "reel"}
              >
                {busy === "reel" ? "Starting…" : "Make the reel"}
              </button>
            </>
          }
        >
          <label className="modal__field">
            How long
            <select value={reelLength} onChange={(event) => setReelLength(event.target.value)}>
              <option value="30">About 30 seconds (4 moments)</option>
              <option value="45">About 45 seconds (5 moments)</option>
              <option value="60">About 60 seconds (6 moments)</option>
            </select>
          </label>
        </Modal>
      )}
    </section>
  );
}

export function LibraryPage() {
  const { snapshot, refreshSync, loadMoreJobs, can } = useAppState();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [moreBusy, setMoreBusy] = useState(false);
  const [page, setPage] = useState(1);
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulk, setBulk] = useState<null | "delete" | "beep">(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState("");
  const [notice, setNotice] = useState("");
  const [perRow, setPerRow] = useState(() => localStorage.getItem("syno.clipsPerRow") || "");
  const navigate = useNavigate();
  const {
    votes,
    rate,
    dialog: voteDialog,
  } = useClipVotes({
    onNotice: setNotice,
    onFixInEditor: (job, clip) =>
      navigate(`/app/videos/${encodeURIComponent(job.id)}/clips/${encodeURIComponent(clip.id)}`),
  });
  // Clips being made again for beeps: when they are all finished, say so (what the current app's toast does)
  const [watches, setWatches] = useState<Array<{ keys: string[]; on: boolean; fresh: boolean }>>(
    [],
  );
  const watchBeeps = (keys: string[], on: boolean) =>
    setWatches((current) => [...current, { keys, on, fresh: true }]);
  useEffect(() => {
    if (!watches.length) return;
    const find = (key: string) => {
      const [jobId, clipId] = key.split(":");
      return snapshot.jobs
        .find((job) => job.id === jobId)
        ?.clips?.find((clip) => clip.id === clipId);
    };
    const messages: Array<[string, boolean]> = [];
    const next = watches
      .map((watch) =>
        watch.fresh
          ? { ...watch, fresh: false, keys: watch.keys.filter((key) => find(key)?.bleep_job) }
          : watch,
      )
      .filter((watch) => {
        if (!watch.keys.length) return false;
        const clips = watch.keys.map(find).filter((clip): clip is ClipSummary => Boolean(clip));
        if (clips.some((clip) => clip.status === "queued" || clip.status === "rendering"))
          return true;
        const done = clips.filter((clip) => clip.status === "done").length;
        const bad = clips.length - done;
        if (done)
          messages.push([
            `${watch.on ? "Beeps added to" : "Beeps taken out of"} ${plural(done, "clip")}.${bad ? ` ${bad} could not be made: open ${bad === 1 ? "it" : "them"} to try again.` : ""}`,
            true,
          ]);
        else if (bad)
          messages.push([
            `${plural(bad, "clip")} could not be made again. Open ${bad === 1 ? "it" : "them"} to try again.`,
            false,
          ]);
        return false;
      });
    if (next.length !== watches.length || next.some((watch, index) => watch !== watches[index]))
      setWatches(next);
    if (messages.length) setNotice(messages.map(([text]) => text).join(" "));
  }, [snapshot.jobs, watches]);
  const creators = new Map(
    snapshot.creators.map((creator) => [creator.id, creator.name || "Streamer"]),
  );
  const jobs = useMemo(
    () =>
      snapshot.jobs.filter((job) => {
        if (job.kind === "post" && !job.editor_library) return false;
        const matches =
          !search.trim() ||
          `${job.title || ""} ${job.source?.name || ""} ${job.uploader || ""} ${job.creator ? creators.get(job.creator) || "" : ""}`
            .toLowerCase()
            .includes(search.trim().toLowerCase());
        if (!matches) return false;
        if (filter === "working") return working(job);
        if (filter === "ready")
          return (
            job.status === "done" && Boolean(job.clips?.some((clip) => clip.status === "done"))
          );
        if (filter === "failed")
          return Boolean(
            job.error ||
            job.status === "cancelled" ||
            job.clips?.some((clip) => clip.status === "error"),
          );
        return true;
      }),
    [creators, filter, search, snapshot.jobs],
  );
  // five videos a page; a search or filter that leaves fewer pages never leaves you on one that is not there
  const pages = Math.max(1, Math.ceil(jobs.length / PAGE_SIZE));
  const current = Math.min(page, pages);
  const visibleJobs = jobs.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE);
  const listTop = useRef<HTMLDivElement>(null);
  const goToPage = (next: number) => {
    setPage(next);
    listTop.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  };
  // no "load more" button: older videos are fetched in the background, one batch at a time
  const stuck = useRef(false);
  useEffect(() => {
    if (!snapshot.jobsMore || moreBusy || stuck.current) return;
    setMoreBusy(true);
    loadMoreJobs()
      .catch(() => {
        stuck.current = true;
      })
      .finally(() => setMoreBusy(false));
  }, [snapshot.jobsMore, moreBusy, loadMoreJobs]);

  const toggle = (key: string) =>
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else {
        next.add(key);
        // a ticked video covers all its clips, so those are not kept as separate ticks
        if (key.startsWith("j:"))
          for (const other of [...next])
            if (other.startsWith(`c:${key.slice(2)}:`)) next.delete(other);
      }
      return next;
    });
  const selectAll = () =>
    setSelected(
      new Set(
        jobs.filter((job) => !working(job) && job.status !== "live").map((job) => jobKey(job.id)),
      ),
    );
  const stopSelecting = () => {
    setSelecting(false);
    setSelected(new Set());
  };
  const closeBulk = () => {
    if (bulkBusy) return;
    setBulk(null);
    setBulkError("");
  };
  const { videos: pickedVideos, clips: pickedClips } = splitSelection(selected);
  const count = pickedVideos.length + pickedClips.length;
  const deleteSelected = async () => {
    setBulkBusy(true);
    setBulkError("");
    try {
      const result = await api<{ videos: number; clips: number; skipped?: number }>(
        "/api/bulk/delete",
        {
          method: "POST",
          body: JSON.stringify({ videos: pickedVideos, clips: pickedClips }),
        },
      );
      setNotice(
        `Deleted ${plural(result.videos, "video")} and ${plural(result.clips, "clip")}` +
          (result.skipped ? `. ${result.skipped} still being made were left alone.` : "."),
      );
      setBulk(null);
      stopSelecting();
      await refreshSync();
    } catch (caught) {
      setBulkError(caught instanceof Error ? caught.message : "Could not delete the selection.");
    } finally {
      setBulkBusy(false);
    }
  };
  const beepSelected = async (on: boolean) => {
    setBulkBusy(true);
    setBulkError("");
    try {
      const result = await api<{ message: string }>("/api/bulk/bleep", {
        method: "POST",
        body: JSON.stringify({ on, videos: pickedVideos, clips: pickedClips }),
      });
      setNotice(result.message);
      const keys = selectedClips(selected, snapshot.jobs).map(
        ({ job, clip }) => `${job.id}:${clip.id}`,
      );
      setBulk(null);
      stopSelecting();
      await refreshSync();
      watchBeeps(keys, on);
    } catch (caught) {
      setBulkError(caught instanceof Error ? caught.message : "Could not change the beeps.");
    } finally {
      setBulkBusy(false);
    }
  };
  const downloadSelected = () => {
    const ids = zipIds(selected, snapshot.jobs);
    if (ids.length)
      window.location.assign(`/api/clips.zip?ids=${encodeURIComponent(ids.join(","))}`);
    else setNotice("Nothing finished is selected yet.");
  };

  const words = badWordCounts(selected, snapshot.jobs);
  return (
    <div
      className={`library-page${perRow ? " has-cols" : ""}`}
      style={perRow ? ({ "--clips-cols": perRow } as React.CSSProperties) : undefined}
    >
      <VideoComposer compact />
      <header className="library-heading">
        <div>
          <p className="eyebrow">Your work</p>
          <h2>All videos and clips</h2>
          <p>Videos stay grouped with every clip made from them.</p>
        </div>
        <div className="library-search">
          <label className="sr-only" htmlFor="library-search">
            Search videos
          </label>
          <input
            id="library-search"
            type="search"
            placeholder="Search videos or streamers"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setPage(1);
            }}
          />
          <div role="group" aria-label="Filter videos">
            {(["all", "working", "ready", "failed"] as Filter[]).map((value) => (
              <button
                type="button"
                aria-pressed={filter === value}
                onClick={() => {
                  setFilter(value);
                  setPage(1);
                }}
                key={value}
              >
                {value === "all"
                  ? "All"
                  : value === "working"
                    ? "In progress"
                    : value === "ready"
                      ? "Ready"
                      : "Needs attention"}
              </button>
            ))}
          </div>
          <label className="library-perrow">
            Clips per row
            <select
              value={perRow}
              onChange={(event) => {
                setPerRow(event.target.value);
                localStorage.setItem("syno.clipsPerRow", event.target.value);
              }}
            >
              <option value="">Auto</option>
              {[3, 4, 5, 6, 7, 8].map((n) => (
                <option value={n} key={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          {jobs.length > 0 && (
            <button
              className="button button--small library-select-toggle"
              type="button"
              aria-pressed={selecting}
              onClick={() => (selecting ? stopSelecting() : setSelecting(true))}
            >
              {selecting ? "Done selecting" : "Select"}
            </button>
          )}
        </div>
      </header>
      {notice && (
        <div className="library-notice" role="status">
          <span>{notice}</span>
          <button type="button" aria-label="Dismiss" onClick={() => setNotice("")}>
            ✕
          </button>
        </div>
      )}
      <div className="library-list" ref={listTop}>
        {jobs.length ? (
          visibleJobs.map((job) => (
            <JobCard
              job={job}
              creatorName={job.creator ? creators.get(job.creator) || "" : ""}
              onChanged={refreshSync}
              selecting={selecting}
              selected={selected}
              onToggle={toggle}
              votes={votes}
              onVote={rate}
              canReel={can("reel")}
              onNotice={setNotice}
              key={job.id}
            />
          ))
        ) : (
          <div className="library-empty surface">
            <Icon name="library" />
            <h2>{snapshot.jobs.length ? "No videos match" : "No clips yet"}</h2>
            <p>
              {snapshot.jobs.length
                ? "Change the search or filter to see more videos."
                : "Paste a video link or upload a file above. Your clips appear here as they are made."}
            </p>
          </div>
        )}
      </div>
      <Pager
        page={current}
        pages={pages}
        total={jobs.length}
        size={PAGE_SIZE}
        label="Pages of videos"
        onPage={goToPage}
      />

      {selecting && (
        <div className="library-selectbar" role="region" aria-label="Selected videos and clips">
          <strong aria-live="polite">{count ? `${count} selected` : "Nothing selected"}</strong>
          <button className="button button--small" type="button" onClick={selectAll}>
            Select all videos
          </button>
          <button
            className="button button--small"
            type="button"
            disabled={!count}
            onClick={() => setSelected(new Set())}
          >
            Clear
          </button>
          <span className="library-selectbar__gap" />
          <button
            className="button button--small"
            type="button"
            disabled={!count}
            onClick={downloadSelected}
          >
            Download
          </button>
          <button
            className="button button--small"
            type="button"
            disabled={!count}
            onClick={() => setBulk("beep")}
          >
            Bad words…
          </button>
          <button
            className="button button--small button--danger"
            type="button"
            disabled={!count}
            onClick={() => setBulk("delete")}
          >
            Delete
          </button>
        </div>
      )}
      {bulk === "delete" && (
        <ConfirmModal
          title="Delete the selection?"
          message={
            <>
              This removes{" "}
              {[
                pickedVideos.length
                  ? `${plural(pickedVideos.length, "video")} with all their clips`
                  : "",
                pickedClips.length ? plural(pickedClips.length, "clip") : "",
              ]
                .filter(Boolean)
                .join(" and ")}{" "}
              for good. It cannot be undone.
            </>
          }
          confirmLabel="Delete"
          danger
          busy={bulkBusy}
          error={bulkError}
          onConfirm={() => void deleteSelected()}
          onClose={closeBulk}
        />
      )}
      {bulk === "beep" && (
        <Modal
          title={`Bad words in ${plural(words.clips, "clip")}`}
          description={
            (words.swearing
              ? `${words.swearing} of them ${words.swearing === 1 ? "has" : "have"} bad words${words.beeped ? `, ${words.beeped} already beeped` : ""}.`
              : "None of them has bad words we know of.") +
            " Each changed clip is made again, a few at a time. Clips without bad words stay as they are."
          }
          busy={bulkBusy}
          onClose={closeBulk}
          footer={
            <>
              <button className="button" type="button" onClick={closeBulk} disabled={bulkBusy}>
                Cancel
              </button>
              <button
                className="button"
                type="button"
                onClick={() => void beepSelected(false)}
                disabled={bulkBusy}
              >
                Stop beeping
              </button>
              <button
                className="button button--primary"
                type="button"
                data-autofocus
                onClick={() => void beepSelected(true)}
                disabled={bulkBusy}
              >
                Beep bad words
              </button>
            </>
          }
        >
          {bulkError && (
            <p className="modal__error" role="alert">
              {bulkError}
            </p>
          )}
        </Modal>
      )}
      {voteDialog}
      {/* the clip editor opens here, over the list, which stays where it was */}
      <Suspense fallback={null}>
        <Outlet />
      </Suspense>
    </div>
  );
}
