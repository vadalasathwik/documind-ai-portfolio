"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, FileText, Microscope, Pill, RefreshCw, ShieldCheck } from "lucide-react";
import { runtimeFetch } from "@/lib/runtime-api";
import { medicalText, type MedicalLocale } from "@/lib/medical-localization";
import { medicalRecordLabel, rememberMedicalRecord, resolveMedicalRecord } from "@/lib/medical-record-selection";
import { MedicalDocumentViewer, type MedicalDocumentSource } from "@/components/medical-document-viewer";

type RecordItem = { record_id: string; report_count: number; document_count?: number; prescription_count?: number; created_at?: string };
type WorkspaceDocument = { document_id: string; record_id: string; original_filename: string; file_type: string; file_size: number; uploaded_at: string; classification: string; processing_status: string; report_id: string | null; prescription_id: string | null; report_confirmation_state?: string | null; observations_awaiting_review?: number; prescription_confirmation_state?: string | null; medication_candidates_awaiting_review?: number };
type Summary = { total_observations: number; observations_awaiting_review: number; below_supplied_range: number; above_supplied_range: number; cannot_be_assessed: number };
type Understanding = {
  record_id: string;
  documents: Array<{ document_id: string; filename: string; classification: string; processing_status: string; report_id: string | null; prescription_id: string | null }>;
  documents_requiring_review: Array<{ document_id: string; original_filename: string; classification: string; processing_status: string; report_id: string | null; prescription_id: string | null; record_id: string }>;
  laboratory_findings: Array<{ observation_id: string; report_id: string; source_document_id: string; source_filename: string; test_name: string; recorded_value: string; unit: string | null; report_interval: string | null; assessment: string; assessment_note: string; general_explanation: string | null; reference_status: string }>;
  eligible_historical_comparisons: Array<{ analyte_name: string; unit: string | null; earlier_report_date: string; earlier_value: string; earlier_source_document_id: string; earlier_source_filename: string; earlier_report_id: string; report_id: string; report_date: string; value: string; difference_from_previous: string; source_document_id: string; source_filename: string; comparison_note: string }>;
  medicines_recorded_in_reviewed_prescriptions: Array<{ prescription_id: string; identity_as_recorded: string | null; generic_name: string | null; active_ingredients: string[]; strength: string | null; formulation: string | null; reference_status: string; reference_uses?: string | null; reference_precautions?: string | null; reference_uses_telugu?: string | null; reference_precautions_telugu?: string | null; instructions: Record<string, string | null>; original_instruction_text: string | null; source_document_id: string; source_filename: string; confirmation_state: string }>;
  missing_information: Array<{ kind: string; source_document_id: string; detail: string }>;
  healthcare_professional_questions: Array<{ source_document_id: string; text_key: string }>;
  source_references: Array<{ source_document_id: string; filename: string; kind: string }>;
  reference_content_status: string;
  model_calls: number;
};

async function getJson<T>(path: string): Promise<T> {
  const response = await runtimeFetch(path, { cache: "no-store" });
  const body = await response.json().catch(() => ({})) as { detail?: string } & T;
  if (!response.ok) throw new Error(body.detail ?? `Request failed (${response.status}).`);
  return body;
}

