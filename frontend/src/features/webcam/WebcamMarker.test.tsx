import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { WebcamMarker } from "./WebcamMarker";
import type { Box } from "./box";

/** The picture answers like the server's still: a JPEG, or a refusal with the reason. */
function stubPicture(answer: "ok" | { refuse: string }) {
  const finder = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/find-webcam")) {
        finder(init?.method);
        return new Response(JSON.stringify({ cam: [0.6, 0.1, 0.3, 0.3] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (answer === "ok") return new Response(new Blob(["jpeg"]), { status: 200 });
      return new Response(JSON.stringify({ detail: answer.refuse }), {
        status: 404,
        headers: { "content-type": "application/json" },
      });
    }),
  );
  return finder;
}

function open(props: { cam?: Box | null; game?: Box | null } = {}) {
  const onSave = vi.fn(async () => undefined);
  const onClose = vi.fn();
  render(
    <WebcamMarker
      help="Drag a box over the webcam."
      picture="/api/creators/c1/frame"
      findUrl="/api/creators/c1/find-webcam"
      cam={props.cam ?? null}
      game={props.game ?? null}
      onSave={onSave}
      onClose={onClose}
    />,
  );
  return { onSave, onClose };
}

async function pictureLoaded() {
  const picture = await waitFor(() => {
    const img = document.querySelector<HTMLImageElement>(".wcm-stage img");
    expect(img).not.toBeNull();
    return img as HTMLImageElement;
  });
  fireEvent.load(picture);
}

describe("Webcam marker", () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:picture");
    URL.revokeObjectURL = vi.fn();
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("saves the box that was already marked, once the picture has loaded", async () => {
    stubPicture("ok");
    const { onSave, onClose } = open({ cam: [0.1, 0.2, 0.3, 0.4] });
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await pictureLoaded();
    await waitFor(() => expect(save).toBeEnabled());
    fireEvent.click(save);
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([0.1, 0.2, 0.3, 0.4], null));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it("'Find it for me' fills the box from the server's answer", async () => {
    const finder = stubPicture("ok");
    const { onSave } = open();
    await pictureLoaded();
    fireEvent.click(await screen.findByRole("button", { name: "Find it for me" }));
    await screen.findByText(/Found it/);
    expect(finder).toHaveBeenCalledWith("POST");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([0.6, 0.1, 0.3, 0.3], null));
  });

  it("refuses a game part without a webcam box", async () => {
    stubPicture("ok");
    const { onSave } = open({ game: [0.1, 0.1, 0.5, 0.5] });
    await pictureLoaded();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Draw the webcam box first");
    expect(onSave).not.toHaveBeenCalled();
  });

  it("shows the server's reason when there is no picture, and cannot be saved", async () => {
    stubPicture({
      refuse: "No wide video from this streamer yet, so there is nothing to look in.",
    });
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No wide video from this streamer yet",
    );
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("moves the box with the arrow keys", async () => {
    stubPicture("ok");
    const { onSave } = open({ cam: [0.2, 0.2, 0.2, 0.2] });
    await pictureLoaded();
    const stage = screen.getByRole("application");
    act(() => stage.focus());
    fireEvent.keyDown(stage, { key: "ArrowRight" });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith([0.205, 0.2, 0.2, 0.2], null));
  });
});
