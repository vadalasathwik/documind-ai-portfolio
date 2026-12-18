"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowLeft, Moon, Sun } from "lucide-react";
import { LocalSessionStatus } from "@/components/chat/local-session-status";
import { DocuMindLogo } from "@/components/brand/documind-logo";
import { getHealth, type Health } from "@/lib/api";

export function SettingsPage() {
  const [health, setHealth] = useState<Health | null>(null);
  const [dark, setDark] = useState(false);
  useEffect(() => {
    let alive = true;
    getHealth().then((value) => { if (alive) setHealth(value); }).catch(() => { if (alive) setHealth(null); });
    const initial = window.setTimeout(() => {
      let value = false;
      try { value = window.localStorage.getItem("documind-theme") === "dark"; } catch { /* Storage may be unavailable. */ }
      if (alive) { setDark(value); document.documentElement.dataset.theme = value ? "dark" : "light"; }
    }, 0);
    return () => { alive = false; window.clearTimeout(initial); };
  }, []);
  const toggleTheme = () => setDark((value) => {
    const next = !value;
    document.documentElement.dataset.theme = next ? "dark" : "light";
    try { window.localStorage.setItem("documind-theme", next ? "dark" : "light"); } catch { /* Storage may be unavailable. */ }
    return next;
  });
  return <main className="settings-page"><header className="settings-header"><Link href="/" aria-label="Back to Home"><DocuMindLogo size={35} variant="icon" decorative /><span><strong>DocuMind AI</strong><small>Global settings</small></span></Link><Link className="settings-home-link" href="/"><ArrowLeft size={15} /> Back to Home</Link></header><section className="settings-content"><span className="home-eyebrow">PREFERENCES</span><h1>Settings</h1><article className="settings-card"><div><h2>Appearance</h2><p>Use your preferred theme across assistant workspaces.</p></div><button className="settings-theme-button" onClick={toggleTheme} aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}>{dark ? <Sun size={17} /> : <Moon size={17} />}{dark ? "Light appearance" : "Dark appearance"}</button></article><article className="settings-card"><div><h2>Local AI connection</h2><p>DocuMind requests model availability from the local backend. No credentials or runtime paths are displayed here.</p></div><LocalSessionStatus health={health} /></article><p className="settings-note">Conversation history, branches, document selections and retrieval preferences are stored by this device’s local backend. Older browser history remains available until imported.</p></section></main>;
}
