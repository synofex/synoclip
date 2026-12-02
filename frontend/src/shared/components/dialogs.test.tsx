import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ask, askText, confirmThen, DialogHost } from "./dialogs";

afterEach(cleanup);

describe("app dialogs", () => {
  it("resolves a confirm with the button chosen and names itself for screen readers", async () => {
    render(<DialogHost />);
    let answer: boolean | undefined;
    act(() => { void ask({ title: "Delete it?", message: "Gone for good.", confirmLabel: "Delete", danger: true }).then((v) => { answer = v; }); });
    expect(screen.getByRole("dialog", { name: "Delete it?" })).toBeInTheDocument();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Delete" })); });
    expect(answer).toBe(true);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
  it("cancels with Escape", async () => {
    render(<DialogHost />);
    let answer: boolean | undefined;
    act(() => { void ask({ title: "Sure?", message: "x", confirmLabel: "Yes" }).then((v) => { answer = v; }); });
    await act(async () => { fireEvent.keyDown(document, { key: "Escape" }); });
    expect(answer).toBe(false);
  });
  it("keeps the typed confirmation disabled until the exact text is typed", async () => {
    render(<DialogHost />);
    let answer: string | null | undefined;
    act(() => { void askText({ title: "Remove Ali?", message: "x", label: "Name", mustType: "Ali", confirmLabel: "Remove" }).then((v) => { answer = v; }); });
    const button = screen.getByRole("button", { name: "Remove" });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Ali" } });
    expect(button).toBeEnabled();
    await act(async () => { fireEvent.click(button); });
    expect(answer).toBe("Ali");
  });
  it("runs the action only after a yes", async () => {
    render(<DialogHost />);
    let ran = 0;
    act(() => { void confirmThen("Remove the saved key?", () => { ran += 1; }); });
    expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Cancel" })); });
    expect(ran).toBe(0);
  });
});
