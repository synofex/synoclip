import { describe, expect, it } from "vitest";

import { applyFailure, emptyAppSnapshot, mergeSyncSnapshot, type AppSnapshot } from "@/state/appState";

const loaded: AppSnapshot = {
  ...emptyAppSnapshot,
  phase: "ready",
  status: { user: { id: "u1" } } as never,
  jobs: [{ id: "job-1" } as never],
};

describe("a failed refresh", () => {
  it("keeps the page and its data once the app has loaded", () => {
    const next = applyFailure(loaded, "Failed to fetch");
    expect(next.phase).toBe("ready");
    expect(next.error).toBe("Failed to fetch");
    expect(next.status).toBe(loaded.status);
    expect(next.jobs).toEqual(loaded.jobs);
  });

  it("is a full error screen only before anything has loaded", () => {
    const next = applyFailure(emptyAppSnapshot, "Request failed (500)");
    expect(next.phase).toBe("error");
    expect(next.error).toBe("Request failed (500)");
  });

  it("clears when the next refresh works", () => {
    const next = mergeSyncSnapshot(applyFailure(loaded, "Failed to fetch"), { v: "2" } as never);
    expect(next.error).toBeNull();
    expect(next.phase).toBe("ready");
  });
});
