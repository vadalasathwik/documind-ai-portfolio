import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalDocumentViewer } from "@/components/medical-document-viewer";

const { runtimeFetch } = vi.hoisted(() => ({ runtimeFetch: vi.fn() }));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));

describe("Medical original source viewer", () => {
  beforeEach(() => {
    runtimeFetch.mockReset();
    HTMLDialogElement.prototype.showModal = vi.fn(function (this: HTMLDialogElement) { this.open = true; });
    HTMLDialogElement.prototype.close = vi.fn(function (this: HTMLDialogElement) { this.open = false; });
    URL.createObjectURL = vi.fn(() => "blob:http://127.0.0.1/synthetic-pdf");
    URL.revokeObjectURL = vi.fn();
  });

  it("renders an authenticated PDF blob in-app at the cited page without sandboxing the PDF viewer", async () => {
    runtimeFetch.mockResolvedValue(new Response("synthetic pdf bytes", { headers: { "Content-Type": "application/pdf" } }));
    render(<MedicalDocumentViewer document={{ document_id: "synthetic-document", original_filename: "synthetic.pdf", file_type: "pdf", page_number: 3 }} onClose={vi.fn()} />);

    const frame = await screen.findByTitle("Original document: synthetic.pdf");
    expect(frame).toHaveAttribute("src", "blob:http://127.0.0.1/synthetic-pdf#page=3");
    expect(frame).not.toHaveAttribute("sandbox");
    expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/documents/synthetic-document/download");
  });

  it("displays fetched UTF-8 text as readable, escaped text", async () => {
    runtimeFetch.mockResolvedValue(new Response("Synthetic source <not markup>", { headers: { "Content-Type": "text/plain" } }));
    render(<MedicalDocumentViewer document={{ document_id: "synthetic-text", original_filename: "synthetic.txt", file_type: "txt" }} onClose={vi.fn()} />);

    expect(await screen.findByText("Synthetic source <not markup>")).toBeVisible();
    expect(screen.queryByTitle("Original document: synthetic.txt")).not.toBeInTheDocument();
  });
});
