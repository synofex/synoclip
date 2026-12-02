/** A clip is 3 to 180 seconds long: the server refuses anything else (studio/jobs.py), so the editor holds to it. */
export const MIN_CLIP_SECONDS = 3;
export const MAX_CLIP_SECONDS = 180;

/**
 * Where the start or the end may go. `min`/`max` are the stretch of video the editor can reach. The end being moved
 * is the one that gives way, so dragging past the limit stops at it instead of pushing the other end.
 */
export function clampClipTime(key: "start" | "end", value: number, start: number, end: number, min: number, max: number) {
  const safe = key === "start"
    ? Math.max(min, end - MAX_CLIP_SECONDS, Math.min(value, end - MIN_CLIP_SECONDS))
    : Math.min(max, start + MAX_CLIP_SECONDS, Math.max(value, start + MIN_CLIP_SECONDS));
  return Math.round(safe * 100) / 100;
}
