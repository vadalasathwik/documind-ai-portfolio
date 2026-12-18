"use client";

import { useCallback, useEffect, useState, type ChangeEvent, type FormEvent } from "react";
import { Check, FileText, LoaderCircle, RefreshCw, Trash2, UploadCloud } from "lucide-react";
import { runtimeFetch } from "@/lib/runtime-api";

type MedicalDocument = {
  document_id: string; record_id?: string; original_filename: string; file_type: string; file_size: number;
  uploaded_at: string; processing_status: string; extraction_error_code: string | null; page_count: number | null;
};
type MedicalObservation = {
  observation_id: string; analyte_name: string; current_analyte_name: string; result_kind: "numeric" | "qualitative";
  result_state: string; current_result_state: string; original_measurement_text: string; current_measurement_text: string;
  original_unit_text: string | null; current_unit_text: string | null; original_reference_range_text: string | null;
  comparison_outcome: string; confirmation_state: string; evidence_validation_state: string;
  evidence?: Array<{ evidence_id: string; page_number: number | null; section_heading: string | null; original_extracted_text: string; validation_state: string }> | null;
  measurement_context?: MedicalContext[] | null;
};
type MedicalContext = {
  context_key: "specimen" | "measurement_method" | "fasting_state" | "collected_at" | "documented_conditions";
  original_state: string; original_value: string | null; original_text: string | null; original_evidence_id: string | null;
  current_state: string; current_value: string | null; current_text: string | null; current_origin: "source_document" | "user_supplied";
  current_evidence_id: string | null; confirmation_state: string; current_revision: number;
  original_evidence: { original_extracted_text: string; source_filename: string; validation_state: string } | null;
  current_evidence: { original_extracted_text: string; source_filename: string; validation_state: string } | null;
};
type MedicalReport = {
  report_id: string; record_id?: string; source_document_id?: string; document_id?: string; title: string | null; category_state?: string; category: string | null; report_date: string | null; observations: MedicalObservation[];
  evidence?: Array<{ validation_state: string; extraction_method: string; original_extracted_text: string; section_heading?: string | null }>;
  model_name: string | null; model_calls: number; actual_provider_input_tokens: number | null; output_tokens: number | null;
  inference_duration_ms: number; model_load_duration_ms: number | null; generation_tokens_per_second: number | null;
  processing_telemetry?: { deterministic_extraction_duration_ms?: number; reconciliation_duration_ms?: number };
  extraction_diagnostics?: {
    reconciliation_events?: Array<{ analyte_name: string; outcome: string; model_candidate: Record<string, unknown> | null }> | null;
    ambiguous_associations?: Array<{ source_ref: string; source_span: string }> | null;
  } | null;
  text_extraction_duration_ms: number; total_processing_duration_ms: number;
};

const contextLabels: Record<MedicalContext["context_key"], string> = {
  specimen: "Specimen", measurement_method: "Measurement method", fasting_state: "Fasting state",
  collected_at: "Sample collection datetime", documented_conditions: "Documented conditions",
};

