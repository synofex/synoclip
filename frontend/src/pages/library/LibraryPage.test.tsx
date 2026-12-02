import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderAt, stubApi } from "@/test/harness";

const replies = {
  "/api/votes": {
    votes: {},
    reasons: { boring: "Boring / not a good moment", crop: "Wrong crop" },
  },
  "/api/bulk/delete": { ok: true, videos: 1, clips: 1 },
  "/api/bulk/bleep": {
    ok: true,
    queued: 1,
    message: "Beeping 1 clip. They are made again a few at a time.",
  },
  "/api/jobs/job-1/clips/clip-1/vote": { vote: -1, reasons: [], note: "" },
};

async function openSelecting() {
  const api = stubApi(replies);
  vi.stubGlobal("fetch", vi.fn(api.fetchStub));
  await renderAt("/app/videos");
  fireEvent.click(await screen.findByRole("button", { name: "Select" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Weekly show" }));
  return api;
}

describe("Library bulk actions and ratings", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("shows how many are selected and covers the video's clips", async () => {
    await openSelecting();
    const bar = screen.getByRole("region", { name: "Selected videos and clips" });
    expect(within(bar).getByText("1 selected")).toBeInTheDocument();
    // the ticked video covers its clip, which is shown ticked and cannot be changed on its own
    const clip = screen.getByRole("checkbox", { name: "Select Strong opening" });
    expect(clip).toBeChecked();
    expect(clip).toBeDisabled();
  });

  it("asks before deleting, then sends the chosen video to the bulk route", async () => {
    const api = await openSelecting();
    fireEvent.click(
      within(screen.getByRole("region", { name: "Selected videos and clips" })).getByRole(
        "button",
        { name: "Delete" },
      ),
    );
    const dialog = await screen.findByRole("dialog", { name: "Delete the selection?" });
    expect(api.calls.some((call) => call.url === "/api/bulk/delete")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(api.calls.some((call) => call.url === "/api/bulk/delete")).toBe(true),
    );
    const call = api.calls.find((item) => item.url === "/api/bulk/delete");
    expect(call?.method).toBe("POST");
    expect(call?.body).toEqual({ videos: ["job-1"], clips: [] });
  });

  it("cancelling the delete question sends nothing", async () => {
    const api = await openSelecting();
    fireEvent.click(
      within(screen.getByRole("region", { name: "Selected videos and clips" })).getByRole(
        "button",
        { name: "Delete" },
      ),
    );
    const dialog = await screen.findByRole("dialog", { name: "Delete the selection?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(api.calls.some((call) => call.url === "/api/bulk/delete")).toBe(false);
  });

  it("beeps the bad words of the selection", async () => {
    const api = await openSelecting();
    fireEvent.click(screen.getByRole("button", { name: "Bad words…" }));
    const dialog = await screen.findByRole("dialog", { name: /Bad words in 1 clip/ });
    fireEvent.click(within(dialog).getByRole("button", { name: "Beep bad words" }));
    await waitFor(() =>
      expect(api.calls.some((call) => call.url === "/api/bulk/bleep")).toBe(true),
    );
    expect(api.calls.find((item) => item.url === "/api/bulk/bleep")?.body).toEqual({
      on: true,
      videos: ["job-1"],
      clips: [],
    });
  });

  it("a thumbs down asks why, and sends the ticked reasons with the vote", async () => {
    const api = stubApi(replies);
    vi.stubGlobal("fetch", vi.fn(api.fetchStub));
    await renderAt("/app/videos");
    fireEvent.click(await screen.findByRole("button", { name: "Not a good clip" }));
    const dialog = await screen.findByRole("dialog", { name: "What's wrong with this clip?" });
    fireEvent.click(await within(dialog).findByRole("checkbox", { name: "Wrong crop" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Send" }));
    await waitFor(() => expect(api.calls.some((call) => call.url.endsWith("/vote"))).toBe(true));
    const vote = api.calls.find((item) => item.url.endsWith("/vote"));
    expect(vote?.method).toBe("PUT");
    expect(vote?.body).toMatchObject({ vote: -1, reasons: ["crop"] });
  });

  it("a thumbs up is saved at once", async () => {
    const api = stubApi({
      ...replies,
      "/api/jobs/job-1/clips/clip-1/vote": { vote: 1, reasons: [], note: "" },
    });
    vi.stubGlobal("fetch", vi.fn(api.fetchStub));
    await renderAt("/app/videos");
    fireEvent.click(await screen.findByRole("button", { name: "Good clip" }));
    await waitFor(() => expect(api.calls.some((call) => call.url.endsWith("/vote"))).toBe(true));
    expect(api.calls.find((item) => item.url.endsWith("/vote"))?.body).toMatchObject({ vote: 1 });
  });
});
