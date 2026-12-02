import { useRef, useState } from "react";

import { type Edge, percentOf, type Segments, trimEdge } from "./timeline";

interface Props {
  segments: Segments;
  duration: number;
  position: number;
  onSeek: (time: number) => void;
  /** Called once when a drag of a part's end is released, with all the parts as they are then. */
  onTrim: (segments: Segments) => void;
}

/**
 * The bar under the video. Blue parts are kept, the gaps between them are cut. Click or drag on the bar to move the
 * playhead, drag the ends of a part to trim it. The arrow keys move the playhead when the bar has focus.
 */
export function EditorTimeline({ segments, duration, position, onSeek, onTrim }: Props) {
  const track = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState<Segments | null>(null);
  const trim = useRef<{ index: number; edge: Edge } | null>(null);
  const scrub = useRef(false);
  const shown = draft ?? segments;

  const timeAt = (clientX: number) => {
    const rect = track.current?.getBoundingClientRect();
    if (!rect || !rect.width) return 0;
    return Math.min(duration, Math.max(0, ((clientX - rect.left) / rect.width) * duration));
  };
  const down = (event: React.PointerEvent) => {
    if (event.button > 0 || !duration) return;
    const handle = (event.target as HTMLElement).closest<HTMLElement>("[data-edge]");
    track.current?.setPointerCapture?.(event.pointerId);
    if (handle) {
      trim.current = {
        index: Number(handle.dataset.part),
        edge: Number(handle.dataset.edge) as Edge,
      };
      setDraft(segments);
    } else {
      scrub.current = true;
      onSeek(timeAt(event.clientX));
    }
    event.preventDefault();
  };
  const move = (event: React.PointerEvent) => {
    if (trim.current)
      setDraft((current) =>
        trimEdge(
          current ?? segments,
          trim.current!.index,
          trim.current!.edge,
          timeAt(event.clientX),
          duration,
        ),
      );
    else if (scrub.current) onSeek(timeAt(event.clientX));
  };
  const up = () => {
    if (trim.current && draft) onTrim(draft);
    trim.current = null;
    scrub.current = false;
    setDraft(null);
  };
  const key = (event: React.KeyboardEvent) => {
    const step = event.shiftKey ? 5 : 1;
    if (event.key === "ArrowLeft") onSeek(Math.max(0, position - step));
    else if (event.key === "ArrowRight") onSeek(Math.min(duration, position + step));
    else return;
    event.preventDefault();
  };

  return (
    <div className="xtl">
      <div
        className="xtrack"
        ref={track}
        role="slider"
        tabIndex={0}
        aria-label="Position in the video"
        aria-valuemin={0}
        aria-valuemax={Math.round(duration)}
        aria-valuenow={Math.round(position)}
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={up}
        onKeyDown={key}
      >
        {shown.map(([start, end], index) => (
          <i
            key={index}
            className={`xseg${draft && trim.current?.index === index ? " trim" : ""}`}
            data-part={index}
            style={{
              left: `${percentOf(start, duration)}%`,
              width: `${percentOf(end - start, duration)}%`,
            }}
          >
            <b
              className="xh l"
              data-part={index}
              data-edge="0"
              title="Drag to trim the start of this part"
            />
            <b
              className="xh r"
              data-part={index}
              data-edge="1"
              title="Drag to trim the end of this part"
            />
          </i>
        ))}
        <i className="xph" style={{ left: `${percentOf(position, duration)}%` }} />
      </div>
    </div>
  );
}
