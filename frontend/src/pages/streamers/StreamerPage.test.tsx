import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderAt, stubApi } from "@/test/harness";

// the dialog opens over the dashboard, which reads the overview
const overview = { paused: false, creators: [], posts: [], daily: [], alerts: false, recording: 0 };

describe("Add a streamer", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("previews a pasted channel and fills in the name from it", async () => {
    const api = stubApi({
      "/api/overview": overview,
      "/api/channel-preview": {
        name: "Daily Stream Live",
        platform: "Twitch",
        followers: "12K followers",
        pic: "",
      },
    });
    vi.stubGlobal("fetch", vi.fn(api.fetchStub));
    await renderAt("/app/creators/new/setup");
    fireEvent.change(await screen.findByLabelText("Channel link"), {
      target: { value: "https://www.twitch.tv/dailystream" },
    });
    expect(await screen.findByText("Twitch · 12K followers")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("Daily Stream Live");
    const lookup = api.calls.find((call) => call.url.startsWith("/api/channel-preview"));
    expect(lookup?.url).toBe(
      "/api/channel-preview?url=" + encodeURIComponent("https://www.twitch.tv/dailystream"),
    );
  });

  it("keeps a name the person typed themselves", async () => {
    const api = stubApi({ "/api/overview": overview, "/api/channel-preview": { name: "Channel Name", platform: "Kick" } });
    vi.stubGlobal("fetch", vi.fn(api.fetchStub));
    await renderAt("/app/creators/new/setup");
    fireEvent.change(await screen.findByLabelText("Name"), {
      target: { value: "My own name" },
    });
    fireEvent.change(screen.getByLabelText("Channel link"), {
      target: { value: "https://kick.com/x" },
    });
    await waitFor(() =>
      expect(api.calls.some((call) => call.url.startsWith("/api/channel-preview"))).toBe(true),
    );
    await screen.findByText("Channel Name");
    expect(screen.getByLabelText("Name")).toHaveValue("My own name");
  });

  it("makes one lookup for a link typed quickly, not one per letter", async () => {
    const api = stubApi({ "/api/overview": overview, "/api/channel-preview": { name: "X" } });
    vi.stubGlobal("fetch", vi.fn(api.fetchStub));
    await renderAt("/app/creators/new/setup");
    const field = await screen.findByLabelText("Channel link");
    for (const value of ["h", "ht", "htt", "http", "https://kick.com/abc"])
      fireEvent.change(field, { target: { value } });
    await screen.findByText("X");
    expect(api.calls.filter((call) => call.url.startsWith("/api/channel-preview"))).toHaveLength(1);
  });
});
