import { type ReactNode, useEffect, useState } from "react";

import { Modal } from "./Modal";

/**
 * The app's own confirm, prompt and notice dialogs, replacing window.confirm, window.prompt and window.alert (which
 * have no styling, block the page and read badly to screen readers). Mount <DialogHost /> once, then anywhere:
 *   if (!(await ask({ title, message, confirmLabel, danger: true }))) return;
 *   const typed = await askText({ ..., mustType: name });   // the text, or null if cancelled
 *   await tell({ title, message });
 */
interface AskOptions { title: string; message: ReactNode; confirmLabel: string; danger?: boolean }
interface AskTextOptions extends AskOptions {
  label: string;
  /** The person must type exactly this before the button works (closing an account, removing a streamer). */
  mustType?: string;
  placeholder?: string;
  optional?: boolean;
}
interface TellOptions { title: string; message: ReactNode }
type Open =
  | ({ kind: "ask"; done: (value: boolean) => void } & AskOptions)
  | ({ kind: "text"; done: (value: string | null) => void } & AskTextOptions)
  | ({ kind: "tell"; done: () => void } & TellOptions);

let show: ((next: Open | null) => void) | null = null;
let current: Open | null = null;

function present(next: Open) {
  // a second dialog while one is open cancels the first, so nothing is left waiting
  if (current?.kind === "ask") current.done(false);
  else if (current?.kind === "text") current.done(null);
  else if (current?.kind === "tell") current.done();
  current = next;
  show?.(next);
}

export const ask = (options: AskOptions) => new Promise<boolean>((resolve) => present({ kind: "ask", done: resolve, ...options }));
export const askText = (options: AskTextOptions) => new Promise<string | null>((resolve) => present({ kind: "text", done: resolve, ...options }));
/** "Are you sure?" then run the action. The button says what it does (Remove, Delete...) from the question's first word. */
export function confirmThen(message: string, action: () => unknown) {
  const verb = message.match(/^(Remove|Delete|Disable|Enable|Decline|Stop|Cancel|Make)\b/)?.[1];
  return ask({ title: message.endsWith("?") && message.length < 60 ? message : "Please confirm", message, confirmLabel: verb ?? "Yes, continue", danger: !["Enable", "Make", undefined].includes(verb) })
    .then((ok) => (ok ? action() : undefined));
}
export const tell = (options: TellOptions) => new Promise<void>((resolve) => present({ kind: "tell", done: resolve, ...options }));

export function DialogHost() {
  const [open, setOpen] = useState<Open | null>(null);
  const [text, setText] = useState("");
  useEffect(() => {
    show = (next) => { setText(""); setOpen(next); };
    return () => { show = null; };
  }, []);

  const close = (value: boolean | string | null) => {
    const was = open;
    current = null;
    setOpen(null);
    if (!was) return;
    if (was.kind === "ask") was.done(Boolean(value));
    else if (was.kind === "text") was.done(typeof value === "string" ? value : null);
    else was.done();
  };

  if (!open) return null;
  if (open.kind === "tell") {
    return (
      <Modal title={open.title} onClose={() => close(true)} footer={<button className="button button--primary" type="button" data-autofocus onClick={() => close(true)}>OK</button>}>
        <div className="modal__text">{open.message}</div>
      </Modal>
    );
  }
  const danger = open.danger ? "button--danger" : "button--primary";
  if (open.kind === "ask") {
    return (
      <Modal
        title={open.title}
        onClose={() => close(false)}
        footer={
          <>
            <button className="button" type="button" onClick={() => close(false)}>Cancel</button>
            <button className={`button ${danger}`} type="button" data-autofocus onClick={() => close(true)}>{open.confirmLabel}</button>
          </>
        }
      >
        <div className="modal__text">{open.message}</div>
      </Modal>
    );
  }
  const ready = open.mustType ? text.trim() === open.mustType : open.optional || text.trim().length > 0;
  return (
    <Modal
      title={open.title}
      onClose={() => close(null)}
      footer={
        <>
          <button className="button" type="button" onClick={() => close(null)}>Cancel</button>
          <button className={`button ${danger}`} type="button" disabled={!ready} onClick={() => close(text)}>{open.confirmLabel}</button>
        </>
      }
    >
      <div className="modal__text">{open.message}</div>
      <label className="modal__field">
        {open.mustType ? <>Type <b>{open.mustType}</b> to confirm</> : open.label}
        <input
          value={text}
          data-autofocus
          autoComplete="off"
          spellCheck={false}
          placeholder={open.placeholder}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => { if (event.key === "Enter" && ready) close(text); }}
        />
      </label>
    </Modal>
  );
}
