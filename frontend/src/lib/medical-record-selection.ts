export type MedicalRecordOption = { record_id: string; report_count: number; document_count?: number; prescription_count?: number; created_at?: string };

const ACTIVE_RECORD_KEY = "documind-medical-active-record";

export function resolveMedicalRecord(records: MedicalRecordOption[], currentRecordId = ""): string {
  const populated = records.filter((record) => (record.document_count ?? 0) > 0);
  const current = records.find((record) => record.record_id === currentRecordId);
  if (current && ((current.document_count ?? 0) > 0 || populated.length !== 1)) return current.record_id;
  if (populated.length === 1) return populated[0].record_id;
  // Multiple collections require a visible, current selection. Do not silently
  // restore an old selection when the workspace is reopened or account changes.
  if (populated.length > 1) return "";
  try {
    const remembered = window.sessionStorage.getItem(ACTIVE_RECORD_KEY) ?? "";
    if (remembered && records.some((record) => record.record_id === remembered)) return remembered;
  } catch { /* Storage may be unavailable. */ }
  return records.length === 1 ? records[0].record_id : "";
}

export function rememberMedicalRecord(recordId: string): void {
  try {
    if (recordId) window.sessionStorage.setItem(ACTIVE_RECORD_KEY, recordId);
    else window.sessionStorage.removeItem(ACTIVE_RECORD_KEY);
  } catch { /* Storage may be unavailable. */ }
}

export function medicalRecordLabel(_index: number, createdAt?: string, documentCount = 0): string {
  const collection = documentCount > 0 ? `${documentCount} ${documentCount === 1 ? "document" : "documents"}` : "empty collection";
  if (!createdAt || Number.isNaN(Date.parse(createdAt))) return `Separate workspace · ${collection}`;
  const date = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric" }).format(new Date(createdAt));
  return `Separate workspace · ${collection} · created ${date}`;
}
