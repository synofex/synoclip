import type { ReportDay } from "@/pages/reports/types";

const compactNumber = new Intl.NumberFormat(undefined, {
  notation: "compact",
  maximumFractionDigits: 1,
});

interface ReportChartProps {
  days: ReportDay[];
  field: "views" | "tokens";
  empty: string;
  ariaLabel: string;
}

export function ReportChart({ days, field, empty, ariaLabel }: ReportChartProps) {
  const width = 900;
  const height = 220;
  const left = 55;
  const top = 12;
  const bottom = 28;
  const chartHeight = height - top - bottom;
  const values = days.map((day) => day[field] ?? 0);
  const peak = Math.max(1, ...values);
  const ceiling = peak * 1.15;
  const cell = (width - left) / Math.max(days.length, 1);
  const bar = Math.max(2, Math.min(14, cell - 5));
  const y = (value: number) => top + chartHeight * (1 - value / ceiling);
  const labelEvery = Math.max(1, Math.round(days.length / 6));

  return (
    <div className="report-chart-scroll">
      <svg className="report-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={ariaLabel}>
        {[0, 1, 2, 3].map((line) => {
          const value = (ceiling * line) / 3;
          return (
            <g key={line}>
              <line x1={left} x2={width} y1={y(value)} y2={y(value)} />
              <text x={left - 8} y={y(value) + 4} textAnchor="end">{compactNumber.format(Math.round(value))}</text>
            </g>
          );
        })}
        {days.map((day, index) => {
          const value = day[field] ?? 0;
          const center = left + index * cell + cell / 2;
          const label = new Date(`${day.day}T12:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short" });
          const count = field === "views" ? day.posts ?? 0 : day.calls ?? 0;
          return (
            <g key={day.day}>
              <title>{`${label}: ${value.toLocaleString()} ${field} from ${count} ${field === "views" ? "posts" : "requests"}`}</title>
              <rect x={center - bar / 2} y={y(value)} width={bar} height={Math.max(0, chartHeight * value / ceiling)} rx="3" />
              {(days.length - 1 - index) % labelEvery === 0 && (
                <text x={center} y={height - 7} textAnchor="middle">{index === days.length - 1 ? "Today" : label}</text>
              )}
            </g>
          );
        })}
        {values.every((value) => value === 0) && (
          <text className="report-chart__empty" x={(width + left) / 2} y={top + chartHeight / 2} textAnchor="middle">{empty}</text>
        )}
      </svg>
    </div>
  );
}

export function HorizontalBars({ rows, empty = "Nothing yet." }: { rows: Array<[string, number, number]>; empty?: string }) {
  const total = Math.max(1, rows.reduce((sum, row) => sum + row[1], 0));
  if (!rows.length) return <p className="report-empty report-empty--small">{empty}</p>;
  return (
    <div className="report-bars">
      {rows.map(([label, value, calls]) => (
        <div className="report-bar" key={label}>
          <div><strong>{label}</strong><span>{compactNumber.format(value)} tokens · {calls.toLocaleString()} {calls === 1 ? "request" : "requests"}</span></div>
          <span className="report-bar__track"><i style={{ width: `${Math.max(2, value / total * 100)}%` }} /></span>
        </div>
      ))}
    </div>
  );
}
