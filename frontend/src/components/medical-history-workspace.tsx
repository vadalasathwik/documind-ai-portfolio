"use client";

import { useEffect, useMemo, useState } from "react";
import { Activity, FileText, GitCompareArrows, RefreshCw } from "lucide-react";
import { runtimeFetch } from "@/lib/runtime-api";
import { medicalRecordLabel, rememberMedicalRecord, resolveMedicalRecord } from "@/lib/medical-record-selection";

type RecordItem = { record_id: string; created_at: string; report_count: number; latest_report_date: string | null; document_count?: number; prescription_count?: number };
type Evidence = {
  source_document_id: string; source_filename: string; page_number: number | null;
  section_heading: string | null; table_heading: string | null; extracted_text: string;
  excerpt_truncated: boolean; validation_state: string;
};
type TimelineEvent = {
  report_id: string; report_title: string | null; report_category: string | null; report_date: string | null;
  date_status: "supported" | "missing" | "unsupported"; original_report_date_text: string | null;
  source_document_id: string; source_filename: string; report_confirmation_state: string;
  observation_count: number; confirmed_observation_count: number; date_evidence: Evidence[];
};
type TrendPoint = {
  observation_id: string; report_id: string; report_date: string; report_title: string | null;
  source_document_id: string; source_filename: string; original_value: string; value: string; unit: string;
  confirmation_state: string; evidence: Evidence[]; x_percent: string | null; y_percent: string | null;
  change_from_previous: string | null;
};
type TrendSeries = {
  analyte_name: string; unit: string | null; point_count: number; chartable: boolean;
  measurement_context: "compatible" | "unknown" | "incompatible"; points: TrendPoint[]; excluded_counts: Record<string, number>;
};
type HistoryData = {
  timeline: { record_id: string; complete: boolean; reports: TimelineEvent[]; counts_note: string };
  trends: { record_id: string; complete: boolean; analytes: string[]; series: TrendSeries[]; counts_note: string };
};
type ComparedMeasurement = {
  report_id: string; report_date: string; source_document_id: string; source_filename: string;
  result_kind: string; original_analyte_name: string; analyte_name: string;
  original_measurement_text: string; current_measurement_text: string;
  original_numeric_value: string | null; current_numeric_value: string | null;
  original_qualitative_term: string | null; current_qualitative_term: string | null; unit: string | null;
  confirmation_state: string; correction_reason: string | null; source_reference_interval_text: string | null; evidence: Evidence[];
};
type Comparison = {
  record_id: string;
  earlier_report: { report_id: string; title: string | null; report_date: string; original_report_date_text: string;
    source_document_id: string; source_filename: string; date_evidence: Evidence[] };
  later_report: { report_id: string; title: string | null; report_date: string; original_report_date_text: string;
    source_document_id: string; source_filename: string; date_evidence: Evidence[] };
  entries: Array<{ analyte_name: string; earlier_measurements: ComparedMeasurement[]; later_measurements: ComparedMeasurement[];
    status: string; delta_later_minus_earlier: string | null; unit: string | null; compatibility_reasons: string[] }>;
  counts_note: string;
};

async function getJson<T>(url: string): Promise<T> {
  const response = await runtimeFetch(url, { cache: "no-store" });
  const payload = await response.json().catch(() => ({})) as { detail?: string } & T;
  if (!response.ok) throw new Error(payload.detail || `Request failed (${response.status}).`);
  return payload;
}

function HistoryEvidence({ items }: { items: Evidence[] }) {
  if (!items.length) return <p className="medical-history-no-evidence">No validated date evidence is available.</p>;
  return <details className="medical-history-evidence"><summary>View source evidence</summary>
    {items.map((item, index) => <blockquote key={`${item.source_document_id}-${index}`}>
      <small>{item.source_filename}{item.page_number ? ` · page ${item.page_number}` : ""}{item.section_heading ? ` · ${item.section_heading}` : ""} · {item.validation_state}{item.excerpt_truncated ? " · excerpt" : ""}</small>
      <span>{item.extracted_text}</span>
    </blockquote>)}
  </details>;
}

