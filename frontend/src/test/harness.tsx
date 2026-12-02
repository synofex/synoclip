import { render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect } from "vitest";

import { App } from "@/App";
import type { StatusResponse } from "@/shared/api/types";
import { AppProviders } from "@/shared/providers/AppProviders";
import { AppStateProvider } from "@/state/AppStateProvider";
import { emptyAppSnapshot, type AppSnapshot } from "@/state/appState";

/** The signed-in owner with a video, a clip and a streamer: the starting point of the page tests. */
export const status: StatusResponse = {
  user: {
    id: "user-1",
    email: "ali@example.test",
    name: "Ali",
    is_admin: true,
    role: "admin",
    has_password: true,
    google: false,
    created_at: 1,
    verified: true,
    photo: 0,
  },
  update: null,
  accounts: true,
  links: { repo: "", follow: "" },
  ai: {
    ready: true,
    provider: "SynoClips AI",
    model: "",
    today_calls: 0,
    today_tokens: 0,
  },
  unread: 0,
  plan: {
    id: "business",
    name: "Business",
    own_ai_key: false,
    unlimited: false,
    free: false,
    storage_gb: 100,
    keep_days: 30,
    feats: {
      editor: true,
      dubbing: true,
      schedule: true,
      analytics: true,
    },
  },
  tour: false,
  youtube: true,
  connect: {},
  max_upload_mb: 1000,
  upload_part_mb: 10,
  max_batch: 3,
  styles: {},
  layouts: [],
};

export async function renderAt(path: string, extra: Partial<AppSnapshot> = {}) {
  const view = render(
    <MemoryRouter initialEntries={[path]}>
      <AppProviders>
        <AppStateProvider
          startPolling={false}
          initialSnapshot={{
            ...emptyAppSnapshot,
            phase: "ready",
            status,
            creators: [{ id: "creator-1", name: "Daily Stream" }],
            jobs: [
              {
                id: "job-1",
                title: "Weekly show",
                status: "done",
                source: { type: "url" },
                clips: [
                  {
                    id: "clip-1",
                    status: "done",
                    title: "Strong opening",
                    file: "clip-1.mp4",
                    length: 32,
                  },
                ],
              },
            ],
            ai: status.ai,
            ...extra,
          }}
        >
          <App />
        </AppStateProvider>
      </AppProviders>
    </MemoryRouter>,
  );
  // pages load when first opened: wait for the page, not the loading placeholder
  await waitFor(() => expect(document.querySelector(".route-loading")).toBeNull());
  return view;
}

/** Answers /api calls from a table of path (or path prefix) to reply, and records every call for the test to check. */
export function stubApi(
  given: Record<string, unknown | ((body: unknown, url: string) => unknown)>,
) {
  // a refresh of the signed-in user must still answer with a user
  const replies: typeof given = { "/api/status": status, ...given };
  const calls: Array<{ url: string; method: string; body: unknown }> = [];
  const fetchStub = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method || "GET").toUpperCase();
    let body: unknown;
    try {
      body = init?.body ? JSON.parse(String(init.body)) : undefined;
    } catch {
      body = init?.body;
    }
    calls.push({ url, method, body });
    // the most specific match wins, so "/api/accounts/bilibili" is not answered by "/api/accounts"
    const key = Object.keys(replies)
      .filter((k) => url === k || url.startsWith(k + "?") || url.startsWith(k + "/"))
      .sort((x, y) => y.length - x.length)[0];
    const reply = key === undefined ? {} : replies[key];
    const data =
      typeof reply === "function"
        ? (reply as (b: unknown, u: string) => unknown)(body, url)
        : reply;
    return {
      ok: true,
      status: 200,
      headers: new Headers({ "content-type": "application/json" }),
      text: async () => JSON.stringify(data),
      json: async () => data,
    } as Response;
  };
  return { fetchStub, calls };
}