function MeasurementContextReview({
  context, contextKey, observation, recordId, onChanged,
}: { context?: MedicalContext; contextKey: MedicalContext["context_key"]; observation: MedicalObservation; recordId: string; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [state, setState] = useState(context?.current_state ?? "unknown");
  const [value, setValue] = useState(context?.current_value ?? "");
  const [origin, setOrigin] = useState<"source_document" | "user_supplied">(context?.current_origin ?? "user_supplied");
  const [evidenceId, setEvidenceId] = useState(context?.current_evidence_id ?? "");
  const [sourceText, setSourceText] = useState(context?.current_text ?? "");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const key = contextKey;
  const endpoint = `/api/medical/records/${encodeURIComponent(recordId)}/observations/${encodeURIComponent(observation.observation_id)}/context/${key}`;

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault(); setBusy(true); setMessage("");
    try {
      await jsonRequest(endpoint, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ context_key: key, state, value: state === "present" ? value.trim() : null,
          origin, evidence_id: origin === "source_document" ? evidenceId : null,
          source_text: origin === "source_document" ? sourceText : null, reason: reason.trim() || null }) });
      setEditing(false); setReason(""); onChanged();
    } catch (error) { setMessage(error instanceof Error ? error.message : "Measurement context could not be saved."); }
    finally { setBusy(false); }
  };

  const confirm = async () => {
    setBusy(true); setMessage("");
    try { await jsonRequest(`${endpoint}/confirm`, { method: "POST" }); onChanged(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Measurement context could not be confirmed."); }
    finally { setBusy(false); }
  };

  return <section className="medical-context-review" aria-label={`${contextLabels[key]} context review`}>
    <div className="medical-context-heading"><strong>{contextLabels[key]}</strong>
      <span>{context?.current_state ?? "unknown"} · {context?.current_origin === "source_document" ? "source text" : "not recorded"} · {context?.confirmation_state ?? "unconfirmed"}</span></div>
    <p><b>Current:</b> {context?.current_state === "present" ? context.current_value : context?.current_state ?? "unknown"}</p>
    {context?.original_state === "present" && <p><b>Original source candidate:</b> {context.original_value}</p>}
    {context?.original_evidence && <blockquote><small>Original · {context.original_evidence.source_filename} · {context.original_evidence.validation_state}</small><br />{context.original_evidence.original_extracted_text}</blockquote>}
    {context?.current_origin === "user_supplied" && <p className="medical-context-note">User-supplied context is retained separately and does not qualify this measurement for historical comparison.</p>}
    {context && context.confirmation_state === "unconfirmed" && context.current_state !== "unknown" && context.current_state !== "ambiguous" &&
      <button type="button" className="medical-confirm-button" disabled={busy} onClick={() => void confirm()}><Check size={14} /> Confirm reviewed context</button>}
    {!editing ? <button type="button" className="medical-correct-button" onClick={() => setEditing(true)}>Review or correct</button> :
      <form className="medical-context-form" onSubmit={(event) => void save(event)}>
        <label>Context state<select value={state} onChange={(event) => setState(event.target.value)}>
          <option value="present">Present</option><option value="unknown">Unknown</option>
          <option value="ambiguous">Ambiguous</option><option value="not_applicable">Not applicable</option>
        </select></label>
        {state === "present" && <label>Explicit value<input required value={value} onChange={(event) => setValue(event.target.value)} maxLength={1000} /></label>}
        <label>Value source<select value={origin} onChange={(event) => setOrigin(event.target.value as "source_document" | "user_supplied")}>
          <option value="user_supplied">User supplied</option><option value="source_document">Source document</option>
        </select></label>
        {origin === "source_document" && <>
          <label>Evidence from this observation<select required value={evidenceId} onChange={(event) => setEvidenceId(event.target.value)}>
            <option value="">Select source evidence</option>{(Array.isArray(observation.evidence) ? observation.evidence : []).map((item) => <option key={item.evidence_id} value={item.evidence_id} disabled={item.validation_state !== "validated"}>{item.section_heading || `Page ${item.page_number ?? "unknown"}`} · {item.validation_state}</option>)}
          </select></label>
          <label>Exact source wording<textarea required value={sourceText} onChange={(event) => setSourceText(event.target.value)} maxLength={2000} /></label>
        </>}
        {context && <label>Reason for correction<input required value={reason} onChange={(event) => setReason(event.target.value)} maxLength={1000} /></label>}
        <button type="submit" disabled={busy}>Save context</button><button type="button" disabled={busy} onClick={() => setEditing(false)}>Cancel</button>
      </form>}
    {message && <p role="alert" className="medical-feedback">{message}</p>}
  </section>;
}

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await runtimeFetch(path, init);
  const data = await response.json().catch(() => ({})) as { detail?: string; error?: { message?: string } } & T;
  if (!response.ok) throw new Error(data.error?.message ?? data.detail ?? `Request failed (${response.status}).`);
  return data;
}

function measurementDisplay(text: string, unit: string | null): string {
  if (!unit || text.trim().toLocaleLowerCase().endsWith(unit.trim().toLocaleLowerCase())) return text;
  return `${text} ${unit}`;
}