function TrendChart({ series }: { series: TrendSeries }) {
  const chartPoints = series.points.filter((point) => point.x_percent !== null && point.y_percent !== null);
  const chartable = series.chartable && chartPoints.length === series.points.length;
  const points = chartPoints.map((point) => `${point.x_percent},${point.y_percent}`).join(" ");
  return <figure className="medical-history-chart">
    {chartable ? <svg viewBox="0 0 100 100" role="img" aria-label={`${series.analyte_name} measurements over supported report dates, in ${series.unit}`}>
      <polyline points={points} />
      {chartPoints.map((point) => <circle key={point.observation_id} cx={point.x_percent ?? undefined} cy={point.y_percent ?? undefined} r="2.5">
        <title>{point.report_date}: {point.value} {point.unit}</title>
      </circle>)}
    </svg> : <p className="medical-history-chart-empty">{series.measurement_context === "incompatible"
      ? "These source measurements have incompatible documented context, so no cross-date chart or difference is shown."
      : "Sufficient confirmed, source-supported measurement context is unavailable, so no cross-date chart or difference is shown."} Source values remain listed below for review.</p>}
    <ol className="medical-history-points">{series.points.map((point) => <li key={point.observation_id}>
      <button type="button" onClick={() => openReport(point.report_id)}>{point.report_date} · {point.value} {point.unit}</button>
      {point.change_from_previous !== null && <span>Change from prior displayed result: {point.change_from_previous} {point.unit}</span>}
      <HistoryEvidence items={point.evidence} />
    </li>)}</ol>
    {Object.keys(series.excluded_counts).length > 0 && <p className="medical-history-note">Excluded from this series: {Object.entries(series.excluded_counts).map(([reason, count]) => `${reason.replaceAll("_", " ")} (${count})`).join("; ")}.</p>}
  </figure>;
}

function openReport(reportId: string) {
  window.dispatchEvent(new CustomEvent("documind:open-medical-report", { detail: reportId }));
  window.location.hash = "reports";
}

function MeasurementText({ item }: { item: ComparedMeasurement }) {
  return <div className="medical-history-measurement">
    <p><strong>{item.current_measurement_text}</strong> <span>({item.confirmation_state})</span></p>
    {item.current_measurement_text !== item.original_measurement_text && <p>Original source value: {item.original_measurement_text}</p>}
    <p>Source-reported reference interval: {item.source_reference_interval_text || "Not stated or unresolved"}</p>
    {item.correction_reason && <p>Correction reason: {item.correction_reason}</p>}
    <HistoryEvidence items={item.evidence} />
  </div>;
}

