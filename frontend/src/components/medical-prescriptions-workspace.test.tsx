import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalPrescriptionsWorkspace } from "@/components/medical-prescriptions-workspace";

const { runtimeFetch } = vi.hoisted(() => ({ runtimeFetch: vi.fn() }));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));

const evidence = [{ exact_source_text: "Strength: 24 mg/capsule", page_number: 1,
  section_heading: "Fictional order", validation_state: "validated", extraction_method: "deterministic" }];
const prescriberEvidence = [{ prescription_evidence_id: "evidence-prescriber", field_key: "prescriber",
  exact_source_text: "Prescriber: Dr. Fictional Example", page_number: 1, section_heading: "Fictional order",
  validation_state: "validated", extraction_method: "deterministic" }];
const dateEvidence = [{ prescription_evidence_id: "evidence-date", field_key: "written_date",
  exact_source_text: "Prescription date: 2026-01-12", page_number: 1, section_heading: "Fictional order",
  validation_state: "validated", extraction_method: "deterministic" }];
const candidate = {
  confirmation: { state: "unconfirmed" }, corrections: [],
  original_medicine_name: { state: "present", value: "Fictional Compound Alpha", original_text: "Fictional Compound Alpha", evidence },
  strength: { state: "present", value: { amount: "24", unit_text: "mg/capsule" }, original_text: "24 mg/capsule", evidence },
  prescribed_dose: { state: "present", value: { amount: "1", unit_text: "capsule" }, original_text: "1 capsule", evidence },
  dosage_form: { state: "present", value: "capsule", original_text: "capsule", evidence },
  route: { state: "missing", value: null, original_text: null, evidence: [] },
  frequency: { state: "ambiguous", value: null, original_text: "BID", evidence: [] },
  duration: { state: "missing", value: null, original_text: null, evidence: [] },
  explicit_start_date: { state: "missing", value: null, original_text: null, evidence: [] },
  explicit_end_date: { state: "missing", value: null, original_text: null, evidence: [] },
  doctor_instructions: { state: "missing", value: null, original_text: null, evidence: [] },
};
const prescription = {
  prescription_id: "rx-a", record_id: "record-a", source_document_id: "doc-a", original_filename: "fictional-order.txt",
  original_instruction_text: "Medicine: Fictional Compound Alpha\nStrength: 24 mg/capsule\nDose: 1 capsule\nFrequency: BID",
  prescriber_state: "missing", prescriber_original_text: null, written_date_state: "missing", written_date: null,
  written_date_original_text: null, confirmation_state: "unconfirmed", processing_status: "ready", extraction_error_code: null,
  header_fields: {
    prescriber: { field_key: "prescriber", original_state: "present", original_value: "Dr. Fictional Example",
      original_source_text: "Prescriber: Dr. Fictional Example", original_evidence_id: "evidence-prescriber",
      current_state: "present", current_value: "Dr. Fictional Example", current_source_text: "Prescriber: Dr. Fictional Example",
      current_evidence_id: "evidence-prescriber", value_origin: "source_document", confirmation_state: "unconfirmed",
      confirmed_by_owner_id: null, confirmed_at: null, evidence: prescriberEvidence,
      revisions: [{ revision_number: 1, actor: "extraction", reason: null, previous_snapshot_json: null,
        new_snapshot_json: "{}", source_evidence_id: "evidence-prescriber", created_at: "2026-01-01" }] },
    written_date: { field_key: "written_date", original_state: "present", original_value: "2026-01-12",
      original_source_text: "Prescription date: 2026-01-12", original_evidence_id: "evidence-date",
      current_state: "present", current_value: "2026-01-12", current_source_text: "Prescription date: 2026-01-12",
      current_evidence_id: "evidence-date", value_origin: "source_document", confirmation_state: "unconfirmed",
      confirmed_by_owner_id: null, confirmed_at: null, evidence: dateEvidence,
      revisions: [{ revision_number: 1, actor: "extraction", reason: null, previous_snapshot_json: null,
        new_snapshot_json: "{}", source_evidence_id: "evidence-date", created_at: "2026-01-01" }] },
  },
  medications: [{ medication_candidate_id: "med-a", confirmation_state: "unconfirmed", current_candidate: candidate,
    evidence, revisions: [{ revision_number: 1, actor: "extraction", reason: null, created_at: "2026-01-01" }] }],
  evidence, revisions: [], extraction_diagnostics: { model_name: "Qwen local", model_calls: 1,
    extraction_route: "manual_review", extraction_complete: false, unmatched_source_line_count: 2,
    actual_provider_input_tokens: 95, output_tokens: 45, inference_duration_ms: 700, model_load_duration_ms: 8 },
};

