import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";

import { AccountPicker } from "@/pages/schedule/SchedulePage";
import type { PublishingAccountSummary } from "@/shared/api/types";

const ACCOUNTS: PublishingAccountSummary[] = [
  { id: "fb1", name: "My Page", platform: "facebook" },
  { id: "yt1", name: "Gaming Shorts", platform: "youtube" },
  { id: "ig1", name: "@mybrand", platform: "instagram" },
  { id: "yt2", name: "Vlogs", platform: "youtube" },
];

function Harness({ supported }: { supported?: string[] }) {
  const [selected, setSelected] = useState<string[]>([]);
  return (
    <MemoryRouter>
      <AccountPicker accounts={ACCOUNTS} supported={supported} selected={selected} change={setSelected} />
      <output data-testid="picked">{selected.slice().sort().join(",")}</output>
    </MemoryRouter>
  );
}

describe("Post to, grouped by platform", () => {
  afterEach(cleanup);

  it("shows one group per platform, in the usual order, with its accounts inside", () => {
    render(<Harness />);
    const groups = screen.getAllByRole("group");
    expect(groups.map((group) => within(group).getByText(/YouTube|Instagram|Facebook/).textContent)).toEqual([
      "YouTube",
      "Instagram",
      "Facebook",
    ]);
    expect(within(groups[0]).getByText("Gaming Shorts")).toBeInTheDocument();
    expect(within(groups[0]).getByText("Vlogs")).toBeInTheDocument();
    expect(within(groups[0]).getByText("0/2")).toBeInTheDocument();
  });

  it("a group's box picks and clears all of its accounts", () => {
    render(<Harness />);
    const all = screen.getByLabelText("All YouTube accounts");
    fireEvent.click(all);
    expect(screen.getByTestId("picked").textContent).toBe("yt1,yt2");
    expect(screen.getByText("2/2")).toBeInTheDocument();
    fireEvent.click(all);
    expect(screen.getByTestId("picked").textContent).toBe("");
  });

  it("picking one account leaves the group half picked", () => {
    render(<Harness />);
    fireEvent.click(screen.getByLabelText("Vlogs"));
    const all = screen.getByLabelText("All YouTube accounts") as HTMLInputElement;
    expect([all.checked, all.indeterminate]).toEqual([false, true]);
    expect(screen.getByText("1/2")).toBeInTheDocument();
  });

  it("a photo post only offers the platforms that take photos", () => {
    render(<Harness supported={["facebook", "instagram"]} />);
    expect(screen.queryByText("YouTube")).not.toBeInTheDocument();
    expect(screen.getAllByRole("group")).toHaveLength(2);
  });
});