export function MedicalHistoryWorkspace({ enabled }: { enabled: boolean | null }) {
  const [records, setRecords] = useState<RecordItem[]>([]);
  const [recordsLoaded, setRecordsLoaded] = useState(false);
  const [recordId, setRecordId] = useState("");
  const [history, setHistory] = useState<HistoryData | null>(null);
  const [comparison, setComparison] = useState<{ key: string; value: Comparison } | null>(null);
  const [earlierReportId, setEarlierReportId] = useState("");
  const [laterReportId, setLaterReportId] = useState("");
  const [selectedAnalyte, setSelectedAnalyte] = useState("");
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    if (!enabled) return () => { active = false; };
    void getJson<{ records: RecordItem[] }>("/api/medical/laboratory/records")
      .then((result) => {
        if (!active) return;
        setRecords(result.records);
        setRecordsLoaded(true);
        setRecordId((current) => resolveMedicalRecord(result.records, current));
      })
      .catch((cause: unknown) => { if (active) { setRecordsLoaded(true); setError(cause instanceof Error ? cause.message : "Medical records could not be loaded."); } });
    return () => { active = false; };
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return;
    const listener = () => {
      void getJson<{ records: RecordItem[] }>("/api/medical/laboratory/records")
        .then((result) => {
          setRecords(result.records);
          if (recordId && !result.records.some((item) => item.record_id === recordId)) {
            setRecordId("");
            setHistory(null);
            setComparison(null);
            setEarlierReportId("");
            setLaterReportId("");
            setError("");
            return;
          }
          setRefreshVersion((current) => current + 1);
        })
        .catch((cause: unknown) => setError(cause instanceof Error ? cause.message : "Medical history could not be refreshed."));
    };
    window.addEventListener("documind:medical-observations-changed", listener);
    return () => window.removeEventListener("documind:medical-observations-changed", listener);
  }, [enabled, recordId]);

  useEffect(() => {
    let active = true;
    if (!enabled || !recordId) return () => { active = false; };
    void Promise.all([
      getJson<{ timeline: HistoryData["timeline"] }>(`/api/medical/history/records/${encodeURIComponent(recordId)}/timeline`),
      getJson<{ trends: HistoryData["trends"] }>(`/api/medical/history/records/${encodeURIComponent(recordId)}/trends`),
    ]).then(([timeline, trends]) => {
      if (!active) return;
      setHistory({ timeline: timeline.timeline, trends: trends.trends });
      setSelectedAnalyte((current) => current && trends.trends.analytes.includes(current) ? current : trends.trends.analytes[0] ?? "");
      const dated = timeline.timeline.reports.filter((item) => item.date_status === "supported" && item.report_category === "laboratory");
      setEarlierReportId((current) => current && dated.some((item) => item.report_id === current) ? current : dated.at(-2)?.report_id ?? "");
      setLaterReportId((current) => current && dated.some((item) => item.report_id === current) ? current : dated.at(-1)?.report_id ?? "");
    }).catch((cause: unknown) => { if (active) setError(cause instanceof Error ? cause.message : "Medical history could not be loaded."); });
    return () => { active = false; };
  }, [enabled, recordId, refreshVersion]);

  useEffect(() => {
    let active = true;
    if (!enabled || !recordId || !earlierReportId || !laterReportId || earlierReportId === laterReportId) return () => { active = false; };
    const key = `${recordId}:${earlierReportId}:${laterReportId}`;
    const params = new URLSearchParams({ report_id_a: earlierReportId, report_id_b: laterReportId });
    void getJson<{ comparison: Comparison }>(`/api/medical/history/records/${encodeURIComponent(recordId)}/compare?${params}`)
      .then((result) => { if (active) setComparison({ key, value: result.comparison }); })
      .catch((cause: unknown) => { if (active) setError(cause instanceof Error ? cause.message : "Reports could not be compared."); });
    return () => { active = false; };
  }, [enabled, earlierReportId, laterReportId, recordId, refreshVersion]);

  const supportedLabReports = useMemo(() => history?.timeline.reports.filter(
    (item) => item.date_status === "supported" && item.report_category === "laboratory",
  ) ?? [], [history]);
  const hasDistinctDatePair = supportedLabReports.some((left, index) =>
    supportedLabReports.slice(index + 1).some((right) => left.report_date !== right.report_date),
  );
  const selectedEarlierReport = supportedLabReports.find((item) => item.report_id === earlierReportId);
  const selectedLaterReport = supportedLabReports.find((item) => item.report_id === laterReportId);
  const earlierOptions = selectedLaterReport
    ? supportedLabReports.filter((item) => item.report_date !== null && item.report_date < selectedLaterReport.report_date!)
    : supportedLabReports;
  const laterOptions = selectedEarlierReport
    ? supportedLabReports.filter((item) => item.report_date !== null && item.report_date > selectedEarlierReport.report_date!)
    : supportedLabReports;
  const comparisonKey = `${recordId}:${earlierReportId}:${laterReportId}`;
  const currentComparison = comparison?.key === comparisonKey ? comparison.value : null;
  const loading = Boolean(recordId) && history === null && !error;
  const analyteSeries = useMemo(() => history?.trends.series.filter(
    (item) => !selectedAnalyte || item.analyte_name === selectedAnalyte,
  ) ?? [], [history, selectedAnalyte]);

  if (enabled === null) return <div className="medical-review-state" role="status">Checking the isolated medical workflow…</div>;
  if (!enabled) return <div className="preview-placeholder"><div className="preview-icon"><Activity size={20} /></div><div><strong>Medical history is unavailable</strong><p>Enable only in an isolated development runtime with synthetic records.</p></div></div>;

  const counts = history?.timeline.reports.reduce((value, report) => ({
    supported: value.supported + Number(report.date_status === "supported"),
    undated: value.undated + Number(report.date_status !== "supported"),
  }), { supported: 0, undated: 0 });

  return <div className="medical-history-workspace">
    <label className="medical-history-record">Medical record<select aria-label="Select medical record" value={recordId} onChange={(event) => {
      setRecordId(event.target.value); rememberMedicalRecord(event.target.value); setHistory(null); setComparison(null); setEarlierReportId(""); setLaterReportId(""); setError("");
    }}>
      <option value="">Select one record</option>
      {records.map((item, index) => <option key={item.record_id} value={item.record_id}>{medicalRecordLabel(index, item.created_at)}</option>)}
    </select></label>
    {error && <p className="medical-history-error" role="alert">{error}</p>}
    {recordsLoaded && !records.length && !error && <p className="medical-history-empty">No reports are available in this synthetic workspace.</p>}
    {records.length > 1 && !recordId && <p className="medical-history-note">Select one record. Results from different records are never combined.</p>}
    {loading && <p className="medical-review-state" role="status"><RefreshCw size={14} className="spin" /> Loading this record’s history…</p>}

    <section className="medical-history-panel" id="timeline">
      <header className="medical-history-panel-heading"><div><span>DATE-ORDERED SOURCE RECORDS</span><h4>Health timeline</h4></div><Activity size={18} /></header>
      {!recordId ? <p className="medical-history-empty">Select a medical record to view its report timeline.</p> : !history?.timeline.reports.length && !loading
        ? <p className="medical-history-empty">No reports in this record.</p>
        : <>
          {history && <p className="medical-history-note">{counts?.supported} reports have validated source dates; {counts?.undated} have missing or unsupported dates. Upload time is not used as a report date. {history.timeline.complete ? "All reports are shown." : "This view reached its report limit and is incomplete."}</p>}
          <ol className="medical-history-timeline">{history?.timeline.reports.map((item) => <li key={item.report_id}>
            <span className="medical-history-timeline-marker" aria-hidden="true" />
            <article><p className="medical-history-date">{item.date_status === "supported" ? item.report_date : item.date_status === "missing" ? "Report date not stated" : "Report date needs source review"}</p>
              <h5>{item.report_title || item.report_category || "Medical report"}</h5>
              <p>{item.source_filename} · {item.report_category || "Category unresolved"} · {item.confirmed_observation_count}/{item.observation_count} observations confirmed</p>
              <button type="button" className="medical-history-source" onClick={() => openReport(item.report_id)}><FileText size={14} /> Open source report</button>
              {item.date_evidence.length > 0 && <HistoryEvidence items={item.date_evidence} />}
            </article>
          </li>)}</ol>
        </>}
    </section>

    <section className="medical-history-panel" aria-labelledby="medical-trends-heading">
      <header className="medical-history-panel-heading"><div><span>CONFIRMED SOURCE OBSERVATIONS</span><h4 id="medical-trends-heading">Historical measurements</h4></div><Activity size={18} /></header>
      {!recordId ? <p className="medical-history-empty">Select a medical record before viewing trends.</p> : !history?.trends.analytes.length
        ? <p className="medical-history-empty">No laboratory measurements are available in this record.</p>
        : <>
          <label className="medical-history-analyte">Measurement<select aria-label="Select measurement" value={selectedAnalyte} onChange={(event) => setSelectedAnalyte(event.target.value)}>
            {history.trends.analytes.map((item) => <option key={item} value={item}>{item}</option>)}
          </select></label>
          {!history.trends.complete && <p className="medical-history-note">The observation safety limit was reached; trend data may be incomplete.</p>}
          <p className="medical-history-note">{history.trends.counts_note}</p>
          <div className="medical-history-series">{analyteSeries.map((series) => <article key={`${series.analyte_name}-${series.unit ?? "unknown"}`}>
            <h5>{series.analyte_name}{series.unit ? ` · ${series.unit}` : " · unit unresolved"}</h5><TrendChart series={series} />
          </article>)}</div>
        </>}
    </section>

    <section className="medical-history-panel" id="compare-reports">
      <header className="medical-history-panel-heading"><div><span>SIDE-BY-SIDE · SAME RECORD</span><h4>Compare reports</h4></div><GitCompareArrows size={18} /></header>
      {!recordId ? <p className="medical-history-empty">Select one medical record before comparing reports.</p> : <>
        <p className="medical-history-note">Only reports with validated, source-stated dates are available. A descriptive difference appears only when owner-confirmed observations have validated source evidence, exact compatible identity and units, and compatible source-documented specimen, method, fasting state, collection time, and conditions. Each report&apos;s own supplied reference interval is shown independently. No percentage change, unit conversion, or clinical interpretation is performed.</p>
        <div className="medical-history-compare-controls">
          <label>Earlier report<select aria-label="Earlier report" value={earlierReportId} onChange={(event) => {
            const next = event.target.value;
            setEarlierReportId(next);
            const nextDate = supportedLabReports.find((item) => item.report_id === next)?.report_date;
            if (selectedLaterReport && nextDate && selectedLaterReport.report_date && selectedLaterReport.report_date <= nextDate) {
              setLaterReportId(supportedLabReports.find((item) => item.report_date && item.report_date > nextDate)?.report_id ?? "");
            }
          }}>
            <option value="">Select earlier report</option>{earlierOptions.map((item) => <option key={item.report_id} value={item.report_id}>{item.report_date} · {item.report_title || item.source_filename}</option>)}
          </select></label>
          <label>Later report<select aria-label="Later report" value={laterReportId} onChange={(event) => setLaterReportId(event.target.value)}>
            <option value="">Select later report</option>{laterOptions.map((item) => <option key={item.report_id} value={item.report_id}>{item.report_date} · {item.report_title || item.source_filename}</option>)}
          </select></label>
        </div>
        {!hasDistinctDatePair && <p className="medical-history-empty">Two categorized laboratory reports with different supported dates are needed for comparison.</p>}
        {currentComparison && <>
          <div className="medical-history-report-headings"><div><span>EARLIER · {currentComparison.earlier_report.report_date}</span><strong>{currentComparison.earlier_report.title || currentComparison.earlier_report.source_filename}</strong><HistoryEvidence items={currentComparison.earlier_report.date_evidence} /></div>
            <div><span>LATER · {currentComparison.later_report.report_date}</span><strong>{currentComparison.later_report.title || currentComparison.later_report.source_filename}</strong><HistoryEvidence items={currentComparison.later_report.date_evidence} /></div></div>
          {currentComparison.entries.length ? <div className="medical-history-comparison-list">{currentComparison.entries.map((entry) => <article key={entry.analyte_name}>
            <h5>{entry.analyte_name}</h5><div className="medical-history-comparison-columns">
              <div>{entry.earlier_measurements.map((item) => <MeasurementText key={item.report_id} item={item} />)}</div>
              <div>{entry.later_measurements.map((item) => <MeasurementText key={item.report_id} item={item} />)}</div>
            </div><p className="medical-history-comparison-status">{entry.status.replaceAll("_", " ")}{entry.delta_later_minus_earlier !== null ? ` · descriptive difference: ${entry.delta_later_minus_earlier} ${entry.unit}` : ""}</p>
            {(entry.compatibility_reasons ?? []).length > 0 && <p className="medical-history-note">Comparison withheld: {(entry.compatibility_reasons ?? []).map((reason) => reason.replaceAll("_", " ")).join("; ")}.</p>}
          </article>)}</div> : <p className="medical-history-empty">The selected reports contain no persisted measurement observations to compare.</p>}
          <p className="medical-history-note">{currentComparison.counts_note}</p>
        </>}
      </>}
    </section>
    <p className="medical-history-disclaimer">These views organize confirmed synthetic report information. They do not assess health, significance, diagnosis, treatment, or urgency.</p>
  </div>;
}