export function MedicalOverviewWorkspace({ enabled, locale, onNavigate, onOpenReport, onOpenPrescription }: {
  enabled: boolean | null; locale: MedicalLocale; onNavigate: (section: string) => void;
  onOpenReport: (reportId: string) => void; onOpenPrescription: (prescriptionId: string, recordId: string) => void;
}) {
  const [records, setRecords] = useState<RecordItem[]>([]);
  const [documents, setDocuments] = useState<WorkspaceDocument[]>([]);
  const [recordId, setRecordId] = useState("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [prescriptionCount, setPrescriptionCount] = useState(0);
  const [sourceDocument, setSourceDocument] = useState<MedicalDocumentSource | null>(null);
  const [understanding, setUnderstanding] = useState<Understanding | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const refreshGeneration = useRef(0);
  const understandingRecordId = useRef("");
  const t = medicalText(locale);
  const populatedRecords = records.filter((record) => (record.document_count ?? 0) > 0);
  const instructionLabels: Record<string, string> = {
    dose: t.instructionDose, route: t.instructionRoute, frequency: t.instructionFrequency,
    duration: t.instructionDuration, food_or_other_instructions: t.instructionFood,
  };

  const refresh = useCallback(async () => {
    if (!enabled) return;
    const generation = ++refreshGeneration.current;
    setBusy(true); setError("");
    try {
      const recordResult = await getJson<{ records: RecordItem[] }>("/api/medical/laboratory/records");
      setRecords(recordResult.records);
      const activeRecord = resolveMedicalRecord(recordResult.records, recordId);
      setRecordId(activeRecord);
      if (generation !== refreshGeneration.current) return;
      if (!activeRecord) { understandingRecordId.current = ""; setDocuments([]); setSummary(null); setPrescriptionCount(0); setUnderstanding(null); return; }
      if (understandingRecordId.current !== activeRecord) {
        setDocuments([]); setSummary(null); setPrescriptionCount(0); setUnderstanding(null);
        understandingRecordId.current = "";
      }
      const [documentResult, summaryResult, prescriptions, understandingResult] = await Promise.all([
        getJson<{ documents: WorkspaceDocument[] }>(`/api/medical/documents/workspace?record_id=${encodeURIComponent(activeRecord)}`),
        getJson<{ summary: Summary }>(`/api/medical/laboratory/records/${encodeURIComponent(activeRecord)}/summary?category=laboratory`),
        getJson<{ total: number }>(`/api/medical/prescriptions?record_id=${encodeURIComponent(activeRecord)}&limit=1`),
        getJson<{ understanding: Understanding }>(`/api/medical/records/${encodeURIComponent(activeRecord)}/understanding`),
      ]);
      if (generation !== refreshGeneration.current) return;
      setDocuments(documentResult.documents); setSummary(summaryResult.summary); setPrescriptionCount(prescriptions.total);
      understandingRecordId.current = understandingResult.understanding.record_id;
      setUnderstanding(understandingResult.understanding);
    } catch (cause) { if (generation === refreshGeneration.current) setError(cause instanceof Error ? cause.message : "Medical records could not be loaded."); }
    finally { if (generation === refreshGeneration.current) setBusy(false); }
  }, [enabled, recordId]);

  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh(); }, 0);
    const changed = () => { void refresh(); };
    window.addEventListener("documind:medical-documents-changed", changed);
    window.addEventListener("documind:medical-observations-changed", changed);
    window.addEventListener("documind:medical-prescriptions-changed", changed);
    return () => { window.clearTimeout(timer); window.removeEventListener("documind:medical-documents-changed", changed); window.removeEventListener("documind:medical-observations-changed", changed); window.removeEventListener("documind:medical-prescriptions-changed", changed); };
  }, [enabled, refresh]);

  if (!enabled) return <div className="medical-overview-boundary"><ShieldCheck size={20} /><div><strong>Medical workspace unavailable in this runtime</strong><p>No medical records are loaded in preview mode.</p></div></div>;
  return <div className="medical-overview">
    <div className="medical-overview-heading"><div><span>YOUR HEALTH INFORMATION</span><h3>Your health overview</h3><p>See what you have saved, review reported results, and return to the original sources. This workspace does not diagnose or recommend treatment.</p></div>
      <div className="medical-overview-actions"><button className="medical-overview-primary" type="button" onClick={() => onNavigate("documents")}>{t.upload}</button>
        <button type="button" onClick={() => void refresh()} disabled={busy} aria-label="Refresh overview"><RefreshCw size={16} /></button></div></div>
    {error && <p role="alert" className="medical-feedback">{error}</p>}
    {populatedRecords.length > 1 && <label className="medical-overview-record">Separate document collection<select value={recordId} aria-label="Overview document collection" onChange={(event) => {
      understandingRecordId.current = ""; setDocuments([]); setSummary(null); setPrescriptionCount(0); setUnderstanding(null); setRecordId(event.target.value); rememberMedicalRecord(event.target.value);
    }}>
      {populatedRecords.map((record, index) => <option key={record.record_id} value={record.record_id}>{medicalRecordLabel(index, record.created_at, record.document_count ?? 0)}</option>)}
    </select></label>}
    {records.length > 0 && populatedRecords.length === 0 && <p className="medical-document-empty">Upload documents to create a separate collection for their patient record.</p>}
    {!records.length && <p className="medical-document-empty">{t.noRecords}. Add a synthetic record in My Documents.</p>}
    <div className="medical-overview-cards">
      <button type="button" onClick={() => onNavigate("documents")}><FileText /><strong>{documents.length}</strong><span>Documents</span></button>
      <button type="button" onClick={() => onNavigate("labs")}><Microscope /><strong>{summary?.total_observations ?? 0}</strong><span>Lab observations</span></button>
      <button type="button" onClick={() => onNavigate("medicines")}><Pill /><strong>{prescriptionCount}</strong><span>Prescription records</span></button>
      <button type="button" onClick={() => onNavigate("timeline")}><Activity /><strong>{records.length}</strong><span>Separate collections</span></button>
    </div>
    <section className="medical-overview-review"><h4>Review status</h4>
      <p>{documents.length} documents saved · {documents.filter((doc) => doc.processing_status === "ready").length} text extraction complete · {documents.filter((doc) => doc.classification === "needs_review").length} need a document type · {documents.filter((doc) => doc.report_confirmation_state === "unconfirmed" || (doc.observations_awaiting_review ?? 0) > 0 || doc.prescription_confirmation_state === "unconfirmed" || (doc.medication_candidates_awaiting_review ?? 0) > 0).length} need information review · {documents.filter((doc) => doc.processing_status === "failed").length} failed.</p>
      <p>{summary?.observations_awaiting_review ?? 0} lab observations need review. Results below/above their own printed interval: {summary?.below_supplied_range ?? 0} below, {summary?.above_supplied_range ?? 0} above. {summary?.cannot_be_assessed ?? 0} cannot be assessed from available source values.</p>
      {understanding?.documents_requiring_review.length ? <button type="button" className="medical-overview-primary" onClick={() => onNavigate("documents")}>Continue review</button>
        : documents.length > 0 && <button type="button" className="medical-overview-primary" onClick={() => onNavigate("documents")}>Review documents</button>}
    </section>
    <section className="medical-overview-review"><h4>Information limits</h4>
      <p>Reference ranges are shown only when printed in the source report. No verified local medicine reference library is configured, so generic identity, uses, and precautions may be unavailable.</p>
      <p>Prescription history does not establish that a medicine is current or being taken. Review the source instructions with a qualified professional.</p>
    </section>
    {understanding && <section className="medical-patient-summary" aria-labelledby="patient-summary-heading">
      <div><h4 id="patient-summary-heading">{t.patientSummary}</h4><p>{t.noDiagnosis}</p></div>
      <section><h5>{t.availableDocuments}</h5>{understanding.documents.length ? <ul>{understanding.documents.map((item) => <li key={item.document_id}>
        {item.filename} · {item.classification.replaceAll("_", " ")} · {item.processing_status}{["visit_note", "discharge_summary", "other"].includes(item.classification) ? ` · ${t.noStructuredExtraction}` : ""}
        <button type="button" onClick={() => {
          const document = documents.find((candidate) => candidate.document_id === item.document_id);
          if (document) setSourceDocument({ document_id: item.document_id, original_filename: item.filename, file_type: document.file_type });
        }}>View original</button>
        {item.report_id && <button type="button" onClick={() => onOpenReport(item.report_id!)}>Review details</button>}
        {item.prescription_id && <button type="button" onClick={() => onOpenPrescription(item.prescription_id!, recordId)}>Review details</button>}
      </li>)}</ul> : <p>{t.noRecords}</p>}</section>
      <section><h5>{t.documentsToReview}</h5>{understanding.documents_requiring_review.length ? <ul>{understanding.documents_requiring_review.map((item) => <li key={item.document_id}>{item.original_filename} · {item.classification.replaceAll("_", " ")} · {item.processing_status}
        {item.report_id && <button type="button" onClick={() => onOpenReport(item.report_id!)}>Review details</button>}
        {item.prescription_id && <button type="button" onClick={() => onOpenPrescription(item.prescription_id!, item.record_id)}>Review details</button>}
      </li>)}</ul> : <p>None currently listed.</p>}</section>
      <section><h5>{t.reviewedFindings}</h5>{understanding.laboratory_findings.length ? understanding.laboratory_findings.map((item) => <article key={item.observation_id}>
        <b>{item.test_name}: {item.recorded_value}</b>
        <p>Report interval: {item.report_interval ?? "not available"} · {item.assessment.replaceAll("_", " ")}</p>
        <p>{item.assessment_note} {item.general_explanation ?? t.referenceUnavailable}</p>
        <p><button type="button" onClick={() => onOpenReport(item.report_id)}>{t.source}: {item.source_filename} · View report evidence</button></p>
      </article>) : <p>No reviewed laboratory findings are available.</p>}</section>
      <section><h5>{t.compatibleHistory}</h5>{understanding.eligible_historical_comparisons.length ? <ul>{understanding.eligible_historical_comparisons.map((item, index) => <li key={`${item.source_document_id}-${index}`}>{item.analyte_name}: {item.earlier_value}{item.unit ? ` ${item.unit}` : ""} on {item.earlier_report_date} → {item.value}{item.unit ? ` ${item.unit}` : ""} on {item.report_date}; difference from previous: {item.difference_from_previous}. {item.comparison_note} <button type="button" onClick={() => onOpenReport(item.earlier_report_id)}>{t.source}: {item.earlier_source_filename}</button> <button type="button" onClick={() => onOpenReport(item.report_id)}>{t.source}: {item.source_filename}</button></li>)}</ul> : <p>No eligible compatible historical difference is available.</p>}</section>
      <section><h5>{t.reviewedMedicines}</h5>{understanding.medicines_recorded_in_reviewed_prescriptions.length ? understanding.medicines_recorded_in_reviewed_prescriptions.map((item, index) => <article key={`${item.source_document_id}-${index}`}>
        <b>{item.identity_as_recorded ?? "Medicine identity unresolved"}</b>
        {item.generic_name ? <p>Generic name: {item.generic_name}</p> : <p>{t.referenceGenericUnavailable}</p>}
        {item.active_ingredients.length ? <p>Active ingredients: {item.active_ingredients.join(", ")}</p> : <p>Active ingredients unavailable.</p>}
        {item.reference_uses ? <p>General uses: {locale === "te" ? item.reference_uses_telugu ?? `${item.reference_uses} · ${t.untranslatedContent}` : item.reference_uses}</p> : <p>{t.referenceUsesUnavailable}</p>}
        {item.reference_precautions ? <p>General precautions: {locale === "te" ? item.reference_precautions_telugu ?? `${item.reference_precautions} · ${t.untranslatedContent}` : item.reference_precautions}</p> : <p>{t.referencePrecautionsUnavailable}</p>}
        {item.generic_name && <p>Generic name: {item.generic_name}</p>}{item.active_ingredients.length > 0 && <p>Ingredients: {item.active_ingredients.join(", ")}</p>}
        <p>{item.strength ?? "Strength unresolved"}{item.formulation ? ` · ${item.formulation}` : ""}</p>
        <dl>{Object.entries(item.instructions).filter(([, value]) => value).map(([key, value]) => <div key={key}><dt>{instructionLabels[key] ?? key.replaceAll("_", " ")}</dt><dd>{value}</dd></div>)}</dl>
        <details><summary>Original prescription instructions</summary><pre>{item.original_instruction_text ?? "Unavailable"}</pre></details>
        <p>{t.noCurrentUse}</p><button type="button" onClick={() => onOpenPrescription(item.prescription_id, recordId)}>{t.source}: {item.source_filename} · Review prescription</button>
      </article>) : <p>No reviewed prescription medicines are available.</p>}</section>
      <section><h5>{t.missingInformation}</h5>{understanding.missing_information.length ? <ul>{understanding.missing_information.map((item, index) => <li key={`${item.source_document_id}-${item.kind}-${index}`}>{item.detail}</li>)}</ul> : <p>None currently identified in the persisted fields.</p>}</section>
      <section><h5>{t.clinicianQuestions}</h5>{understanding.healthcare_professional_questions.length ? <ul>{understanding.healthcare_professional_questions.map((item, index) => <li key={`${item.source_document_id}-${index}`}>{t.askAboutResult}</li>)}</ul> : <p>No questions were generated from reviewed findings.</p>}</section>
      <p className="medical-patient-summary-source-note">{understanding.source_references.length} source references · Verified medical reference content is unavailable · {understanding.model_calls} model calls</p>
    </section>}
    {sourceDocument && <MedicalDocumentViewer document={sourceDocument} onClose={() => setSourceDocument(null)} />}
  </div>;
}
