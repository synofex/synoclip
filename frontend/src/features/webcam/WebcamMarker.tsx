import { useEffect, useRef, useState } from "react";

import { api } from "@/shared/api/client";
import { Modal } from "@/shared/components/Modal";
import { moveBox, newBox, nudge, resizeBox, type Box, type Handle } from "./box";
import "./WebcamMarker.css";

interface Props {
  title?: string;
  help: string;
  /** Address of a still picture of the stream. */
  picture: string;
  /** Address that looks for the webcam by itself (POST). Without it the "Find it for me" button is hidden. */
  findUrl?: string;
  /** What "Find it for me" sends (a pasted link is looked at by its address). */
  findBody?: unknown;
  /** How the picture is asked for, when it is not a plain GET (a pasted link is asked for with a POST). */
  pictureInit?: RequestInit;
  cam: Box | null;
  game: Box | null;
  onSave: (cam: Box | null, game: Box | null) => Promise<void>;
  onClose: () => void;
}

type Which = "cam" | "game";
type Drag = {
  mode: "new" | "move" | "size";
  start: [number, number];
  from: Box | null;
  handle?: Handle;
};
const HANDLES: Handle[] = ["nw", "ne", "sw", "se"];

/**
 * "Mark the webcam": draw a box over the webcam on a picture of the stream (and, if you like, one over the part of
 * the game to show). Drag to draw, drag a box to move it, drag a corner to resize, arrow keys to nudge (Shift resizes).
 * Boxes are fractions of the picture, which is what the server stores.
 */
