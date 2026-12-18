import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalReportsWorkspace } from "@/components/medical-reports-workspace";

const { runtimeFetch } = vi.hoisted(() => ({ runtimeFetch: vi.fn() }));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));

describe("synthetic Medical reports workspace", () => {
  beforeEach(() => runtimeFetch.mockReset());

  it("keeps upload controls absent when the development feature gate is off", async () => {
    render(<MedicalReportsWorkspace enabled={false} />);
    expect(await screen.findByText("Medical report ingestion is disabled")).toBeVisible();
    expect(document.querySelector('input[type="file"]')).toBeNull();
  });

  it("shows extracted provenance and permits user confirmation", async () => {
    const report = { report_id: "synthetic-report", title: "Synthetic report", category: "laboratory", report_date: null,
      evidence: [{ validation_state: "needs_review", extraction_method: "table_parser", original_extracted_text: "140 | 4.2 | mmol/L", section_heading: "Synthetic table" }],
      extraction_diagnostics: { reconciliation_events: [], ambiguous_associations: [{ source_ref: "s0", source_span: "140 | 4.2 | mmol/L" }] },
      observations: [{ observation_id: "synthetic-observation", analyte_name: "Fictional analyte", current_analyte_name: "Fictional analyte",
        result_kind: "numeric", result_state: "present", current_result_state: "present", original_measurement_text: "140 mmol/L",
        current_measurement_text: "140 mmol/L", original_unit_text: "mmol/L", current_unit_text: "mmol/L", original_reference_range_text: null,
        comparison_outcome: "not_assessable", confirmation_state: "unconfirmed", evidence_validation_state: "validated",
        evidence: [{ page_number: 1, section_heading: "Synthetic panel", original_extracted_text: "Fictional analyte: 140 mmol/L.", validation_state: "validated" }] }] };
    runtimeFetch.mockImplementation(async (path: string) => {
      if (path === "/api/medical/documents") return Response.json({ documents: [{ document_id: "synthetic-document", original_filename: "synthetic.txt", file_type: "txt", file_size: 20, uploaded_at: "now", processing_status: "ready", extraction_error_code: null, page_count: null }] });
      if (path === "/api/medical/reports") return Response.json({ reports: [{ report_id: report.report_id, source_document_id: "synthetic-document" }] });
      if (path === "/api/medical/laboratory/records") return Response.json({ records: [] });
      if (path === "/api/medical/reports/synthetic-report") return Response.json(report);
      if (path === "/api/medical/observations/synthetic-observation/confirm") return Response.json({ confirmation_state: "confirmed" });
      return Response.json({}, { status: 200 });
    });
    render(<MedicalReportsWorkspace enabled={true} />);
    fireEvent.click(await screen.findByRole("button", { name: "Review" }));
    expect(await screen.findByText("Fictional analyte: 140 mmol/L.")).toBeVisible();
    expect(screen.getByText(/flattened table row has ambiguous label\/value associations/i)).toBeVisible();
    expect(screen.getByText("140 | 4.2 | mmol/L")).toBeVisible();
    expect(screen.getByRole("article")).toHaveTextContent("Extracted: 140 mmol/L");
    expect(screen.getByRole("article")).not.toHaveTextContent("Extracted: 140 mmol/L mmol/L");
    expect(screen.getByRole("button", { name: "Confirm reviewed value" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Confirm reviewed value" }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/observations/synthetic-observation/confirm", expect.objectContaining({ method: "POST" })));
  });

  it.each([
    ["diagnostics absent", undefined, false],
    ["reconciliation events absent", { ambiguous_associations: [] }, false],
    ["diagnostic arrays empty", { reconciliation_events: [], ambiguous_associations: [] }, false],
    ["diagnostic arrays populated", {
      reconciliation_events: [
        { analyte_name: "Sodium", outcome: "model_incomplete", model_candidate: null },
        { analyte_name: "Potassium", outcome: "model_conflict", model_candidate: { numeric_value: "4.2" } },
      ],
      ambiguous_associations: [{ source_ref: "s0", source_span: "synthetic source row" }],
    }, true],
  ])("renders legacy report data when %s", async (_label, extractionDiagnostics, expectDiagnostics) => {
    const report = {
      report_id: "legacy-report", title: "Synthetic backward-compatible report", category_state: "present", category: "other", report_date: null,
      model_name: null, model_calls: 0, actual_provider_input_tokens: null, output_tokens: null, inference_duration_ms: 0,
      model_load_duration_ms: null, generation_tokens_per_second: null, text_extraction_duration_ms: 0,
      total_processing_duration_ms: 0, observations: [], evidence: [],
      ...(extractionDiagnostics === undefined ? {} : { extraction_diagnostics: extractionDiagnostics }),
    };
    runtimeFetch.mockImplementation(async (path: string) => {
      if (path === "/api/medical/documents") return Response.json({ documents: [{ document_id: "legacy-document", original_filename: "synthetic-legacy.pdf", file_type: "pdf", file_size: 12, uploaded_at: "now", processing_status: "ready", extraction_error_code: null, page_count: 1 }] });
      if (path === "/api/medical/reports") return Response.json({ reports: [{ report_id: "legacy-report", source_document_id: "legacy-document" }] });
      if (path === "/api/medical/laboratory/records") return Response.json({ records: [] });
      if (path === "/api/medical/reports/legacy-report") return Response.json(report);
      return Response.json({});
    });

    render(<MedicalReportsWorkspace enabled={true} />);
    fireEvent.click(await screen.findByRole("button", { name: "Review" }));
    expect(await screen.findByText("Synthetic backward-compatible report")).toBeVisible();
    if (expectDiagnostics) {
      expect(screen.getByText(/Model-assisted extraction was incomplete/)).toBeVisible();
      expect(screen.getByText(/ambiguous label\/value associations/)).toBeVisible();
      expect(screen.getByText(/Model candidate conflict for Potassium/)).toBeVisible();
    } else {
      expect(screen.queryByText(/Model-assisted extraction was incomplete/)).not.toBeInTheDocument();
      expect(screen.queryByText(/Model candidate conflict/)).not.toBeInTheDocument();
    }
  });
});
