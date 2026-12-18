"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  PanelLeft, FileText, Home, Menu, MessageSquareText,
  Moon, Settings2, ShieldCheck, Sun, X,
} from "lucide-react";
import { DocuMindLogo } from "@/components/brand/documind-logo";
import { AccountMenu } from "@/lib/auth-context";

export type Workspace = "general" | "documents" | "document-chat" | "health" | "finance";
export type WorkspaceNavItem = { label: string; href: string; current?: boolean; icon?: ReactNode; onNavigate?: () => void };

const workspaceIdentity: Record<Workspace, { label: string; accent: string }> = {
  general: { label: "General Assistant", accent: "general" },
  documents: { label: "Document Assistant", accent: "document" },
  "document-chat": { label: "Document Assistant", accent: "document" },
  health: { label: "Medical Assistant", accent: "health" },
  finance: { label: "Finance Assistant", accent: "finance" },
};

const navigation: Record<Workspace, WorkspaceNavItem[]> = {
  general: [{ label: "General Assistant", href: "/general", current: true, icon: <MessageSquareText size={16} /> }],
  documents: [
    { label: "Document Chat", href: "/document-chat", icon: <ShieldCheck size={16} /> },
    { label: "Document Library", href: "/documents", current: true, icon: <FileText size={16} /> },
  ],
  "document-chat": [
    { label: "Document Chat", href: "/document-chat", current: true, icon: <ShieldCheck size={16} /> },
    { label: "Document Library", href: "/documents", icon: <FileText size={16} /> },
  ],
  health: [
    { label: "Medical chat · Preview", href: "/health#medical-chat", current: true, icon: <MessageSquareText size={16} /> },
    { label: "My reports · Preview", href: "/health#reports", icon: <FileText size={16} /> },
    { label: "Lab results · Preview", href: "/health#lab-results", icon: <FileText size={16} /> },
    { label: "Health timeline · Preview", href: "/health#timeline", icon: <MessageSquareText size={16} /> },
    { label: "Compare reports · Preview", href: "/health#compare-reports", icon: <FileText size={16} /> },
    { label: "Appointment preparation · Preview", href: "/health#appointments", icon: <MessageSquareText size={16} /> },
  ],
  finance: [
    { label: "Overview · Preview", href: "/finance#overview", current: true, icon: <MessageSquareText size={16} /> },
    { label: "Income · Preview", href: "/finance#income", icon: <FileText size={16} /> },
    { label: "Loans · Preview", href: "/finance#loans", icon: <FileText size={16} /> },
    { label: "Savings and goals · Preview", href: "/finance#goals", icon: <ShieldCheck size={16} /> },
  ],
};

