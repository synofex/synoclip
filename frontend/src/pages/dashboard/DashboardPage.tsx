import { PlatformLogo } from "@/shared/components/PlatformLogo";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { openAddStreamer } from "@/features/streamers/AddStreamerDialog";
import { VideoComposer } from "@/features/video-setup/VideoComposer";
import { Icon } from "@/layout/Icon";
import { api } from "@/shared/api/client";
import type {
  JobSummary,
  OverviewCreator,
  OverviewDay,
  OverviewPost,
  OverviewResponse,
} from "@/shared/api/types";
import { useAppState } from "@/state/AppStateProvider";
import { useHandle } from "@/shared/channelName";
import "@/pages/dashboard/DashboardPage.css";

const number = new Intl.NumberFormat(undefined, {
  notation: "compact",
  maximumFractionDigits: 1,
});

function compact(value: number) {
  return number.format(value || 0);
}

function safeExternalUrl(value?: string) {
  if (!value) return "";
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : "";
  } catch {
    return "";
  }
}

interface ChecklistStep {
  title: string;
  help: string;
  done: boolean;
  label: string;
  href: string;
  optional?: boolean;
}

function SetupChecklist() {
  const { snapshot } = useAppState();
  const steps: ChecklistStep[] = [
    {
      title: "Generate your first clips",
      help: "Paste a link above and finish the clip setup.",
      done: snapshot.jobs.length > 0,
      label: "Paste a link",
      href: "#composer-video-link",
    },
    {
      title: "Connect where you post",
      help: "Connect YouTube, Instagram, TikTok, Facebook or Bilibili.",
      done: snapshot.publishingAccounts.length > 0,
      label: "Connect",
      href: "/app/settings/integrations",
    },
    {
      title: "Clip a streamer automatically",
      help: "Add a streamer so live streams can be captured and clipped.",
      done: snapshot.creators.length > 0,
      label: "Add streamer",
      href: "/app/creators/new/setup",
      optional: true,
    },
  ];
  if (snapshot.creators.length) {
    steps.push({
      title: "Turn on auto-capture",
      help: "Start capturing when one of your streamers goes live.",
      done: snapshot.creators.some((creator) => creator.auto_watch),
      label: "Streamer settings",
      href: `/app/creators/${encodeURIComponent(snapshot.creators[0].id)}/setup`,
      optional: true,
    });
  }
  const required = steps.filter((step) => !step.optional);
  const done = required.filter((step) => step.done).length;
  if (required.every((step) => step.done)) return null;

  return (
    <section
      className="dashboard-section setup-checklist surface"
      aria-labelledby="setup-checklist-title"
    >
      <header className="section-heading">
        <div>
          <p className="eyebrow">Getting started</p>
          <h2 id="setup-checklist-title">Finish setting up</h2>
        </div>
        <span>
          {done} of {required.length} essentials done
        </span>
      </header>
      <div className="setup-checklist__rows">
        {steps.map((step) => (
          <div className={`setup-step${step.done ? " is-done" : ""}`} key={step.title}>
            <span className="setup-step__mark" aria-hidden="true">
              {step.done ? "✓" : ""}
            </span>
            <div>
              <strong>
                {step.optional && <small>For streamers</small>}
                {step.title}
              </strong>
              <span>{step.done ? "Done" : step.help}</span>
            </div>
            {!step.done && <StepLink href={step.href}>{step.label}</StepLink>}
          </div>
        ))}
      </div>
    </section>
  );
}

function InProgress({ jobs }: { jobs: JobSummary[] }) {
  const active = jobs.filter((job) =>
    ["queued", "running", "cancelling"].includes(job.status ?? ""),
  );
  if (!active.length) return null;
  return (
    <section className="dashboard-section" aria-labelledby="in-progress-title">
      <header className="section-heading">
        <h2 id="in-progress-title">In progress</h2>
        <Link to="/app/videos">Open Library</Link>
      </header>
      <div className="progress-list surface">
        {active.map((job) => {
          const progress = Math.max(0, Math.min(100, Math.round((job.progress ?? 0) * 100)));
          return (
            <Link className="progress-row" to="/app/videos" key={job.id}>
              <span className="progress-row__thumb">
                {job.thumb ? (
                  <img src={`/media/${job.id}/thumb.jpg`} alt="" />
                ) : (
                  <Icon name="library" />
                )}
              </span>
              <span className="progress-row__body">
                <strong>{job.title || job.source?.name || "Video"}</strong>
                <span>
                  {job.status === "queued" ? "Waiting its turn" : job.stage || "Processing video"}
                </span>
                <span className="progress-track">
                  <i style={{ width: `${progress}%` }} />
                </span>
              </span>
              <b>{progress}%</b>
            </Link>
          );
        })}
      </div>
    </section>
  );
}

