"use client";

import { useCallback, useEffect, useState, type ChangeEvent } from "react";
import { FileText, FolderPlus, LoaderCircle, Search, Trash2, UploadCloud } from "lucide-react";
import { runtimeFetch } from "@/lib/runtime-api";
import { medicalText, type MedicalLocale } from "@/lib/medical-localization";
import { medicalRecordLabel, rememberMedicalRecord, resolveMedicalRecord } from "@/lib/medical-record-selection";
import { MedicalDocumentViewer, type MedicalDocumentSource } from "@/components/medical-document-viewer";

type RecordItem = { record_id: string; report_count: number; document_count?: number; prescription_count?: number; created_at?: string };
type Category = "laboratory" | "prescription" | "visit_note" | "discharge_summary" | "other";
type WorkspaceDocument = {
  document_id: string; record_id: string; original_filename: string; file_type: string; file_size: number; uploaded_at: string;
  processing_status: string; extraction_error_code: string | null; classification: string; report_id: string | null;
  prescription_id: string | null; report_confirmation_state: string | null; observations_awaiting_review: number;
  prescription_confirmation_state: string | null; medication_candidates_awaiting_review: number;
  index_status: string | null; index_progress: number | null; index_error_code: string | null;
  deletion_state: string | null; deletion_last_error_code: string | null; deletion_attempt_count: number;
  saved: boolean; extracted: boolean; classification_needed: boolean; needs_review: boolean;
  indexed: boolean; available_to_ask_ai: boolean; index_chunk_count: number; embedding_count: number;
};
type QueuedFile = { file: File; category: Category | "" };
type LibraryFilter = "all" | "ready" | "processing" | "review" | "failed";

function libraryStatus(doc: WorkspaceDocument): LibraryFilter | "uploaded" {
  if (doc.deletion_state === "pending") return "failed";
  if (doc.processing_status === "failed" || doc.index_status === "failed") return "failed";
  if (doc.processing_status === "queued" || doc.processing_status === "processing" || ["queued", "indexing"].includes(doc.index_status ?? "")) return "processing";
  if (doc.available_to_ask_ai) return "ready";
  if (doc.needs_review || doc.classification_needed) return "review";
  return "uploaded";
}

function formatFileSize(size: number): string {
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await runtimeFetch(path, init);
  const body = await response.json().catch(() => ({})) as { detail?: string; error?: { message?: string } } & T;
  if (!response.ok) throw new Error(body.error?.message ?? body.detail ?? `Request failed (${response.status}).`);
  return body;
}

function filenameSuggestion(filename: string): Category | "" {
  if (/\b(rx|prescription|medication-order)\b/i.test(filename)) return "prescription";
  if (/\b(lab|laboratory|blood-test|test-results)\b/i.test(filename)) return "laboratory";
  if (/\b(discharge|discharge-summary)\b/i.test(filename)) return "discharge_summary";
  if (/\b(visit-note|clinic-note|medical-summary)\b/i.test(filename)) return "visit_note";
  return "";
}

