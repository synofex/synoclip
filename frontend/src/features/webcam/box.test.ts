import { describe, expect, it } from "vitest";

import { fit, MIN_SIZE, moveBox, newBox, nudge, resizeBox } from "./box";

describe("webcam box", () => {
  it("draws a box in any drag direction", () => {
    expect(newBox([0.5, 0.5], [0.2, 0.1])).toEqual([0.2, 0.1, 0.3, 0.4]);
  });
  it("never leaves the picture or gets smaller than the server allows", () => {
    expect(fit([0.9, 0.9, 0.5, 0.5])).toEqual([0.5, 0.5, 0.5, 0.5]);
    expect(fit([0.1, 0.1, 0, 0])).toEqual([0.1, 0.1, MIN_SIZE, MIN_SIZE]);
  });
  it("moves with the pointer and stops at the edge", () => {
    expect(moveBox([0.1, 0.1, 0.2, 0.2], [0.1, 0.1], [0.9, 0.1])).toEqual([0.8, 0.1, 0.2, 0.2]);
  });
  it("resizes from a corner and keeps the opposite corner", () => {
    expect(resizeBox([0.2, 0.2, 0.2, 0.2], "se", [0.6, 0.5])).toEqual([0.2, 0.2, 0.4, 0.3]);
    expect(resizeBox([0.2, 0.2, 0.2, 0.2], "nw", [0.1, 0.1])).toEqual([0.1, 0.1, 0.3, 0.3]);
  });
  it("nudges with the arrows and resizes with Shift", () => {
    expect(nudge([0.2, 0.2, 0.2, 0.2], "ArrowRight", false)).toEqual([0.205, 0.2, 0.2, 0.2]);
    expect(nudge([0.2, 0.2, 0.2, 0.2], "ArrowDown", true)).toEqual([0.2, 0.2, 0.2, 0.205]);
  });
});
