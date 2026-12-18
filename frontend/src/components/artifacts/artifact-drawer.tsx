"use client";

import { useEffect, useRef } from "react";
import { Check, Copy, Download, X } from "lucide-react";
import type { Artifact } from "@/lib/artifacts/parser";
import { ArtifactPreview } from "./artifact-preview";

type Props = { artifact: Artifact | null; copied: boolean; onCopy: () => void; onClose: () => void };

export function ArtifactDrawer({ artifact, copied, onCopy, onClose }: Props) {
  const closeButton = useRef<HTMLButtonElement>(null);
  const closeRef = useRef(onClose);
  const artifactId = artifact?.id;
  useEffect(() => { closeRef.current = onClose; }, [onClose]);
  useEffect(() => {
    if (!artifactId) return;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButton.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") { closeRef.current(); return; }
      if (event.key !== "Tab") return;
      const controls = [...document.querySelectorAll<HTMLElement>(".artifact-drawer button:not(:disabled), .artifact-drawer [href], .artifact-drawer [tabindex]:not([tabindex='-1'])")];
      if (!controls.length) return;
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => { window.removeEventListener("keydown", onKey); previousFocus?.focus(); };
  }, [artifactId]);

  if (!artifact) return null;
  const download = () => {
    const blob = new Blob([artifact.content], { type: "text/plain;charset=utf-8" });
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = href;
    anchor.download = `${artifact.title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}.${artifact.extension}`;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(href), 0);
  };
  return (
    <>
      <button className="artifact-backdrop" aria-label="Close artifact preview" onClick={onClose} />
      <aside className="artifact-drawer" role="dialog" aria-modal="true" aria-labelledby="artifact-title" data-testid="artifact-drawer">
        <header className="artifact-header">
          <div><span className="artifact-eyebrow">ARTIFACT PREVIEW</span><h2 id="artifact-title">{artifact.title}</h2><span className="artifact-language">{artifact.language}</span></div>
          <div className="artifact-actions">
            <button onClick={onCopy} aria-label="Copy artifact">{copied ? <Check size={15} /> : <Copy size={15} />}<span>{copied ? "Copied" : "Copy"}</span></button>
            <button onClick={download} aria-label="Download artifact"><Download size={15} /><span>Download</span></button>
            <button ref={closeButton} className="artifact-close" onClick={onClose} aria-label="Close preview"><X size={18} /></button>
          </div>
        </header>
        <div className="artifact-origin">Generated text from this conversation. Preview only; code is never executed.</div>
        <ArtifactPreview artifact={artifact} />
      </aside>
    </>
  );
}
