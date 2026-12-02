import { useQuery } from "@tanstack/react-query";

import { HorizontalBars, ReportChart } from "@/pages/reports/ReportChart";
import type { UsageResponse } from "@/pages/reports/types";
import { api } from "@/shared/api/client";
import { useAppState } from "@/state/AppStateProvider";
import "@/pages/reports/Reports.css";

const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
function when(seconds: number) {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function UsagePage() {
  const { snapshot } = useAppState();
  const usage = useQuery({
    queryKey: ["usage"],
    queryFn: () => api<UsageResponse>("/api/usage"),
    refetchInterval: 60_000,
  });

  if (usage.isPending)
    return (
      <div className="report-loading" aria-label="Loading AI activity">
        {Array.from({ length: 5 }, (_, index) => (
          <span key={index} />
        ))}
      </div>
    );
  if (usage.isError || !usage.data)
    return (
      <div className="report-error surface">
        <span>
          {usage.error instanceof Error ? usage.error.message : "Could not load AI activity."}
        </span>
        <button className="button button--primary" onClick={() => void usage.refetch()}>
          Try again
        </button>
      </div>
    );
  const data = usage.data;

  return (
    <div className="report-page usage-page">
      <section className="report-intro">
        <div>
          <p className="eyebrow">Account usage</p>
          <h2>AI activity and token use</h2>
          <p>
            See the requests Syno Clips made while finding moments, writing text and preparing your
            videos.
          </p>
        </div>
      </section>
      {!data.ready && (
        <div className="ai-warning" role="status">
          {snapshot.status?.user?.is_admin
            ? "No AI engine is connected, so moments are picked by loudness. Connect one under Settings."
            : "No AI engine is connected on this server yet, so the loudest moments are picked."}
        </div>
      )}
      <section className="report-metrics" aria-label="AI usage totals">
        <article className="report-metric surface">
          <span>AI engine</span>
          <strong>{data.ready ? data.provider || "Ready" : "Not set up"}</strong>
          <small>{data.ready && data.model ? data.model : "Engine"}</small>
        </article>
        <article className="report-metric surface">
          <span>Requests today</span>
          <strong>{(data.today_calls || 0).toLocaleString()}</strong>
          <small>Since midnight</small>
        </article>
        <article className="report-metric surface">
          <span>Tokens today</span>
          <strong>{compact.format(data.today_tokens || 0)}</strong>
          <small>Input and output</small>
        </article>
        <article className="report-metric surface">
          <span>Requests overall</span>
          <strong>{(data.calls_total || 0).toLocaleString()}</strong>
          <small>All recorded activity</small>
        </article>
        <article className="report-metric surface">
          <span>Tokens overall</span>
          <strong>{compact.format(data.tokens_total || 0)}</strong>
          <small>
            {data.tokens_in_total != null
              ? `${compact.format(data.tokens_in_total)} in · ${compact.format(data.tokens_out_total || 0)} out`
              : "All recorded activity"}
          </small>
        </article>
      </section>

      <section className="report-card surface">
        <header>
          <div>
            <h2>Daily token use</h2>
            <p>Past 30 days.</p>
          </div>
        </header>
        <ReportChart
          days={data.daily || []}
          field="tokens"
          empty="No AI used in the last 30 days"
          ariaLabel="AI tokens used per day for the last 30 days"
        />
      </section>
      <div className="report-grid">
        <section className="report-card surface">
          <header>
            <div>
              <h2>By task</h2>
              <p>All time</p>
            </div>
          </header>
          <HorizontalBars rows={data.by_purpose || []} />
        </section>
        <section className="report-card surface">
          <header>
            <div>
              <h2>By streamer</h2>
              <p>All time</p>
            </div>
          </header>
          <HorizontalBars rows={data.by_creator || []} />
        </section>
      </div>
      <section className="report-card surface">
        <header>
          <div>
            <h2>Latest requests</h2>
            <p>The latest {(data.recent || []).length} AI calls</p>
          </div>
        </header>
        {data.recent?.length ? (
          <div className="usage-table-wrap">
            <table className="usage-table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>What</th>
                  <th>Streamer</th>
                  <th>Video</th>
                  <th>Tokens</th>
                </tr>
              </thead>
              <tbody>
                {data.recent.map((item, index) => (
                  <tr key={`${item.t}:${item.purpose}:${index}`}>
                    <td>{when(item.t)}</td>
                    <td>{item.purpose}</td>
                    <td>{item.creator_name || "None"}</td>
                    <td>{item.where || ""}</td>
                    <td>{(item.tokens || 0).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="report-empty">No AI calls yet.</p>
        )}
      </section>
    </div>
  );
}
