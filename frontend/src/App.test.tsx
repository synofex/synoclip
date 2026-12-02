import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderAt } from "@/test/harness";

describe("React routes", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("loads the migrated dashboard from the existing overview API", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () =>
              JSON.stringify({
                paused: false,
                creators: [
                  {
                    id: "creator-1",
                    name: "Daily Stream",
                    state: "idle",
                    autopost: false,
                    clips_today: 2,
                    clips_total: 4,
                    posted_today: 1,
                    posted_total: 3,
                    queued: 0,
                    failed: 0,
                    views: 1200,
                    earnings: 0,
                  },
                ],
                posts: [],
                daily: [{ day: "2026-11-26", clips: 2, posted: 1, views: 1200 }],
                alerts: false,
                recording: 0,
              }),
          }) as Response,
      ),
    );

    await renderAt("/app");

    expect(
      screen.getByRole("heading", { name: "Make clips from a video" }),
    ).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Last 14 days" })).toBeInTheDocument();
    expect(screen.getByText("1.2K")).toBeInTheDocument();
  });

  it("renders the application shell and keeps route context", async () => {
    await renderAt("/app/videos");

    expect(screen.getByRole("heading", { name: "Library", level: 1 })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Daily Stream" })).toHaveAttribute(
      "href",
      "/app/creators/creator-1",
    );
    expect(screen.getByRole("heading", { name: "All videos and clips" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Weekly show" })).toBeInTheDocument();
    expect(screen.getByText("Strong opening")).toBeInTheDocument();
  });

  it("previews a link and opens the React clip setup", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const body = url.startsWith("/api/preview")
          ? {
              title: "A useful long video",
              uploader: "Synofex",
              duration: 600,
              is_live: false,
              thumb: "",
            }
          : url.startsWith("/api/recipe")
            ? {
                options: {
                  clip_mode: "ai",
                  ai_max_len: 90,
                  max_clips: 6,
                  min_len: 15,
                  max_len: 60,
                  style: "soft",
                  layout: "blur",
                  quality: 1080,
                  reel: 0,
                  bleep: true,
                  enhance: false,
                  zoom: false,
                  sfx: false,
                  transitions: false,
                  music: "off",
                  color: "natural",
                  facecam_pos: "top",
                  facecam_sync: 0,
                },
                edit: { tight: false, speed: 1 },
                speeds: [1, 1.1],
                remembered: false,
                music: [],
                studio: null,
                limits: {
                  max_clips: [1, 10],
                  min_len: [5, 120],
                  max_len: [10, 180],
                  ai_max_len: [20, 90],
                },
              }
            : { videos: 1, known: 1, seconds: 600, warning: null };
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          text: async () => JSON.stringify(body),
        } as Response;
      }),
    );
    await renderAt("/app/videos");
    fireEvent.change(screen.getByLabelText("Video link"), {
      target: { value: "https://youtube.com/watch?v=abcdefghijk" },
    });
    // a complete video link is taken the moment it is pasted: no need to press Add
    expect(await screen.findByText("A useful long video")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Generate clips" }));
    expect(await screen.findByRole("dialog", { name: "Set up your clips" })).toBeInTheDocument();
    expect(await screen.findByText("AI decides")).toBeInTheDocument();
  });

  it("renders streamer live capture and settings routes", async () => {
    await renderAt("/app/creators/creator-1");

    expect(screen.getByRole("heading", { name: "Daily Stream", level: 1 })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Ready when they go live" })).toBeInTheDocument();
    expect(
      screen
        .getAllByRole("link", { name: "Settings" })
        .find((link) => link.getAttribute("href")?.includes("/creators/")),
    ).toHaveAttribute("href", "/app/creators/creator-1/setup");
  });

  it("opens a Library clip in the React editor", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const body = url.includes("/editor")
          ? {
              video: "/api/jobs/job-1/clips/clip-1/source",
              offset: 0,
              min: 0,
              max: 60,
              words: [
                { w: "Hello", s: 0, e: 0.5 },
                { w: "world", s: 0.6, e: 1.1 },
              ],
              edits: {},
              bleep: true,
              keywords: [],
              cap_size: 100,
              frames: {
                blur: { as: "fit", fg_h: 900, hook_y: 160, cap_y: 1300 },
              },
            }
          : url === "/api/looks"
            ? { ready: [], mine: [], default: "soft" }
            : { hashtags: ["clips"], platforms: {}, copy: {}, max: 12 };
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          text: async () => JSON.stringify(body),
        } as Response;
      }),
    );

    await renderAt("/app/videos/job-1/clips/clip-1");

    expect(
      await screen.findByRole("heading", { name: "Library", level: 1 }),
    ).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("tab", { name: "Text" }));
    expect(screen.getByLabelText("Caption word Hello")).toHaveValue("Hello");
    expect(screen.getByText("#clips")).toBeInTheDocument();
  });

  it("renders the full video editor project hub", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const body =
          url === "/api/clips"
            ? { clips: [] }
            : {
                projects: [
                  {
                    id: "e1234567890",
                    title: "Product interview",
                    status: "ready",
                    progress: 1,
                    duration: 600,
                    kept: 540,
                    length: 540,
                    lang: "en",
                    thumb: null,
                    dubs: {},
                    export: { status: "idle", progress: 0 },
                  },
                ],
                settings: {
                  enabled: true,
                  dubbing: true,
                  premium: true,
                  fast: true,
                  can_edit: true,
                  can_project: true,
                  can_dub: true,
                  can_premium: true,
                  can_fast: true,
                  languages: [],
                  voices: [],
                },
              };
        return {
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          text: async () => JSON.stringify(body),
        } as Response;
      }),
    );

    await renderAt("/app/editor");
    expect(await screen.findByRole("heading", { name: "Edit a full video" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Product interview" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open editor" })).toHaveAttribute(
      "href",
      "/app/editor/e1234567890",
    );
  });

  it("renders the dedicated dubbing workspace", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () =>
              JSON.stringify({
                projects: [],
                settings: {
                  enabled: true,
                  dubbing: true,
                  premium: true,
                  fast: true,
                  can_edit: true,
                  can_project: true,
                  can_dub: true,
                  can_premium: true,
                  can_fast: true,
                  languages: [{ code: "es", name: "Spanish" }],
                  voices: [],
                },
              }),
          }) as Response,
      ),
    );

    await renderAt("/app/dubbing");
    expect(await screen.findByRole("heading", { name: "Dub a project" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Choose a project" })).toBeInTheDocument();
  });

  it("renders the publishing schedule composer and queue", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () =>
              JSON.stringify({
                upcoming: [],
                recent: [],
                videos: [],
                formats: { text: ["facebook"], photo: ["facebook", "instagram"] },
              }),
          }) as Response,
      ),
    );

    await renderAt("/app/schedule");
    expect(await screen.findByRole("heading", { name: "New scheduled post" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Choose a video" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Your posts" })).toBeInTheDocument();
  });

  it("renders publishing analytics from the views report", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () =>
              JSON.stringify({
                days: 30,
                engagement: {
                  views: { value: 12400, reported: 3, total: 3 },
                  likes: { value: 820, reported: 3, total: 3 },
                  comments: { value: 44, reported: 3, total: 3 },
                  followers: { value: 5600, reported: 1, total: 1 },
                },
                totals: {
                  views: 12400,
                  posts: 3,
                  clips: 2,
                  per_clip: 6200,
                  live_views: 9000,
                  upload_views: 3400,
                },
                studios: [
                  {
                    id: "creator-1",
                    name: "Daily Stream",
                    views: 9000,
                    clips: 1,
                    posts: 2,
                    live: true,
                    per_clip: 9000,
                  },
                ],
                streams: [],
                videos: [],
                top_clips: [
                  {
                    job: "job-1",
                    clip: "clip-1",
                    title: "Strong opening",
                    studio: "Daily Stream",
                    live: true,
                    views: 9000,
                    posts: [{ platform: "youtube", account: "Main", views: 9000 }],
                  },
                ],
                platforms: [{ platform: "youtube", views: 12400, posts: 3, counted: true }],
                daily: [{ day: "2026-11-26", views: 12400, posts: 3 }],
                updated: "View counts refresh every two hours.",
              }),
          }) as Response,
      ),
    );

    await renderAt("/app/analytics");
    expect(
      await screen.findByRole("heading", { name: "See what earns attention" }),
    ).toBeInTheDocument();
    expect(screen.getByText("12.4K")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Top clips" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open clip: Strong opening" })).toHaveAttribute(
      "href",
      "/app/videos/job-1/clips/clip-1",
    );
  });

  it("renders AI activity and request history", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () =>
              JSON.stringify({
                ready: true,
                provider: "SynoClips AI",
                model: "",
                today_calls: 2,
                today_tokens: 1800,
                calls_total: 24,
                tokens_total: 45000,
                tokens_in_total: 40000,
                tokens_out_total: 5000,
                daily: [{ day: "2026-11-26", tokens: 1800, calls: 2 }],
                by_purpose: [["Find the best moments", 30000, 12]],
                by_creator: [["Daily Stream", 30000, 12]],
                recent: [
                  {
                    t: 1795647600,
                    tokens: 900,
                    purpose: "Find the best moments",
                    where: "Weekly show",
                    creator_name: "Daily Stream",
                  },
                ],
              }),
          }) as Response,
      ),
    );

    await renderAt("/app/usage");
    expect(
      await screen.findByRole("heading", { name: "AI activity and token use" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "By task" })).toBeInTheDocument();
    expect(screen.getAllByText("Find the best moments").length).toBeGreaterThan(0);
    expect(screen.getByText("Weekly show")).toBeInTheDocument();
  });

  it("renders the account's email and the password form", async () => {
    await renderAt("/app/settings/profile");
    expect(await screen.findByRole("heading", { name: "Sign-in", level: 2 })).toBeInTheDocument();
    expect(screen.getAllByText("ali@example.test").length).toBeGreaterThan(0);
    expect(screen.getByLabelText("Current password")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out of this device" })).toBeInTheDocument();
  });

  it("keeps every settings menu link pointing at its own page, whichever page is open", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () => JSON.stringify({ on: true, name: "Ali Clips" }),
          }) as Response,
      ),
    );

    await renderAt("/app/settings/profile");
    const menu = within(screen.getByRole("navigation", { name: "Settings sections" }));
    for (const [name, path] of [
      ["Models", "models"],
      ["Integrations", "integrations"],
      ["Proxies", "proxies"],
      ["Dubbing", "dubbing"],
      ["Sounds", "sounds"],
      ["Stream highlights", "highlights"],
      ["Usage", "usage"],
      ["Account", "profile"],
    ]) {
      expect(menu.getByRole("link", { name: new RegExp(name) })).toHaveAttribute(
        "href",
        `/app/settings/${path}`,
      );
    }
  });

  it("signs in with the one account's email and password", async () => {
    const fetchMock = vi.fn(
      async () =>
        ({
          ok: true,
          status: 200,
          headers: new Headers({ "content-type": "application/json" }),
          text: async () => JSON.stringify({ user: { id: "u1" } }),
        }) as Response,
    );
    vi.stubGlobal("fetch", fetchMock);
    await renderAt("/login?next=/app/videos");
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ali@example.test" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "password123" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/auth/login",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    expect(screen.queryByText(/Sign up/)).not.toBeInTheDocument();
  });

  it("asks for the setup code only when the browser is not on this computer", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () => JSON.stringify({ needs_setup: true, needs_code: true }),
          }) as Response,
      ),
    );
    await renderAt("/setup");
    expect(await screen.findByRole("heading", { name: "Set up Syno Clips" })).toBeInTheDocument();
    expect(await screen.findByLabelText(/Setup code/)).toBeInTheDocument();
  });

  it("keeps the page and shows a banner when a background refresh failed", async () => {
    await renderAt("/app/videos", { error: "Failed to fetch" });

    expect(screen.getByRole("heading", { name: "Library", level: 1 })).toBeInTheDocument();
    expect(screen.getByText("Strong opening")).toBeInTheDocument();
    expect(screen.getByText(/can't be reached right now/i)).toBeInTheDocument();
  });

  it("opens Library from the dashboard without leaving the React app", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          ({
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/json" }),
            text: async () =>
              JSON.stringify({
                paused: false,
                creators: [],
                posts: [],
                daily: [],
                alerts: false,
                recording: 0,
              }),
          }) as Response,
      ),
    );
    await renderAt("/app");

    fireEvent.click((await screen.findAllByRole("link", { name: /^Library/ }))[0]);

    expect(await screen.findByRole("heading", { name: "Library", level: 1 })).toBeInTheDocument();
  });
});
