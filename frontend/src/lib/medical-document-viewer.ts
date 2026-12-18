import { runtimeFetch } from "@/lib/runtime-api";

const pendingViews = new Map<string, Promise<Blob>>();

async function requestMedicalDocument(documentId: string): Promise<Blob> {
  const response = await runtimeFetch(`/api/medical/documents/${encodeURIComponent(documentId)}/download`);
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string };
    throw new Error(body.detail ?? `The original document could not be opened (${response.status}).`);
  }
  return response.blob();
}

export function fetchMedicalDocument(documentId: string): Promise<Blob> {
  const existing = pendingViews.get(documentId);
  if (existing) return existing;
  const request = requestMedicalDocument(documentId);
  pendingViews.set(documentId, request);
  void request.then(
    () => { if (pendingViews.get(documentId) === request) pendingViews.delete(documentId); },
    () => { if (pendingViews.get(documentId) === request) pendingViews.delete(documentId); },
  );
  return request;
}
