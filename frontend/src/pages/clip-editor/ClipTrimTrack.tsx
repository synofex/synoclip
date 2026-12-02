import { useRef } from "react";

interface Props {
  /** The stretch of video the editor can reach, in seconds. */
  min: number;
  max: number;
  /** Where the clip starts and ends now. */
  start: number;
  end: number;
  playhead: number;
  onTrim: (key: "start" | "end", time: number) => void;
  onSeek: (time: number) => void;
}

/**
 * The trim bar under the preview, like the current app's: the blue part is the clip, the grey parts are the video
 * just before and after it. Drag a blue end to trim, press the bar to move the playhead, or use the arrow keys on
 * an end (half a second a step, Shift for five).
 */
export function ClipTrimTrack({ min, max, start, end, playhead, onTrim, onSeek }: Props) {
  const track = useRef<HTMLDivElement>(null);
  const drag = useRef<"start" | "end" | "seek" | null>(null);
  const span = Math.max(0.001, max - min);
  const percent = (time: number) => Math.min(100, Math.max(0, ((time - min) / span) * 100));
  const timeAt = (clientX: number) => {
    const rect = track.current?.getBoundingClientRect();
    if (!rect || !rect.width) return min;
    return min + Math.min(1, Math.max(0, (clientX - rect.left) / rect.width)) * span;
  };

  const down = (event: React.PointerEvent) => {
    if (event.button > 0) return;
    const edge = (event.target as HTMLElement).closest<HTMLElement>("[data-edge]")?.dataset.edge;
    drag.current = edge === "start" || edge === "end" ? edge : "seek";
    track.current?.setPointerCapture?.(event.pointerId);
    if (drag.current === "seek") onSeek(timeAt(event.clientX));
    event.preventDefault();
  };
  const move = (event: React.PointerEvent) => {
    const mode = drag.current;
    if (!mode) return;
    if (mode === "seek") onSeek(timeAt(event.clientX));
    else onTrim(mode, timeAt(event.clientX));
  };
  const release = () => {
    drag.current = null;
  };
  const nudge = (key: "start" | "end") => (event: React.KeyboardEvent) => {
    const step = event.shiftKey ? 5 : 0.5;
    if (event.key === "ArrowLeft") onTrim(key, (key === "start" ? start : end) - step);
    else if (event.key === "ArrowRight") onTrim(key, (key === "start" ? start : end) + step);
    else return;
    event.preventDefault();
  };

  return (
    <div
      className="trim"
      ref={track}
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={release}
      onPointerCancel={release}
    >
      <i className="trim__rail" />
      <i
        className="trim__kept"
        style={{ left: `${percent(start)}%`, width: `${percent(end) - percent(start)}%` }}
      />
      <i className="trim__head" style={{ left: `${percent(playhead)}%` }} />
      {(["start", "end"] as const).map((key) => (
        <b
          key={key}
          className="trim__handle"
          role="slider"
          tabIndex={0}
          data-edge={key}
          aria-label={key === "start" ? "Where the clip starts" : "Where the clip ends"}
          aria-valuemin={Math.round(min)}
          aria-valuemax={Math.round(max)}
          aria-valuenow={Math.round(key === "start" ? start : end)}
          style={{ left: `${percent(key === "start" ? start : end)}%` }}
          onKeyDown={nudge(key)}
        />
      ))}
    </div>
  );
}
