"use client";

import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { fetchMedicalDocument } from "@/lib/medical-document-viewer";

export type MedicalDocumentSource = { document_id: string; original_filename: string; file_type: string; page_number?: number | null };

function readTextBlob(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "");
    reader.onerror = () => reject(new Error("The saved text source could not be read."));
    reader.readAsText(blob, "UTF-8");
  });
}

export function MedicalDocumentViewer({ document, onClose }: { document: MedicalDocumentSource; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [textLoaded, setTextLoaded] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const element = dialog.current;
    if (element && !element.open) element.showModal();
    let objectUrl = "";
    let active = true;
    void fetchMedicalDocument(document.document_id).then((blob) => {
      if (!active) return;
      if (document.file_type === "txt") {
        return readTextBlob(blob).then((content) => { if (active) { setText(content); setTextLoaded(true); } });
      }
      objectUrl = URL.createObjectURL(blob);
      setUrl(objectUrl);
    }).catch((cause: unknown) => {
      if (active) setError(cause instanceof Error ? cause.message : "The original document could not be opened.");
    });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      if (element?.open) element.close();
    };
  }, [document.document_id, document.file_type]);

  const downloadable = url ? <a href={url} download={document.original_filename}>Download original file</a> : null;
  return <dialog ref={dialog} className="medical-document-viewer" aria-labelledby="medical-document-viewer-title" onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <div className="medical-document-viewer-header"><div><span>ORIGINAL SOURCE</span><h2 id="medical-document-viewer-title">{document.original_filename}</h2></div>
      <button type="button" aria-label="Close original document" onClick={onClose}><X size={18} /></button></div>
    {error ? <p role="alert" className="medical-feedback">{error}</p>
      : document.file_type === "txt" ? textLoaded
        ? <pre className="medical-document-viewer-text">{text}</pre>
        : <p role="status">Opening the saved text…</p>
        : document.file_type === "pdf" ? url
          ? <iframe className="medical-document-viewer-frame" title={`Original document: ${document.original_filename}`} src={`${url}${document.page_number ? `#page=${document.page_number}` : ""}`} />
          : <p role="status">Opening the saved PDF…</p>
          : <div className="medical-document-viewer-download"><p>This Word file is saved as uploaded. Download it to open it in a document viewer.</p>{downloadable}</div>}
  </dialog>;
}