function ActivityChart({ days }: { days: OverviewDay[] }) {
  const width = 720;
  const height = 220;
  const left = 34;
  const bottom = 28;
  const top = 12;
  const chartHeight = height - top - bottom;
  const peak = Math.max(1, ...days.map((day) => Math.max(day.clips, day.posted)));
  const step = Math.max(1, Math.ceil(peak / 4));
  const ceiling = step * 4;
  const cell = (width - left) / Math.max(days.length, 1);
  const bar = Math.max(3, Math.min(14, (cell - 8) / 2));
  const y = (value: number) => top + chartHeight * (1 - value / ceiling);
  const empty = days.every((day) => !day.clips && !day.posted);

  return (
    <svg
      className="activity-chart"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label="Clips made and published per day for the last 14 days"
    >
      {[0, 1, 2, 3, 4].map((line) => (
        <g key={line}>
          <line x1={left} x2={width} y1={y(line * step)} y2={y(line * step)} />
          <text x={left - 8} y={y(line * step) + 4} textAnchor="end">
            {line * step}
          </text>
        </g>
      ))}
      {days.map((day, index) => {
        const center = left + index * cell + cell / 2;
        const label = new Date(`${day.day}T12:00:00`).toLocaleDateString(undefined, {
          day: "numeric",
          month: "short",
        });
        return (
          <g key={day.day}>
            <title>{`${label}: ${day.clips} clips made, ${day.posted} published`}</title>
            <rect
              className="activity-chart__made"
              x={center - bar - 1}
              y={y(day.clips)}
              width={bar}
              height={Math.max(0, (chartHeight * day.clips) / ceiling)}
              rx="3"
            />
            <rect
              className="activity-chart__posted"
              x={center + 1}
              y={y(day.posted)}
              width={bar}
              height={Math.max(0, (chartHeight * day.posted) / ceiling)}
              rx="3"
            />
            {index % 2 === (days.length - 1) % 2 && (
              <text x={center} y={height - 7} textAnchor="middle">
                {index === days.length - 1 ? "Today" : label}
              </text>
            )}
          </g>
        );
      })}
      {empty && (
        <text
          className="activity-chart__empty"
          x={(width + left) / 2}
          y={top + chartHeight / 2}
          textAnchor="middle"
        >
          No clips in the last 14 days yet
        </text>
      )}
    </svg>
  );
}

function ActivityPanel({ overview }: { overview: OverviewResponse }) {
  const totals = overview.creators.reduce(
    (all, creator) => ({
      earnings: all.earnings + creator.earnings,
      queued: all.queued + creator.queued,
      failed: all.failed + creator.failed,
      clipsToday: all.clipsToday + creator.clips_today,
      postedToday: all.postedToday + creator.posted_today,
    }),
    {
      earnings: 0,
      queued: 0,
      failed: 0,
      clipsToday: 0,
      postedToday: 0,
    },
  );
  const made = overview.daily.reduce((sum, day) => sum + day.clips, 0);
  const posted = overview.daily.reduce((sum, day) => sum + day.posted, 0);
  // Views on the clips published in these 14 days. The creators' own "views" is every post ever made, which is
  // not "last 14 days" and made this number far too high.
  const views = overview.daily.reduce((sum, day) => sum + (day.views || 0), 0);
  const showEarnings = totals.earnings > 0;

  return (
    <section className="dashboard-panel surface" aria-labelledby="activity-title">
      <header className="dashboard-panel__header">
        <div>
          <p className="eyebrow">Performance</p>
          <h2 id="activity-title">Last 14 days</h2>
        </div>
        <p>
          Today: {totals.clipsToday} made, {totals.postedToday} published
          {totals.failed ? `, ${totals.failed} failed` : ""}
        </p>
      </header>
      <div className="metric-strip">
        <div>
          <span>Clips made</span>
          <strong>{made}</strong>
        </div>
        <div>
          <span>Published</span>
          <strong>{posted}</strong>
        </div>
        <div title="Views so far on the clips published in the last 14 days">
          <span>Views</span>
          <strong>{compact(views)}</strong>
        </div>
        <div>
          <span>{showEarnings ? "Est. earnings" : "Scheduled"}</span>
          <strong>{showEarnings ? `$${totals.earnings.toFixed(2)}` : totals.queued}</strong>
        </div>
      </div>
      <div className="chart-legend">
        <span>
          <i />
          Clips made
        </span>
        <span>
          <i />
          Published
        </span>
      </div>
      <ActivityChart days={overview.daily} />
    </section>
  );
}

