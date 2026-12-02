import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api } from "@/shared/api/client";
import type { EditorIndex, EditorProject } from "@/features/video-editor/types";
import "@/features/video-editor/VideoEditor.css";

function clock(value: number) {
  const seconds = Math.max(0, Math.round(value || 0));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function DubbingPage() {
  const navigate = useNavigate();
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const index = useQuery({
    queryKey: ["editor-index"],
    queryFn: () => api<EditorIndex>("/api/editor"),
    refetchInterval: (query) =>
      query.state.data?.projects.some(
        (project) =>
          ["fetching", "transcribing"].includes(project.status) ||
          Object.values(project.dubs || {}).some((dub) =>
            ["queued", "dubbing"].includes(dub.status),
          ),
      )
        ? 3000
        : false,
  });

  const add = async (event: React.FormEvent) => {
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
      navigate(`/app/dubbing/${project.id}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The video could not be added.");
    } finally {
      setBusy(false);
    }
  };

  const dubbed = (index.data?.projects || []).filter(
    (project) => Object.keys(project.dubs || {}).length,
  );
  return (
    <div className="project-hub dubbing-home">
      {!index.data?.settings.can_dub && index.data && (
        <div className="editor-note">
          {index.data.settings.why_dub || "Dubbing is not available."}
        </div>
      )}
      <section className="surface dubbing-hero">
        <div>
          <p className="eyebrow">Translate the whole video</p>
          <h2>Dub a project</h2>
          <p>
            Choose a prepared project, or add a video link. Cut silences first, then choose Premium
            speaker cloning or a faster AI voice.
          </p>
        </div>
        <form onSubmit={(event) => void add(event)}>
          <label className="sr-only" htmlFor="dub-url">
            Video link
          </label>
          <input
            id="dub-url"
            type="url"
            value={url}
            onChange={(event) => setUrl(event.target.value)}
            placeholder="Paste a video link"
          />
          <button className="button button--primary" disabled={busy}>
            {busy ? "Adding…" : "Add video"}
          </button>
        </form>
        {error && <p className="editor-error">{error}</p>}
      </section>
      <section className="project-section">
        <header>
          <div>
            <p className="eyebrow">Ready to dub</p>
            <h2>Choose a project</h2>
          </div>
        </header>
        <div className="project-list">
          {(index.data?.projects || []).map((project) => (
            <article className="surface project-row" key={project.id}>
              <span className="project-thumb">
                {project.thumb && <img src={project.thumb} alt="" />}
                <span>{clock(project.length || project.duration)}</span>
              </span>
              <div>
                <h3>{project.title}</h3>
                <p>
                  {project.status === "ready"
                    ? `${project.lang ? `Spoken in ${project.lang} · ` : ""}${Object.keys(project.dubs || {}).length} dubs`
                    : project.status === "error"
                      ? project.error
                      : `${project.status} · ${Math.round((project.progress || 0) * 100)}%`}
                </p>
              </div>
              <Link className="button editor-button" to={`/app/dubbing/${project.id}`}>
                {project.status === "ready" ? "Choose language" : "View progress"}
              </Link>
            </article>
          ))}
          {index.data && !index.data.projects.length && (
            <div className="editor-empty">
              Add your first video above, or open a Library clip in the full editor.
            </div>
          )}
        </div>
      </section>
      <section className="project-section">
        <header>
          <div>
            <p className="eyebrow">Recent output</p>
            <h2>Dubbed videos</h2>
          </div>
        </header>
        <div className="dubbed-grid">
          {dubbed.flatMap((project) =>
            Object.entries(project.dubs || {}).map(([lang, dub]) => (
              <article className="surface dub-card" key={`${project.id}-${lang}`}>
                <span className={`dub-status dub-status--${dub.status}`}>{dub.status}</span>
                <h3>{project.title}</h3>
                <p>
                  {dub.name || lang} · {dub.kind === "fast" ? "Fast AI voice" : "Premium voice"}
                </p>
                {dub.status === "ready" ? (
                  <div>
                    <audio controls src={dub.audio || `/media/edit/${project.id}/dub-${lang}`} />
                    <a
                      className="button editor-button"
                      href={`${dub.audio || `/media/edit/${project.id}/dub-${lang}`}?download=1`}
                      download
                    >
                      Download audio
                    </a>
                  </div>
                ) : (
                  <Link to={`/app/dubbing/${project.id}`}>View progress</Link>
                )}
              </article>
            )),
          )}
          {index.data && !dubbed.length && (
            <div className="editor-empty">Dubs you create will appear here.</div>
          )}
        </div>
      </section>
    </div>
  );
}
