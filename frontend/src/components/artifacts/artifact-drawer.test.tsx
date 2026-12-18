import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ArtifactDrawer } from "./artifact-drawer";

const artifact = { id: "assistant-1:0", messageId: "assistant-1", title: "PYTHON artifact 1", language: "python", content: "print('safe')", extension: "py" };

describe("ArtifactDrawer", () => {
  it("copies content, downloads a text artifact, and closes from keyboard", async () => {
    const onCopy = vi.fn();
    const onClose = vi.fn();
    const createObjectURL = vi.fn().mockReturnValue("blob:artifact");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", { ...URL, createObjectURL, revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    render(<ArtifactDrawer artifact={artifact} copied={false} onCopy={onCopy} onClose={onClose} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy artifact" }));
    expect(onCopy).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "Download artifact" }));
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(click).toHaveBeenCalledOnce();
    await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:artifact"));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledOnce();
    click.mockRestore();
  });
});
