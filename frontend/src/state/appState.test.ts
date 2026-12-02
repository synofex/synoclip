import { describe, expect, it } from "vitest";

import type { StatusResponse } from "@/shared/api/types";
import { applyStatus, emptyAppSnapshot, mergeSyncSnapshot, pollDelay } from "@/state/appState";

const status = {
  user: { id: "u", email: "u@test", name: "User", is_admin: false, role: "user", has_password: true, google: false, created_at: 0, verified: true, photo: 0 },
  update: null,
  accounts: true,
  links: { repo: "", follow: "" },
  ai: { ready: true, provider: "SynoClips AI", model: "", today_calls: 0, today_tokens: 0 },
  unread: 2,
  plan: { id: "free", name: "Free", own_ai_key: false, unlimited: false, free: true, storage_gb: 1, keep_days: 7, feats: { editor: true } },
  tour: false,
  youtube: false,
  connect: {},
  max_upload_mb: 500,
  upload_part_mb: 10,
  max_batch: 1,
  styles: {},
  layouts: [],
} satisfies StatusResponse;

describe("application state", () => {
  it("keeps existing data when an unchanged sync returns only a version", () => {
    const current = {
      ...applyStatus(emptyAppSnapshot, status),
      jobs: [{ id: "job-1", status: "done" }],
      creators: [{ id: "creator-1", name: "Streamer" }],
    };

    const next = mergeSyncSnapshot(current, { v: "new-version" }, 123);

    expect(next.jobs).toEqual(current.jobs);
    expect(next.creators).toEqual(current.creators);
    expect(next.syncVersion).toBe("new-version");
    expect(next.lastSyncAt).toBe(123);
  });

  it("merges changed plan and notification fields into status", () => {
    const current = applyStatus(emptyAppSnapshot, status);
    const next = mergeSyncSnapshot(current, { v: "2", unread: 5, feats: { editor: false } });

    expect(next.unread).toBe(5);
    expect(next.status?.unread).toBe(5);
    expect(next.status?.plan?.feats.editor).toBe(false);
  });

  it("adapts polling to page visibility and active work", () => {
    const ready = applyStatus(emptyAppSnapshot, status);
    expect(pollDelay(ready, true)).toBe(20_000);
    expect(pollDelay({ ...ready, creators: [{ id: "c", live_job: "j" }] }, false)).toBe(1_000);
    expect(pollDelay({ ...ready, jobs: [{ id: "j", status: "running" }] }, false)).toBe(2_000);
    expect(pollDelay(ready, false)).toBe(4_000);
  });
});
