import { type ReactNode, useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";

import "./Modal.css";

interface ModalProps {
  title: string;
  description?: string;
  onClose: () => void;
  children?: ReactNode;
  footer?: ReactNode;
  /** While something is being saved the dialog cannot be closed with Escape. */
  busy?: boolean;
  wide?: boolean;
}

const FOCUSABLE =
  'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';

/**
 * A dialog that behaves like one: it names itself for screen readers, takes focus when it opens, keeps Tab inside
 * it, closes on Escape (unless it is busy), stops the page behind it from scrolling and gives focus back to what
 * opened it. The dimmed area around it does not close it, so a half-filled form is never lost by a stray click.
 */
export function Modal({ title, description, onClose, children, footer, busy, wide }: ModalProps) {
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const descId = useId();
  const latest = useRef({ onClose, busy });
  latest.current = { onClose, busy };

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const node = panel.current;
    (node?.querySelector<HTMLElement>("[data-autofocus]") ?? node)?.focus();
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !latest.current.busy) {
        event.stopPropagation();
        latest.current.onClose();
      } else if (event.key === "Tab" && node) {
        const items = [...node.querySelectorAll<HTMLElement>(FOCUSABLE)];
        if (!items.length) {
          event.preventDefault();
          return;
        }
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

  return createPortal(
    <div className="modal-layer">
      <div className="modal-scrim" aria-hidden="true" />
      <div
        className={`modal${wide ? " modal--wide" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descId : undefined}
        tabIndex={-1}
        ref={panel}
      >
        <header className="modal__head">
          <h2 id={titleId}>{title}</h2>
          {description && <p id={descId}>{description}</p>}
        </header>
        {children && <div className="modal__body">{children}</div>}
        {footer && <footer className="modal__foot">{footer}</footer>}
      </div>
    </div>,
    document.body,
  );
}

interface ConfirmProps {
  title: string;
  message: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  busy?: boolean;
  error?: string;
  onConfirm: () => void;
  onClose: () => void;
}

/** "Are you sure?" in the app's own dialog: names what will happen, and the one button that does it. */
export function ConfirmModal({
  title,
  message,
  confirmLabel,
  danger,
  busy,
  error,
  onConfirm,
  onClose,
}: ConfirmProps) {
  return (
    <Modal
      title={title}
      busy={busy}
      onClose={onClose}
      footer={
        <>
          <button className="button" type="button" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button
            className={`button ${danger ? "button--danger" : "button--primary"}`}
            type="button"
            data-autofocus
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? "Please wait…" : confirmLabel}
          </button>
        </>
      }
    >
      <div className="modal__text">{message}</div>
      {error && (
        <p className="modal__error" role="alert">
          {error}
        </p>
      )}
    </Modal>
  );
}
