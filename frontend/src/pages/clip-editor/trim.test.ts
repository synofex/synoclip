import { describe, expect, it } from "vitest";

import { clampClipTime } from "@/pages/clip-editor/trim";

// The editor can reach 0 to 1000 s of the video. The clip starts at 100 s and ends at 200 s.
const clamp = (key: "start" | "end", value: number, start = 100, end = 200) => clampClipTime(key, value, start, end, 0, 1000);

describe("clip length", () => {
  it("never goes under 3 seconds", () => {
    expect(clamp("start", 199)).toBe(197);
    expect(clamp("end", 101)).toBe(103);
  });

  it("never goes over 180 seconds (the server refuses longer clips)", () => {
    expect(clamp("start", 10)).toBe(20);
    expect(clamp("end", 400)).toBe(280);
  });

  it("stays inside the video the editor can reach", () => {
    expect(clampClipTime("start", -50, 5, 40, 0, 1000)).toBe(0);
    expect(clampClipTime("end", 5000, 900, 950, 0, 1000)).toBe(1000);
  });

  it("lets a normal move through, rounded to a hundredth of a second", () => {
    expect(clamp("start", 120.456)).toBe(120.46);
    expect(clamp("end", 150)).toBe(150);
  });
});
