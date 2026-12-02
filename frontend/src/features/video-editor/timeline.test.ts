import { describe, expect, it } from "vitest";

import { keptSeconds, partAt, skipTarget, splitAt, trimEdge, type Segments } from "./timeline";

const parts: Segments = [
  [0, 4],
  [6, 10],
];

describe("timeline", () => {
  it("adds up what is kept and finds the part under the playhead", () => {
    expect(keptSeconds(parts)).toBe(8);
    expect(partAt(parts, 2)).toBe(0);
    expect(partAt(parts, 5)).toBe(-1);
    expect(partAt(parts, 8)).toBe(1);
  });
  it("trims an end but never into a neighbour, past its own other end, or off the video", () => {
    expect(trimEdge(parts, 0, 1, 7, 12)[0][1]).toBe(6);
    expect(trimEdge(parts, 1, 0, 1, 12)[1][0]).toBe(4);
    expect(trimEdge(parts, 0, 1, -3, 12)[0][1]).toBe(0.05);
    expect(trimEdge(parts, 1, 1, 99, 12)[1][1]).toBe(12);
    expect(parts[0][1]).toBe(4);
  });
  it("jumps over a cut while playing, and stops at the end", () => {
    expect(skipTarget(parts, 2)).toBeUndefined();
    expect(skipTarget(parts, 4.5)).toBe(6);
    expect(skipTarget(parts, 11)).toBeNull();
  });
  it("splits a part in two, but not right at its ends or inside a cut", () => {
    expect(splitAt(parts, 2)).toEqual([
      [0, 2],
      [2, 4],
      [6, 10],
    ]);
    expect(splitAt(parts, 0.05)).toBeNull();
    expect(splitAt(parts, 5)).toBeNull();
  });
});