beforeEach(() => {
  runtimeFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/api/medical/prescriptions/records")) return Response.json({ records: [{ record_id: "record-a", report_count: 0, document_count: 1 }] });
    if (url.includes("/api/medical/prescriptions/rx-a?")) return Response.json({ prescription });
    if (url.includes("/api/medical/prescriptions?")) return Response.json({ prescriptions: [prescription] });
    if (url.includes("/api/medical/prescriptions/upload")) return Response.json({ document: { document_id: "doc-new" } }, { status: 202 });
    if (url.includes("/medications/med-a/confirm")) return Response.json({ prescription });
    if (url.includes("/medications/med-a?")) return Response.json({ prescription });
    if (url.includes("/header/") && url.endsWith("/confirm?record_id=record-a")) return Response.json({ prescription });
    if (url.includes("/header/")) return Response.json({ prescription });
    throw new Error(`Unexpected ${init?.method ?? "GET"} ${url}`);
  });
});

describe("Medical prescriptions workspace", () => {
  it.each([
    ["deterministic_only", "Deterministic extraction", true],
    ["targeted_hybrid", "Targeted hybrid extraction", true],
    ["manual_review", "Requires manual review", false],
  ])("shows the %s route without model reasoning", async (route, label, complete) => {
    Object.assign(prescription.extraction_diagnostics, { extraction_route: route, extraction_complete: complete,
      route_reason_codes: ["internal_reason_code_must_not_render"], model_calls: route === "targeted_hybrid" ? 1 : 0 });
    render(<MedicalPrescriptionsWorkspace enabled />);
    fireEvent.click(await screen.findByRole("button", { name: /fictional-order.txt/ }));
    const status = await screen.findByTestId("prescription-extraction-route");
    expect(status).toHaveTextContent(label);
    expect(status).not.toHaveTextContent("internal_reason_code_must_not_render");
    expect(status).toHaveTextContent(complete ? "human review is still required" : "Incomplete extraction");
  });

  it("requires a selected record and keeps the default-disabled view empty", () => {
    render(<MedicalPrescriptionsWorkspace enabled={false} />);
    expect(screen.getByText(/Prescription ingestion is not available/)).toBeVisible();
    expect(screen.queryByLabelText("Medical record")).not.toBeInTheDocument();
    expect(runtimeFetch).not.toHaveBeenCalled();
  });

  it("shows source evidence and uncertainty, then records review and corrections explicitly", async () => {
    render(<MedicalPrescriptionsWorkspace enabled />);
    const open = await screen.findByRole("button", { name: /fictional-order.txt/ });
    fireEvent.click(open);
    expect(await screen.findByText("24 mg/capsule")).toBeVisible();
    expect(screen.getByText("Frequency", { selector: "dt" })).toBeVisible();
    expect(screen.getByText(/ambiguous · source: BID/)).toBeVisible();
    expect(screen.getAllByText(/Strength: 24 mg\/capsule/).length).toBeGreaterThan(0);
    expect(screen.getByText(/not clinical verification/i)).toBeVisible();

    fireEvent.change(screen.getByRole("combobox", { name: "Correction field for candidate 1" }), { target: { value: "frequency" } });
    fireEvent.change(screen.getByLabelText("Corrected value"), { target: { value: "once each morning" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Synthetic review correction" } });
    fireEvent.click(screen.getByRole("button", { name: "Save correction" }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("/medications/med-a?"), expect.objectContaining({ method: "PUT" })));

    fireEvent.click(screen.getByRole("button", { name: "Confirm reviewed fields" }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("/medications/med-a/confirm"), expect.objectContaining({ method: "POST" })));
    const confirmCall = runtimeFetch.mock.calls.find(([url]) => String(url).includes("/medications/med-a/confirm"));
    expect(JSON.parse(confirmCall?.[1]?.body as string).reviewed_fields).toHaveLength(10);
  });

  it("uses the sole populated collection without an ordinary-user record selector", async () => {
    render(<MedicalPrescriptionsWorkspace enabled />);
    await screen.findByText("Prescription history");
    expect(screen.getByRole("button", { name: /Add prescription/ })).toBeDisabled();
    await waitFor(() => expect(screen.queryByLabelText("Prescription document collection")).not.toBeInTheDocument());
    expect(screen.queryByLabelText("Medical record")).not.toBeInTheDocument();
    const file = new File(["Synthetic fictional order"], "synthetic-order.txt", { type: "text/plain" });
    fireEvent.change(screen.getByLabelText("Upload a text-based prescription source"), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: /Add prescription/ }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/prescriptions/upload", expect.objectContaining({ method: "POST" })));
    expect(runtimeFetch.mock.calls.some(([url]) => String(url).includes("/api/documents"))).toBe(false);
  });

  it("reviews source and user-supplied header corrections while preserving extracted values", async () => {
    render(<MedicalPrescriptionsWorkspace enabled />);
    fireEvent.click(await screen.findByRole("button", { name: /fictional-order.txt/ }));
    expect(await screen.findByRole("region", { name: "Prescription header review" })).toBeVisible();
    expect(screen.getByText("Original extraction: Dr. Fictional Example")).toBeVisible();
    expect(screen.getAllByRole("button", { name: "View source" }).length).toBeGreaterThan(0);

    fireEvent.change(screen.getByLabelText("Supporting evidence for Prescriber"), { target: { value: "evidence-prescriber" } });
    fireEvent.change(screen.getByLabelText("Corrected prescriber"), { target: { value: "Dr. Fictional Example" } });
    fireEvent.change(screen.getAllByLabelText("Correction reason")[0], { target: { value: "Synthetic source review" } });
    fireEvent.click(screen.getAllByRole("button", { name: /Save header correction/ })[0]);
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("/header/prescriber?"), expect.objectContaining({ method: "PUT" })));
    const sourceCorrection = runtimeFetch.mock.calls.find(([url]) => String(url).includes("/header/prescriber?"));
    expect(JSON.parse(sourceCorrection?.[1]?.body as string)).toMatchObject({
      source_evidence_id: "evidence-prescriber", value: "Dr. Fictional Example",
    });

    fireEvent.click(screen.getByRole("button", { name: /Confirm review of prescriber/ }));
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("/header/prescriber/confirm?"), expect.objectContaining({ method: "POST" })));

    fireEvent.change(screen.getByLabelText("Corrected prescription date"), { target: { value: "2026-02-14" } });
    fireEvent.change(screen.getAllByLabelText("Correction reason")[1], { target: { value: "Synthetic user correction" } });
    fireEvent.click(screen.getAllByRole("button", { name: /Save header correction/ })[1]);
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith(expect.stringContaining("/header/written_date?"), expect.objectContaining({ method: "PUT" })));
    const userCorrection = runtimeFetch.mock.calls.find(([url]) => String(url).includes("/header/written_date?"));
    expect(JSON.parse(userCorrection?.[1]?.body as string)).toMatchObject({ source_evidence_id: null, value: "2026-02-14" });
    expect(screen.getByText("Original extraction: 2026-01-12")).toBeVisible();
    expect(screen.getAllByText(/Header revision history/)).toHaveLength(2);
  });

  it("keeps missing and ambiguous header values unresolved instead of inventing dates or identities", async () => {
    Object.assign(prescription.header_fields.prescriber, {
      original_state: "missing", original_value: null, original_source_text: null, original_evidence_id: null,
      current_state: "missing", current_value: null, current_source_text: null, current_evidence_id: null,
      evidence: [],
    });
    Object.assign(prescription.header_fields.written_date, {
      original_state: "ambiguous", original_value: null, original_source_text: "01/02/2026", original_evidence_id: null,
      current_state: "ambiguous", current_value: null, current_source_text: "01/02/2026", current_evidence_id: null,
      evidence: [],
    });
    render(<MedicalPrescriptionsWorkspace enabled />);
    fireEvent.click(await screen.findByRole("button", { name: /fictional-order.txt/ }));
    expect(await screen.findByText("Current: missing")).toBeVisible();
    expect(screen.getByText("Current: ambiguous")).toBeVisible();
    expect(screen.getByText("Original extraction: ambiguous")).toBeVisible();
    expect(screen.queryByText("2026-01-12")).not.toBeInTheDocument();
  });
});
