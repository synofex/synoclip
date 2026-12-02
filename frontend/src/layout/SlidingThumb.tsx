import { useLayoutEffect, useRef, useState } from "react";

export interface ThumbBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

/**
 * The marker that slides to the open page's item, like the current app's sidebar and settings list: one shape that
 * moves (with a little spring) from the item you were on to the one you chose, instead of the highlight jumping.
 *
 * `selector` finds the active item inside the container; `key` is whatever changes when the active item does (the
 * address, the collapsed state). Put `<SlidingThumb box={thumb} />` first inside the container and give the
 * container `position: relative`. Until the marker has been measured (or where nothing can be measured) the
 * active item keeps its own highlight, so nothing is ever left unmarked.
 */
export function useSlidingThumb<T extends HTMLElement>(selector: string, key: unknown) {
  const ref = useRef<T>(null);
  const [thumb, setThumb] = useState<ThumbBox | null>(null);

  useLayoutEffect(() => {
    const measure = () => {
      const box = ref.current;
      const active = box?.querySelector<HTMLElement>(selector);
      if (!box || !active || !active.offsetWidth) return setThumb(null);
      const next = {
        x: active.offsetLeft,
        y: active.offsetTop,
        w: active.offsetWidth,
        h: active.offsetHeight,
      };
      setThumb((was) =>
        was && was.x === next.x && was.y === next.y && was.w === next.w && was.h === next.h
          ? was
          : next,
      );
    };
    measure();
    if (typeof ResizeObserver === "undefined" || !ref.current) return;
    const watch = new ResizeObserver(measure);
    watch.observe(ref.current);
    return () => watch.disconnect();
  }, [selector, key]);

  return { ref, thumb };
}

export function SlidingThumb({ box }: { box: ThumbBox | null }) {
  // the first placement is without motion, so the marker does not fly in from the corner
  const placed = useRef(false);
  const first = Boolean(box) && !placed.current;
  if (box) placed.current = true;
  return (
    <i
      className={`mthumb${box ? " on" : ""}${first ? " mthumb--still" : ""}`}
      aria-hidden="true"
      style={
        box
          ? { width: box.w, height: box.h, transform: `translate(${box.x}px, ${box.y}px)` }
          : undefined
      }
    />
  );
}
