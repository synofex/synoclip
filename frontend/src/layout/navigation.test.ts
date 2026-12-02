import { describe, expect, it } from "vitest";

import { routeMeta, toolNavigation } from "@/layout/navigation";
import type { StatusResponse } from "@/shared/api/types";

function statusWithFeatures(feats: Record<string, boolean>): StatusResponse {
  return {
    user: { id: "u", email: "u@test", name: "User", is_admin: false, role: "user", has_password: true, google: false, created_at: 0, verified: true, photo: 0 },
    update: null,
    accounts: true,
    links: { repo: "", follow: "" },
    ai: { ready: true, provider: "SynoClips AI", model: "", today_calls: 0, today_tokens: 0 },
    unread: 0,
    plan: { id: "free", name: "Free", own_ai_key: false, unlimited: false, free: true, storage_gb: 1, keep_days: 7, feats },
    tour: false,
    youtube: false,
    connect: {},
    max_upload_mb: 500,
    upload_part_mb: 10,
    max_batch: 1,
    styles: {},
    layouts: [],
  };
}

describe("application navigation", () => {
  it("hides gated tools", () => {
    const tools = toolNavigation(statusWithFeatures({ editor: false }));

    expect(tools.some((item) => item.to === "/app/editor")).toBe(false);
    expect(tools.some((item) => item.to === "/app/dubbing")).toBe(true);
  });

  it("uses the streamer name for a creator route", () => {
    expect(routeMeta("/app/creators/creator-1/activity", [{ id: "creator-1", name: "Daily Stream" }]).title).toBe(
      "Daily Stream activity",
    );
  });
});
