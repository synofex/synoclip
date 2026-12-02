import { useQuery } from "@tanstack/react-query";
import { type CSSProperties, useState } from "react";

import { api } from "@/shared/api/client";
import "./CaptionLooks.css";

export interface Look {
  id: string;
  name: string;
  font: string;
  size: number;
  text: string;
  spoken: string;
  upper?: boolean;
  outline: number;
  outline_color: string;
  effect?: string;
  effect_color?: string;
  group?: string;
  halo?: number;
  tile?: string | null;
  tile_round?: number;
  plate?: string | null;
  plate_opacity?: number;
  plate_r?: number;
  reveal?: string;
  spacing?: number;
  mine?: boolean;
}
export interface LooksResponse {
  ready: Look[];
  mine: Look[];
  default: string;
  fonts?: Array<{ name: string; file: string }>;
}

/** Every caption font is loaded from this server under its own name, once, the first time looks are shown. */
const loadedFonts = new Set<string>();
export function loadFonts(fonts: LooksResponse["fonts"]) {
  for (const font of fonts ?? []) {
    if (loadedFonts.has(font.name) || typeof FontFace === "undefined") continue;
    loadedFonts.add(font.name);
    document.fonts.add(new FontFace(font.name, `url(/fonts/${encodeURIComponent(font.file)})`));
  }
}

/** Looks are shown in the groups the server gives them (Clean, Bold, Boxed...), with a mine group last. */
export function groupLooks(looks: LooksResponse): Array<[string, Look[]]> {
  const groups = new Map<string, Look[]>();
  for (const look of looks.ready) {
    const name = look.group || "Ready-made";
    groups.set(name, [...(groups.get(name) ?? []), look]);
  }
  const mine = looks.mine ?? [];
  return [
    ...groups.entries(),
    ...(mine.length ? ([["Your looks", mine]] as Array<[string, Look[]]>) : []),
  ];
}

/**
 * A picture of one look, drawn the way the current app draws it: its font, outline, glow, the highlighted word's
 * pill or box, and the plate behind the line. The premium looks show three words with the middle one being said.
 */
export function LookPreview({ look }: { look: Look }) {
  const premium = Boolean(look.group) && look.group !== "Classic" && look.group !== "Mine";
  const base: CSSProperties = {
    fontFamily: `'${look.font}',sans-serif`,
    color: look.text,
    letterSpacing: look.spacing ? `${look.spacing / 8}px` : undefined,
  };
  if (premium) {
    const words = look.upper ? ["THE", "BEST", "PART"] : ["the", "best", "part"];
    const halo = look.halo
      ? `0 0 ${(look.halo * 0.35).toFixed(1)}px rgba(0,0,0,.9),0 0 ${(look.halo * 0.8).toFixed(1)}px rgba(0,0,0,.55)`
      : undefined;
    const size =
      Math.max(10, Math.min(16, look.size / 8.2)) *
      (look.upper ? 0.82 : 1) *
      (look.spacing ? 0.85 : 1);
    const plateOpacity = Math.round((255 * (look.plate_opacity ?? 75)) / 100)
      .toString(16)
      .padStart(2, "0");
    return (
      <span
        className="look-preview"
        style={{
          ...base,
          fontSize: size,
          textShadow: halo,
          WebkitTextStroke: look.outline
            ? `${Math.max(1, look.outline / 4).toFixed(1)}px ${look.outline_color}`
            : undefined,
          paintOrder: "stroke fill",
        }}
      >
        <span
          style={{
            display: "inline-block",
            ...(look.plate
              ? {
                  background: `${look.plate}${plateOpacity}`,
                  padding: ".28em .5em",
                  borderRadius: Math.round((look.plate_r || 22) / 6),
                }
              : {}),
          }}
        >
          {words[0]}&nbsp;
          <b
            style={{
              fontWeight: "inherit",
              color: look.spoken,
              ...(look.tile
                ? {
                    background: look.tile,
                    padding: ".04em .22em",
                    borderRadius: `${(((look.tile_round ?? 100) / 100) * 0.62).toFixed(2)}em`,
                    textShadow: "none",
                  }
                : {}),
            }}
          >
            {words[1]}
          </b>
          &nbsp;
          <i
            style={{
              fontStyle: "normal",
              ...(look.reveal === "dim"
                ? { opacity: 0.38 }
                : look.reveal === "build"
                  ? { visibility: "hidden" }
                  : {}),
            }}
          >
            {words[2]}
          </i>
        </span>
      </span>
    );
  }
  const words = look.upper ? ["CLIP", "THIS"] : ["Clip", "this"];
  const highlight: CSSProperties = {
    fontWeight: "inherit",
    color: look.spoken,
    ...(look.effect === "box"
      ? { background: look.effect_color, padding: "0 .28em", borderRadius: ".28em" }
      : {}),
    ...(look.effect === "glow"
      ? { textShadow: `0 0 8px ${look.effect_color},0 0 2px ${look.effect_color}` }
      : {}),
  };
  return (
    <span className="look-preview" style={{ ...base, fontSize: 14 }}>
      <span
        style={{
          display: "inline-block",
          ...(look.plate
            ? {
                background: look.plate,
                padding: ".3em .55em",
                borderRadius: ".4em",
                height: "auto",
              }
            : {}),
        }}
      >
        {words[0]}&nbsp;<b style={highlight}>{words[1]}</b>
      </span>
    </span>
  );
}

