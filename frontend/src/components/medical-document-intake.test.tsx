import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalDocumentIntake } from "@/components/medical-document-intake";

const { runtimeFetch } = vi.hoisted(() => ({ runtimeFetch: vi.fn() }));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));

describe("unified synthetic Medical document intake", () => {
  beforeEach(() => {
    runtimeFetch.mockReset();
    runtimeFetch.mockImplementation(async (path: string) => {
      if (path === "/api/medical/laboratory/records") return Response.json({ records: [{ record_id: "record-synthetic", report_count: 0 }] });
      if (path.startsWith("/api/medical/documents/workspace")) return Response.json({ documents: [] });
      return Response.json({ document: { document_id: "document-synthetic" } }, { status: 202 });
    });
  });

  it("queues multiple typed files and routes them to the existing authorized workflows", async () => {
    render(<MedicalDocumentIntake enabled locale="en" onUploaded={() => undefined} onOpenReport={() => undefined} onOpenPrescription={() => undefined} onViewOverview={() => undefined} />);
    const input = await screen.findByLabelText(/Upload documents/);
    const lab = new File(["Synthetic laboratory report"], "synthetic-lab-report.txt", { type: "text/plain" });
    const summary = new File(["Synthetic visit summary"], "synthetic-visit-note.txt", { type: "text/plain" });
    fireEvent.change(input, { target: { files: [lab, summary] } });
    expect(await screen.findByRole("combobox", { name: "Document type for synthetic-lab-report.txt" })).toHaveValue("laboratory");
    expect(screen.getByRole("combobox", { name: "Document type for synthetic-visit-note.txt" })).toHaveValue("visit_note");
    await screen.findByRole("button", { name: "Upload documents" });
    fireEvent.click(screen.getByRole("button", { name: "Upload documents" }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/documents/upload-to-record", expect.objectContaining({ method: "POST" })));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/documents/archive-upload", expect.objectContaining({ method: "POST" })));
    expect(await screen.findByText(/Upload finished: 2 saved for processing, 0 not saved/)).toBeVisible();
  });

  it("supports owner-scoped creation of an empty record without adding fixture data", async () => {
    runtimeFetch.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/medical/laboratory/records") return Response.json({ records: [] });
      if (path.startsWith("/api/medical/documents/workspace")) return Response.json({ documents: [] });
      if (path === "/api/medical/records" && init?.method === "POST") return Response.json({ record: { record_id: "created-record", report_count: 0 } }, { status: 201 });
      return Response.json({});
    });
    render(<MedicalDocumentIntake enabled locale="en" onUploaded={() => undefined} onOpenReport={() => undefined} onOpenPrescription={() => undefined} onViewOverview={() => undefined} />);
    fireEvent.click(await screen.findByRole("button", { name: "Create synthetic record" }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/records", expect.objectContaining({ method: "POST" })));
    expect(await screen.findByText(/new empty Medical record is ready/)).toBeVisible();
  });

  it("keeps indexed availability separate from classification review and shows backend counts", async () => {
    runtimeFetch.mockImplementation(async (path: string) => {
      if (path === "/api/medical/laboratory/records") return Response.json({ records: [
        { record_id: "collection-one", report_count: 3, document_count: 3, created_at: "2026-12-15T10:00:00Z" },
        { record_id: "collection-two", report_count: 1, document_count: 1, created_at: "2026-12-14T10:00:00Z" },
      ] });
      if (path.startsWith("/api/medical/documents/workspace")) return Response.json({ documents: [
        ...["one", "two", "three"].map((name) => ({
          document_id: `doc-${name}`, record_id: "collection-one", original_filename: `${name}-lab.pdf`,
          file_type: "pdf", file_size: 2048, uploaded_at: "2026-12-15T10:30:00Z", processing_status: "ready",
          extraction_error_code: null, classification: "needs_review", report_id: `report-${name}`,
          prescription_id: null, report_confirmation_state: "unconfirmed", observations_awaiting_review: 0,
          prescription_confirmation_state: null, medication_candidates_awaiting_review: 0,
          index_status: "ready", index_progress: 100, index_error_code: null, saved: true, extracted: true,
          classification_needed: true, needs_review: false, indexed: true, available_to_ask_ai: true,
          index_chunk_count: 1, embedding_count: 1,
        })),
      ] });
      return Response.json({});
    });

    render(<MedicalDocumentIntake enabled locale="en" onUploaded={() => undefined} onOpenReport={() => undefined} onOpenPrescription={() => undefined} onViewOverview={() => undefined} />);

    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/documents/workspace", expect.anything()));
    await waitFor(() => expect(screen.getByLabelText("Document status counts").textContent).toContain("Indexed 3"));
    expect(screen.getAllByText("Classification needed")).toHaveLength(4);
    expect(screen.getAllByText("Available to Ask AI")).toHaveLength(3);
    expect(screen.getByLabelText("Document status counts")).toHaveTextContent("Indexed 3");
    expect(screen.getByLabelText("Document status counts")).toHaveTextContent("Ready for questions 3");
    expect(screen.getAllByText("Ready", { exact: true })).toHaveLength(3);
    const firstCollection = screen.getByRole("button", { name: /Select Separate workspace · 3 documents/ });
    expect(screen.getByRole("button", { name: /Select .*1 document/ })).toHaveAttribute("aria-pressed", "false");
    expect(firstCollection).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(firstCollection);
    expect(firstCollection).toHaveAttribute("aria-pressed", "true");
  });

  it("shows deletion pending without claiming completion and retries the same source", async () => {
    const source = {
      document_id: "pending-doc", record_id: "record-synthetic", original_filename: "synthetic-lab.pdf",
      file_type: "pdf", file_size: 2048, uploaded_at: "2026-12-15T10:30:00Z", processing_status: "ready",
      extraction_error_code: null, classification: "laboratory", report_id: "report-a", prescription_id: null,
      report_confirmation_state: "confirmed", observations_awaiting_review: 0, prescription_confirmation_state: null,
      medication_candidates_awaiting_review: 0, index_status: "ready", index_progress: 100, index_error_code: null,
      saved: true, extracted: true, classification_needed: false, needs_review: false, indexed: true,
      available_to_ask_ai: false, index_chunk_count: 1, embedding_count: 1,
      deletion_state: "pending", deletion_last_error_code: "projection_cleanup_pending", deletion_attempt_count: 1,
    };
    let pending = true;
    let deleteCalls = 0;
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path === "/api/medical/laboratory/records") return Response.json({ records: [{ record_id: "record-synthetic", report_count: 1, document_count: 1 }] });
      if (path.startsWith("/api/medical/documents/workspace")) return Response.json({ documents: pending ? [source] : [] });
      if (path === "/api/medical/documents/pending-doc" && init?.method === "DELETE") {
        deleteCalls += 1;
        if (deleteCalls === 1) return Response.json({ status: "pending", error_code: "projection_cleanup_pending" }, { status: 202 });
        pending = false;
        return new Response(null, { status: 204 });
      }
      return Response.json({});
    });

    render(<MedicalDocumentIntake enabled locale="en" onUploaded={() => undefined} onOpenReport={() => undefined} onOpenPrescription={() => undefined} onViewOverview={() => undefined} />);
    expect(await screen.findByText("Deletion pending · projection_cleanup_pending")).toBeVisible();
    expect(screen.getByRole("button", { name: "Retry deletion cleanup synthetic-lab.pdf" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Retry deletion cleanup synthetic-lab.pdf" }));
    expect(await screen.findByText(/Deletion of synthetic-lab.pdf is pending/)).toBeVisible();
    expect(screen.getByText("Deletion pending")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Retry deletion cleanup synthetic-lab.pdf" }));
    await waitFor(() => expect(deleteCalls).toBe(2));
    await waitFor(() => expect(screen.queryByText("synthetic-lab.pdf")).not.toBeInTheDocument());
    expect(confirm).toHaveBeenCalledTimes(2);
    confirm.mockRestore();
  });
});
