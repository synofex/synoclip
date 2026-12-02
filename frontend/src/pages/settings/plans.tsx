import { useQuery } from "@tanstack/react-query";

import { api } from "@/shared/api/client";

interface UsageData {
  plan: string;
  unlimited: boolean;
  renews_at?: number;
  storage: Limit;
  streams: Limit & { hours?: number };
  videos_today: Limit;
  videos_month?: Limit;
  keep_days?: number;
}
interface Limit {
  now?: number;
  used?: number;
  cap: number | null;
}
function Loading({ query }: { query: { isPending: boolean; error: Error | null } }) {
  if (query.isPending) return <div className="settings-loading" />;
  if (query.error)
    return <div className="settings-notice settings-notice--bad">{query.error.message}</div>;
  return null;
}

function formatBytes(value: number) {
  if (!value) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(units.length - 1, Math.floor(Math.log(value) / Math.log(1024)));
  return `${(value / 1024 ** index).toFixed(index > 1 ? 1 : 0)} ${units[index]}`;
}
function UsageRow({
  label,
  value,
  cap,
  note,
  bytes,
}: {
  label: string;
  value: number;
  cap: number | null;
  note?: string;
  bytes?: boolean;
}) {
  const pct = cap ? Math.min(100, Math.round((value / cap) * 100)) : 0;
  const fmt = (number: number) => (bytes ? formatBytes(number) : number.toLocaleString());
  return (
    <div className="usage-row">
      <div>
        <strong>{label}</strong>
        <span>{cap ? `${fmt(value)} of ${fmt(cap)} · ${pct}%` : `${fmt(value)} · no limit`}</span>
      </div>
      {cap && (
        <span className={`usage-track${pct >= 90 ? " is-bad" : pct >= 80 ? " is-warn" : ""}`}>
          <i style={{ width: `${pct}%` }} />
        </span>
      )}
      {note && <small className="settings-help">{note}</small>}
    </div>
  );
}
export function PlanUsagePanel() {
  const query = useQuery({
    queryKey: ["settings", "plan-usage"],
    queryFn: () => api<UsageData>("/api/my-usage"),
  });
  if (!query.data) return <Loading query={query} />;
  const data = query.data;
  return (
    <section className="settings-section surface">
      <header>
        <p className="eyebrow">Limits</p>
        <h2>Usage</h2>
        <p>What this account uses: storage, live streams and videos.</p>
      </header>
      <div className="usage-list">
        <UsageRow
          label="Storage"
          value={data.storage.used || 0}
          cap={data.storage.cap}
          bytes
          note={
            data.keep_days ? `Videos are deleted ${data.keep_days} days after they are added.` : ""
          }
        />
        <UsageRow
          label="Live streams recording now"
          value={data.streams.now || 0}
          cap={data.streams.cap}
          note={data.streams.hours ? `Each stream can run up to ${data.streams.hours} hours.` : ""}
        />
        <UsageRow
          label="Videos in the last 24 hours"
          value={data.videos_today.now || 0}
          cap={data.videos_today.cap}
        />
        {data.videos_month?.cap && (
          <UsageRow
            label="Videos in the last 30 days"
            value={data.videos_month.now || 0}
            cap={data.videos_month.cap}
          />
        )}
      </div>
    </section>
  );
}
