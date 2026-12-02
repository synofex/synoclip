import { describe, expect, it } from "vitest";

import { badWordCounts, clipKey, jobKey, selectedClips, splitSelection, zipIds } from "./selection";
import type { JobSummary } from "@/shared/api/types";

const jobs = [
  { id: "job-aaaa1111", clips: [
    { id: "c1", status: "done", file: "a.mp4", bleeps: 1 },
    { id: "c2", status: "rendering" },
    { id: "r1", status: "done", file: "r.mp4", kind: "reel", swear: true },
  ] },
  { id: "job-bbbb2222", clips: [{ id: "c9", status: "done", file: "z.mp4", swear: true }] },
] as unknown as JobSummary[];

describe("library selection", () => {
  it("splits keys into videos and clips", () => {
    expect(splitSelection([jobKey("v1"), clipKey("v2", "c3")])).toEqual({ videos: ["v1"], clips: [["v2", "c3"]] });
  });
  it("counts a clip once when its video and the clip are both ticked", () => {
    expect(selectedClips([jobKey("job-aaaa1111"), clipKey("job-aaaa1111", "c1")], jobs)).toHaveLength(3);
  });
  it("zips only finished clips", () => {
    expect(zipIds([jobKey("job-aaaa1111")], jobs)).toEqual(["job-aaaa1111.c1", "job-aaaa1111.r1"]);
  });
  it("leaves reels out of the bad-word counts", () => {
    expect(badWordCounts([jobKey("job-aaaa1111"), jobKey("job-bbbb2222")], jobs)).toEqual({ clips: 3, swearing: 2, beeped: 1 });
  });
});
