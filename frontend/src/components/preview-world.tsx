"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import {
  Activity, ArrowRight, FileText, Landmark, LockKeyhole, MessageSquareText, PiggyBank,
  ShieldCheck, Wallet,
} from "lucide-react";
import { WorkspaceShell, type WorkspaceNavItem } from "@/components/workspace-shell";
import { MedicalReportsWorkspace } from "@/components/medical-reports-workspace";
import { MedicalOverviewWorkspace } from "@/components/medical-overview-workspace";
import { MedicalDocumentIntake } from "@/components/medical-document-intake";
import { MedicalChatWorkspace } from "@/components/medical-chat-workspace";
import type { MedicalReadiness } from "@/components/medical-chat-workspace";
import { MedicalLaboratoryWorkspace } from "@/components/medical-laboratory-workspace";
import { MedicalPrescriptionsWorkspace } from "@/components/medical-prescriptions-workspace";
import { MedicalHistoryWorkspace } from "@/components/medical-history-workspace";
import { MedicalDocumentViewer, type MedicalDocumentSource } from "@/components/medical-document-viewer";
import { runtimeFetch } from "@/lib/runtime-api";
import { medicalText, type MedicalLocale } from "@/lib/medical-localization";

type PreviewKind = "health" | "finance";

const sections: Record<PreviewKind, WorkspaceNavItem[]> = {
  health: [],
  finance: [
    { label: "Overview · Preview", href: "/finance#overview", current: true, icon: <Wallet size={16} /> },
    { label: "Income · Preview", href: "/finance#income", icon: <Landmark size={16} /> },
    { label: "Loans · Preview", href: "/finance#loans", icon: <FileText size={16} /> },
    { label: "Savings and goals · Preview", href: "/finance#goals", icon: <PiggyBank size={16} /> },
  ],
};

const normalizeMedicalSection = (section: string): string => ({ overview: "summary", reports: "documents", "lab-results": "summary", labs: "summary", medicines: "summary", prescriptions: "summary", timeline: "summary", "medical-chat": "ask" }[section] ?? section);

