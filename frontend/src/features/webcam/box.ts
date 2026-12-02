/** Webcam boxes are [x, y, width, height] as fractions of the picture, like the server stores them. */
export type Box = [number, number, number, number];
export type Handle = "nw" | "ne" | "sw" | "se";
type Point = [number, number];

/** A box is at least 3% wide and high (the server's rule too). */
export const MIN_SIZE = 0.03;
const clamp = (value: number, low: number, high: number) => Math.min(high, Math.max(low, value));
const round = (value: number) => Math.round(value * 10000) / 10000;

/** Keeps a box inside the picture and no smaller than the server allows. */
export function fit([x, y, w, h]: Box): Box {
  const width = clamp(w, MIN_SIZE, 1);
  const height = clamp(h, MIN_SIZE, 1);
  return [
    round(clamp(x, 0, 1 - width)),
    round(clamp(y, 0, 1 - height)),
    round(width),
    round(height),
  ];
}

/** A box dragged out between two points. */
export function newBox(from: Point, to: Point): Box {
  return fit([
    Math.min(from[0], to[0]),
    Math.min(from[1], to[1]),
    Math.abs(to[0] - from[0]),
    Math.abs(to[1] - from[1]),
  ]);
}

/** A box moved by how far the pointer travelled, kept inside the picture. */
export function moveBox(box: Box, from: Point, to: Point): Box {
  return fit([box[0] + to[0] - from[0], box[1] + to[1] - from[1], box[2], box[3]]);
}

/** A box resized by dragging one corner to the pointer; the opposite corner stays put. */
export function resizeBox(box: Box, handle: Handle, to: Point): Box {
  let [x, y, w, h] = box;
  const right = x + w;
  const bottom = y + h;
  if (handle.includes("w")) x = Math.min(to[0], right - MIN_SIZE);
  else w = Math.max(to[0] - x, MIN_SIZE);
  if (handle.includes("n")) y = Math.min(to[1], bottom - MIN_SIZE);
  else h = Math.max(to[1] - y, MIN_SIZE);
  if (handle.includes("w")) w = right - x;
  if (handle.includes("n")) h = bottom - y;
  return fit([x, y, w, h]);
}

/** Arrow keys move a box by half a percent; with Shift they resize it. */
export function nudge(box: Box, key: string, resize: boolean): Box {
  const step = 0.005;
  const dx = key === "ArrowRight" ? step : key === "ArrowLeft" ? -step : 0;
  const dy = key === "ArrowDown" ? step : key === "ArrowUp" ? -step : 0;
  const [x, y, w, h] = box;
  return resize
    ? fit([x, y, clamp(w + dx, MIN_SIZE, 1 - x), clamp(h + dy, MIN_SIZE, 1 - y)])
    : fit([x + dx, y + dy, w, h]);
}
