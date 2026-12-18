"use client";

import { useCallback, useEffect, useState } from "react";
import { FileText, Microscope, RefreshCw, Search } from "lucide-react";
import { runtimeFetch } from "@/lib/runtime-api";
import { medicalText, type MedicalLocale } from "@/lib/medical-localization";
import { medicalRecordLabel, rememberMedicalRecord, resolveMedicalRecord } from "@/lib/medical-record-selection";

type RecordItem = { record_id: string; created_at: string; report_count: number; latest_report_date: string | null; document_count?: number; prescription_count?: number };
type Summary = {
  record_id: string; complete: boolean; total_observations: number; confirmed_observations: number; corrected_observations: number;
  observations_awaiting_review: number; eligible_confirmed_observations: number; within_supplied_range: number;
  below_supplied_range: number; above_supplied_range: number; cannot_be_assessed: number;
  qualitative_observations: number; conflicting_report_flags: number; counts_note: string;
};
type Observation = {
  observation_id: string; record_id: string; report_id: string; report_title: string | null; report_date: string | null;
  report_date_state: string; source_document_id: string; original_filename: string; analyte_name: string; current_analyte_name: string;
  result_kind: "numeric" | "qualitative"; original_measurement_text: string; original_numeric_value: string | null;
  original_qualitative_term: string | null; original_unit_text: string | null; current_measurement_text: string;
  current_numeric_value: string | null; current_qualitative_term: string | null; current_unit_text: string | null;
  reference_state: string; reference_lower: string | null; reference_upper: string | null; lower_inclusive: boolean;
  upper_inclusive: boolean; original_reference_range_text: string | null; reference_unit_state: string; reference_unit_text: string | null;
  reported_flag_label: string | null; reported_flag_meaning: string | null; comparison_outcome: string;
  comparison_reason_codes: string[]; evidence_validation_state: string; confirmation_state: string;
  correction_reason: string | null; correction_display_text: string | null; general_explanation?: string | null;
  general_explanation_telugu?: string | null; reference_explanation_status?: string;
  evidence: Array<{
    page_number: number | null; section_heading: string | null; table_heading?: string | null;
    original_extracted_text: string; original_measurement_text: string | null; extraction_method: string; validation_state: string;
  }>; eligible_for_range_summary: boolean;
};
type Trend = { series: Array<{ analyte_name: string; unit: string | null; measurement_context: string; points: Array<{ report_date: string; value: string; change_from_previous: string | null; source_filename: string }> }> };

async function getJson<T>(url: string): Promise<T> {
  const response = await runtimeFetch(url, { cache: "no-store" });
  const payload = await response.json().catch(() => ({})) as { detail?: string } & T;
  if (!response.ok) throw new Error(payload.detail || `Request failed (${response.status}).`);
  return payload;
}

function withUnit(text: string, unit: string | null): string {
  if (!unit || text.trim().toLocaleLowerCase().endsWith(unit.trim().toLocaleLowerCase())) return text;
  return `${text} ${unit}`;
}

function ReferenceRange({ item }: { item: Observation }) {
  if (item.result_kind !== "numeric" || !item.eligible_for_range_summary || item.reference_state !== "present" || item.reference_unit_state !== "present") return null;
  const value = Number(item.current_numeric_value);
  const low = item.reference_lower === null ? null : Number(item.reference_lower);
  const high = item.reference_upper === null ? null : Number(item.reference_upper);
  if (!Number.isFinite(value) || (low !== null && !Number.isFinite(low)) || (high !== null && !Number.isFinite(high))) return null;
  const min = low ?? Math.min(value, high as number) - Math.abs((high as number) * .2 || 1);
  const max = high ?? Math.max(value, low as number) + Math.abs((low as number) * .2 || 1);
  const span = max - min;
  if (!(span > 0)) return null;
  const raw = ((value - min) / span) * 100;
  const position = Math.max(0, Math.min(100, raw));
  const offScale = raw < 0 ? "below displayed scale" : raw > 100 ? "above displayed scale" : "";
  return <figure className="medical-range-figure" aria-label={`Comparison against supplied report range ${item.original_reference_range_text}`}>
    <figcaption>Comparison against supplied report range · {item.reference_unit_text}</figcaption>
    <div className="medical-range-labels"><span>{low === null ? "No lower bound stated" : `${item.lower_inclusive ? "≥" : ">"} ${low}`}</span><span>{high === null ? "No upper bound stated" : `${item.upper_inclusive ? "≤" : "<"} ${high}`}</span></div>
    <div className="medical-range-track" role="img" aria-label={`${item.current_numeric_value} ${item.current_unit_text || ""}; ${item.comparison_outcome.replaceAll("_", " ")}${offScale ? `, ${offScale}` : ""}`}>
      <span className="medical-range-marker" style={{ left: `${position}%` }} />
    </div>
    <div className="medical-range-result">{item.current_numeric_value} {item.current_unit_text} · {item.comparison_outcome.replaceAll("_", " ")}{offScale ? ` · ${offScale}` : ""}</div>
  </figure>;
}