export function MedicalReportsWorkspace({ enabled, uploadEnabled = true, showLibrary = true }: {
  enabled: boolean | null; uploadEnabled?: boolean; showLibrary?: boolean;
}) {
  const [documents, setDocuments] = useState<MedicalDocument[]>([]);
  const [reports, setReports] = useState<MedicalReport[]>([]);
  const [records, setRecords] = useState<Array<{ record_id: string; report_count: number }>>([]);
  const [uploadRecordId, setUploadRecordId] = useState("");
  const [selected, setSelected] = useState<MedicalReport | null>(null);
  const [selectedReportId, setSelectedReportId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [correctionId, setCorrectionId] = useState<string | null>(null);
  const [correctionText, setCorrectionText] = useState("");
  const [correctionUnit, setCorrectionUnit] = useState("");
  const [correctionReason, setCorrectionReason] = useState("");
  const diagnostics = selected?.extraction_diagnostics;
  const reconciliationEvents = Array.isArray(diagnostics?.reconciliation_events) ? diagnostics.reconciliation_events : [];
  const ambiguousAssociations = Array.isArray(diagnostics?.ambiguous_associations) ? diagnostics.ambiguous_associations : [];
  const selectedEvidence = Array.isArray(selected?.evidence) ? selected.evidence : [];
  const selectedObservations = Array.isArray(selected?.observations) ? selected.observations : [];

  const refresh = useCallback(async () => {
    if (!enabled) return;
    const [documentResult, reportResult, recordResult] = await Promise.all([
      jsonRequest<{ documents: MedicalDocument[] }>("/api/medical/documents", { cache: "no-store" }),
      jsonRequest<{ reports: MedicalReport[] }>("/api/medical/reports", { cache: "no-store" }),
      jsonRequest<{ records: Array<{ record_id: string; report_count: number }> }>("/api/medical/laboratory/records", { cache: "no-store" }),
    ]);
    setDocuments(documentResult.documents);
    setReports(reportResult.reports);
    setRecords(recordResult.records);
    setUploadRecordId((current) => current && recordResult.records.some((record) => record.record_id === current) ? current : "");
    if (selectedReportId) {
      const fresh = reportResult.reports.find((report) => report.report_id === selectedReportId);
      setSelected(fresh ? await jsonRequest<MedicalReport>(`/api/medical/reports/${fresh.report_id}`, { cache: "no-store" }) : null);
    }
  }, [enabled, selectedReportId]);

  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh().catch((error: unknown) => setMessage(error instanceof Error ? error.message : "Medical reports could not be loaded.")); }, 0);
    return () => window.clearTimeout(timer);
  }, [refresh]);
  useEffect(() => {
    if (!documents.some((item) => item.processing_status === "queued" || item.processing_status === "processing")) return;
    const timer = window.setInterval(() => { void refresh().catch(() => undefined); }, 1500);
    return () => window.clearInterval(timer);
  }, [documents, refresh]);

  const upload = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = "";
    if (!file) return;
    setBusy(true); setMessage("");
    try {
      const form = new FormData(); form.set("file", file);
      const uploadPath = uploadRecordId ? "/api/medical/documents/upload-to-record" : "/api/medical/documents/upload";
      if (uploadRecordId) form.set("record_id", uploadRecordId);
      await jsonRequest(uploadPath, { method: "POST", body: form });
      setMessage("Report queued for local text extraction and structured review.");
      await refresh();
    } catch (error) { setMessage(error instanceof Error ? error.message : "The report could not be uploaded."); }
    finally { setBusy(false); }
  };

  const openReport = async (reportId: string) => {
    try { const report = await jsonRequest<MedicalReport>(`/api/medical/reports/${reportId}`, { cache: "no-store" }); setSelectedReportId(reportId); setSelected(report); setMessage(""); }
    catch (error) { setMessage(error instanceof Error ? error.message : "The report could not be opened."); }
  };

  useEffect(() => {
    const listener = (event: Event) => {
      const reportId = (event as CustomEvent<unknown>).detail;
      if (typeof reportId === "string") void openReport(reportId);
    };
    window.addEventListener("documind:open-medical-report", listener);
    const pendingReportId = window.sessionStorage.getItem("documind-medical-open-report");
    if (pendingReportId) {
      window.sessionStorage.removeItem("documind-medical-open-report");
      window.setTimeout(() => { void openReport(pendingReportId); }, 0);
    }
    return () => window.removeEventListener("documind:open-medical-report", listener);
  });

  const confirm = async (id: string) => {
    try { await jsonRequest(`/api/medical/observations/${id}/confirm`, { method: "POST" }); await refresh(); window.dispatchEvent(new Event("documind:medical-observations-changed")); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Confirmation failed."); }
  };

  const correct = async (event: FormEvent<HTMLFormElement>, item: MedicalObservation) => {
    event.preventDefault();
    const numeric = item.result_kind === "numeric" ? correctionText.match(/[+-]?(?:\d+(?:\.\d*)?|\.\d+)/)?.[0] ?? null : null;
    const qualitative = item.result_kind === "qualitative" ? correctionText.trim() : null;
    try {
      await jsonRequest(`/api/medical/observations/${item.observation_id}/correct`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ analyte_name: item.current_analyte_name || item.analyte_name, measurement_text: correctionText.trim(),
          numeric_value: numeric, qualitative_term: qualitative, unit_state: correctionUnit.trim() ? "present" : "missing",
          unit_text: correctionUnit.trim() || null, reason: correctionReason.trim() }) });
      setCorrectionId(null); setCorrectionText(""); setCorrectionUnit(""); setCorrectionReason("");
      window.dispatchEvent(new Event("documind:medical-observations-changed"));
      await refresh();
    } catch (error) { setMessage(error instanceof Error ? error.message : "The correction could not be saved."); }
  };

  const remove = async (id: string) => {
    if (!window.confirm("Delete this synthetic report, its extracted medical data, and its source file? Existing conversation history remains with citations unavailable; future answers use only the remaining sources.")) return;
    try {
      const response = await runtimeFetch(`/api/medical/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (response.status === 202 || response.status === 409) {
        const body = await response.json().catch(() => ({})) as { error_code?: string };
        setMessage(`Deletion is pending (${body.error_code ?? "cleanup_pending"}). Future answers use the remaining sources; existing history remains with unavailable citations. Retry cleanup in the Documents section.`);
      } else if (response.status !== 204) {
        const body = await response.json().catch(() => ({})) as { detail?: string; error?: { message?: string } };
        throw new Error(body.error?.message ?? body.detail ?? `Deletion failed (${response.status}).`);
      } else setMessage("Report and extracted data deleted. Conversation history remains with citations unavailable; future answers use only the remaining sources.");
      setSelected(null); setSelectedReportId(null); window.dispatchEvent(new Event("documind:medical-observations-changed"));
      window.dispatchEvent(new Event("documind:medical-documents-changed")); await refresh();
    }
    catch (error) { setMessage(error instanceof Error ? error.message : "Deletion failed."); }
  };

  const refreshSelected = () => {
    window.dispatchEvent(new Event("documind:medical-observations-changed"));
    void refresh().catch((error: unknown) => setMessage(error instanceof Error ? error.message : "Medical report could not be refreshed."));
  };

  if (enabled === null) return <div className="medical-review-state" role="status">Checking the isolated medical workflow…</div>;
  if (!enabled) return <div className="preview-placeholder"><div className="preview-icon"><FileText size={20} /></div><div><strong>Medical report ingestion is disabled</strong><p>This runtime is in preview mode. No medical uploads, records, chat, or clinical analysis are available.</p><small>Enable only in an isolated development runtime with synthetic fixtures.</small></div></div>;

  return <div className="medical-reports-workspace">
    <div className="medical-synthetic-notice"><strong>SYNTHETIC DEVELOPMENT ONLY</strong><span>Use fictional test fixtures only. This setting cannot determine whether a file contains real patient information. Real-data support is not enabled.</span></div>
    <div className="medical-report-toolbar">
      {uploadEnabled && <>
      <label className="medical-record-target">Add report to<select value={uploadRecordId} onChange={(event) => setUploadRecordId(event.target.value)} disabled={busy} aria-label="Add report to record"><option value="">Create a separate record</option>{records.map((record) => <option key={record.record_id} value={record.record_id}>Record · {record.record_id.slice(0, 8)} · {record.report_count} report{record.report_count === 1 ? "" : "s"}</option>)}</select></label>
      <label className="medical-upload-button"><UploadCloud size={16} /> {busy ? "Uploading…" : "Upload report"}<input type="file" accept=".pdf,.docx,.txt,application/pdf" disabled={busy} onChange={upload} /></label>
      </>}
      <button type="button" className="medical-refresh-button" onClick={() => void refresh()} aria-label="Refresh medical reports"><RefreshCw size={16} /></button>
    </div>
    {message && <p className="medical-feedback" role="status">{message}</p>}
    {selected ? <div className="medical-report-detail">
      <button className="medical-back-button" onClick={() => { setSelected(null); setSelectedReportId(null); }}>← All reports</button>
      <h4>{selected.title || "Untitled report"}</h4>
      <p>{selected.category ?? "Category not stated"}{selected.report_date ? ` · ${selected.report_date}` : " · Date not stated"}</p>
      {(!selected.category || selected.category_state !== "present") && <section className="medical-classification-review" aria-label="Review document type">
        <p role="status">Document type is unresolved. Review the source evidence before relying on this report; type confirmation is unavailable in this workspace.</p>
      </section>}
      {reconciliationEvents.some((item) => item.outcome === "model_incomplete") &&
        <p className="medical-feedback" role="status">Model-assisted extraction was incomplete. Review the original source; deterministic candidates are retained only where their label and value match the same source row.</p>}
      {ambiguousAssociations.length ? <p className="medical-feedback" role="status">A flattened table row has ambiguous label/value associations. No observation was guessed; review the highlighted source row.</p> : null}
      {reconciliationEvents.filter((item) => item.outcome === "model_conflict").map((item) =>
        <p className="medical-feedback" role="status" key={`conflict-${item.analyte_name}`}>Model candidate conflict for {item.analyte_name}: {String(item.model_candidate?.numeric_value ?? item.model_candidate?.qualitative_term ?? "unresolved")}. The source-row candidate is shown for review.</p>)}
      <p className="medical-telemetry">{selected.model_name ? `${selected.model_name} · ${selected.model_calls} model call${selected.model_calls === 1 ? "" : "s"}` : "Local model telemetry unavailable"}
        {selected.actual_provider_input_tokens !== null ? ` · ${selected.actual_provider_input_tokens} input tokens` : " · provider input count not reported"}
        {selected.output_tokens !== null ? ` · ${selected.output_tokens} output tokens` : " · output count not reported"}
        {selected.inference_duration_ms ? ` · ${selected.inference_duration_ms} ms inference` : ""}
        {selected.processing_telemetry?.deterministic_extraction_duration_ms !== undefined ? ` · ${selected.processing_telemetry.deterministic_extraction_duration_ms} ms deterministic parse` : ""}
        {selected.processing_telemetry?.reconciliation_duration_ms !== undefined ? ` · ${selected.processing_telemetry.reconciliation_duration_ms} ms reconciliation` : ""}
        {selected.model_load_duration_ms !== null ? ` · ${selected.model_load_duration_ms} ms model load` : ""}
        {selected.generation_tokens_per_second !== null ? ` · ${selected.generation_tokens_per_second} tokens/s` : ""}</p>
      {selectedEvidence.filter((item) => selected.category !== "laboratory" || item.validation_state === "needs_review").map((item, index) =>
        <blockquote key={`report-evidence-${index}`}><small>{item.section_heading || "Source text"} · {item.validation_state}</small><br />{item.original_extracted_text}</blockquote>)}
      {selectedObservations.length === 0 ? <p>No structured observations were extracted. Review the original file or delete it.</p> : selectedObservations.map((item) => <article className="medical-observation-card" key={item.observation_id}>
        <div className="medical-observation-heading"><strong>{item.current_analyte_name || item.analyte_name}</strong><span>{item.confirmation_state}</span></div>
        <p><b>Extracted:</b> {measurementDisplay(item.original_measurement_text, item.original_unit_text)}</p>
        {item.current_measurement_text !== item.original_measurement_text && <p><b>Current:</b> {measurementDisplay(item.current_measurement_text, item.current_unit_text)}</p>}
        <p><b>Report interval:</b> {item.original_reference_range_text || "Not stated or unresolved"}</p>
        <p><b>Comparison:</b> {item.comparison_outcome.replaceAll("_", " ")} · {item.evidence_validation_state === "validated" ? "source text matched" : "needs source review"}</p>
        {(Array.isArray(item.evidence) ? item.evidence : []).map((evidence, index) => <blockquote key={index}><small>{evidence.section_heading || (evidence.page_number ? `Page ${evidence.page_number}` : "Source text")} · {evidence.validation_state}</small><br />{evidence.original_extracted_text}</blockquote>)}
        <div className="medical-context-list"><h5>Measurement context</h5>{(["specimen", "measurement_method", "fasting_state", "collected_at", "documented_conditions"] as const).map((key) =>
          <MeasurementContextReview key={key} contextKey={key} context={(Array.isArray(item.measurement_context) ? item.measurement_context : []).find((value) => value.context_key === key)}
            observation={item} recordId={selected.record_id ?? documents.find((document) => document.document_id === (selected.document_id ?? selected.source_document_id))?.record_id ?? ""}
            onChanged={refreshSelected} />)}</div>
        {item.confirmation_state === "unconfirmed" && <button className="medical-confirm-button" onClick={() => void confirm(item.observation_id)}><Check size={15} /> Confirm reviewed value</button>}
        {correctionId === item.observation_id ? <form className="medical-correction-form" onSubmit={(event) => void correct(event, item)}>
          <label>Corrected display value<input value={correctionText} onChange={(event) => setCorrectionText(event.target.value)} required maxLength={240} /></label>
          <label>Unit, if stated<input value={correctionUnit} onChange={(event) => setCorrectionUnit(event.target.value)} maxLength={120} /></label>
          <label>Reason for correction<input value={correctionReason} onChange={(event) => setCorrectionReason(event.target.value)} required maxLength={1000} /></label>
          <button type="submit">Save correction</button><button type="button" onClick={() => setCorrectionId(null)}>Cancel</button>
        </form> : <button className="medical-correct-button" onClick={() => { setCorrectionId(item.observation_id); setCorrectionText(item.current_measurement_text); setCorrectionUnit(item.current_unit_text ?? ""); }}>Correct value</button>}
      </article>)}
    </div> : !showLibrary ? <div className="medical-report-list"><p>Select a saved source above to review its details.</p></div> : <div className="medical-report-list">
      {documents.length === 0 ? <div className="medical-empty-reports"><FileText size={22} /><strong>No reports yet</strong><span>Upload a fictional PDF, DOCX, or UTF-8 text report to begin.</span></div> : documents.map((document) => {
        const report = reports.find((candidate) => (candidate as MedicalReport & { source_document_id?: string }).source_document_id === document.document_id);
        const status = document.processing_status;
        return <article className="medical-document-row" key={document.document_id}>
          <span className="medical-document-icon"><FileText size={18} /></span><div><strong>{document.original_filename}</strong><small>{document.file_type.toUpperCase()} · {status === "processing" || status === "queued" ? <><LoaderCircle size={12} className="spin" /> {status}</> : status === "failed" ? `Needs attention · ${document.extraction_error_code ?? "processing_failed"}` : "Ready for review"}</small></div>
          {report && <button onClick={() => void openReport(report.report_id)}>Review</button>}
          <button className="medical-delete-button" aria-label={`Delete ${document.original_filename}`} onClick={() => void remove(document.document_id)}><Trash2 size={15} /></button>
        </article>;
      })}
    </div>}
  </div>;
}