/**
 * Pictures of every caption look, in categories, with a small category menu; pick one to use it. The video editor
 * lets this fetch the looks; the clip editor passes the ones it already has as `data`.
 */
export function CaptionLooks({
  value,
  onChange,
  data,
}: {
  value: string;
  onChange: (id: string) => void;
  data?: LooksResponse | null;
}) {
  const [category, setCategory] = useState("");
  // categories the person folded away (all start open)
  const [folded, setFolded] = useState<string[]>([]);
  const query = useQuery({
    queryKey: ["looks"],
    queryFn: async () => {
      const result = await api<LooksResponse>("/api/looks");
      loadFonts(result.fonts);
      return result;
    },
    staleTime: 5 * 60_000,
    retry: 0,
    enabled: !data,
  });
  const looks = data ?? query.data;
  if (!looks && query.isLoading) return <p className="help">Loading the looks…</p>;
  if (!looks)
    return <p className="help">The looks could not be loaded. Your current look is kept.</p>;
  const groups = groupLooks(looks);
  const shown = category ? groups.filter(([name]) => name === category) : groups;
  return (
    <div className="look-groups">
      {groups.length > 1 && (
        <label className="look-filter">
          Category
          <select
            value={category}
            aria-label="Caption look category"
            onChange={(event) => setCategory(event.target.value)}
          >
            <option value="">All categories</option>
            {groups.map(([name, items]) => (
              <option value={name} key={name}>
                {name} ({items.length})
              </option>
            ))}
          </select>
        </label>
      )}
      {shown.map(([group, items]) => (
        <div key={group} className={folded.includes(group) ? "is-folded" : undefined}>
          <h4>
            <button
              type="button"
              className="look-group__toggle"
              aria-expanded={!folded.includes(group)}
              onClick={() =>
                setFolded((current) =>
                  current.includes(group)
                    ? current.filter((name) => name !== group)
                    : [...current, group],
                )
              }
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  d="m6 9 6 6 6-6"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </svg>
              {group}
              <small>{items.length}</small>
            </button>
          </h4>
          <div className="look-tiles" hidden={folded.includes(group)}>
            {items.map((look) => (
              <button
                type="button"
                key={look.id}
                aria-pressed={value === look.id}
                onClick={() => onChange(look.id)}
              >
                <span className="look-tiles__sample">
                  <LookPreview look={look} />
                </span>
                <strong>{look.name}</strong>
                {look.id === looks.default && <small>Recommended</small>}
              </button>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