export function PreviewWorld({ kind }: { kind: PreviewKind }) {
  const [dark, setDark] = useState(false);
  const [medicalEnabled, setMedicalEnabled] = useState<boolean | null>(null);
  const [medicalReadiness, setMedicalReadiness] = useState<MedicalReadiness>("checking");
  const [activeHealthSection, setActiveHealthSection] = useState("summary");
  const [locale, setLocale] = useState<MedicalLocale>("en");
  const [sourceDocument, setSourceDocument] = useState<MedicalDocumentSource | null>(null);
  const health = kind === "health";
  const active = health ? "health" : "finance";
  const title = health ? "Medical Assistant" : "Finance Assistant";

  useEffect(() => {
    const initial = window.setTimeout(() => {
      let value = false;
      try { value = window.localStorage.getItem("documind-theme") === "dark"; } catch { /* Storage may be unavailable. */ }
      setDark(value);
      document.documentElement.dataset.theme = value ? "dark" : "light";
      try { setLocale(window.localStorage.getItem("documind-medical-locale") === "te" ? "te" : "en"); } catch { /* Storage may be unavailable. */ }
    }, 0);
    return () => window.clearTimeout(initial);
  }, []);

  useEffect(() => {
    if (!health) return;
    let active = true;
    const refresh = async () => {
      try {
        const response = await runtimeFetch("/api/medical/status", { cache: "no-store" });
        if (!active) return;
        if (response.status === 404) { setMedicalEnabled(false); setMedicalReadiness("feature_disabled"); return; }
        if (!response.ok) { setMedicalReadiness(response.status === 401 ? "authentication_required" : "backend_unavailable"); return; }
        const result = await response.json() as { enabled: boolean; readiness?: MedicalReadiness };
        setMedicalEnabled(result.enabled);
        setMedicalReadiness(result.enabled ? result.readiness ?? "vector_database_unavailable" : "feature_disabled");
      } catch { if (active) setMedicalReadiness("backend_unavailable"); }
    };
    const timer = window.setTimeout(() => void refresh(), 0);
    const retry = window.setInterval(() => void refresh(), 10000);
    return () => { active = false; window.clearTimeout(timer); window.clearInterval(retry); };
  }, [health]);

  useEffect(() => {
    if (!health) return;
    const syncActiveSection = () => setActiveHealthSection(normalizeMedicalSection(window.location.hash.slice(1) || "overview"));
    syncActiveSection();
    window.addEventListener("hashchange", syncActiveSection);
    return () => window.removeEventListener("hashchange", syncActiveSection);
  }, [health]);

  const toggleTheme = () => setDark((value) => {
    const next = !value;
    document.documentElement.dataset.theme = next ? "dark" : "light";
    try { window.localStorage.setItem("documind-theme", next ? "dark" : "light"); } catch { /* Storage may be unavailable. */ }
    return next;
  });

  const text = medicalText(locale);
  const navigateMedical = (section: string) => {
    const target = normalizeMedicalSection(section);
    setActiveHealthSection(target);
    const anchors: Record<string, string> = { labs: "medical-summary-labs", medicines: "medical-summary-medicines", timeline: "medical-summary-timeline" };
    if (anchors[section]) window.setTimeout(() => document.getElementById(anchors[section])?.scrollIntoView({ behavior: "smooth", block: "start" }), 0);
  };
  const medicalSections: WorkspaceNavItem[] = [
    { label: text.documents, href: "/health#documents", icon: <FileText size={16} /> },
    { label: "Ask AI", href: "/health#ask", icon: <MessageSquareText size={16} /> },
    { label: "Health Summary", href: "/health#summary", icon: <Activity size={16} /> },
  ].map((item) => ({ ...item, current: item.href.endsWith(`#${activeHealthSection}`), onNavigate: () => navigateMedical(item.href.split("#")[1] ?? "overview") }));
  const openReport = (reportId: string) => {
    window.sessionStorage.setItem("documind-medical-open-report", reportId);
    navigateMedical("documents");
    window.setTimeout(() => window.dispatchEvent(new CustomEvent("documind:open-medical-report", { detail: reportId })), 0);
  };
  const openPrescription = (prescriptionId: string, recordId: string) => {
    window.sessionStorage.setItem("documind-medical-open-prescription", prescriptionId);
    window.sessionStorage.setItem("documind-medical-open-prescription-record", recordId);
    navigateMedical("summary");
  };
  const navItems = health ? medicalSections : sections.finance;
  return <WorkspaceShell active={active} title={title} dark={dark} onToggleTheme={toggleTheme} navItems={navItems}>
    <div className={`preview-scroll preview-${kind}`}>
      <section id="overview" className="preview-hero">
        <span className="preview-status"><LockKeyhole size={13} /> {health ? medicalEnabled === true ? "SYNTHETIC DEVELOPMENT · LIMITED" : medicalEnabled === false ? "PREVIEW · NOT OPERATIONAL" : "CHECKING MEDICAL CAPABILITY" : "PREVIEW · NOT OPERATIONAL"}</span>
        <h2>{health ? "Ask questions about your medical documents" : "Take control of your finances"}</h2>
        <p>{health ? "Upload reports, ask questions grounded in their contents, and review the original evidence." : "A dedicated space to understand income, expenses, loans and savings, and explore financial goals."}</p>
        <div className="preview-boundary"><ShieldCheck size={16} /><span>{health ? medicalEnabled === true ? "Synthetic-only document review and evidence-grounded questions are enabled in this isolated development runtime. This assistant does not diagnose, prescribe, or make clinical decisions." : medicalEnabled === false ? "Preview only. Medical uploads and document questions are not available in this runtime." : "Checking the authenticated Medical capability. This assistant remains synthetic-only and is not a clinician." : "No financial records are collected. This preview does not calculate, plan, or provide financial advice."}</span></div>
      </section>

      {health ? <>
        <div className="medical-assistant-toolbar">
          <span><LockKeyhole size={14} /> {medicalEnabled === true ? "Synthetic development · limited" : medicalEnabled === false ? "Preview · not operational" : "Checking availability…"}</span>
          <label>{text.language}<select aria-label={text.language} value={locale} onChange={(event) => {
            const next = event.target.value as MedicalLocale; setLocale(next);
            try { window.localStorage.setItem("documind-medical-locale", next); } catch { /* Storage may be unavailable. */ }
          }}><option value="en">{text.english}</option><option value="te">{text.telugu}</option></select></label>
        </div>
        <div className="medical-assistant-section" key={activeHealthSection}>
          {activeHealthSection === "summary" && <>
            <MedicalOverviewWorkspace enabled={medicalEnabled === true} locale={locale} onNavigate={navigateMedical} onOpenReport={openReport} onOpenPrescription={openPrescription} />
            <section className="medical-summary-subsection" id="medical-summary-labs"><h3>Lab results</h3><MedicalLaboratoryWorkspace enabled={medicalEnabled === true} locale={locale} /></section>
            <section className="medical-summary-subsection" id="medical-summary-medicines"><h3>Prescription information</h3><MedicalPrescriptionsWorkspace enabled={medicalEnabled === true} uploadEnabled={false} locale={locale} /></section>
            <section className="medical-summary-subsection" id="medical-summary-timeline"><h3>Health timeline</h3><MedicalHistoryWorkspace enabled={medicalEnabled === true} /></section>
          </>}
          {activeHealthSection === "documents" && <>
            <MedicalDocumentIntake enabled={medicalEnabled === true} locale={locale} onUploaded={() => undefined} onOpenReport={openReport} onOpenPrescription={openPrescription} onViewOverview={() => navigateMedical("summary")} />
            <MedicalReportsWorkspace enabled={medicalEnabled === true} uploadEnabled={false} showLibrary={false} />
          </>}
          {activeHealthSection === "ask" && <MedicalChatWorkspace enabled={medicalEnabled} readiness={medicalReadiness} onViewSource={setSourceDocument} />}
        </div>
      </> : <>
        <section className="preview-section" id="financial-overview"><div className="preview-section-heading"><div><span>UNDER DEVELOPMENT</span><h3>Financial overview</h3></div><Wallet size={19} /></div><div className="preview-placeholder"><div className="preview-icon"><Wallet size={20} /></div><div><strong>Income and cash-flow tools are not available yet</strong><p>Future planning will use information you choose to provide. This preview stores no financial data and displays no sample balances or calculations.</p><small>Empty preview · no financial records stored</small></div></div></section>
        <section className="preview-section" id="income"><div className="preview-section-heading"><div><span>PLANNED WORKSPACE</span><h3>Income and expenses</h3></div><Landmark size={19} /></div><div className="preview-placeholder"><div className="preview-icon"><Landmark size={20} /></div><div><strong>Cash-flow workspace preview</strong><p>Income and expenses will require explicit user entry and review before analysis.</p><small>Forms and persistence are not enabled</small></div></div></section>
        <section className="preview-section" id="loans"><div className="preview-section-heading"><div><span>PLANNED WORKSPACE</span><h3>Loans and repayments</h3></div><FileText size={19} /></div><div className="preview-placeholder"><div className="preview-icon"><FileText size={20} /></div><div><strong>Loan workspace preview</strong><p>Loan terms, interest methods, charges and schedules require validated calculation tools.</p><small>No loan data is collected</small></div></div></section>
        <section className="preview-section" id="goals"><div className="preview-section-heading"><div><span>PLANNED WORKSPACE</span><h3>Savings and goals</h3></div><PiggyBank size={19} /></div><div className="preview-placeholder"><div className="preview-icon"><PiggyBank size={20} /></div><div><strong>Planning workspace preview</strong><p>Goal scenarios and projections are not available until their calculation and validation work is implemented.</p><small>No recommendation is generated</small></div></div></section>
      </>}
      {health && sourceDocument && <MedicalDocumentViewer document={sourceDocument} onClose={() => setSourceDocument(null)} />}
      <footer className="preview-footer"><Link href="/">Return to all assistants <ArrowRight size={15} /></Link></footer>
    </div>
  </WorkspaceShell>;
}