export function WebcamMarker({
  title = "Mark the webcam",
  help,
  picture,
  findUrl,
  findBody,
  pictureInit,
  cam: camIn,
  game: gameIn,
  onSave,
  onClose,
}: Props) {
  const [cam, setCam] = useState<Box | null>(camIn);
  const [game, setGame] = useState<Box | null>(gameIn);
  const [which, setWhich] = useState<Which>("cam");
  const [state, setState] = useState<"loading" | "ready" | "none">("loading");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null);
  const drag = useRef<Drag | null>(null);
  const stage = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);

  const get = (target: Which) => (target === "cam" ? cam : game);
  const put = (target: Which, box: Box | null) => (target === "cam" ? setCam(box) : setGame(box));
  const at = (event: { clientX: number; clientY: number }): [number, number] => {
    const rect = image.current?.getBoundingClientRect();
    if (!rect || !rect.width || !rect.height) return [0, 0];
    return [
      Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width)),
      Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height)),
    ];
  };

  const down = (event: React.PointerEvent) => {
    if (state !== "ready" || event.button > 0) return;
    const target = event.target as HTMLElement;
    const boxEl = target.closest<HTMLElement>("[data-box]");
    const handle = target.closest<HTMLElement>("[data-handle]")?.dataset.handle as
      Handle | undefined;
    const point = at(event);
    let active = which;
    if (boxEl) {
      active = boxEl.dataset.box as Which;
      setWhich(active);
    }
    const current = get(active);
    drag.current =
      handle && current
        ? { mode: "size", start: point, from: current, handle }
        : boxEl && current
          ? { mode: "move", start: point, from: current }
          : { mode: "new", start: point, from: null };
    stage.current?.setPointerCapture?.(event.pointerId);
    stage.current?.focus({ preventScroll: true });
    event.preventDefault();
  };
  const move = (event: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const point = at(event);
    const next =
      d.mode === "new"
        ? newBox(d.start, point)
        : d.mode === "move" && d.from
          ? moveBox(d.from, d.start, point)
          : d.from && d.handle
            ? resizeBox(d.from, d.handle, point)
            : null;
    if (next) put(which, next);
  };
  const up = () => {
    drag.current = null;
  };
  const key = (event: React.KeyboardEvent) => {
    const box = get(which);
    if (!box || !event.key.startsWith("Arrow")) return;
    event.preventDefault();
    put(which, nudge(box, event.key, event.shiftKey));
  };

  const find = async () => {
    if (!findUrl) return;
    setBusy("find");
    setMessage(null);
    try {
      const result = await api<{ cam?: Box | null; note?: string }>(findUrl, {
        method: "POST",
        body: JSON.stringify(findBody ?? {}),
      });
      if (result?.cam) {
        setCam(result.cam);
        setWhich("cam");
        setMessage({ text: "Found it. Check the box, then save." });
      } else
        setMessage({
          text: result?.note || "No steady webcam was found. Draw the box by hand.",
          bad: true,
        });
    } catch (caught) {
      setMessage({
        text: caught instanceof Error ? caught.message : "Could not look for the webcam.",
        bad: true,
      });
    } finally {
      setBusy("");
    }
  };
  const save = async () => {
    if (game && !cam)
      return setMessage({
        text: "Draw the webcam box first. The game part is only used with it.",
        bad: true,
      });
    setBusy("save");
    setMessage(null);
    try {
      await onSave(cam, game);
      onClose();
    } catch (caught) {
      setMessage({ text: caught instanceof Error ? caught.message : "Could not save.", bad: true });
      setBusy("");
    }
  };

  // The picture is fetched once (making it can take a while on the server) and shown from memory; a failure shows
  // the reason the server gave.
  const [src, setSrc] = useState("");
  const [why, setWhy] = useState("");
  useEffect(() => {
    let cancelled = false;
    let url = "";
    void fetch(picture, { credentials: "same-origin", ...pictureInit })
      .then(async (response) => {
        if (!response.ok) {
          let reason = "";
          try {
            reason = (await response.json()).detail || "";
          } catch {
            /* not JSON */
          }
          throw new Error(reason || "No wide video from this streamer yet.");
        }
        const blob = await response.blob();
        if (cancelled) return;
        url = URL.createObjectURL(blob);
        setSrc(url);
      })
      .catch((caught: unknown) => {
        if (cancelled) return;
        setWhy(caught instanceof Error ? caught.message : "The picture couldn't be loaded.");
        setState("none");
      });
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [picture]);

  return (
    <Modal
      title={title}
      description={help}
      wide
      busy={Boolean(busy)}
      onClose={onClose}
      footer={
        <>
          <button className="button" type="button" onClick={onClose} disabled={Boolean(busy)}>
            Cancel
          </button>
          <button
            className="button button--primary"
            type="button"
            onClick={() => void save()}
            disabled={Boolean(busy) || state !== "ready"}
          >
            {busy === "save" ? "Saving…" : "Save"}
          </button>
        </>
      }
    >
      <div className="wcm-bar" role="group" aria-label="Which box to draw">
        <button type="button" aria-pressed={which === "cam"} onClick={() => setWhich("cam")}>
          Webcam
        </button>
        <button type="button" aria-pressed={which === "game"} onClick={() => setWhich("game")}>
          Game part <small>optional</small>
        </button>
        <span className="wcm-gap" />
        {findUrl && (
          <button
            type="button"
            className="button button--small"
            disabled={state !== "ready" || Boolean(busy)}
            onClick={() => void find()}
          >
            {busy === "find" ? "Looking…" : "Find it for me"}
          </button>
        )}
        <button
          type="button"
          className="button button--small"
          disabled={!get(which)}
          onClick={() => {
            put(which, null);
            if (which === "cam") setGame(null);
          }}
        >
          Clear
        </button>
      </div>
      {state === "none" ? (
        <p className="modal__error" role="alert">
          {why} Draw the box on a screenshot in the current app, or pick another framing.
        </p>
      ) : (
        <div
          className="wcm-stage"
          ref={stage}
          tabIndex={0}
          role="application"
          aria-label="Picture of the stream. Drag to draw a box. Arrow keys move the box, Shift with arrows resizes it."
          onPointerDown={down}
          onPointerMove={move}
          onPointerUp={up}
          onPointerCancel={up}
          onKeyDown={key}
        >
          {state === "loading" && <span className="wcm-say">Loading a picture of the stream…</span>}
          {src && (
            <img
              ref={image}
              src={src}
              alt=""
              draggable={false}
              onLoad={() => setState("ready")}
              onError={() => {
                setWhy("The picture couldn't be read.");
                setState("none");
              }}
              hidden={state !== "ready"}
            />
          )}
          {state === "ready" &&
            (["cam", "game"] as Which[]).map((target) => {
              const box = get(target);
              if (!box) return null;
              return (
                <div
                  key={target}
                  className={`wcm-box wcm-box--${target}${which === target ? " is-active" : ""}`}
                  data-box={target}
                  style={{
                    left: `${box[0] * 100}%`,
                    top: `${box[1] * 100}%`,
                    width: `${box[2] * 100}%`,
                    height: `${box[3] * 100}%`,
                  }}
                >
                  <b>{target === "cam" ? "Webcam" : "Game"}</b>
                  {which === target &&
                    HANDLES.map((handle) => (
                      <i
                        key={handle}
                        className={`wcm-handle wcm-handle--${handle}`}
                        data-handle={handle}
                      />
                    ))}
                </div>
              );
            })}
        </div>
      )}
      {message && (
        <p
          className={message.bad ? "modal__error" : "modal__note"}
          role={message.bad ? "alert" : "status"}
        >
          {message.text}
        </p>
      )}
    </Modal>
  );
}