function postStatus(post: OverviewPost) {
  if (post.status === "posted") return ["Published", "ok"];
  if (post.status === "failed") return ["Failed", "bad"];
  if (post.status === "posting") return ["Publishing", "run"];
  if (post.status === "held") return ["Held back", "warn"];
  if (post.waiting) return [post.needs_action ? "Needs a fix" : "Waiting", "warn"];
  return [
    new Date(post.due_at * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    }),
    "",
  ];
}

function PublishingPanel({ overview }: { overview: OverviewResponse }) {
  const { refreshSync, snapshot } = useAppState();
  const channel = useHandle();
  const queryClient = useQueryClient();
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");

  const refresh = async () => {
    await Promise.all([queryClient.invalidateQueries({ queryKey: ["overview"] }), refreshSync()]);
  };
  const togglePause = async () => {
    setWorking("pause");
    setError("");
    try {
      await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ paused: !overview.paused }),
      });
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not change publishing.");
    } finally {
      setWorking("");
    }
  };
  const postAction = async (post: OverviewPost, action: "cancel" | "retry") => {
    setWorking(post.id);
    setError("");
    try {
      await api(`/api/posts/${encodeURIComponent(post.id)}/${action}`, {
        method: "POST",
      });
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not update that post.");
    } finally {
      setWorking("");
    }
  };
  const canPause = overview.paused || overview.posts.some((post) => post.status === "scheduled");

  return (
    <section
      className="dashboard-panel publishing-panel surface"
      aria-labelledby="publishing-title"
    >
      <header className="dashboard-panel__header">
        <div>
          <p className="eyebrow">Up next</p>
          <h2 id="publishing-title">Publishing schedule</h2>
          {overview.paused && <p>Paused. Captures and clipping continue.</p>}
        </div>
        {canPause && (
          <button
            className={`button button--small${overview.paused ? " button--primary" : ""}`}
            type="button"
            disabled={working === "pause"}
            onClick={() => void togglePause()}
          >
            {overview.paused ? "Resume" : "Pause"}
          </button>
        )}
      </header>
      {error && (
        <p className="panel-error" role="alert">
          {error}
        </p>
      )}
      <div className="publishing-list">
        {overview.posts.length ? (
          overview.posts.map((post) => {
            const [label, tone] = postStatus(post);
            const external = safeExternalUrl(post.url);
            return (
              <article className="publishing-row" key={post.id}>
                <PlatformLogo platform={post.platform || ""} />
                <div className="publishing-row__content">
                  <div className="publishing-row__top">
                    <span>{channel(post.account_name)}</span>
                    <span className={`status-pill${tone ? ` status-pill--${tone}` : ""}`}>
                      {label}
                    </span>
                  </div>
                  <strong>
                    {external ? (
                      <a href={external} target="_blank" rel="noopener noreferrer">
                        {post.title}
                      </a>
                    ) : (
                      post.title
                    )}
                  </strong>
                  <small>
                    {post.creator_name || "No streamer"}
                    {post.views != null ? ` · ${post.views.toLocaleString()} views` : ""}
                  </small>
                  {post.problem && (
                    <p className="post-problem">
                      <strong>{post.problem.title}</strong>
                      <span>{post.problem.why}</span>
                    </p>
                  )}
                  {!post.problem && post.error && <p className="post-problem">{post.error}</p>}
                </div>
                <div className="publishing-row__actions">
                  {post.status === "scheduled" && post.waiting && (
                    <button
                      type="button"
                      disabled={working === post.id}
                      onClick={() => void postAction(post, "retry")}
                    >
                      Try now
                    </button>
                  )}
                  {post.status === "scheduled" && (
                    <button
                      type="button"
                      disabled={working === post.id}
                      onClick={() => void postAction(post, "cancel")}
                    >
                      Cancel
                    </button>
                  )}
                  {(post.status === "failed" || post.status === "held") && (
                    <button
                      type="button"
                      disabled={working === post.id}
                      onClick={() => void postAction(post, "retry")}
                    >
                      {post.status === "held" ? "Post anyway" : "Retry"}
                    </button>
                  )}
                </div>
              </article>
            );
          })
        ) : (
          <div className="publishing-empty">
            <Icon name="schedule" />
            <strong>Nothing scheduled yet</strong>
            <span>Open a clip in Library and choose Schedule.</span>
            {snapshot.publishingAccounts.length === 0 && (
              <Link to="/app/settings/integrations">Connect an account</Link>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function StreamerState({ creator }: { creator: OverviewCreator }) {
  const labels = {
    recording: "Capturing",
    waiting: "Standing by",
    idle: "Idle",
  } as const;
  return (
    <span className={`status-pill status-pill--${creator.state}`}>{labels[creator.state]}</span>
  );
}

/** Streamers shown at first, and how many more each "See more" adds. */
const STREAMERS_STEP = 5;

function Streamers({ creators }: { creators: OverviewCreator[] }) {
  const [shown, setShown] = useState(STREAMERS_STEP);
  const rest = creators.length - shown;
  // the channel's own picture, once it has been saved for the channel the streamer records (as the original does)
  const { snapshot } = useAppState();
  const pics = new Map<string, string>();
  for (const c of snapshot.creators)
    if (c.profile?.pic && c.profile.channel === c.channel)
      pics.set(
        c.id,
        `/api/creators/${encodeURIComponent(c.id)}/avatar?v=${Math.round(c.profile.at ?? 0)}`,
      );
  return (
    <section className="dashboard-section" aria-labelledby="streamers-title">
      <header className="section-heading">
        <h2 id="streamers-title">Streamers</h2>
        <button className="button button--small" type="button" onClick={openAddStreamer}>
          Add streamer
        </button>
      </header>
      <div className="streamer-list surface">
        {creators.length ? (
          creators.slice(0, shown).map((creator) => {
            const details = [
              `${creator.clips_today} today`,
              `${creator.posted_today} published`,
              `${compact(creator.views)} views`,
              creator.autopost ? "auto-publish on" : "auto-publish off",
              creator.queued ? `${creator.queued} scheduled` : "",
              creator.failed ? `${creator.failed} failed` : "",
            ]
              .filter(Boolean)
              .join(" · ");
            return (
              <Link
                className="streamer-row"
                to={`/app/creators/${encodeURIComponent(creator.id)}`}
                key={creator.id}
              >
                <span className="streamer-avatar">
                  {pics.has(creator.id) ? (
                    <img src={pics.get(creator.id)} alt="" />
                  ) : (
                    creator.name.charAt(0).toUpperCase()
                  )}
                </span>
                <span>
                  <strong>{creator.name}</strong>
                  <small>{details}</small>
                </span>
                <StreamerState creator={creator} />
                {creator.earnings > 0 && <b>${creator.earnings.toFixed(2)}</b>}
              </Link>
            );
          })
        ) : (
          <div className="streamer-empty">
            <strong>No streamers yet</strong>
            <span>
              Add one for each streamer you clip. Their channels, clips and posting accounts stay
              together.
            </span>
          </div>
        )}
        {creators.length > STREAMERS_STEP && (
          <div className="streamer-more">
            {rest > 0 ? (
              <button type="button" onClick={() => setShown((count) => count + STREAMERS_STEP)}>
                See more ({Math.min(rest, STREAMERS_STEP)} of {rest} more)
              </button>
            ) : (
              <button type="button" onClick={() => setShown(STREAMERS_STEP)}>
                Show fewer
              </button>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function DashboardSkeleton() {
  return (
    <div className="dashboard-skeleton" aria-label="Loading dashboard" aria-busy="true">
      <span />
      <span />
      <span />
    </div>
  );
}

function StepLink({ href, children }: { href: string; children: React.ReactNode }) {
  return href.startsWith("#") ? (
    <a className="button button--small" href={href}>
      {children}
    </a>
  ) : (
    <Link className="button button--small" to={href}>
      {children}
    </Link>
  );
}

export function DashboardPage() {
  const { snapshot } = useAppState();
  const queryClient = useQueryClient();
  const overview = useQuery({
    queryKey: ["overview"],
    queryFn: () => api<OverviewResponse>("/api/overview"),
    refetchInterval: 30_000,
  });

  useEffect(() => {
    if (snapshot.syncVersion) void queryClient.invalidateQueries({ queryKey: ["overview"] });
  }, [queryClient, snapshot.syncVersion]);

  const firstRun =
    snapshot.jobs.length === 0 && !snapshot.creators.some((creator) => creator.live_job);
  const content = useMemo(() => overview.data, [overview.data]);

  return (
    <div className="dashboard-page">
      <VideoComposer />
      <SetupChecklist />
      {overview.isLoading && <DashboardSkeleton />}
      {overview.isError && (
        <section className="surface dashboard-query-error">
          <strong>Dashboard details could not load</strong>
          <span>{overview.error.message}</span>
          <button
            className="button button--small"
            type="button"
            onClick={() => void overview.refetch()}
          >
            Try again
          </button>
        </section>
      )}
      {content && !firstRun && (
        <>
          <InProgress jobs={snapshot.jobs} />
          <div className="dashboard-grid">
            <ActivityPanel overview={content} />
            <PublishingPanel overview={content} />
          </div>
          <Streamers creators={content.creators} />
        </>
      )}
    </div>
  );
}
