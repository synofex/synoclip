import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { uploadProjectVideo } from "@/features/video-setup/upload";
import { Icon } from "@/layout/Icon";
import { api } from "@/shared/api/client";
import { Pager } from "@/shared/components/Pager";
import type { EditorIndex, EditorProject } from "@/features/video-editor/types";
import "@/features/video-editor/VideoEditor.css";
import { ask } from "@/shared/components/dialogs";

interface LibraryClip {
  job: string;
  clip: string;
  title: string;
  video?: string;
  cover?: string;
  length?: number;
  project?: string;
}

/** Library clips shown on one page of the editor's picker. */
const CLIPS_PER_PAGE = 5;

function duration(value: number) {
  const seconds = Math.max(0, Math.round(value || 0));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function ProjectHub() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [upload, setUpload] = useState<{ name: string; progress: number } | null>(null);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [clipPage, setClipPage] = useState(1);
  const index = useQuery({
    queryKey: ["editor-index"],
    queryFn: () => api<EditorIndex>("/api/editor"),
    refetchInterval: (query) =>
      query.state.data?.projects.some((project) =>
        ["fetching", "transcribing"].includes(project.status),
      )
        ? 3000
        : false,
  });
  const clips = useQuery({
    queryKey: ["editor-clips"],
    queryFn: () => api<{ clips: LibraryClip[] }>("/api/clips"),
  });
  const base = "/app/editor";
  const projects = index.data?.projects || [];

  const startLink = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!/^https?:\/\//i.test(url.trim())) {
      setError("Paste the full video link, starting with https://");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const project = await api<EditorProject>("/api/editor", {
        method: "POST",
        body: JSON.stringify({ url: url.trim() }),
      });
      navigate(`${base}/${project.id}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The project could not be started.");
    } finally {
      setBusy(false);
    }
  };

  const startUpload = async (file?: File) => {
    if (!file) return;
    setError("");
    setUpload({ name: file.name, progress: 0 });
    try {
      const result = await uploadProjectVideo<{ project: EditorProject }>(
        file,
        "edit",
        (progress) => setUpload({ name: file.name, progress }),
      );
      navigate(`${base}/${result.project.id}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The upload failed.");
      setUpload(null);
    }
  };

  const openClip = async (clip: LibraryClip) => {
    setBusy(true);
    setError("");
    try {
      const result = await api<{ project: EditorProject }>("/api/editor/from-clip", {
        method: "POST",
        body: JSON.stringify({ job: clip.job, clip: clip.clip }),
      });
      navigate(`${base}/${result.project.id}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The clip could not be opened.");
    } finally {
      setBusy(false);
    }
  };

  const remove = async (id: string, title: string) => {
    if (
      !(await ask({
        title: "Delete this project?",
        message: `“${title}” and all its edits and dubs are removed for good.`,
        confirmLabel: "Delete",
        danger: true,
      }))
    )
      return;
    await api(`/api/editor/${encodeURIComponent(id)}`, { method: "DELETE" });
    await queryClient.invalidateQueries({ queryKey: ["editor-index"] });
  };

  const visibleClips = (clips.data?.clips || []).filter((clip) =>
    `${clip.title} ${clip.video || ""}`.toLowerCase().includes(search.toLowerCase()),
  );
  // five Library clips a page
  const clipPages = Math.max(1, Math.ceil(visibleClips.length / CLIPS_PER_PAGE));
  const clipNow = Math.min(clipPage, clipPages);
  const shownClips = visibleClips.slice((clipNow - 1) * CLIPS_PER_PAGE, clipNow * CLIPS_PER_PAGE);

  return (
    <div className="project-hub">
      {index.data?.settings.can_edit === false ? (
        <div className="editor-note" role="alert">
          {index.data.settings.why_edit || "The video editor is not available."}
        </div>
      ) : (
        <section className="surface source-card">
          <div>
            <p className="eyebrow">New project</p>
            <h2>Edit a full video</h2>
            <p>
              Add a link or upload a video. Syno Clips prepares the transcript, preview and full
              editing timeline.
            </p>
          </div>
          <form onSubmit={(event) => void startLink(event)}>
            <label className="sr-only" htmlFor="editor-url">
              Video link
            </label>
            <input
              id="editor-url"
              type="url"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              placeholder="Paste a YouTube, Twitch, Kick, Bilibili or video link"
            />
            <button className="button button--primary" disabled={busy}>
              <Icon name="plus" /> {busy ? "Starting…" : "Start project"}
            </button>
            <button
              className="button editor-button"
              type="button"
              onClick={() => fileRef.current?.click()}
              disabled={!!upload}
            >
              <Icon name="editor" /> Upload
            </button>
            <input
              ref={fileRef}
              type="file"
              accept="video/*"
              hidden
              onChange={(event) => void startUpload(event.target.files?.[0])}
            />
          </form>
          {upload && (
            <div className="editor-progress" role="status">
              <span>
                <b>{upload.name}</b>
                <small>{upload.progress < 100 ? "Uploading" : "Preparing project"}</small>
              </span>
              <strong>{upload.progress}%</strong>
              <i>
                <b style={{ width: `${upload.progress}%` }} />
              </i>
            </div>
          )}
          {error && (
            <p className="editor-error" role="alert">
              {error}
            </p>
          )}
        </section>
      )}

      <section className="project-section">
        <header>
          <div>
            <p className="eyebrow">Workspace</p>
            <h2>Your projects</h2>
          </div>
        </header>
        {index.isLoading && <div className="editor-empty">Loading projects…</div>}
        {index.isError && (
          <div className="editor-empty editor-error">
            Could not load projects. <button onClick={() => void index.refetch()}>Try again</button>
          </div>
        )}
        {!index.isLoading && !projects.length && (
          <div className="editor-empty">
            <Icon name="library" />
            <b>No projects yet</b>
            <span>Your projects will appear here.</span>
          </div>
        )}
        <div className="project-list">
          {projects.map((project) => (
            <article className="surface project-row" key={project.id}>
              <Link className="project-thumb" to={`${base}/${project.id}`}>
                {project.thumb ? <img src={project.thumb} alt="" /> : <Icon name="library" />}
                {project.duration > 0 && <span>{duration(project.duration)}</span>}
              </Link>
              <div>
                <Link to={`${base}/${project.id}`}>
                  <h3>{project.title || "Untitled video"}</h3>
                </Link>
                <p>
                  {project.status === "ready"
                    ? `${duration(project.length || project.kept)} edited · ${Object.keys(project.dubs || {}).length} dubs`
                    : project.status === "error"
                      ? project.error || "This project could not be prepared."
                      : `${project.status === "fetching" ? "Getting video" : "Writing transcript"} · ${Math.round((project.progress || 0) * 100)}%`}
                </p>
              </div>
              <Link className="button editor-button" to={`${base}/${project.id}`}>
                {project.status === "ready" ? "Open editor" : "View progress"}
              </Link>
              <button
                className="editor-icon-button"
                type="button"
                aria-label={`Delete ${project.title}`}
                onClick={() => void remove(project.id, project.title)}
              >
                <Icon name="close" />
              </button>
            </article>
          ))}
        </div>
      </section>

      <section className="project-section library-picker">
        <header>
          <div>
            <p className="eyebrow">Reuse your work</p>
            <h2>Choose a Library clip</h2>
          </div>
          <input
            type="search"
            aria-label="Search Library clips"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setClipPage(1);
            }}
            placeholder="Search clips"
          />
        </header>
        <p>Open a finished clip as a project to change its cuts, captions, crop, sound or dub.</p>
        <div className="project-list">
          {shownClips.map((clip) => (
            <article className="surface project-row" key={`${clip.job}-${clip.clip}`}>
              <span className="project-thumb">
                {clip.cover ? <img src={clip.cover} alt="" /> : <Icon name="library" />}
                {clip.length ? <span>{duration(clip.length)}</span> : null}
              </span>
              <div>
                <h3>{clip.title || "Untitled clip"}</h3>
                <p>{clip.video ? `From ${clip.video}` : "Library clip"}</p>
              </div>
              <button
                className="button editor-button"
                disabled={busy}
                onClick={() => void openClip(clip)}
              >
                {clip.project ? "Open" : "Edit"}
              </button>
            </article>
          ))}
          {clips.data && !visibleClips.length && (
            <div className="editor-empty">No Library clips match your search.</div>
          )}
        </div>
        <Pager
          page={clipNow}
          pages={clipPages}
          total={visibleClips.length}
          size={CLIPS_PER_PAGE}
          label="Pages of Library clips"
          onPage={setClipPage}
        />
      </section>
    </div>
  );
}
