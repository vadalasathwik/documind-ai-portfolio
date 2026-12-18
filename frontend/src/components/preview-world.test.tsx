import { act, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PreviewWorld } from "@/components/preview-world";

vi.mock("@/lib/auth-context", () => ({
  AccountMenu: () => <button type="button">Account menu</button>,
}));
const { runtimeFetch } = vi.hoisted(() => ({ runtimeFetch: vi.fn() }));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));

describe("Medical Assistant preview", () => {
  beforeEach(() => runtimeFetch.mockResolvedValue(Response.json({ enabled: false })));

  it("keeps medical controls unavailable without collecting information when the gate is off", async () => {
    render(<PreviewWorld kind="health" />);

    expect(screen.getByRole("heading", { name: "Medical Assistant" })).toBeVisible();
    expect(await screen.findByText("PREVIEW · NOT OPERATIONAL")).toBeVisible();
    expect(screen.getByText(/Preview only. Medical uploads and document questions are not available/)).toBeVisible();
    for (const label of ["Documents", "Ask AI", "Health Summary"]) {
      expect(screen.getByRole("link", { name: label })).toBeVisible();
    }
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(document.querySelector('input[type="file"]')).toBeNull();
    expect(await screen.findByText("Medical workspace unavailable in this runtime")).toBeVisible();
    expect(screen.getByRole("link", { name: "Back to Home" })).toHaveAttribute("href", "/");
    expect(within(screen.getByRole("navigation", { name: "Medical Assistant pages" })).getAllByRole("link")).toHaveLength(3);
  });

  it("marks the selected primary Medical section", async () => {
    render(<PreviewWorld kind="health" />);

    const navigation = screen.getByRole("navigation", { name: "Medical Assistant pages" });
    expect(await within(navigation).findByRole("link", { name: "Health Summary" })).toHaveAttribute("aria-current", "page");
    expect(within(navigation).getByRole("link", { name: "Documents" })).not.toHaveAttribute("aria-current", "page");

    act(() => {
      window.location.hash = "#ask";
      window.dispatchEvent(new Event("hashchange"));
    });

    expect(within(navigation).getByRole("link", { name: "Ask AI" })).toHaveAttribute("aria-current", "page");
    expect(within(navigation).getByRole("link", { name: "Health Summary" })).not.toHaveAttribute("aria-current", "page");
  });
});
