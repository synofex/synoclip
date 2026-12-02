import { type ReactNode, useEffect, useRef } from "react";
import { createPortal } from "react-dom";

import "./DialogShell.css";

const FOCUSABLE =
  'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';

interface Props {
  /** Names the dialog for screen readers. */
  label: string;
  /** Called on Escape and when the dimmed area is pressed. It may ask first (unsaved changes) and then leave. */
  onClose: () => void | Promise<void>;
  children: ReactNode;
  /** A small dialog (a message), not the big two-column editor. */
  small?: boolean;
}

/**
 * A big dialog that sits over the page it was opened from (the page behind stays where it was), dimmed and slightly
 * blurred, like the current app's clip editor. It names itself for screen readers, takes focus, keeps Tab inside,
 * closes on Escape, stops the page behind from scrolling and gives focus back. A smaller dialog opened on top of it
 * (a confirmation) is left to handle its own Escape and Tab.
 */
export function DialogShell({ label, onClose, children, small }: Props) {
  const panel = useRef<HTMLDivElement>(null);
  const latest = useRef(onClose);
  latest.current = onClose;

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const node = panel.current;
    node?.focus();
    const onTop = () => {
      const open = document.querySelectorAll('[role="dialog"][aria-modal="true"]');
      return open[open.length - 1] === node;
    };
    const key = (event: KeyboardEvent) => {
      if (!node || !onTop()) return;
      if (event.key === "Escape") {
        event.stopPropagation();
        void latest.current();
      } else if (event.key === "Tab") {
        const items = [...node.querySelectorAll<HTMLElement>(FOCUSABLE)];
        if (!items.length) return event.preventDefault();
        const first = items[0];
        const last = items[items.length - 1];
        if (
          event.shiftKey &&
          (document.activeElement === first || document.activeElement === node)
        ) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", key, true);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", key, true);
      document.body.style.overflow = overflow;
      opener?.focus?.();
    };
  }, []);

  // in the page itself, not inside the app shell: a page header or sidebar can never paint over it
  return createPortal(
    <div className="dialog-layer">
      <div className="dialog-scrim" aria-hidden="true" onClick={() => void latest.current()} />
      <div
        className={`dialog-shell${small ? " dialog-shell--small" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
        ref={panel}
      >
        {children}
      </div>
    </div>,
    document.body,
  );
}
