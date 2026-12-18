"use client";

import { ChangeEvent, useCallback, useEffect, useState } from "react";
import { FileText, LoaderCircle, RefreshCw, Sparkles, Trash2, UploadCloud } from "lucide-react";
import { Doc, DocumentJob, documentsApi, Summary } from "@/lib/documents-api";
import { WorkspaceShell } from "@/components/workspace-shell";

const modes = ["overview", "concise", "detailed", "key_points", "structured"];
const size = (bytes: number) => bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(0)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

export default function DocumentsPage() {
  const [docs, setDocs] = useState<Doc[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [sections, setSections] = useState<{ id: string; source_label: string; text: string }[]>([]);
  const [summaries, setSummaries] = useState<Summary[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [filter, setFilter] = useState("");
  const [dark, setDark] = useState(false);
  const [jobs, setJobs] = useState<DocumentJob[]>([]);
  const [activeIndex, setActiveIndex] = useState<{ status: string; progress: number } | null>(null);
  const refresh = useCallback(async () => { try { const data = await documentsApi.list(); setDocs(data.documents); } catch (error) { setMessage(error instanceof Error ? error.message : "Could not connect to DocuMind."); } }, []);
  useEffect(() => { const initial = window.setTimeout(() => void refresh(), 0); const timer = window.setInterval(refresh, 2500); return () => { window.clearTimeout(initial); window.clearInterval(timer); }; }, [refresh]);
  useEffect(() => { const initial = window.setTimeout(() => { let value = false; try { value = window.localStorage?.getItem("documind-theme") === "dark"; } catch { /* Storage can be unavailable in restricted browser contexts. */ } setDark(value); document.documentElement.dataset.theme = value ? "dark" : "light"; }, 0); return () => window.clearTimeout(initial); }, []);
  useEffect(() => { const timer = window.setTimeout(() => { const id = new URLSearchParams(window.location.search).get("document"); if (id) setSelected(id); }, 0); return () => window.clearTimeout(timer); }, []);
  useEffect(() => {
    if (!selected) return;
    let cancelled = false;
    const refreshDetails = () => { void documentsApi.detail(selected).then((detail) => { if (!cancelled) { setJobs(detail.jobs); setActiveIndex({ status: detail.document.index_status, progress: detail.document.index_progress }); } }).catch((error) => { if (!cancelled) setMessage(error.message); }); };
    void Promise.all([documentsApi.sections(selected), documentsApi.summaries(selected), documentsApi.detail(selected)]).then(([s, a, detail]) => { if (cancelled) return; setSections(s.sections); setSummaries(a.summaries); setJobs(detail.jobs); setActiveIndex({ status: detail.document.index_status, progress: detail.document.index_progress }); }).catch((error) => { if (!cancelled) setMessage(error.message); });
    const timer = window.setInterval(refreshDetails, 1000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [selected]);

  const upload = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []); event.target.value = ""; if (!files.length) return;
    setBusy(true); setMessage("");
    try { const result = await documentsApi.upload(files); const issues = result.issues.map((item) => `${item.filename}: ${item.message}`); const added = result.documents.length ? `${result.documents.length} document${result.documents.length === 1 ? "" : "s"} added. Processing and chat preparation will start automatically.` : ""; setMessage([added, ...issues].filter(Boolean).join(" ") || "No files were added."); if (result.documents[0]) setSelected(result.documents[0].id); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Upload failed."); } finally { setBusy(false); }
  };

  const runSummary = async (mode: string) => {
    if (!selected) return; setBusy(true); setMessage(`Generating ${mode.replace("_", " ")} with the local model…`);
    try { const { job_id } = await documentsApi.summarize(selected, mode); let finished = false; for (let i = 0; i < 240; i++) { await new Promise((resolve) => window.setTimeout(resolve, 1000)); const job = await documentsApi.job(job_id); setJobs((current) => [...current.filter((item) => item.id !== job.id), job]); if (job.status === "ready") { setMessage("Summary ready."); const result = await documentsApi.summaries(selected); setSummaries(result.summaries); finished = true; break; } if (["failed", "cancelled"].includes(job.status)) { setMessage(job.status === "cancelled" ? "Summary cancelled." : "Summary generation failed. Check the local model and retry."); finished = true; break; } } if (!finished) setMessage("Summary is taking longer than expected. It can be cancelled or checked again in a moment."); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Summary generation failed."); } finally { setBusy(false); await refresh(); }
  };

  const deleteActive = async () => {
    if (!active || busy || !window.confirm(`Delete ${active.original_filename} and its local data?`)) return;
    setBusy(true);
    try { await documentsApi.remove(active.id); setSelected(null); setMessage("Document and its search index were deleted."); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "The document could not be deleted. Try again."); }
    finally { setBusy(false); }
  };

  const active = docs.find((doc) => doc.id === selected);
  const processJob = [...jobs].reverse().find((job) => job.kind === "process" && ["queued", "processing"].includes(job.status));
  const summaryJob = [...jobs].reverse().find((job) => job.kind === "summary" && ["queued", "processing"].includes(job.status));
  const visible = docs.filter((doc) => doc.original_filename.toLowerCase().includes(filter.toLowerCase()));
  const prepareActive = async (force = false) => {
    if (!active) return;
    setMessage("Preparing document for chat…");
    try { const result = await documentsApi.index(active.id, force); setMessage(result.status === "ready" ? "Document is ready for chat." : "Document preparation queued."); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Document preparation could not start."); }
  };
  const retryDocument = async (doc: Doc) => {
    setBusy(true);
    setMessage("Retrying document processing…");
    try { await documentsApi.retry(doc.id); setMessage("Document processing retry queued."); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Document processing could not be retried."); }
    finally { setBusy(false); }
  };
  const documentStatus = (doc: Doc) => {
    if (doc.processing_status === "queued" || doc.processing_status === "processing") return "Processing";
    if (doc.processing_status === "preparing" || doc.index_status === "queued" || doc.index_status === "indexing") return "Preparing for chat";
    if (doc.processing_status === "failed" || doc.processing_status === "cancelled" || doc.index_status === "failed" || doc.index_status === "cancelled") return "Failed";
    if (doc.index_status === "stale") return "Failed";
    if (doc.processing_status === "ready" && doc.index_status === "ready") return "Ready";
    return "Not prepared";
  };
  return <WorkspaceShell active="documents" title="Document Library" dark={dark} onToggleTheme={() => { const next = !dark; setDark(next); document.documentElement.dataset.theme = next ? "dark" : "light"; try { window.localStorage?.setItem("documind-theme", next ? "dark" : "light"); } catch { /* Storage can be unavailable in restricted browser contexts. */ } }} actions={<label className="documents-upload"><UploadCloud size={16} /> Add files<input type="file" accept=".pdf,.docx,.txt" multiple onChange={upload} /></label>}>
    <div className="documents-page">
    <div className="documents-grid"><section className="documents-list-panel"><div className="documents-list-head"><h2>Your library <span>{docs.length}</span></h2><input aria-label="Search documents" placeholder="Find a document" value={filter} onChange={(e) => setFilter(e.target.value)} /></div>
      {busy && <p className="documents-status"><LoaderCircle className="spin" size={15} /> Working with your local model…</p>}
      {message && <p role="status" className="documents-message">{message}</p>}
      {visible.length ? <ul className="documents-list">{visible.map((doc) => { const status = documentStatus(doc); return <li key={doc.id}><button className={`documents-item ${selected === doc.id ? "selected" : ""}`} onClick={() => setSelected(doc.id)}><span className="document-file-icon"><FileText size={18} /></span><span className="document-item-main"><strong>{doc.original_filename}</strong><small>{doc.file_type.toUpperCase()} · {size(doc.file_size)} · {doc.chunk_count ? `${doc.chunk_count} sections` : status}</small></span><span className={`document-status ${status.toLowerCase().replaceAll(" ", "-")}`}>{status}</span></button></li>; })}</ul> : <div className="documents-empty"><UploadCloud size={28} aria-hidden="true" /><strong>No documents yet</strong><span>Upload a PDF, DOCX, or TXT. DocuMind extracts and prepares it for chat automatically.</span><small>Upload → Process → Prepare for chat → Ask</small><label className="documents-empty-cta">Upload your first document<input type="file" accept=".pdf,.docx,.txt" multiple onChange={upload} /></label></div>}
    </section>
    <section className="document-detail">{active ? <><div className="document-detail-heading"><div><span className="documents-kicker">DOCUMENT DETAILS</span><h2>{active.original_filename}</h2><p>{active.file_type.toUpperCase()} · {size(active.file_size)} · {new Date(active.uploaded_at).toLocaleDateString()}</p></div><button className="document-icon-button" aria-label="Delete document" onClick={() => void deleteActive()} disabled={busy}><Trash2 size={16} /></button></div>
      <div className="document-detail-actions"><a className="document-action" href={documentsApi.downloadUrl(active.id)}><FileText size={15} /> Download original</a>{["failed", "cancelled"].includes(active.processing_status) && active.extraction_status !== "ready" && <button className="document-action" onClick={() => void retryDocument(active)}><RefreshCw size={15} /> Retry processing</button>}{active.extraction_status === "ready" && active.index_status === "not_indexed" && <button className="document-action" onClick={() => void prepareActive()}>Prepare for chat</button>}{active.extraction_status === "ready" && ["failed", "cancelled"].includes(active.index_status) && <button className="document-action" onClick={() => void prepareActive()}><RefreshCw size={15} /> Retry preparation</button>}{active.index_status === "stale" && <button className="document-action" onClick={() => void prepareActive(true)}><RefreshCw size={15} /> Reindex</button>}</div>
      {processJob && <div className="document-job-progress"><span>{active.extraction_status === "ready" ? "Preparing for chat" : processJob.status === "queued" ? "Processing · waiting in the local queue" : "Processing · extracting text and sections"}</span>{active.extraction_status !== "ready" && <button className="document-action" onClick={() => void documentsApi.cancel(active.id).then(() => setMessage("Processing cancellation requested.")).catch((error) => setMessage(error.message))}>Cancel processing</button>}</div>}
      {activeIndex?.status === "indexing" && <div className="document-job-progress"><span>Preparing for chat · {activeIndex.progress}%</span><progress max={100} value={activeIndex.progress} aria-label="Chat preparation progress" /></div>}
      {active.extraction_warnings.map((warning) => <p className="documents-warning" key={warning}>{warning}</p>)}
      {summaryJob && <div className="document-job-progress"><span>Generating {summaryJob.mode?.replace("_", " ") ?? "summary"} · {summaryJob.progress}%</span><progress max={100} value={summaryJob.progress} aria-label="Summary progress" /><button className="document-action" onClick={() => void documentsApi.cancelJob(summaryJob.id).then(() => setMessage("Summary cancellation requested.")).catch((error) => setMessage(error.message))}>Cancel summary</button></div>}
      {active.processing_status === "ready" && <><div className="document-summary-controls"><strong><Sparkles size={15} /> Local summaries</strong><div>{modes.map((mode) => <button key={mode} disabled={busy} onClick={() => void runSummary(mode)}>{mode.replace("_", " ")}</button>)}</div></div>
        {summaries.map((summary) => <article className="document-summary" key={summary.id}><div><b>{summary.mode.replace("_", " ")}</b><small>{new Date(summary.created_at).toLocaleString()}</small></div><pre>{summary.content}</pre>{summary.source_references.length > 0 && <small>Based on {summary.source_references.slice(0, 5).join(" · ")}</small>}</article>)}
        <h3>Extracted text <span>{active.extracted_char_count.toLocaleString()} characters</span></h3><div className="document-sections">{sections.map((section) => <article key={section.id}><small>{section.source_label}</small><p>{section.text}</p></article>)}{!sections.length && <p>Preparing extracted sections…</p>}</div></>}
      {active.processing_status === "processing" || active.processing_status === "queued" ? <div className="document-processing"><LoaderCircle className="spin" size={20} />{active.processing_status === "queued" ? "Waiting in the local processing queue" : "Extracting document text"}</div> : null}
    </> : <div className="document-placeholder"><FileText size={34} /><h2>Select a document</h2><p>Processed files, extracted text, and local summaries appear here.</p></div>}</section></div>
    </div>
  </WorkspaceShell>;
}
