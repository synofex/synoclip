import { afterEach, describe, expect, it } from "vitest";

import { appHome, isReactPreview, signInUrl } from "@/shared/routing";

describe("routing helpers", () => {
  afterEach(() => window.history.pushState({}, "", "/"));

  it("sends someone to the sign-in page they belong on, keeping where they were", () => {
    expect(signInUrl("/react/app/videos", "?tab=1")).toBe("/react/login?next=%2Freact%2Fapp%2Fvideos%3Ftab%3D1");
    expect(signInUrl("/app/settings")).toBe("/login?next=%2Fapp%2Fsettings");
  });

  it("knows whether the preview is open, and where the app lives", () => {
    window.history.pushState({}, "", "/react/app/videos");
    expect(isReactPreview()).toBe(true);
    expect(appHome()).toBe("/react/app");
    window.history.pushState({}, "", "/app/videos");
    expect(isReactPreview()).toBe(false);
    expect(appHome()).toBe("/app");
  });

  it("does not take a similar-looking path for the preview", () => {
    expect(isReactPreview("/reactor/app")).toBe(false);
  });
});
