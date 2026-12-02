import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { ReportChart } from "@/pages/reports/ReportChart";
import type { AnalyticsRank, AnalyticsResponse } from "@/pages/reports/types";
import { api } from "@/shared/api/client";
import { PlatformLogo } from "@/shared/components/PlatformLogo";
import { useAppState } from "@/state/AppStateProvider";
import "@/pages/reports/Reports.css";

const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
const ranges = [
  [7, "7 days"],
  [30, "30 days"],
  [90, "90 days"],
  [365, "A year"],
] as const;
const platformNames: Record<string, string> = {
  youtube: "YouTube",
  instagram: "Instagram",
  tiktok: "TikTok",
  facebook: "Facebook",
  bilibili: "Bilibili",
};
const platformColors: Record<string, string> = {
  youtube: "#ff0033",
  instagram: "#c13584",
  tiktok: "#171717",
  facebook: "#1877f2",
  bilibili: "#00aeec",
};

/** Every ranking shows its top five. */
const TOP = 5;

function platformName(value: string) {
  return platformNames[value] ?? value;
}
function safeExternalUrl(value?: string) {
  if (!value) return "";
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}

function RankList({
  rows,
  empty,
  video,
}: {
  rows: AnalyticsRank[];
  empty: string;
  video?: boolean;
}) {
  const shown = rows.slice(0, TOP);
  const top = Math.max(1, ...shown.map((row) => row.views));
  if (!rows.length) return <p className="report-empty report-empty--small">{empty}</p>;
  return (
    <>
      <ol className="report-rank">
        {shown.map((row, index) => (
          <li key={row.id}>
            <span className="report-rank__number">{index + 1}</span>
            <span className="report-rank__body">
              <span className="report-rank__top">
                <strong>{row.name}</strong>
                <span>{compact.format(row.views)} views</span>
              </span>
              <span className="report-track">
                <i style={{ width: `${Math.max(2, (row.views / top) * 100)}%` }} />
              </span>
              <small>
                {video && row.studio ? `${row.studio} · ` : ""}
                {row.clips} {row.clips === 1 ? "clip" : "clips"} · {compact.format(row.per_clip)}{" "}
                per clip
              </small>
            </span>
          </li>
        ))}
      </ol>
      {rows.length > TOP && (
        <p className="report-more">
          Top {TOP} of {rows.length}
        </p>
      )}
    </>
  );
}

