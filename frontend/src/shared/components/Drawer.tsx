import { type ReactNode, useEffect } from "react";
import { createPortal } from "react-dom";

import "./Drawer.css";

/**
 * A panel that slides in from the right over the page. Escape and the close button close it; the dimmed area does
 * not, so a half-filled form is never lost by a stray click.
 */
export function Drawer({
  label,
  onClose,
  children,
}: {
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", key);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", key);
      document.body.style.overflow = overflow;
    };
  }, [onClose]);
  return createPortal(
    <div className="drawer-layer">
      <div className="drawer-scrim" aria-hidden="true" />
      <aside className="drawer" role="dialog" aria-modal="true" aria-label={label}>
        {children}
      </aside>
    </div>,
    document.body,
  );
}