export function WorkspaceShell({
  active,
  title,
  dark,
  onToggleTheme,
  actions,
  sidebarContent,
  navItems,
  children,
}: {
  active: Workspace;
  title: string;
  dark: boolean;
  onToggleTheme: () => void;
  actions?: ReactNode;
  sidebarContent?: ReactNode;
  navItems?: WorkspaceNavItem[];
  children: ReactNode;
}) {
  const [mobileOpen, setMobileOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const sidebar = useRef<HTMLElement>(null);
  const openButton = useRef<HTMLButtonElement>(null);
  const identity = workspaceIdentity[active];
  const items = navItems ?? navigation[active];

  useEffect(() => {
    if (!mobileOpen) return;
    const first = sidebar.current?.querySelector<HTMLElement>("a,button:not([disabled])");
    first?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMobileOpen(false);
        requestAnimationFrame(() => openButton.current?.focus());
      }
      if (event.key !== "Tab" || !sidebar.current) return;
      const focusable = Array.from(sidebar.current.querySelectorAll<HTMLElement>("a[href],button:not([disabled])"));
      if (!focusable.length) return;
      const firstItem = focusable[0];
      const lastItem = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === firstItem) { event.preventDefault(); lastItem.focus(); }
      else if (!event.shiftKey && document.activeElement === lastItem) { event.preventDefault(); firstItem.focus(); }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen]);

  const closeMobile = () => {
    const restoreFocus = mobileOpen;
    setMobileOpen(false);
    if (restoreFocus) requestAnimationFrame(() => openButton.current?.focus());
  };

  const changeCollapsed = (next: boolean) => {
    setCollapsed(next);
    requestAnimationFrame(() => {
      sidebar.current?.querySelector<HTMLButtonElement>(next ? ".sidebar-logo-toggle" : ".sidebar-collapse")?.focus();
    });
  };

  return <main className={`workspace app-workspace workspace-${identity.accent}`} data-workspace={identity.accent}>
    <div className={`sidebar-backdrop ${mobileOpen ? "visible" : ""}`} onClick={closeMobile} aria-hidden="true" />
    <aside id="workspace-navigation" ref={sidebar} className={`sidebar app-sidebar ${collapsed ? "collapsed" : ""} ${mobileOpen ? "mobile-open" : ""}`} aria-label={`${identity.label} navigation`} aria-modal={mobileOpen || undefined} role={mobileOpen ? "dialog" : undefined} onClickCapture={(event) => { if (mobileOpen && (event.target as HTMLElement).closest("a,button")) closeMobile(); }}>
      <div className="brand-row">
        {collapsed ? <button className="sidebar-logo-toggle" onClick={() => changeCollapsed(false)} aria-label="Expand sidebar" aria-expanded="false" aria-controls="workspace-navigation" title="Expand sidebar"><DocuMindLogo size={35} variant="icon" decorative /></button> : <>
          <Link className="sidebar-brand-link" href="/" aria-label="DocuMind AI home"><DocuMindLogo size={35} variant="compact" className="sidebar-logo" /></Link>
          <button className="icon-button sidebar-collapse" onClick={() => changeCollapsed(true)} aria-label="Collapse sidebar" aria-expanded="true" aria-controls="workspace-navigation" title="Collapse sidebar"><PanelLeft size={17} aria-hidden="true" /></button>
        </>}
        <button className="icon-button mobile-close" onClick={closeMobile} aria-label="Close navigation"><X size={19} /></button>
      </div>
      <div className="workspace-identity"><span className="workspace-identity-mark" aria-hidden="true">{identity.accent === "health" ? "✚" : identity.accent === "finance" ? "₹" : identity.accent === "document" ? "▤" : "✳"}</span><span>{identity.label}</span></div>
      <Link className="home-back-link" href="/" onClick={closeMobile} aria-label="Back to Home" title="Back to Home"><Home size={16} /><span>Back to Home</span></Link>
      {sidebarContent}
      <nav className="workspace-nav" aria-label={`${identity.label} pages`}>
        {items.map((item) => <Link key={item.href} href={item.href} aria-current={item.current ? "page" : undefined} aria-label={item.label} title={item.label} onClick={() => { item.onNavigate?.(); closeMobile(); }}>{item.icon ?? <FileText size={16} />}<span>{item.label}</span></Link>)}
      </nav>
      <div className="sidebar-bottom">
        <div className="sidebar-note"><ShieldCheck size={15} /><span>Private local backend<br /><small>History stays on this device</small></span></div>
        <Link className="theme-button settings-link" href="/settings" onClick={closeMobile} title="Settings"><Settings2 size={16} /><span>Settings</span></Link>
        <button className="theme-button" onClick={onToggleTheme} aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}>{dark ? <Sun size={17} /> : <Moon size={17} />}<span>{dark ? "Light appearance" : "Dark appearance"}</span></button>
      </div>
    </aside>
    <section className="main-panel app-main-panel">
      <header className="topbar"><div className="topbar-left"><button ref={openButton} className="icon-button mobile-menu" onClick={() => { setCollapsed(false); setMobileOpen(true); }} aria-label="Open navigation"><Menu size={20} /></button><DocuMindLogo size={25} variant="icon" className="topbar-logo" decorative /><h1 className="topbar-title">{title}</h1></div><div className="topbar-right">{actions}<AccountMenu /></div></header>
      {children}
    </section>
  </main>;
}