export function MedicalLaboratoryWorkspace({ enabled, locale = "en" }: { enabled: boolean | null; locale?: MedicalLocale }) {
  const t = medicalText(locale);
  const [records, setRecords] = useState<RecordItem[]>([]);
  const [recordId, setRecordId] = useState("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [observations, setObservations] = useState<Observation[]>([]);
  const [trends, setTrends] = useState<Trend | null>(null);
  const [total, setTotal] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [query, setQuery] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [rangeStatus, setRangeStatus] = useState("");
  const [category, setCategory] = useState("laboratory");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refreshRecords = useCallback(async () => {
    if (!enabled) return [];
    const result = await getJson<{ records: RecordItem[] }>("/api/medical/laboratory/records");
    setRecords(result.records);
    setRecordId((current) => resolveMedicalRecord(result.records, current));
    return result.records;
  }, [enabled]);

  const refresh = useCallback(async () => {
    if (!enabled || !recordId) { setSummary(null); setObservations([]); setTotal(0); return; }
    setBusy(true); setError("");
    try {
      const params = new URLSearchParams({ record_id: recordId, limit: "100" });
      if (category) params.set("category", category);
      if (query.trim()) params.set("search", query.trim());
      if (confirmation) params.set("confirmation_state", confirmation);
      if (rangeStatus) params.set("range_status", rangeStatus);
      const [summaryResult, observationResult, trendResult] = await Promise.all([
        getJson<{ summary: Summary }>(`/api/medical/laboratory/records/${encodeURIComponent(recordId)}/summary?category=${category || "all"}`),
        getJson<{ observations: Observation[]; total: number }>(`/api/medical/laboratory/observations?${params.toString()}`),
        getJson<{ trends: Trend }>(`/api/medical/history/records/${encodeURIComponent(recordId)}/trends`),
      ]);
      setSummary(summaryResult.summary);
      setObservations(observationResult.observations);
      setTrends(trendResult.trends);
      setTotal(observationResult.total);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Laboratory results could not be loaded."); }
    finally { setBusy(false); }
  }, [category, confirmation, enabled, query, rangeStatus, recordId]);

  const loadMore = async () => {
    if (!recordId || loadingMore) return;
    setLoadingMore(true);
    try {
      const params = new URLSearchParams({ record_id: recordId, limit: "100", offset: String(observations.length) });
      params.set("category", category || "all");
      if (query.trim()) params.set("search", query.trim());
      if (confirmation) params.set("confirmation_state", confirmation);
      if (rangeStatus) params.set("range_status", rangeStatus);
      const result = await getJson<{ observations: Observation[]; total: number }>(`/api/medical/laboratory/observations?${params.toString()}`);
      setObservations((current) => [...current, ...result.observations]);
      setTotal(result.total);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "More observations could not be loaded."); }
    finally { setLoadingMore(false); }
  };

  useEffect(() => { const timer = window.setTimeout(() => { void refreshRecords().catch((cause: unknown) => setError(cause instanceof Error ? cause.message : "Records could not be loaded.")); }, 0); return () => window.clearTimeout(timer); }, [refreshRecords]);
  useEffect(() => { const timer = window.setTimeout(() => { void refresh(); }, 0); return () => window.clearTimeout(timer); }, [refresh]);
  useEffect(() => {
    const listener = () => {
      void refreshRecords().then((freshRecords) => {
        if (recordId && freshRecords.some((record) => record.record_id === recordId)) return refresh();
        return undefined;
      }).catch((cause: unknown) => setError(cause instanceof Error ? cause.message : "Laboratory results could not be refreshed."));
    };
    window.addEventListener("documind:medical-observations-changed", listener);
    return () => window.removeEventListener("documind:medical-observations-changed", listener);
  }, [recordId, refresh, refreshRecords]);

  if (enabled === null) return <div className="medical-review-state" role="status">Checking the isolated medical workflow…</div>;
  if (!enabled) return <div className="preview-placeholder"><div className="preview-icon"><Microscope size={20} /></div><div><strong>Laboratory workspace is unavailable</strong><p>Enable only in an isolated development runtime with synthetic fixtures.</p></div></div>;

  const openReport = (reportId: string) => {
    window.dispatchEvent(new CustomEvent("documind:open-medical-report", { detail: reportId }));
    window.location.hash = "reports";
  };

  return <div className="medical-lab-workspace">
    <div className="medical-synthetic-notice"><strong>SYNTHETIC DEVELOPMENT ONLY</strong><span>Deterministic organization of report values. Range comparisons use only intervals printed in the selected report; they are not clinical safety assessments.</span></div>
    <div className="medical-lab-controls">
      <label>Medical record<select value={recordId} onChange={(event) => { setRecordId(event.target.value); rememberMedicalRecord(event.target.value); }} aria-label="Select medical record">
        <option value="">Select one record</option>{records.map((record, index) => <option key={record.record_id} value={record.record_id}>{medicalRecordLabel(index, record.created_at)}</option>)}
      </select></label>
      <button type="button" className="medical-refresh-button" onClick={() => { void refreshRecords().then(refresh); }} aria-label="Refresh laboratory results"><RefreshCw size={16} /></button>
    </div>
    {!records.length && <div className="medical-empty-reports"><FileText size={22} /><strong>No medical records</strong><span>Upload a synthetic laboratory report in My Reports. Each report starts in a separate record unless you select an existing record there.</span></div>}
    {records.length > 1 && !recordId && <p className="medical-feedback" role="status">Select a record to view its observations. Records are never combined automatically.</p>}
    {error && <p className="medical-feedback" role="alert">{error}</p>}
    {recordId && summary && <>
      <div className="medical-lab-counts" aria-label="Laboratory summary counts">
        <div><strong>{summary.total_observations}</strong><span>Total</span></div><div><strong>{summary.confirmed_observations}</strong><span>Confirmed</span></div>
        <div><strong>{summary.corrected_observations}</strong><span>Corrected</span></div><div><strong>{summary.observations_awaiting_review}</strong><span>Awaiting review</span></div>
        <div><strong>{summary.within_supplied_range}</strong><span>Within supplied range</span></div><div><strong>{summary.below_supplied_range}</strong><span>Below supplied range</span></div>
        <div><strong>{summary.above_supplied_range}</strong><span>Above supplied range</span></div><div><strong>{summary.cannot_be_assessed}</strong><span>Cannot be assessed</span></div>
        <div><strong>{summary.qualitative_observations}</strong><span>Qualitative</span></div><div><strong>{summary.conflicting_report_flags}</strong><span>Flag conflicts</span></div>
      </div>
      <p className="medical-count-note">{summary.counts_note}</p>
      {!summary.complete && <p className="medical-feedback" role="status">Summary scanning reached its 10,000-observation safety limit. Narrow the report category before interpreting these counts.</p>}
      <div className="medical-lab-filters">
        <label className="medical-lab-search"><Search size={15} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search analyte or report" aria-label="Search observations" /></label>
        <label>Report category<select value={category} onChange={(event) => setCategory(event.target.value)}><option value="laboratory">Laboratory</option><option value="all">All report categories</option><option value="imaging">Imaging</option><option value="pathology">Pathology</option><option value="visit_note">Visit note</option><option value="discharge_summary">Discharge summary</option><option value="other">Other</option></select></label>
        <label>Review<select value={confirmation} onChange={(event) => setConfirmation(event.target.value)}><option value="">All review states</option><option value="unconfirmed">Unconfirmed</option><option value="confirmed">Confirmed</option><option value="corrected">Corrected</option></select></label>
        <label>Comparison<select value={rangeStatus} onChange={(event) => setRangeStatus(event.target.value)}><option value="">All comparison states</option><option value="within_supplied_range">Within supplied range</option><option value="below_supplied_range">Below supplied range</option><option value="above_supplied_range">Above supplied range</option><option value="not_assessable">Cannot be assessed</option><option value="requires_confirmation">Requires review</option><option value="incompatible_measurement">Incompatible units</option></select></label>
      </div>
      {busy && <p className="medical-review-state" role="status">Loading observations…</p>}
      {!busy && observations.length === 0 && <div className="medical-empty-reports"><Microscope size={22} /><strong>No matching laboratory observations</strong><span>Try a different filter or review reports in this record.</span></div>}
      <div className="medical-lab-list">{observations.map((item) => <article className="medical-lab-card" key={item.observation_id}>
        <div className="medical-observation-heading"><strong>{item.current_analyte_name}</strong><span>{item.confirmation_state}</span></div>
        <p className="medical-lab-value"><b>Current result:</b> {withUnit(item.current_measurement_text, item.current_unit_text)}{item.result_kind === "qualitative" ? " · qualitative" : ""}</p>
        {item.confirmation_state === "corrected" && <p className="medical-correction-provenance"><b>User-corrected:</b> original report extraction was “{withUnit(item.original_measurement_text, item.original_unit_text)}”. Reason: {item.correction_reason || "not provided"}</p>}
        <p><b>Report range:</b> {withUnit(item.original_reference_range_text || "Not stated or unresolved", item.reference_unit_text)}</p>
        <p><b>Comparison:</b> {item.comparison_outcome.replaceAll("_", " ")}{item.confirmation_state === "unconfirmed" ? " · unconfirmed; not included in range summaries" : ""}</p>
        <p><b>{t.whatTestMeasures}:</b> {locale === "te"
          ? item.general_explanation_telugu ?? (item.general_explanation ? `${item.general_explanation} · ${t.untranslatedContent}` : t.generalExplanationUnavailable)
          : item.general_explanation ?? t.generalExplanationUnavailable}</p>
        <p><b>{t.historicalComparison}:</b> {(() => {
          const series = trends?.series.find((entry) => entry.analyte_name.trim().toLocaleLowerCase() === item.current_analyte_name.trim().toLocaleLowerCase() && entry.unit === item.current_unit_text);
          const previous = series?.points.find((point) => point.change_from_previous !== null && point.source_filename === item.original_filename);
          return previous ? `${previous.change_from_previous} ${series?.unit ?? ""} from the preceding compatible confirmed measurement on ${previous.report_date}.` : t.noCompatibleDifference;
        })()}</p>
        <p>{t.clinicianQuestionPrompt}</p>
        {item.reported_flag_label && <p><b>Report-provided flag:</b> {item.reported_flag_label} ({item.reported_flag_meaning}); preserved from the source report.</p>}
        <p className="medical-lab-source">{item.report_title || item.original_filename} · {item.report_date || "Report date not stated"} · {item.evidence_validation_state}</p>
        <ReferenceRange item={item} />
        {item.evidence.map((source, index) => <blockquote key={`${item.observation_id}-${index}`}><small>{source.section_heading || source.table_heading || (source.page_number ? `Page ${source.page_number}` : "Source evidence")} · {source.extraction_method} · {source.validation_state}</small><br />{source.original_extracted_text}</blockquote>)}
        <button type="button" className="medical-source-button" onClick={() => openReport(item.report_id)}><FileText size={14} /> Open source report</button>
      </article>)}</div>
      {observations.length < total && <button type="button" className="medical-source-button" onClick={() => void loadMore()} disabled={loadingMore}>{loadingMore ? "Loading…" : `Load more (${observations.length} of ${total})`}</button>}
    </>}
  </div>;
}
