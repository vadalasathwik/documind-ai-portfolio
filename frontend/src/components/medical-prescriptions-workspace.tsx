"use client";

import { useCallback, useEffect, useMemo, useState, type ChangeEvent, type FormEvent } from "react";
import { Check, FileText, LoaderCircle, Pill, Trash2, UploadCloud } from "lucide-react";
import { runtimeFetch } from "@/lib/runtime-api";
import { medicalText, type MedicalLocale } from "@/lib/medical-localization";
import { medicalRecordLabel, rememberMedicalRecord, resolveMedicalRecord } from "@/lib/medical-record-selection";

type MedicalRecord = { record_id: string; report_count: number; document_count?: number; prescription_count?: number; created_at?: string };
type PrescriptionEvidence = { prescription_evidence_id?: string; exact_source_text: string; page_number: number | null; section_heading: string | null; validation_state: string; extraction_method: string; field_key?: string };
type PrescriptionField = { state: string; value: unknown; original_text: string | null; value_origin?: string; evidence: PrescriptionEvidence[] };
type PrescriptionHeaderField = {
  field_key: "prescriber" | "written_date"; original_state: string; original_value: string | null;
  original_source_text: string | null; original_evidence_id: string | null; current_state: string;
  current_value: string | null; current_source_text: string | null; current_evidence_id: string | null;
  value_origin: "source_document" | "user_entered"; confirmation_state: "unconfirmed" | "confirmed" | "corrected";
  confirmed_by_owner_id: string | null; confirmed_at: string | null; evidence: PrescriptionEvidence[];
  revisions: Array<{ revision_number: number; actor: string; reason: string | null; previous_snapshot_json: string | null; new_snapshot_json: string; source_evidence_id: string | null; created_at: string }>;
};
type MedicationCandidate = {
  medication_candidate_id: string; confirmation_state: string; reference_status?: string;
  verified_reference?: { generic_name?: string | null; active_ingredients?: string[]; strength?: string | null; formulation?: string | null;
    uses_text?: string | null; precautions_text?: string | null; uses_telugu_text?: string | null; precautions_telugu_text?: string | null;
    source_url: string; publisher: string; source_version: string; verified_on: string; applicable_market: string } | null;
  current_candidate: {
    confirmation: { state: string }; corrections: Array<{ field_name: string; previous_value: string | null; corrected_value: string; reason: string }>;
    original_medicine_name: PrescriptionField; strength: PrescriptionField; prescribed_dose: PrescriptionField;
    dosage_form: PrescriptionField; route: PrescriptionField; frequency: PrescriptionField; duration: PrescriptionField;
    explicit_start_date: PrescriptionField; explicit_end_date: PrescriptionField; doctor_instructions: PrescriptionField;
  }; evidence: PrescriptionEvidence[]; revisions: Array<{ revision_number: number; actor: string; reason: string | null; created_at: string }>;
};
type Prescription = {
  prescription_id: string; record_id: string; source_document_id: string; original_filename: string;
  original_instruction_text: string; prescriber_state: string; prescriber_original_text: string | null;
  written_date_state: string; written_date: string | null; written_date_original_text: string | null;
  current_prescriber: string | null; current_written_date: string | null;
  header_fields: Partial<Record<"prescriber" | "written_date", PrescriptionHeaderField>>;
  confirmation_state: string; processing_status: string; extraction_error_code: string | null;
  medications: MedicationCandidate[]; evidence: PrescriptionEvidence[]; revisions: Array<{ revision_number: number; actor: string; reason: string | null; created_at: string }>;
  extraction_diagnostics?: { model_name?: string; extraction_route?: "deterministic_only" | "targeted_hybrid" | "manual_review";
    recognized_row_count?: number; unmatched_source_line_count?: number; unresolved_field_count?: number;
    deterministic_assessment_duration_ms?: number; reconciliation_duration_ms?: number;
    model_calls?: number; actual_provider_input_tokens?: number | null;
    output_tokens?: number | null; inference_duration_ms?: number; model_load_duration_ms?: number | null;
    text_extraction_duration_ms?: number; total_processing_duration_ms?: number; extraction_complete?: boolean;
    model_attempts?: Array<{ status: string; duration_ms?: number }> };
};

