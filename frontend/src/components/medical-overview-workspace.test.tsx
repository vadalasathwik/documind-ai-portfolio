import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalOverviewWorkspace } from "@/components/medical-overview-workspace";

vi.mock("@/lib/runtime-api", () => ({ runtimeFetch: vi.fn() }));
import { runtimeFetch } from "@/lib/runtime-api";

const records = { records: [{ record_id: "synthetic-record-a", report_count: 1 }] };
const understanding = {
  record_id: "synthetic-record-a", documents: [{ document_id: "doc-a", filename: "synthetic-lab.txt", classification: "laboratory", processing_status: "ready" }],
  documents_requiring_review: [],
  laboratory_findings: [{ observation_id: "obs-a", report_id: "report-a", source_document_id: "doc-a", source_filename: "synthetic-lab.txt", test_name: "Synthetic analyte Z", recorded_value: "150.25", unit: "mmol/L", report_interval: "135–145 mmol/L", assessment: "above_supplied_range", assessment_note: "Compared only with this report's supplied interval.", general_explanation: null, reference_status: "unavailable_no_approved_reference_content" }],
  eligible_historical_comparisons: [{ analyte_name: "Synthetic analyte Z", unit: "mmol/L", earlier_report_date: "2026-04-10", earlier_value: "148", earlier_source_document_id: "doc-prior", earlier_source_filename: "synthetic-lab-prior.txt", report_date: "2026-05-10", value: "150.25", difference_from_previous: "2.25", source_document_id: "doc-a", source_filename: "synthetic-lab.txt", comparison_note: "Descriptive Decimal difference; not clinical interpretation." }],
  medicines_recorded_in_reviewed_prescriptions: [{ identity_as_recorded: "Fictional Tablet 5 mg", generic_name: null, active_ingredients: [], strength: "5 mg", formulation: "tablet", reference_status: "unavailable_no_approved_reference_content", instructions: { dose: "1 tablet", route: "oral", frequency: "twice daily", duration: null, food_or_other_instructions: "with food" }, original_instruction_text: "Take 1 tablet twice daily with food.", source_document_id: "doc-rx", source_filename: "synthetic-rx.txt", confirmation_state: "confirmed" }],
  missing_information: [{ kind: "duration", source_document_id: "doc-rx", detail: "Confirmed prescription is missing or has unresolved duration." }],
  healthcare_professional_questions: [{ source_document_id: "doc-a", text_key: "ask_healthcare_professional_about_reported_result" }],
  source_references: [], reference_content_status: "unavailable_no_approved_local_catalog_entries", model_calls: 0,
};

function response(payload: unknown) { return new Response(JSON.stringify(payload), { status: 200, headers: { "Content-Type": "application/json" } }); }

describe("Medical patient understanding overview", () => {
  beforeEach(() => {
    vi.mocked(runtimeFetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response(records);
      if (url.includes("/documents/workspace")) return response({ documents: understanding.documents });
      if (url.includes("/laboratory/records/") && url.includes("summary")) return response({ summary: { total_observations: 1, observations_awaiting_review: 0, below_supplied_range: 0, above_supplied_range: 1, cannot_be_assessed: 0 } });
      if (url.includes("/api/medical/prescriptions?")) return response({ total: 1 });
      if (url.includes("/understanding")) return response({ understanding });
      return response({});
    });
  });

  it("shows a deterministic source-backed summary and preserves instruction text verbatim", async () => {
    render(<MedicalOverviewWorkspace enabled locale="en" onNavigate={vi.fn()} onOpenReport={vi.fn()} onOpenPrescription={vi.fn()} />);
    expect(await screen.findByText("Patient summary")).toBeInTheDocument();
    expect(screen.getAllByText(/150.25 mmol\/L/).length).toBeGreaterThan(0);
    expect(screen.getByText("Synthetic analyte Z: 150.25", { exact: true })).toBeInTheDocument();
    expect(screen.queryByText("Synthetic analyte Z: 150.25 mmol/L mmol/L", { exact: true })).not.toBeInTheDocument();
    expect(screen.getAllByText("Verified generic identity is unavailable; it is not inferred from the recorded name.").length).toBeGreaterThan(0);
    expect(screen.getAllByText("1 tablet", { exact: false }).length).toBeGreaterThan(0);
    expect(screen.getAllByText("twice daily", { exact: false }).length).toBeGreaterThan(0);
    expect(screen.getAllByText("with food", { exact: false }).length).toBeGreaterThan(0);
    expect(screen.getByText(/Original prescription instructions/)).toBeInTheDocument();
    expect(screen.getByText(/Verified medical reference content is unavailable · 0 model calls/)).toBeInTheDocument();
    expect(vi.mocked(runtimeFetch).mock.calls.some(([url]) => String(url).includes("/understanding"))).toBe(true);
  });

  it("refreshes the deterministic summary after switching records", async () => {
    vi.mocked(runtimeFetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{ record_id: "synthetic-record-a", report_count: 1, document_count: 2 }, { record_id: "synthetic-record-b", report_count: 0, document_count: 1 }] });
      if (url.includes("/documents/workspace")) return response({ documents: [] });
      if (url.includes("/laboratory/records/") && url.includes("summary")) return response({ summary: { total_observations: 0, observations_awaiting_review: 0, below_supplied_range: 0, above_supplied_range: 0, cannot_be_assessed: 0 } });
      if (url.includes("/api/medical/prescriptions?")) return response({ total: 0 });
      if (url.includes("/understanding")) return response({ understanding: { ...understanding, documents: [], laboratory_findings: [], eligible_historical_comparisons: [], medicines_recorded_in_reviewed_prescriptions: [], missing_information: [], healthcare_professional_questions: [], source_references: [] } });
      return response({});
    });
    render(<MedicalOverviewWorkspace enabled locale="te" onNavigate={vi.fn()} onOpenReport={vi.fn()} onOpenPrescription={vi.fn()} />);
    await waitFor(() => expect(screen.getByLabelText("Overview document collection").querySelectorAll("option")).toHaveLength(2));
    fireEvent.change(await screen.findByLabelText("Overview document collection"), { target: { value: "synthetic-record-a" } });
    await waitFor(() => expect(vi.mocked(runtimeFetch).mock.calls.some(([url]) => String(url).includes("synthetic-record-a/understanding"))).toBe(true));
    await screen.findByText("రోగి సారాంశం");
    fireEvent.change(screen.getByLabelText("Overview document collection"), { target: { value: "synthetic-record-b" } });
    await waitFor(() => expect(vi.mocked(runtimeFetch).mock.calls.some(([url]) => String(url).includes("synthetic-record-b/understanding"))).toBe(true));
  });
});
