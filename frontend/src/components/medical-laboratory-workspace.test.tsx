import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalLaboratoryWorkspace } from "@/components/medical-laboratory-workspace";

const { runtimeFetch } = vi.hoisted(() => ({ runtimeFetch: vi.fn() }));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));

const summary = { record_id: "synthetic-record", complete: true, total_observations: 2, confirmed_observations: 1, corrected_observations: 0,
  observations_awaiting_review: 1, eligible_confirmed_observations: 1, within_supplied_range: 1, below_supplied_range: 0,
  above_supplied_range: 0, cannot_be_assessed: 0, qualitative_observations: 1, conflicting_report_flags: 0,
  counts_note: "Confirmed numerical observations only." };

describe("synthetic Medical laboratory workspace", () => {
  beforeEach(() => { runtimeFetch.mockReset(); window.location.hash = ""; });

  it("requires record selection when multiple records exist and keeps their summaries separate", async () => {
    runtimeFetch.mockImplementation(async (path: string | undefined) => {
      const requestPath = path ?? "";
      if (requestPath === "/api/medical/laboratory/records") return Response.json({ records: [
        { record_id: "synthetic-record", created_at: "2026-01-01", report_count: 2, latest_report_date: "2026-02-01" },
        { record_id: "other-record", created_at: "2026-01-01", report_count: 1, latest_report_date: null },
      ] });
      if (requestPath.includes("/summary")) return Response.json({ summary });
      if (requestPath.includes("/observations?") && requestPath.includes("offset=1")) return Response.json({ observations: [], total: 2 });
      if (requestPath.includes("/observations?")) return Response.json({ observations: [{
        observation_id: "synthetic-observation", record_id: "synthetic-record", report_id: "synthetic-report",
        report_title: "Fictional panel", report_date: "2026-02-01", report_date_state: "present", source_document_id: "source",
        original_filename: "synthetic.txt", analyte_name: "Fictional sodium", current_analyte_name: "Fictional sodium",
        result_kind: "numeric", original_measurement_text: "140", original_numeric_value: "140", original_qualitative_term: null,
        original_unit_text: "mmol/L", current_measurement_text: "140", current_numeric_value: "140", current_qualitative_term: null,
        current_unit_text: "mmol/L", reference_state: "present", reference_lower: "135", reference_upper: "145",
        lower_inclusive: true, upper_inclusive: true, original_reference_range_text: "135–145 mmol/L",
        reference_unit_state: "present", reference_unit_text: "mmol/L", reported_flag_label: null, reported_flag_meaning: null,
        comparison_outcome: "within_supplied_range", comparison_reason_codes: [], evidence_validation_state: "validated",
        confirmation_state: "confirmed", correction_reason: null, correction_display_text: null,
        evidence: [{ page_number: 1, section_heading: "Synthetic chemistry", original_extracted_text: "Fictional sodium 140 mmol/L", extraction_method: "text_layer", validation_state: "validated" }],
        eligible_for_range_summary: true,
      }], total: 2 });
      return Response.json({});
    });
    render(<MedicalLaboratoryWorkspace enabled />);
    expect(await screen.findByText("Select a record to view its observations. Records are never combined automatically.")).toBeVisible();
    fireEvent.change(screen.getByRole("combobox", { name: "Select medical record" }), { target: { value: "synthetic-record" } });
    expect(await screen.findByText("Fictional sodium")).toBeVisible();
    expect(screen.getByText("140 mmol/L · within supplied range")).toBeVisible();
    expect(screen.getByText("Fictional sodium 140 mmol/L")).toBeVisible();
    expect(screen.getByText("Comparison against supplied report range · mmol/L")).toBeVisible();
    expect(screen.getByRole("button", { name: "Open source report" })).toBeVisible();
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("record_id=synthetic-record"), expect.any(Object)));
    fireEvent.change(screen.getByRole("combobox", { name: "Report category" }), { target: { value: "all" } });
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("category=all"), expect.any(Object)));
    fireEvent.change(screen.getByRole("textbox", { name: "Search observations" }), { target: { value: "sodium" } });
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("search=sodium"), expect.any(Object)));
    fireEvent.click(screen.getByRole("button", { name: "Load more (1 of 2)" }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("offset=1"), expect.any(Object)));
    const reportNavigation = vi.fn();
    window.addEventListener("documind:open-medical-report", reportNavigation, { once: true });
    fireEvent.click(screen.getByRole("button", { name: "Open source report" }));
    expect(reportNavigation).toHaveBeenCalledOnce();
    expect(window.location.hash).toBe("#reports");
  });

  it("shows a clean empty state when no synthetic records exist", async () => {
    runtimeFetch.mockResolvedValue(Response.json({ records: [] }));
    render(<MedicalLaboratoryWorkspace enabled />);
    expect(await screen.findByText("No medical records")).toBeVisible();
    expect(screen.queryByText(/No matching laboratory observations/)).toBeNull();
  });

  it("keeps the unavailable feature gate read-only", async () => {
    render(<MedicalLaboratoryWorkspace enabled={false} />);
    expect(await screen.findByText("Laboratory workspace is unavailable")).toBeVisible();
    expect(screen.queryByRole("combobox", { name: "Select medical record" })).toBeNull();
  });
});