const fieldLabels: Array<[keyof MedicationCandidate["current_candidate"], string]> = [
  ["original_medicine_name", "Medicine name as written"], ["strength", "Medicine strength"], ["prescribed_dose", "Prescribed dose"],
  ["dosage_form", "Dosage form"], ["route", "Route"], ["frequency", "Frequency"], ["duration", "Duration"],
  ["explicit_start_date", "Explicit start date"], ["explicit_end_date", "Explicit end date"], ["doctor_instructions", "Doctor instructions"],
];
const reviewedFields = fieldLabels.map(([key]) => key);

function notifyPrescriptionChange() {
  window.dispatchEvent(new Event("documind:medical-prescriptions-changed"));
  window.dispatchEvent(new Event("documind:medical-documents-changed"));
}

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await runtimeFetch(path, init);
  const data = await response.json().catch(() => ({})) as { detail?: string; error?: { message?: string } } & T;
  if (!response.ok) throw new Error(data.error?.message ?? data.detail ?? `Request failed (${response.status}).`);
  return data;
}

function displayValue(field: PrescriptionField): string {
  if (field.state !== "present") return field.original_text ? `${field.state} · source: ${field.original_text}` : field.state;
  if (field.value && typeof field.value === "object" && "amount" in field.value && "unit_text" in field.value) {
    const quantity = field.value as { amount: string; unit_text: string };
    return `${quantity.amount} ${quantity.unit_text}`;
  }
  return String(field.value ?? field.original_text ?? "present");
}

