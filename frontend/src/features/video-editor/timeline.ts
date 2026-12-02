/** The kept parts of a video, as [start, end] seconds in the order they play. Everything between them is cut. */
export type Segments = Array<[number, number]>;
export type Edge = 0 | 1;

/** A part is never shorter than this, so a trim cannot make it vanish. */
export const MIN_PART = 0.05;

const round = (value: number) => Math.round(value * 1000) / 1000;

/** How many seconds are kept. */
export const keptSeconds = (segments: Segments) =>
  segments.reduce((sum, [a, b]) => sum + (b - a), 0);

/** Where a time sits on the bar, as a percentage of the whole video. */
export const percentOf = (time: number, duration: number) =>
  duration ? (time / duration) * 100 : 0;

/** The part the playhead is inside, or -1 when it is in a cut. */
export function partAt(segments: Segments, time: number) {
  return segments.findIndex(([a, b]) => time >= a && time <= b);
}

/**
 * Moves one end of a part to `time`. An end stops at its neighbour's edge, at the other end of its own part (less
 * the minimum length) and at the ends of the video, so parts never overlap or turn inside out.
 */
export function trimEdge(
  segments: Segments,
  index: number,
  edge: Edge,
  time: number,
  duration: number,
): Segments {
  const next = segments.map(([a, b]) => [a, b] as [number, number]);
  const part = next[index];
  if (!part) return segments;
  const low = edge === 0 ? (index > 0 ? next[index - 1][1] : 0) : part[0] + MIN_PART;
  const high =
    edge === 0 ? part[1] - MIN_PART : index < next.length - 1 ? next[index + 1][0] : duration;
  part[edge] = round(Math.min(high, Math.max(low, time)));
  return next;
}

/** Where playing should jump to when the playhead has run into a cut: the start of the next kept part, or null at the end. */
export function skipTarget(segments: Segments, time: number): number | null | undefined {
  if (partAt(segments, time) >= 0) return undefined; // inside a kept part: keep playing
  const next = segments.find(([a]) => a > time);
  return next ? next[0] : null;
}

/** Splits the part under `time` in two. Too close to either end does nothing. */
export function splitAt(segments: Segments, time: number): Segments | null {
  const index = partAt(segments, time);
  if (index < 0) return null;
  const [a, b] = segments[index];
  if (time - a < 0.1 || b - time < 0.1) return null;
  const out = segments.map(([x, y]) => [x, y] as [number, number]);
  out.splice(index, 1, [a, round(time)], [round(time), b]);
  return out;
}