export function AnalyticsPage() {
  const [days, setDays] = useState(30);
  const { snapshot } = useAppState();
  const report = useQuery({
    queryKey: ["analytics", days],
    queryFn: () => api<AnalyticsResponse>(`/api/views?days=${days}`),
    refetchInterval: 120_000,
  });

  if (report.isPending)
    return (
      <div className="report-loading" aria-label="Loading analytics">
        {Array.from({ length: 5 }, (_, index) => (
          <span key={index} />
        ))}
      </div>
    );
  if (report.isError || !report.data)
    return (
      <div className="report-error surface">
        <span>
          {report.error instanceof Error ? report.error.message : "Could not load analytics."}
        </span>
        <button className="button button--primary" onClick={() => void report.refetch()}>
          Try again
        </button>
      </div>
    );

  const data = report.data;
  const social = [
    ["views", "Total views"],
    ["likes", "Total likes"],
    ["comments", "Total comments"],
    ["followers", "Followers and subscribers"],
  ] as const;
  const platforms = data.platforms.filter((platform) => platform.posts || platform.views);
  // the connected publishing accounts, counted by platform for the tenth card
  const accounts = snapshot.publishingAccounts;
  const perPlatform = Object.keys(platformNames)
    .map(
      (key) =>
        [
          key,
          accounts.filter((account) =>
            String(account.platform || account.label || "")
              .toLowerCase()
              .includes(key),
          ).length,
        ] as const,
    )
    .filter(([, count]) => count > 0);

  return (
    <div className="report-page analytics-page">
      <section className="report-intro">
        <div>
          <p className="eyebrow">Published performance</p>
          <h2>See what earns attention</h2>
          <p>Views collected from the accounts where Syno Clips published your clips.</p>
        </div>
        <div className="report-range" role="group" aria-label="Analytics time range">
          {ranges.map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={days === value}
              onClick={() => setDays(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </section>

      <section className="report-metrics social-metrics" aria-label="Social totals">
        {social.map(([key, label]) => {
          const stat = data.engagement[key];
          return (
            <article className="report-metric surface" key={key}>
              <span>{label}</span>
              <strong className={stat?.value == null ? "is-waiting" : ""}>
                {stat?.value == null ? "—" : stat.value.toLocaleString()}
              </strong>
              <small>
                {stat?.reported
                  ? `${stat.reported} of ${stat.total} ${key === "followers" ? "accounts" : "posts"} reported`
                  : "Waiting for platform data"}
              </small>
            </article>
          );
        })}
        <article className="report-metric surface">
          <span>Accounts connected</span>
          <strong>{accounts.length}</strong>
          <small>
            {accounts.length ? (
              perPlatform.map(([key, count]) => `${platformName(key)} ${count}`).join(" · ")
            ) : (
              <Link to="/app/settings/integrations">Connect an account</Link>
            )}
          </small>
        </article>
      </section>

      <section className="report-metrics" aria-label={`Totals for the last ${data.days} days`}>
        <article className="report-metric surface">
          <span>Views</span>
          <strong>{compact.format(data.totals.views)}</strong>
          <small>Across published posts</small>
        </article>
        <article className="report-metric surface">
          <span>Clips posted</span>
          <strong>{data.totals.clips.toLocaleString()}</strong>
          <small>Distinct clips</small>
        </article>
        <article className="report-metric surface">
          <span>Posts</span>
          <strong>{data.totals.posts.toLocaleString()}</strong>
          <small>Across every account</small>
        </article>
        <article className="report-metric surface">
          <span>Views per clip</span>
          <strong>{compact.format(data.totals.per_clip)}</strong>
          <small>Average performance</small>
        </article>
        <article className="report-metric surface">
          <span>From live streams</span>
          <strong>{compact.format(data.totals.live_views)}</strong>
          <small>{compact.format(data.totals.upload_views)} from videos</small>
        </article>
      </section>

      <section className="report-card surface">
        <header>
          <div>
            <h2>Views by posting day</h2>
            <p>Each post's current views, grouped by the day it went out.</p>
          </div>
        </header>
        <ReportChart
          days={data.daily}
          field="views"
          empty="No views counted in this time yet"
          ariaLabel={`Views by posting day for the last ${data.days} days`}
        />
      </section>

      <div className="report-grid">
        <section className="report-card surface">
          <header>
            <div>
              <h2>Top streamers</h2>
              <p>Most views first</p>
            </div>
          </header>
          <RankList rows={data.studios} empty="No posted clips in this time yet." />
        </section>
        <section className="report-card surface">
          <header>
            <div>
              <h2>By platform</h2>
              <p>Where the views come from</p>
            </div>
          </header>
          {platforms.length ? (
            <ul className="platform-list">
              {platforms.map((platform) => (
                <li key={platform.platform}>
                  <PlatformLogo platform={platform.platform} />
                  <span>
                    <strong>{platformName(platform.platform)}</strong>
                    <small>
                      {platform.posts} {platform.posts === 1 ? "post" : "posts"}
                    </small>
                  </span>
                  <span>
                    {platform.counted
                      ? `${compact.format(platform.views)} views`
                      : "Views not shared"}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="report-empty report-empty--small">Nothing posted in this time yet.</p>
          )}
        </section>
      </div>

      <div className="report-grid">
        <section className="report-card surface">
          <header>
            <div>
              <h2>Top live streams</h2>
              <p>Streams whose clips got the most views</p>
            </div>
          </header>
          <RankList
            rows={data.streams}
            video
            empty="No clips from live streams posted in this time."
          />
        </section>
        <section className="report-card surface">
          <header>
            <div>
              <h2>Top videos</h2>
              <p>Uploaded or linked videos</p>
            </div>
          </header>
          <RankList rows={data.videos} video empty="No clips from videos posted in this time." />
        </section>
      </div>

      <section className="report-card surface">
        <header>
          <div>
            <h2>Top clips</h2>
            <p>Views from every account each clip went to</p>
          </div>
        </header>
        {data.top_clips.length ? (
          <ol className="clip-rank">
            {data.top_clips.slice(0, TOP).map((clip, index) => (
              <li key={`${clip.job}:${clip.clip}`}>
                <Link
                  className="clip-rank__cover"
                  to={`/app/videos/${encodeURIComponent(clip.job)}/clips/${encodeURIComponent(clip.clip)}`}
                  aria-label={`Open clip: ${clip.title}`}
                >
                  {clip.cover ? <img src={clip.cover} alt="" loading="lazy" /> : <span>Clip</span>}
                  <b>{index + 1}</b>
                </Link>
                <span className="clip-rank__copy">
                  <strong>{clip.title}</strong>
                  <small>
                    {[clip.studio, clip.live ? "Live stream" : "Video"].filter(Boolean).join(" · ")}
                  </small>
                  <span className="clip-platforms">
                    {clip.posts.map((post, postIndex) => {
                      const href = safeExternalUrl(post.url);
                      const content = (
                        <>
                          <i
                            style={
                              { "--platform": platformColors[post.platform] } as React.CSSProperties
                            }
                          />
                          {platformName(post.platform)} ·{" "}
                          {post.views == null ? "—" : compact.format(post.views)}
                        </>
                      );
                      return href ? (
                        <a
                          href={href}
                          target="_blank"
                          rel="noreferrer"
                          key={`${post.platform}:${post.account}:${postIndex}`}
                        >
                          {content}
                        </a>
                      ) : (
                        <span key={`${post.platform}:${post.account}:${postIndex}`}>{content}</span>
                      );
                    })}
                  </span>
                </span>
                <strong className="clip-rank__views">
                  {compact.format(clip.views)}
                  <small>views</small>
                </strong>
              </li>
            ))}
          </ol>
        ) : (
          <p className="report-empty">
            No clips posted in this time yet. Publish clips from the Library, or switch on
            auto-posting in a streamer's settings.
          </p>
        )}
      </section>
      <p className="report-footnote">{data.updated}</p>
    </div>
  );
}