export function MedicalPrescriptionsWorkspace({ enabled, uploadEnabled = true, locale = "en" }: { enabled: boolean | null; uploadEnabled?: boolean; locale?: MedicalLocale }) {
  const t = medicalText(locale);
  const [records, setRecords] = useState<MedicalRecord[]>([]);
  const [recordId, setRecordId] = useState("");
  const [prescriptions, setPrescriptions] = useState<Prescription[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");
  const [correction, setCorrection] = useState<{ medicationId: string; field: string; value: string; reason: string } | null>(null);
  const [headerCorrection, setHeaderCorrection] = useState<{ field: "prescriber" | "written_date"; value: string; reason: string; evidenceId: string } | null>(null);

  const refreshRecords = useCallback(async () => {
    const result = await jsonRequest<{ records: MedicalRecord[] }>("/api/medical/prescriptions/records", { cache: "no-store" });
    setRecords(result.records);
    const pendingRecord = window.sessionStorage.getItem("documind-medical-open-prescription-record");
    if (pendingRecord && result.records.some((record) => record.record_id === pendingRecord)) {
      setRecordId(pendingRecord); rememberMedicalRecord(pendingRecord); window.sessionStorage.removeItem("documind-medical-open-prescription-record");
    } else setRecordId((current) => resolveMedicalRecord(result.records, current));
  }, []);

  const refreshPrescriptions = useCallback(async () => {
    if (!recordId) { setPrescriptions([]); return; }
    const result = await jsonRequest<{ prescriptions: Prescription[] }>(`/api/medical/prescriptions?record_id=${encodeURIComponent(recordId)}`, { cache: "no-store" });
    setPrescriptions(result.prescriptions);
  }, [recordId]);

  useEffect(() => {
    if (!enabled) return;
    const task = window.setTimeout(() => {
      void refreshRecords().catch((error) => setMessage(error instanceof Error ? error.message : "Medical records could not be loaded."));
    }, 0);
    return () => window.clearTimeout(task);
  }, [enabled, refreshRecords]);

  useEffect(() => {
    if (!enabled || !recordId) return;
    const task = window.setTimeout(() => {
      setLoading(true);
      void refreshPrescriptions().catch((error) => setMessage(error instanceof Error ? error.message : "Prescriptions could not be loaded."))
        .finally(() => setLoading(false));
    }, 0);
    return () => window.clearTimeout(task);
  }, [enabled, recordId, refreshPrescriptions]);

  useEffect(() => {
    const pending = window.sessionStorage.getItem("documind-medical-open-prescription");
    if (pending && prescriptions.some((item) => item.prescription_id === pending)) {
      const task = window.setTimeout(() => {
        window.sessionStorage.removeItem("documind-medical-open-prescription");
        setSelectedId(pending);
      }, 0);
      return () => window.clearTimeout(task);
    }
    return undefined;
  }, [prescriptions]);

  const hasActiveProcessing = prescriptions.some((item) => ["queued", "processing"].includes(item.processing_status));
  useEffect(() => {
    if (!enabled || !recordId || !hasActiveProcessing) return;
    const timer = window.setInterval(() => { void refreshPrescriptions().catch(() => undefined); }, 1200);
    return () => window.clearInterval(timer);
  }, [enabled, recordId, hasActiveProcessing, refreshPrescriptions]);

  const selected = useMemo(() => prescriptions.find((item) => item.prescription_id === selectedId) ?? null,
    [prescriptions, selectedId]);
  const populatedRecords = records.filter((record) => (record.document_count ?? 0) > 0);

  const upload = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!recordId || !uploadFile) { setMessage("Select a medical record and a text-based PDF, DOCX, or UTF-8 TXT file."); return; }
    setBusy(true); setMessage("");
    const form = new FormData(); form.set("record_id", recordId); form.set("file", uploadFile);
    try {
      await jsonRequest("/api/medical/prescriptions/upload", { method: "POST", body: form });
      setUploadFile(null);
      const input = document.getElementById("prescription-file") as HTMLInputElement | null;
      if (input) input.value = "";
      await refreshPrescriptions();
      notifyPrescriptionChange();
      setMessage("Prescription source added. Extracted fields remain unconfirmed until you review them.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "The prescription source could not be uploaded."); }
    finally { setBusy(false); }
  };

  const refreshSelected = async (prescriptionId: string) => {
    const result = await jsonRequest<{ prescription: Prescription }>(`/api/medical/prescriptions/${encodeURIComponent(prescriptionId)}?record_id=${encodeURIComponent(recordId)}`, { cache: "no-store" });
    setPrescriptions((current) => current.map((item) => item.prescription_id === prescriptionId ? result.prescription : item));
  };

  const confirmHeader = async (prescription: Prescription, field: "prescriber" | "written_date") => {
    setBusy(true); setMessage("");
    try {
      await jsonRequest(`/api/medical/prescriptions/${encodeURIComponent(prescription.prescription_id)}/header/${field}/confirm?record_id=${encodeURIComponent(recordId)}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reviewed: true }),
      });
      await refreshSelected(prescription.prescription_id);
      notifyPrescriptionChange();
      setMessage("Header review recorded. This does not establish clinical verification.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Header review could not be saved."); }
    finally { setBusy(false); }
  };

  const saveHeaderCorrection = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selected || !headerCorrection) return;
    setBusy(true); setMessage("");
    try {
      await jsonRequest(`/api/medical/prescriptions/${encodeURIComponent(selected.prescription_id)}/header/${headerCorrection.field}?record_id=${encodeURIComponent(recordId)}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: headerCorrection.value, reason: headerCorrection.reason,
          source_evidence_id: headerCorrection.evidenceId || null }),
      });
      await refreshSelected(selected.prescription_id);
      notifyPrescriptionChange();
      setHeaderCorrection(null);
      setMessage(headerCorrection.evidenceId
        ? "Source-supported correction saved. Review it again to confirm."
        : "User-supplied correction saved without source evidence. Review it again to confirm.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Header correction could not be saved."); }
    finally { setBusy(false); }
  };

  const focusSource = () => {
    const source = document.getElementById("prescription-source-text");
    source?.scrollIntoView({ block: "center" });
    source?.focus({ preventScroll: true });
  };

  const confirmMedicine = async (prescription: Prescription, medicine: MedicationCandidate) => {
    setBusy(true); setMessage("");
    try {
      await jsonRequest(`/api/medical/prescriptions/${encodeURIComponent(prescription.prescription_id)}/medications/${encodeURIComponent(medicine.medication_candidate_id)}/confirm?record_id=${encodeURIComponent(recordId)}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reviewed_fields: reviewedFields }),
      });
      await refreshSelected(prescription.prescription_id);
      notifyPrescriptionChange();
      setMessage("Review recorded. This does not establish clinical verification.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Review could not be saved."); }
    finally { setBusy(false); }
  };

  const saveCorrection = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selected || !correction) return;
    setBusy(true); setMessage("");
    try {
      await jsonRequest(`/api/medical/prescriptions/${encodeURIComponent(selected.prescription_id)}/medications/${encodeURIComponent(correction.medicationId)}?record_id=${encodeURIComponent(recordId)}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ field_name: correction.field, value: correction.value, reason: correction.reason }),
      });
      await refreshSelected(selected.prescription_id); setCorrection(null);
      notifyPrescriptionChange();
      setMessage("User-supplied correction saved separately from source evidence.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Correction could not be saved."); }
    finally { setBusy(false); }
  };

  const removePrescription = async (prescription: Prescription) => {
    if (!window.confirm(`Delete the prescription in “${prescription.original_filename}”? This removes the entire source document, extracted prescription data, and Ask AI index. Existing conversation history remains with citations unavailable; future answers use only the remaining sources.`)) return;
    setBusy(true); setMessage("");
    try {
      const response = await runtimeFetch(`/api/medical/prescriptions/${encodeURIComponent(prescription.prescription_id)}?record_id=${encodeURIComponent(recordId)}`, { method: "DELETE" });
      if (response.status === 202 || response.status === 409) {
        const body = await response.json().catch(() => ({})) as { error_code?: string };
        setMessage(`Prescription source deletion is pending (${body.error_code ?? "cleanup_pending"}). Future answers use the remaining sources; existing history remains with unavailable citations. Retry cleanup in the Documents section.`);
      } else if (response.status !== 204) {
        const body = await response.json().catch(() => ({})) as { detail?: string; error?: { message?: string } };
        throw new Error(body.error?.message ?? body.detail ?? `Prescription deletion failed (${response.status}).`);
      } else setMessage("Prescription, its complete source document, extracted data and index were deleted. Conversation history remains with citations unavailable; future answers use only the remaining sources.");
      setSelectedId(null); await refreshPrescriptions();
      notifyPrescriptionChange();
    } catch (error) { setMessage(error instanceof Error ? error.message : "Prescription deletion failed."); }
    finally { setBusy(false); }
  };

  if (enabled === null) return <div className="medical-prescriptions-state" role="status"><LoaderCircle className="spin" size={18} /> Checking the isolated Medical workspace…</div>;
  if (!enabled) return <div className="medical-prescriptions-state">Prescription ingestion is not available in this runtime. No prescription data is loaded.</div>;

  return <div className="medical-prescriptions-workspace">
    <p className="medical-prescriptions-boundary">Prescription records preserve what a supplied document says. They do not prescribe treatment, prove that medicine was taken, or determine what is current.</p>
    <div className="medical-prescriptions-toolbar">
      {populatedRecords.length > 1 && <label>Separate document collection<select aria-label="Prescription document collection" value={recordId} onChange={(event) => { setRecordId(event.target.value); rememberMedicalRecord(event.target.value); setSelectedId(null); setMessage(""); }}>
        {populatedRecords.map((record, index) => <option key={record.record_id} value={record.record_id}>{medicalRecordLabel(index, record.created_at, record.document_count ?? 0)}</option>)}
      </select></label>}
      {records.length > 0 && populatedRecords.length === 0 && <p>Upload a prescription document to begin review.</p>}
    </div>
    {!records.length && <p className="medical-prescriptions-empty">Create a synthetic medical record in My Reports before adding a prescription. This workspace does not add sample records.</p>}
    {uploadEnabled && <form className="medical-prescription-upload" onSubmit={(event) => void upload(event)}>
      <label htmlFor="prescription-file">Upload a text-based prescription source</label>
      <input id="prescription-file" type="file" accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain"
        disabled={!recordId || busy} onChange={(event: ChangeEvent<HTMLInputElement>) => setUploadFile(event.target.files?.[0] ?? null)} />
      <small>PDF, DOCX, or UTF-8 TXT. Scanned pages, images, and handwriting are not supported. Maximum extracted text: 12,000 characters.</small>
      <button type="submit" disabled={!recordId || !uploadFile || busy}><UploadCloud size={15} /> Add prescription</button>
    </form>}
    {message && <p className="medical-feedback" role="status">{message}</p>}
    {selected ? <section className="medical-prescription-detail" aria-label="Prescription detail">
      <div className="medical-prescription-detail-heading"><div><button type="button" className="medical-prescription-back" onClick={() => setSelectedId(null)}>← Prescriptions</button><h4>{selected.original_filename}</h4></div>
        <button type="button" className="medical-prescription-delete" disabled={busy} onClick={() => void removePrescription(selected)} aria-label="Delete prescription"><Trash2 size={15} /> Delete</button></div>
      <p className="medical-prescription-status" role="status">Status: {selected.processing_status}{selected.extraction_error_code ? ` · ${selected.extraction_error_code}` : ""}</p>
      {selected.processing_status !== "ready" && <div className="medical-prescription-interrupted" role="alert">
        Extraction did not finish. No medication fields are available for review. The source remains stored in Medical-only storage until you delete it.
        <h5>Preserved source text</h5><pre className="medical-prescription-source">{selected.original_instruction_text}</pre>
      </div>}
      {selected.processing_status === "ready" && <>
      <div className="medical-prescription-boundary">Extracted candidates are unconfirmed. Review each field and its source excerpt. A confirmation records your review, not clinical verification.</div>
        <div className="medical-prescription-route" role="status" data-testid="prescription-extraction-route">
          <b>{selected.extraction_diagnostics?.extraction_route === "deterministic_only" ? "Deterministic extraction" :
            selected.extraction_diagnostics?.extraction_route === "targeted_hybrid" ? "Targeted hybrid extraction" : "Requires manual review"}</b>
          <span>{selected.extraction_diagnostics?.extraction_complete === false ? "Incomplete extraction. Review the original source and every unresolved field." :
            "Extraction pass complete; human review is still required before confirmation."}</span>
          {(selected.extraction_diagnostics?.unmatched_source_line_count ?? 0) > 0 &&
            <span>{selected.extraction_diagnostics?.unmatched_source_line_count} unmatched source line(s) retained for review.</span>}
        </div>
        {selected.extraction_diagnostics?.extraction_complete === false && <p className="medical-feedback" role="alert">Extraction was incomplete. Keep unresolved fields as shown and review the original source manually.</p>}
        <h5>Original extracted source text</h5><pre id="prescription-source-text" tabIndex={-1} className="medical-prescription-source">{selected.original_instruction_text}</pre>
        <section className="medical-prescription-headers" aria-label="Prescription header review">
          <h5>Prescription header review</h5>
          {(["prescriber", "written_date"] as const).map((key) => {
            const header = selected.header_fields?.[key];
            if (!header) return <p key={key} className="medical-prescription-empty">Header review is unavailable for this source.</p>;
            const label = key === "prescriber" ? "Prescriber" : "Prescription date";
            const evidenceOptions = header.evidence.filter((item) => item.validation_state === "validated" && item.prescription_evidence_id);
            const edit = headerCorrection?.field === key ? headerCorrection : null;
            return <article className="medical-prescription-header-field" key={key}>
              <div className="medical-prescription-header-values">
                <div><b>{label}</b><span>Current: {header.current_state === "present" ? header.current_value : header.current_state}
                  {header.value_origin === "user_entered" && <small className="medical-user-origin"> · user supplied</small>}</span>
                  <small>Original extraction: {header.original_state === "present" ? header.original_value : header.original_state}</small>
                </div>
                <span className={`medical-header-review-status is-${header.confirmation_state}`}>{header.confirmation_state}</span>
              </div>
              {header.evidence.map((item) => <div className="medical-prescription-evidence" key={item.prescription_evidence_id ?? `${key}-${item.exact_source_text}`}>
                <FileText size={13} /> <span>{item.page_number ? `Page ${item.page_number} · ` : ""}{item.exact_source_text}</span>
                <button type="button" onClick={focusSource}>View source</button>
              </div>)}
              {header.confirmation_state === "unconfirmed" && <button type="button" disabled={busy}
                onClick={() => void confirmHeader(selected,key)}>
                <Check size={14} /> Confirm review of {header.current_state === "present" ? label.toLowerCase() : `${label.toLowerCase()} marked ${header.current_state}`}
              </button>}
              <form className="medical-prescription-header-correction" onSubmit={(event) => void saveHeaderCorrection(event)}>
                <label>{key === "written_date" ? "Corrected prescription date" : "Corrected prescriber"}
                  <input required type={key === "written_date" ? "date" : "text"} maxLength={key === "written_date" ? undefined : 2000}
                    value={edit?.value ?? ""} onChange={(event) => setHeaderCorrection({
                      field: key, value: event.target.value, reason: edit?.reason ?? "", evidenceId: edit?.evidenceId ?? "",
                    })} /></label>
                <label>Supporting evidence
                  <select aria-label={`Supporting evidence for ${label}`} value={edit?.evidenceId ?? ""}
                    onChange={(event) => setHeaderCorrection({ field: key, value: edit?.value ?? "",
                      reason: edit?.reason ?? "", evidenceId: event.target.value })}>
                    <option value="">User supplied — no source evidence</option>
                    {evidenceOptions.map((item) => <option key={item.prescription_evidence_id} value={item.prescription_evidence_id}>
                      {item.page_number ? `Page ${item.page_number} · ` : ""}{item.exact_source_text}
                    </option>)}
                  </select>
                </label>
                <label>Correction reason<textarea required maxLength={1000} value={edit?.reason ?? ""}
                  onChange={(event) => setHeaderCorrection({ field: key, value: edit?.value ?? "",
                    reason: event.target.value, evidenceId: edit?.evidenceId ?? "" })} /></label>
                <button type="submit" disabled={busy}><Check size={14} /> Save header correction</button>
                <small>Any correction resets review to unconfirmed. A source-supported value must match the selected excerpt.</small>
              </form>
              <details><summary>Header revision history ({header.revisions.length})</summary>
                {header.revisions.map((revision) => <p key={revision.revision_number}>Revision {revision.revision_number} · {revision.actor} · {revision.reason ?? "Initial extraction"} · {revision.created_at}</p>)}
              </details>
            </article>;
          })}
        </section>
        {selected.medications.map((medicine, index) => <article className="medical-prescription-medicine" key={medicine.medication_candidate_id}>
          <h5><Pill size={15} /> Medicine candidate {index + 1} · {medicine.current_candidate.confirmation.state}</h5>
          <section className="medical-medicine-summary" aria-label={`Patient summary for medicine candidate ${index + 1}`}>
            <strong>{displayValue(medicine.current_candidate.original_medicine_name)}</strong>
            {medicine.verified_reference ? <>
              <p>Verified generic identity: {medicine.verified_reference.generic_name ?? t.referenceGenericUnavailable}</p>
              {medicine.verified_reference.active_ingredients?.length ? <p>Active ingredients: {medicine.verified_reference.active_ingredients.join(", ")}</p> : <p>Active ingredients: unavailable in this reference entry.</p>}
              {medicine.verified_reference.uses_text ? <p>General uses: {locale === "te" ? medicine.verified_reference.uses_telugu_text ?? `${medicine.verified_reference.uses_text} · ${t.untranslatedContent}` : medicine.verified_reference.uses_text}</p> : <p>{t.referenceUsesUnavailable}</p>}
              {medicine.verified_reference.precautions_text ? <p>General precautions: {locale === "te" ? medicine.verified_reference.precautions_telugu_text ?? `${medicine.verified_reference.precautions_text} · ${t.untranslatedContent}` : medicine.verified_reference.precautions_text}</p> : <p>{t.referencePrecautionsUnavailable}</p>}
              <small>Reference: <a href={medicine.verified_reference.source_url} target="_blank" rel="noreferrer">{medicine.verified_reference.publisher}</a> · {medicine.verified_reference.source_version} · verified {medicine.verified_reference.verified_on} · {medicine.verified_reference.applicable_market}</small>
            </> : <>
              <p>{t.referenceGenericUnavailable}</p>
              <p>{t.referenceUsesUnavailable} {t.referencePrecautionsUnavailable}</p>
            </>}
            {medicine.current_candidate.confirmation.state === "confirmed" || medicine.current_candidate.confirmation.state === "corrected" ? <dl>
              <div><dt>{t.instructionDose}</dt><dd>{displayValue(medicine.current_candidate.prescribed_dose)}</dd></div>
              <div><dt>{t.instructionFrequency}</dt><dd>{displayValue(medicine.current_candidate.frequency)}</dd></div>
              <div><dt>{t.instructionDuration}</dt><dd>{displayValue(medicine.current_candidate.duration)}</dd></div>
              <div><dt>{t.instructionFood}</dt><dd>{displayValue(medicine.current_candidate.doctor_instructions)}</dd></div>
            </dl> : <p>Dosage and schedule details remain hidden from the patient summary until this candidate is reviewed and confirmed.</p>}
            <small>A historical prescription does not show that this medicine is current or being taken.</small>
          </section>
          <dl>{fieldLabels.map(([key, label]) => {
            const field = medicine.current_candidate[key] as PrescriptionField;
            return <div className="medical-prescription-field" key={key}>
              <dt>{label}</dt><dd>{displayValue(field)}{field.value_origin === "user_entered" && <small className="medical-user-origin"> · user supplied</small>}</dd>
              {field.evidence.map((evidence, evidenceIndex) => <dd className="medical-prescription-evidence" key={`${key}-${evidenceIndex}`}><FileText size={13} /> <span>{evidence.page_number ? `Page ${evidence.page_number} · ` : ""}{evidence.section_heading ? `${evidence.section_heading} · ` : ""}{evidence.exact_source_text}</span><button type="button" onClick={focusSource}>View source</button></dd>)}
            </div>;
          })}</dl>
          {medicine.current_candidate.corrections.length > 0 && <div className="medical-prescription-revisions"><h6>Correction history</h6>{medicine.current_candidate.corrections.map((entry, correctionIndex) => <p key={`${entry.field_name}-${correctionIndex}`}>{entry.field_name}: {entry.previous_value ?? "unresolved"} → {entry.corrected_value} · {entry.reason} · user supplied</p>)}</div>}
          <div className="medical-prescription-actions">
            {medicine.confirmation_state === "unconfirmed" && <button type="button" disabled={busy} onClick={() => void confirmMedicine(selected, medicine)}><Check size={14} /> Confirm reviewed fields</button>}
            <label>Correct a field<select aria-label={`Correction field for candidate ${index + 1}`} value={correction?.medicationId === medicine.medication_candidate_id ? correction.field : ""}
              onChange={(event) => setCorrection(event.target.value ? { medicationId: medicine.medication_candidate_id, field: event.target.value, value: "", reason: "" } : null)}>
              <option value="">Choose a field to correct</option>{fieldLabels.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select></label>
            {correction?.medicationId === medicine.medication_candidate_id && <form className="medical-prescription-correction" onSubmit={(event) => void saveCorrection(event)}>
              <label>Corrected value<input required maxLength={2000} value={correction.value} onChange={(event) => setCorrection({ ...correction, value: event.target.value })} /></label>
              <label>Reason<textarea required maxLength={1000} value={correction.reason} onChange={(event) => setCorrection({ ...correction, reason: event.target.value })} /></label>
              <button type="submit" disabled={busy}>Save correction</button>
            </form>}
          </div>
          <details><summary>Revision history ({medicine.revisions.length})</summary>{medicine.revisions.map((revision) => <p key={revision.revision_number}>Revision {revision.revision_number} · {revision.actor} · {revision.reason ?? "Initial extraction"}</p>)}</details>
        </article>)}
        <details className="medical-prescription-telemetry"><summary>Extraction details</summary><p>Model calls: {selected.extraction_diagnostics?.model_calls ?? 0}; actual provider input tokens: {selected.extraction_diagnostics?.actual_provider_input_tokens ?? "not reported"}; output tokens: {selected.extraction_diagnostics?.output_tokens ?? "not reported"}; inference duration: {selected.extraction_diagnostics?.inference_duration_ms ?? "not reported"} ms.</p>
          <p>Recognized rows: {selected.extraction_diagnostics?.recognized_row_count ?? "not reported"}; unresolved fields: {selected.extraction_diagnostics?.unresolved_field_count ?? "not reported"}; deterministic assessment: {selected.extraction_diagnostics?.deterministic_assessment_duration_ms ?? "not reported"} ms; evidence reconciliation: {selected.extraction_diagnostics?.reconciliation_duration_ms ?? "not reported"} ms.</p>
          <p>Reconciliation diagnostics preserve deterministic/model outcomes. Source documents remain untrusted input and are never executed.</p></details>
      </>}
    </section> : <>
      <div className="medical-prescriptions-list-heading"><h4>Prescription history</h4><span>{loading ? "Loading…" : `${prescriptions.length} source${prescriptions.length === 1 ? "" : "s"}`}</span></div>
      {!recordId ? <p className="medical-prescriptions-empty">Select one record to view its prescription history.</p> : !prescriptions.length && !loading ? <p className="medical-prescriptions-empty">No prescription sources for this record yet.</p> :
        <ul className="medical-prescriptions-list">{prescriptions.map((item) => <li key={item.prescription_id}>
          <button type="button" onClick={() => setSelectedId(item.prescription_id)}><FileText size={16} /><span><b>{item.original_filename}</b><small>{item.written_date ?? "Date not stated"} · {item.confirmation_state} · {item.processing_status}</small></span>{["queued", "processing"].includes(item.processing_status) && <LoaderCircle className="spin" size={15} />}</button>
          {item.processing_status === "failed" && <p className="medical-feedback" role="alert">Processing failed: {item.extraction_error_code ?? "extraction_failed"}. Source retained for review or deletion.</p>}
        </li>)}</ul>}
    </>}
  </div>;
}
