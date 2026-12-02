import { describe, expect, it } from "vitest";

import { buildTiles, filterTiles, type CatalogInput } from "./catalog";

const base: CatalogInput = {
  admin: false, can: () => true, connect: { youtube: true, facebook: true }, accounts: [{ platform: "tiktok", reconnect: true }, { platform: "facebook" }],
  summary: { alerts: { discord: true, telegram: false }, keys: 0, webhooks: 2, assistants: 0,
    ai: { ready: true, provider: "gemini", model: "g-1", providers: [{ id: "gemini", label: "Gemini" }, { id: "ollama", label: "Ollama" }] } },
};
const pill = (tiles: ReturnType<typeof buildTiles>, id: string) => tiles.find((t) => t.id === id)?.pill;

describe("integrations catalog", () => {
  const tiles = buildTiles(base);
  it("reports publishing status from accounts and server setup", () => {
    expect(pill(tiles, "youtube")).toBe("Ready to connect");
    expect(pill(tiles, "tiktok")).toBe("Reconnect needed");
    expect(pill(tiles, "facebook")).toBe("Connected");
    expect(pill(tiles, "instagram")).toBe("Ready to connect");
    expect(pill(tiles, "bilibili")).toBe("Add your app");
  });
  it("hides developer tiles when the plan has no API and skips Ollama on own-key setups", () => {
    expect(buildTiles({ ...base, can: (f) => f !== "api" }).some((t) => t.cat === "dev")).toBe(false);
    expect(buildTiles({ ...base, summary: { ...base.summary, own: true } }).some((t) => t.id === "ai-ollama")).toBe(false);
  });
  it("filters by word and category, with counts", () => {
    const { list, counts } = filterTiles(tiles, "tube", "all");
    expect(list.map((t) => t.id).sort()).toEqual(["youtube"]);
    expect(counts.publishing).toBe(1);
    expect(filterTiles(tiles, "", "alerts").list).toHaveLength(2);
  });
});
