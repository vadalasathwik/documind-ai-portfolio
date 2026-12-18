import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalHistoryWorkspace } from "@/components/medical-history-workspace";

const { runtimeFetch } = vi.hoisted(() => ({ runtimeFetch: vi.fn() }));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));

const evidence = {
  source_document_id: "synthetic-doc-a", source_filename: "synthetic-report.txt", page_number: 1,
  section_heading: "Laboratory", table_heading: null, extracted_text: "Report date: 2026-01-02. Sodium: 140 mmol/L.",
  excerpt_truncated: false, validation_state: "validated",
};
const reports = [
  { report_id: "report-old", report_title: "Older synthetic report", report_category: "laboratory", report_date: "2026-01-02",
    date_status: "supported", original_report_date_text: "2026-01-02", source_document_id: "doc-old", source_filename: "old.txt",
    report_confirmation_state: "unconfirmed", observation_count: 1, confirmed_observation_count: 1, date_evidence: [evidence] },
  { report_id: "report-new", report_title: "Newer synthetic report", report_category: "laboratory", report_date: "2026-02-02",
    date_status: "supported", original_report_date_text: "2026-02-02", source_document_id: "doc-new", source_filename: "new.txt",
    report_confirmation_state: "unconfirmed", observation_count: 1, confirmed_observation_count: 1, date_evidence: [evidence] },
];

beforeEach(() => {
  runtimeFetch.mockImplementation(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/medical/laboratory/records")) return Response.json({ records: [{ record_id: "record-a", created_at: "2026-01-01", report_count: 2, latest_report_date: "2026-02-02" }] });
    if (url.endsWith("/timeline")) return Response.json({ timeline: { record_id: "record-a", complete: true, reports, counts_note: "Source dates only." } });
    if (url.endsWith("/trends")) return Response.json({ trends: { record_id: "record-a", complete: true, analytes: ["Sodium"], counts_note: "Confirmed values only.", series: [{
      analyte_name: "Sodium", unit: "mmol/L", point_count: 2, chartable: true, measurement_context: "compatible", excluded_counts: {}, points: [
        { observation_id: "obs-a", report_id: "report-old", report_date: "2026-01-02", report_title: "Older synthetic report", source_document_id: "doc-old", source_filename: "old.txt", original_value: "140", value: "140", unit: "mmol/L", confirmation_state: "confirmed", evidence: [evidence], x_percent: "5", y_percent: "95", change_from_previous: null },
        { observation_id: "obs-b", report_id: "report-new", report_date: "2026-02-02", report_title: "Newer synthetic report", source_document_id: "doc-new", source_filename: "new.txt", original_value: "141.25", value: "141.25", unit: "mmol/L", confirmation_state: "confirmed", evidence: [evidence], x_percent: "95", y_percent: "5", change_from_previous: "1.25" },
      ],
    }] } });
    if (url.includes("/compare?")) return Response.json({ comparison: {
      record_id: "record-a",
      earlier_report: { report_id: "report-old", title: "Older synthetic report", report_date: "2026-01-02", original_report_date_text: "2026-01-02", source_document_id: "doc-old", source_filename: "old.txt", date_evidence: [evidence] },
      later_report: { report_id: "report-new", title: "Newer synthetic report", report_date: "2026-02-02", original_report_date_text: "2026-02-02", source_document_id: "doc-new", source_filename: "new.txt", date_evidence: [evidence] },
      entries: [{ analyte_name: "Sodium", earlier_measurements: [{ report_id: "report-old", report_date: "2026-01-02", source_document_id: "doc-old", source_filename: "old.txt", result_kind: "numeric", original_analyte_name: "Sodium", analyte_name: "Sodium", original_measurement_text: "140 mmol/L", current_measurement_text: "140 mmol/L", original_numeric_value: "140", current_numeric_value: "140", original_qualitative_term: null, current_qualitative_term: null, unit: "mmol/L", confirmation_state: "confirmed", correction_reason: null, evidence: [evidence] }],
        later_measurements: [{ report_id: "report-new", report_date: "2026-02-02", source_document_id: "doc-new", source_filename: "new.txt", result_kind: "numeric", original_analyte_name: "Sodium", analyte_name: "Sodium", original_measurement_text: "141.25 mmol/L", current_measurement_text: "141.25 mmol/L", original_numeric_value: "141.25", current_numeric_value: "141.25", original_qualitative_term: null, current_qualitative_term: null, unit: "mmol/L", confirmation_state: "confirmed", correction_reason: null, source_reference_interval_text: "134-146 mmol/L", evidence: [evidence] }], status: "compatible_measurement_context", delta_later_minus_earlier: "1.25", unit: "mmol/L", compatibility_reasons: [] }],
      counts_note: "No clinical interpretation.",
    } });
    throw new Error(`Unexpected request ${url}`);
  });
});

describe("Medical history workspace", () => {
  it("renders source-dated observations, context uncertainty, and provenance-backed report comparison", async () => {
    render(<MedicalHistoryWorkspace enabled />);

    expect(await screen.findByRole("heading", { name: "Health timeline" })).toBeVisible();
    fireEvent.change(screen.getByRole("combobox", { name: "Select medical record" }), { target: { value: "record-a" } });
    expect((await screen.findAllByText("2026-01-02", { exact: false })).length).toBeGreaterThan(0);
    expect(screen.getByRole("heading", { name: "Historical measurements" })).toBeVisible();
    expect(await screen.findByRole("img", { name: /Sodium measurements over supported report dates/ })).toBeVisible();
    expect(screen.getByText(/Change from prior displayed result: 1.25 mmol\/L/)).toBeVisible();

    expect(screen.getByRole("heading", { name: "Compare reports" })).toBeVisible();
    await waitFor(() => expect(screen.getByText(/compatible measurement context/)).toBeVisible());
    expect(screen.getByText("Source-reported reference interval: 134-146 mmol/L")).toBeVisible();
    const comparison = screen.getByText("Sodium", { selector: "h5" }).closest("article");
    expect(comparison).not.toBeNull();
    expect(within(comparison as HTMLElement).getByText(/compatible measurement context/)).toBeVisible();
    expect(within(comparison as HTMLElement).getAllByText("View source evidence").length).toBeGreaterThan(0);
    expect(screen.getByText(/do not assess health, significance, diagnosis, treatment, or urgency/i)).toBeVisible();
    expect(runtimeFetch.mock.calls.every(([url]) => !String(url).includes("qwen"))).toBe(true);
  });

  it("reloads selected-record history after confirmation, correction, or deletion events", async () => {
    render(<MedicalHistoryWorkspace enabled />);
    await screen.findByRole("heading", { name: "Health timeline" });
    fireEvent.change(screen.getByRole("combobox", { name: "Select medical record" }), { target: { value: "record-a" } });
    await waitFor(() => expect(runtimeFetch.mock.calls.filter(([url]) => String(url).endsWith("/timeline")).length).toBe(1));
    window.dispatchEvent(new Event("documind:medical-observations-changed"));
    await waitFor(() => expect(runtimeFetch.mock.calls.filter(([url]) => String(url).endsWith("/timeline")).length).toBe(2));
  });

  it("keeps historical records unavailable when the medical gate is off", () => {
    render(<MedicalHistoryWorkspace enabled={false} />);
    expect(screen.getByText("Medical history is unavailable")).toBeVisible();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  });
});