export function MedicalDocumentIntake({ enabled, locale, onUploaded, onOpenReport, onOpenPrescription, onViewOverview }: {
  enabled: boolean | null; locale: MedicalLocale; onUploaded: () => void;
  onOpenReport: (reportId: string) => void; onOpenPrescription: (prescriptionId: string, recordId: string) => void; onViewOverview: () => void;
}) {
  const [records, setRecords] = useState<RecordItem[]>([]);
  const [recordId, setRecordId] = useState("");
  const [files, setFiles] = useState<QueuedFile[]>([]);
  const [documents, setDocuments] = useState<WorkspaceDocument[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [lastUpload, setLastUpload] = useState<{ added: number; failed: number } | null>(null);
  const [sourceDocument, setSourceDocument] = useState<MedicalDocumentSource | null>(null);
  const [libraryFilter, setLibraryFilter] = useState<LibraryFilter>("all");
  const [filenameSearch, setFilenameSearch] = useState("");
  const t = medicalText(locale);

  const refresh = useCallback(async () => {
    if (!enabled) return;
    const [recordResult, documentResult] = await Promise.all([
      jsonRequest<{ records: RecordItem[] }>("/api/medical/laboratory/records", { cache: "no-store" }),
      jsonRequest<{ documents: WorkspaceDocument[] }>("/api/medical/documents/workspace", { cache: "no-store" }),
    ]);
    setRecords(recordResult.records);
    setRecordId((current) => resolveMedicalRecord(recordResult.records, current));
    setDocuments(documentResult.documents);
  }, [enabled]);

  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh().catch((error: unknown) => setMessage(error instanceof Error ? error.message : "Medical documents could not be loaded.")); }, 0);
    const changed = () => { void refresh().catch(() => undefined); };
    window.addEventListener("documind:medical-documents-changed", changed);
    return () => { window.clearTimeout(timer); window.removeEventListener("documind:medical-documents-changed", changed); };
  }, [refresh]);

  useEffect(() => {
    if (!documents.some((item) => item.processing_status === "queued" || item.processing_status === "processing" || ["queued", "indexing"].includes(item.index_status ?? ""))) return;
    const timer = window.setInterval(() => { void refresh().catch(() => undefined); }, 1200);
    return () => window.clearInterval(timer);
  }, [documents, refresh]);

  const createRecord = async () => {
    setBusy(true); setMessage("");
    try {
      const result = await jsonRequest<{ record: RecordItem }>("/api/medical/records", { method: "POST" });
      setRecordId(result.record.record_id);
      rememberMedicalRecord(result.record.record_id);
      await refresh();
      setRecordId(result.record.record_id);
      rememberMedicalRecord(result.record.record_id);
      setMessage("A new empty Medical record is ready. Documents will remain scoped to it.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Medical record could not be created."); }
    finally { setBusy(false); }
  };

  const selectFiles = (event: ChangeEvent<HTMLInputElement>) => {
    const selected = Array.from(event.currentTarget.files ?? []);
    setFiles((current) => [...current, ...selected.map((file) => ({ file, category: filenameSuggestion(file.name) }))]);
    event.currentTarget.value = "";
  };

  const updateCategory = (index: number, category: Category | "") => setFiles((current) => current.map((item, itemIndex) => itemIndex === index ? { ...item, category } : item));

  const upload = async () => {
    if (!recordId || files.length === 0 || files.some((item) => !item.category)) return;
    setBusy(true); setMessage("");
    const outcomes: string[] = []; let added = 0; let failed = 0;
    for (const item of files) {
      const form = new FormData(); form.set("record_id", recordId); form.set("file", item.file);
      try {
        if (item.category === "prescription") {
          await jsonRequest("/api/medical/prescriptions/upload", { method: "POST", body: form });
        } else if (item.category === "laboratory") {
          await jsonRequest("/api/medical/documents/upload-to-record", { method: "POST", body: form });
        } else {
          form.set("category", item.category);
          await jsonRequest("/api/medical/documents/archive-upload", { method: "POST", body: form });
        }
        added += 1;
        outcomes.push(`${item.file.name}: saved for processing`);
      } catch (error) { failed += 1; outcomes.push(`${item.file.name}: ${error instanceof Error ? error.message : "upload failed"}`); }
    }
    setLastUpload({ added, failed });
    setFiles([]); setBusy(false); setMessage(`Upload finished: ${added} saved for processing, ${failed} not saved. ${outcomes.join(" · ")}`);
    window.dispatchEvent(new Event("documind:medical-documents-changed"));
    window.dispatchEvent(new Event("documind:medical-observations-changed"));
    onUploaded();
  };

  const processingComplete = documents.filter((doc) => doc.processing_status === "ready").length;
  const classificationNeeded = documents.filter((doc) => doc.processing_status === "ready" && doc.classification === "needs_review").length;
  const informationReviewNeeded = documents.filter((doc) => doc.processing_status === "ready" && doc.classification !== "needs_review" && (
    doc.report_confirmation_state === "unconfirmed" || doc.observations_awaiting_review > 0 ||
    doc.prescription_confirmation_state === "unconfirmed" || doc.medication_candidates_awaiting_review > 0
  )).length;
  const processingFailed = documents.filter((doc) => doc.processing_status === "failed").length;
  const libraryCounts = {
    all: documents.length,
    ready: documents.filter((doc) => libraryStatus(doc) === "ready").length,
    processing: documents.filter((doc) => libraryStatus(doc) === "processing").length,
    review: documents.filter((doc) => doc.needs_review || doc.classification_needed).length,
    failed: documents.filter((doc) => libraryStatus(doc) === "failed").length,
  };
  const visibleDocuments = documents.filter((doc) => (libraryFilter === "all" || libraryStatus(doc) === libraryFilter)
    && doc.original_filename.toLocaleLowerCase().includes(filenameSearch.trim().toLocaleLowerCase()));
  const nextReview = documents.find((doc) => doc.processing_status === "ready" && (
    doc.classification === "needs_review" || doc.report_confirmation_state === "unconfirmed" || doc.observations_awaiting_review > 0 ||
    doc.prescription_confirmation_state === "unconfirmed" || doc.medication_candidates_awaiting_review > 0
  ));
  const continueReview = () => {
    if (nextReview?.prescription_id) onOpenPrescription(nextReview.prescription_id, nextReview.record_id);
    else if (nextReview?.report_id) onOpenReport(nextReview.report_id);
  };

  if (!enabled) return <div className="preview-placeholder"><FileText size={18} /><div><strong>Medical documents are unavailable</strong><p>Use only the isolated synthetic development workspace.</p></div></div>;
  const populatedRecords = records.filter((item) => (item.document_count ?? 0) > 0);
  const emptyRecords = records.filter((item) => (item.document_count ?? 0) === 0);
  return <div className="medical-document-intake">
    <div className="medical-document-intake-heading"><div><span>ONE OWNER-SCOPED DOCUMENT LIBRARY</span><h3>{t.documents}</h3><p>Upload several PDF, DOCX, or UTF-8 TXT sources together. Choose or confirm each document type before processing.</p></div>
      <button type="button" onClick={() => void refresh()} disabled={busy}>Refresh</button></div>
    <section className="medical-record-picker" aria-labelledby="medical-record-picker-heading">
    <div className="medical-record-picker-heading"><div><h4 id="medical-record-picker-heading">Choose a document collection</h4><p>Each collection stays separate. With several populated collections, select one below; the app will never combine them.</p></div>
        <button type="button" onClick={() => void createRecord()} disabled={busy || files.length > 0}><FolderPlus size={15} /> {records.length ? "Create new collection" : t.createRecord}</button></div>
      {populatedRecords.length > 1 && !recordId && <p id="medical-upload-record-status" className="medical-upload-queue-status" role="status" aria-live="polite">Choose which collection to use. Documents are never combined automatically.</p>}
      {!records.length && <p className="medical-document-empty" id="medical-upload-record-status" role="status">Create a document collection before uploading. No sample documents are added.</p>}
      {!!populatedRecords.length && <div className="medical-record-options" role="group" aria-label="Choose a document collection">
        {populatedRecords.map((record, index) => <button key={record.record_id} type="button" aria-pressed={recordId === record.record_id}
          aria-label={`Select ${medicalRecordLabel(index, record.created_at, record.document_count ?? 0)}`} disabled={busy || files.length > 0}
          className={recordId === record.record_id ? "medical-record-option is-selected" : "medical-record-option"}
          onClick={() => { setRecordId(record.record_id); rememberMedicalRecord(record.record_id); }}>
          <strong>Collection {index + 1} · {record.record_id.slice(-6)} · {medicalRecordLabel(index, record.created_at, record.document_count ?? 0)}</strong>
          <span>{record.document_count ?? 0} documents · {record.report_count} reports · {record.prescription_count ?? 0} prescriptions</span>
        </button>)}
      </div>}
      {emptyRecords.length > 0 && <details className="medical-empty-collections"><summary>Other empty collections ({emptyRecords.length})</summary><div className="medical-record-options" role="group" aria-label="Choose an empty document collection">
        {emptyRecords.map((record, index) => <button key={record.record_id} type="button" aria-pressed={recordId === record.record_id}
          aria-label={`Select ${medicalRecordLabel(index, record.created_at, 0)}`} disabled={busy || files.length > 0}
          className={recordId === record.record_id ? "medical-record-option is-selected" : "medical-record-option"}
          onClick={() => { setRecordId(record.record_id); rememberMedicalRecord(record.record_id); }}>
          <strong>{medicalRecordLabel(index, record.created_at, 0)}</strong><span>Documents stay separate from other collections.</span>
        </button>)}
      </div></details>}
      {recordId && <p className="medical-record-selection-status" role="status">Selected collection {recordId.slice(-6)} · {records.find((item) => item.record_id === recordId)?.document_count ?? 0} documents. New uploads and questions use this collection only.</p>}
      {!recordId && records.length > 0 && <p className="medical-record-selection-status" id="medical-upload-record-status">Select a document collection to enable upload.</p>}
      {files.length > 0 && <p className="medical-record-selection-status" role="status">The destination is locked while files are queued. Remove all queued files before changing records.</p>}
    </section>
    {(documents.length > 0 || lastUpload !== null) && <section className="medical-upload-review-progress" aria-label="Document review progress">
      <h4>Your document progress</h4>
      <div><span><strong>{documents.length}</strong> uploaded</span><span><strong>{processingComplete}</strong> processing complete</span>
        <span><strong>{classificationNeeded}</strong> need document type</span><span><strong>{informationReviewNeeded}</strong> need information review</span>
        <span><strong>{processingFailed}</strong> failed</span></div>
      <p>Processing complete means text extraction finished. It does not mean the information was extracted correctly or confirmed.</p>
      {lastUpload && <p role="status">This upload: {lastUpload.added} saved, {lastUpload.failed} failed.</p>}
      {nextReview ? <button type="button" className="medical-overview-primary" onClick={continueReview}>Continue review · {nextReview.original_filename}</button>
        : documents.some((doc) => doc.processing_status === "queued" || doc.processing_status === "processing")
          ? <button type="button" disabled>Waiting for document processing</button>
          : <button type="button" className="medical-overview-primary" onClick={onViewOverview}>View Health Overview</button>}
    </section>}
    <label className="medical-multi-upload">
      <UploadCloud size={17} /><span>{t.upload}</span>
      <input type="file" multiple accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain" aria-describedby={!recordId ? "medical-upload-record-status" : undefined} disabled={!recordId || busy} onChange={selectFiles} />
      <small>Text-layer documents only. Scanned files and OCR are not supported. Filename suggestions are optional hints and must be confirmed.</small>
    </label>
    {files.length > 0 && <p id="medical-upload-queue-status" className="medical-upload-queue-status" role="status" aria-live="polite">
      {files.some((item) => !item.category)
        ? `${files.length} file${files.length === 1 ? "" : "s"} selected. Choose a document type for each queued file below to enable upload.`
        : `${files.length} file${files.length === 1 ? " is" : "s are"} queued and ready to upload.`}
    </p>}
    {files.length > 0 && <div className="medical-upload-queue" aria-label="Files queued for upload">{files.map((item, index) => <div className="medical-upload-queue-row" key={`${item.file.name}-${item.file.size}-${index}`}>
      <FileText size={16} /><div className="medical-upload-file-name"><strong>{item.file.name}</strong><small>{formatFileSize(item.file.size)}</small></div>
      <label>Document type<select aria-label={`Document type for ${item.file.name}`} value={item.category} disabled={busy} onChange={(event) => updateCategory(index, event.target.value as Category | "")}>
        <option value="">Review type</option><option value="laboratory">Lab report</option><option value="prescription">Prescription</option>
        <option value="visit_note">Visit note / medical summary</option><option value="discharge_summary">Discharge summary</option><option value="other">Historical / other document</option>
      </select></label>
      {!busy && <button type="button" aria-label={`Remove ${item.file.name}`} onClick={() => setFiles((current) => current.filter((_, itemIndex) => itemIndex !== index))}>Remove</button>}
    </div>)}</div>}
    <button type="button" className="medical-unified-upload-button" aria-describedby={files.length ? "medical-upload-queue-status" : !recordId ? "medical-upload-record-status" : undefined} disabled={!recordId || files.length === 0 || files.some((item) => !item.category) || busy} onClick={() => void upload()}>
      {busy ? <><LoaderCircle className="spin" size={15} /> Processing documents…</> : <><UploadCloud size={15} /> {t.upload}</>}
    </button>
    {message && <p role="status" className="medical-feedback">{message}</p>}
    <section className="medical-unified-document-list" aria-labelledby="medical-library-heading"><div className="medical-library-heading"><div><h4 id="medical-library-heading">Document library · {documents.length}</h4><p>Saved, extracted and indexed are separate states. Only indexed documents are available to Ask AI.</p></div>
      <label className="medical-library-search"><Search size={15} /><span className="sr-only">Search filenames</span><input type="search" value={filenameSearch} onChange={(event) => setFilenameSearch(event.target.value)} placeholder="Search filenames" /></label></div>
      <div className="medical-library-counts" aria-label="Document status counts">
        <span>Saved <strong>{documents.filter((doc) => doc.saved).length}</strong></span>
        <span>Extracted <strong>{documents.filter((doc) => doc.extracted).length}</strong></span>
        <span>Classification needed <strong>{documents.filter((doc) => doc.classification_needed).length}</strong></span>
        <span>Indexed <strong>{documents.filter((doc) => doc.indexed).length}</strong></span>
        <span>Ready for questions <strong>{documents.filter((doc) => doc.available_to_ask_ai).length}</strong></span>
        <span>Needs review <strong>{documents.filter((doc) => doc.needs_review).length}</strong></span>
        <span>Processing <strong>{libraryCounts.processing}</strong></span><span>Failed <strong>{libraryCounts.failed}</strong></span>
      </div>
      <nav className="medical-library-filters" aria-label="Filter documents">{([
        ["all", "All documents"], ["ready", "Ready"], ["processing", "Processing"], ["review", "Needs review"], ["failed", "Failed"],
      ] as const).map(([key, label]) => <button type="button" key={key} aria-pressed={libraryFilter === key} onClick={() => setLibraryFilter(key)}>{label} · {libraryCounts[key]}</button>)}</nav>
      {!!visibleDocuments.length && <div className="medical-library-table-head" role="row"><span>Filename · type</span><span>Uploaded</span><span>Extraction</span><span>Indexing</span><span>Review state</span><span>Actions</span></div>}
      {visibleDocuments.length ? visibleDocuments.map((doc) => {
      const extractionState = doc.deletion_state === "pending" ? "Deletion pending"
        : doc.extraction_error_code ? `Failed · ${doc.extraction_error_code}`
        : doc.extracted ? "Extracted" : doc.processing_status === "processing" || doc.processing_status === "queued" ? "Processing" : "Uploaded";
      const indexState = doc.deletion_state === "pending" ? "Source unavailable while deletion cleanup retries"
        : doc.available_to_ask_ai ? "Ready for questions"
        : doc.index_status === "queued" || doc.index_status === "indexing" ? `Preparing for questions · ${doc.index_progress ?? 0}%`
          : doc.index_status === "failed" || doc.index_status === "stale" || doc.index_status === "missing" ? "Index unavailable · retry needed" : "Not indexed";
      const actionLabel = doc.classification === "needs_review" ? "Review original evidence"
        : doc.prescription_id ? "Review prescription" : doc.classification === "laboratory" ? "Review laboratory report" : "View original evidence";
      const simpleStatus = libraryStatus(doc);
      return <article className="medical-library-row" key={doc.document_id}>
        <div className="medical-library-cell medical-library-filename"><FileText size={16} /><div><strong>{doc.original_filename}</strong><small>{doc.file_type.toUpperCase()} · {formatFileSize(doc.file_size)} · collection {doc.record_id.slice(-6)}</small></div></div>
        <span className="medical-library-cell">{new Intl.DateTimeFormat("en-IN", { dateStyle: "medium" }).format(new Date(doc.uploaded_at))}</span>
        <span className="medical-library-cell">{extractionState}</span>
        <span className="medical-library-cell">{indexState}<small>{doc.indexed ? `${doc.embedding_count} embeddings · ${doc.index_chunk_count} chunks` : ""}</small></span>
        <div className="medical-library-facts">
          {doc.deletion_state === "pending" && <span className="medical-library-status is-failed">Deletion pending · {doc.deletion_last_error_code ?? "cleanup retry needed"}</span>}
          {doc.deletion_state !== "pending" && doc.available_to_ask_ai && <span className="medical-library-status is-ready">Available to Ask AI</span>}
          {doc.classification_needed && <span className="medical-library-status is-review">Classification needed</span>}
          {doc.needs_review && <span className="medical-library-status is-review">Information review needed</span>}
          {!doc.saved && <span className="medical-library-status is-failed">Original file missing</span>}
        </div>
        <div className="medical-library-actions">
        <button type="button" disabled={!doc.saved || doc.deletion_state === "pending"} onClick={() => setSourceDocument({ document_id: doc.document_id, original_filename: doc.original_filename, file_type: doc.file_type })}>View original</button>
        {doc.classification_needed && doc.report_id && <button type="button" onClick={() => onOpenReport(doc.report_id!)}>Review classification</button>}
        {!doc.classification_needed && doc.report_id && <button type="button" disabled={doc.processing_status !== "ready"} onClick={() => onOpenReport(doc.report_id!)}>{actionLabel}</button>}
        {doc.prescription_id && <button type="button" disabled={doc.processing_status !== "ready"} onClick={() => onOpenPrescription(doc.prescription_id!, doc.record_id)}>{actionLabel}</button>}
        <button type="button" className="medical-library-delete" aria-label={`${doc.deletion_state === "pending" ? "Retry deletion cleanup" : "Delete"} ${doc.original_filename}`} onClick={() => {
          const confirmed = window.confirm(doc.deletion_state === "pending"
            ? `Retry deletion cleanup for “${doc.original_filename}”?\n\nThe source remains unavailable while cleanup is pending.`
            : `Delete “${doc.original_filename}”?\n\nThis removes the document and extracted data from the collection and Ask AI retrieval. Existing conversation history remains with citations unavailable; future answers use only the remaining sources.`);
          if (!confirmed) return;
          void (async () => {
            setBusy(true); setMessage("");
            try {
              const response = await runtimeFetch(`/api/medical/documents/${encodeURIComponent(doc.document_id)}`, { method: "DELETE" });
              if (response.status === 202 || response.status === 409) {
                const body = await response.json().catch(() => ({})) as { error_code?: string };
                setMessage(`Deletion of ${doc.original_filename} is pending (${body.error_code ?? "cleanup_pending"}). Future answers use the remaining sources; existing history remains with unavailable citations. Retry cleanup from this row.`);
                await refresh();
                window.dispatchEvent(new Event("documind:medical-documents-changed"));
                return;
              }
              if (response.status !== 204) {
                const body = await response.json().catch(() => ({})) as { detail?: string; error?: { message?: string } };
                throw new Error(body.error?.message ?? body.detail ?? `Document deletion failed (${response.status}).`);
              }
              setSourceDocument((current) => current?.document_id === doc.document_id ? null : current);
              setMessage(`Deleted ${doc.original_filename} and its extracted medical data. Existing conversation history remains with citations unavailable; future answers use only the remaining sources.`);
              await refresh();
              window.dispatchEvent(new Event("documind:medical-documents-changed"));
              onUploaded();
            } catch (error) { setMessage(error instanceof Error ? error.message : "The document could not be deleted."); }
            finally { setBusy(false); }
          })();
        }}><Trash2 size={14} /> {doc.deletion_state === "pending" ? "Retry cleanup" : "Delete"}</button>
        </div>
        <span className={`medical-library-filter-status is-${simpleStatus}`}>{simpleStatus === "ready" ? "Ready" : simpleStatus === "review" ? "Needs review" : simpleStatus === "failed" ? "Failed" : simpleStatus === "processing" ? "Processing" : "Uploaded"}</span>
      </article>;
    }) : <p>{documents.length ? "No documents match this search and filter." : "No sources have been uploaded to this account."}</p>}</section>
    <p className="medical-source-language-note">Original source wording is preserved and shown as written. Medical instructions are not machine-translated.</p>
    {sourceDocument && <MedicalDocumentViewer document={sourceDocument} onClose={() => setSourceDocument(null)} />}
  </div>;
}
