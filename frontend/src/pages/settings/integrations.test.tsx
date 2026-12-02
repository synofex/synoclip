import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderAt, stubApi } from "@/test/harness";

const appForm = {
  id_label: "Client ID",
  secret_label: "Client secret",
  redirect: "http://example.test/oauth/youtube/callback",
  https: false,
};
const replies = {
  "/api/integrations": {
    admin: true,
    engine: true,
    ai: { ready: false, provider: "gemini", model: "", providers: [{ id: "gemini", label: "Gemini" }] },
    alerts: { discord: false, telegram: false },
    keys: 0,
    webhooks: 0,
    assistants: 0,
    public_url: "",
  },
  "/api/accounts": [],
  "/api/my-apps": {
    youtube: { ...appForm, own: false, id_hint: "", server: false, using: "", console: "Google Cloud", scopes: ["youtube.upload"], checkable: true },
  },
  "/api/apps": { youtube: { ...appForm, ready: false, id_hint: "" } },
  "/api/accounts/bilibili": {
    categories: [{ id: 21, name: "Daily life" }],
    official: false,
    no_app: "Bilibili is not set up on this server.",
    cookie: true,
    cookie_warning: "This uses your own cookie and is not official.",
    limits: { title: 80, tags: 10, tag_len: 20, desc: 2000 },
  },
  "/api/my-apps/youtube": { ok: true },
  "/api/accounts/bilibili/cookie": { ok: true },
};

async function openIntegrations() {
  const api = stubApi(replies);
  vi.stubGlobal("fetch", vi.fn(api.fetchStub));
  await renderAt("/app/settings/integrations");
  await screen.findByRole("heading", { name: "Connect Syno Clips to your stack" });
  return api;
}

describe("Integrations catalog and app setup", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("lists the platforms with their status and filters by search", async () => {
    await openIntegrations();
    const youtube = screen.getByRole("button", { name: "Set up: YouTube" }).closest("article") as HTMLElement;
    expect(within(youtube).getByText("Needs setup")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "bilibili" } });
    expect(screen.queryByRole("button", { name: "Set up: YouTube" })).toBeNull();
    expect(screen.getAllByText("Bilibili").length).toBeGreaterThan(0);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "no such thing" } });
    expect(screen.getByText(/Nothing matches/)).toBeInTheDocument();
  });

  it("saves the id and secret of your own app, and only enables Save once something is typed", async () => {
    const api = await openIntegrations();
    fireEvent.click(screen.getByRole("button", { name: "Set up: YouTube" }));
    const form = (await screen.findByText("Use your own YouTube app", { selector: "summary span" })).closest("details") as HTMLElement;
    const save = within(form).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Client ID"), { target: { value: "my-id-123" } });
    fireEvent.change(within(form).getByLabelText("Client secret"), { target: { value: "my-secret" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(api.calls.some((c) => c.url === "/api/my-apps/youtube" && c.method === "PUT")).toBe(true));
    expect(api.calls.find((c) => c.url === "/api/my-apps/youtube" && c.method === "PUT")?.body).toEqual({
      client_id: "my-id-123",
      client_secret: "my-secret",
    });
  });

  it("an admin's server app form sends the platform with the keys", async () => {
    const api = await openIntegrations();
    fireEvent.click(screen.getByRole("button", { name: "Set up: YouTube" }));
    const form = (await screen.findByText("This server's YouTube app")).closest("details") as HTMLElement;
    fireEvent.change(within(form).getByLabelText("Client ID"), { target: { value: "server-id-1" } });
    fireEvent.change(within(form).getByLabelText("Client secret"), { target: { value: "server-secret" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.calls.some((c) => c.url === "/api/apps" && c.method === "PUT")).toBe(true));
    expect(api.calls.find((c) => c.url === "/api/apps" && c.method === "PUT")?.body).toEqual({
      platform: "youtube",
      client_id: "server-id-1",
      client_secret: "server-secret",
    });
  });

  it("sends the Bilibili cookie only when both parts are filled", async () => {
    const api = await openIntegrations();
    fireEvent.click(screen.getByRole("button", { name: "Set up: Bilibili" }));
    const form = (await screen.findByText("Or post with your own Bilibili cookie")).closest("details") as HTMLElement;
    const save = within(form).getByRole("button", { name: "Save cookie" });
    fireEvent.change(within(form).getByLabelText("SESSDATA"), { target: { value: "abc" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("bili_jct"), { target: { value: "def" } });
    fireEvent.click(save);
    await waitFor(() => expect(api.calls.some((c) => c.url === "/api/accounts/bilibili/cookie")).toBe(true));
    expect(api.calls.find((c) => c.url === "/api/accounts/bilibili/cookie")?.body).toEqual({ sessdata: "abc", bili_jct: "def" });
  });
});
