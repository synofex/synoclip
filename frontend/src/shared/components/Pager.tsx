import "./Pager.css";

/** The page numbers to show: the first, the last and the ones around the open page, with "…" for the gaps. */
export function pageWindow(current: number, pages: number): Array<number | "…"> {
  const wanted = new Set([1, pages, current - 1, current, current + 1]);
  const shown = [...wanted].filter((page) => page >= 1 && page <= pages).sort((a, b) => a - b);
  const out: Array<number | "…"> = [];
  shown.forEach((page, index) => {
    if (index && page - shown[index - 1] > 1) out.push("…");
    out.push(page);
  });
  return out;
}

interface PagerProps {
  page: number;
  pages: number;
  total: number;
  size: number;
  label: string;
  onPage: (page: number) => void;
}

/** Previous, numbered pages and Next, with a line saying which items are showing. */
export function Pager({ page, pages, total, size, label, onPage }: PagerProps) {
  if (pages <= 1) return null;
  const from = (page - 1) * size + 1;
  const to = Math.min(total, page * size);
  return (
    <nav className="pager" aria-label={label}>
      <span className="pager__range" aria-live="polite">
        {from}–{to} of {total}
      </span>
      <div className="pager__pages">
        <button type="button" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          Previous
        </button>
        {pageWindow(page, pages).map((item, index) =>
          item === "…" ? (
            <span className="pager__gap" key={`gap-${index}`} aria-hidden="true">
              …
            </span>
          ) : (
            <button
              type="button"
              key={item}
              aria-current={item === page ? "page" : undefined}
              aria-label={`Page ${item}`}
              className={item === page ? "is-current" : ""}
              onClick={() => onPage(item)}
            >
              {item}
            </button>
          ),
        )}
        <button type="button" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          Next
        </button>
      </div>
    </nav>
  );
}
