"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ArrowUpRight, CircleAlert, CircleCheck, Files, HeartPulse, LoaderCircle, MessageCircle, Moon, Settings2, Sun, Wallet } from "lucide-react";
import { DocuMindLogo } from "@/components/brand/documind-logo";
import { getHealth, type Health } from "@/lib/api";
import { AccountMenu } from "@/lib/auth-context";
import { runtimeFetch } from "@/lib/runtime-api";

type ConnectionState = "checking" | "online" | "backend-unavailable" | "ollama-offline" | "model-unavailable";
type Runtime = { state: ConnectionState; model: string | null };

const worlds = [
  { name: "General Assistant", description: "Ask, write, learn and explore.", href: "/general", availability: "ready", icon: MessageCircle, accent: "general", action: "Enter workspace" },
  { name: "Medical Assistant", description: "Understand your medical information.", href: "/health", availability: "preview", icon: HeartPulse, accent: "health", action: "Explore preview" },
  { name: "Document Assistant", description: "Turn your documents into knowledge.", href: "/document-chat", availability: "ready", icon: Files, accent: "document", action: "Enter workspace" },
  { name: "Finance Assistant", description: "Understand your money and plan ahead.", href: "/finance", availability: "preview", icon: Wallet, accent: "finance", action: "Explore preview" },
] as const;

function toRuntime(health: Health): Runtime {
  if (!health.backend_available) return { state: "backend-unavailable", model: health.configured_model || null };
  if (!health.ollama_available) return { state: "ollama-offline", model: health.configured_model || null };
  if (!health.model_available) return { state: "model-unavailable", model: health.configured_model || null };
  return { state: "online", model: health.configured_model };
}

function LocalAiStatus({ runtime }: { runtime: Runtime }) {
  const copy: Record<ConnectionState, { title: string; detail: string }> = {
    checking: { title: "Checking local AI", detail: "Reading local runtime status" },
    online: { title: "Local AI online", detail: `${runtime.model ?? "Configured model"} · through Ollama` },
    "backend-unavailable": { title: "Backend unavailable", detail: "Start the local DocuMind backend; status will retry." },
    "ollama-offline": { title: "Ollama offline", detail: "Start the local Ollama service; status will retry." },
    "model-unavailable": { title: "Model unavailable", detail: `Check that ${runtime.model ?? "the configured model"} is available in Ollama.` },
  };
  const { title, detail } = copy[runtime.state];
  const StatusIcon = runtime.state === "online" ? CircleCheck : runtime.state === "checking" ? LoaderCircle : CircleAlert;
  return <div className={`home-runtime-status is-${runtime.state}`} data-testid="home-runtime-status" data-runtime-state={runtime.state} role="status" aria-live="polite">
    <span className="home-runtime-icon"><StatusIcon size={17} aria-hidden="true" /></span>
    <span className="home-runtime-copy"><strong>{title}</strong><small>{detail}</small></span>
  </div>;
}

export function HomeDashboard() {
  const [runtime, setRuntime] = useState<Runtime>({ state: "checking", model: null });
  const [medicalAvailability, setMedicalAvailability] = useState<"checking" | "enabled" | "review" | "preview" | "unavailable">("checking");
  const [dark, setDark] = useState(false);

  const refreshRuntime = useCallback(async (signal?: AbortSignal) => {
    try {
      const health = await getHealth(signal);
      setRuntime(toRuntime(health));
    } catch {
      if (!signal?.aborted) setRuntime({ state: "backend-unavailable", model: null });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const initial = window.setTimeout(() => void refreshRuntime(controller.signal), 0);
    const timer = window.setInterval(() => void refreshRuntime(), 15000);
    const themeInit = window.setTimeout(() => {
      let value = false;
      try { value = window.localStorage.getItem("documind-theme") === "dark"; } catch { /* Storage may be unavailable. */ }
      setDark(value);
      document.documentElement.dataset.theme = value ? "dark" : "light";
    }, 0);
    return () => { controller.abort(); window.clearTimeout(initial); window.clearTimeout(themeInit); window.clearInterval(timer); };
  }, [refreshRuntime]);

  useEffect(() => {
    let active = true;
    const refreshMedical = async () => {
      try {
        const response = await runtimeFetch("/api/medical/status", { cache: "no-store" });
        if (!active) return;
        if (response.status === 404) { setMedicalAvailability("preview"); return; }
        if (!response.ok) { setMedicalAvailability("unavailable"); return; }
        const status = await response.json() as { enabled?: boolean; chat_available?: boolean };
        setMedicalAvailability(status.enabled ? status.chat_available ? "enabled" : "review" : "preview");
      } catch {
        if (active) setMedicalAvailability("unavailable");
      }
    };
    void refreshMedical();
    const timer = window.setInterval(() => void refreshMedical(), 10000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);

  const toggleTheme = () => setDark((value) => {
    const next = !value;
    document.documentElement.dataset.theme = next ? "dark" : "light";
    try { window.localStorage.setItem("documind-theme", next ? "dark" : "light"); } catch { /* Storage may be unavailable. */ }
    return next;
  });

  return <main className="home-page">
    <header className="home-header">
      <Link className="home-brand" href="/" aria-label="DocuMind AI Home"><DocuMindLogo size={38} variant="lockup" /></Link>
      <div className="home-header-actions"><LocalAiStatus runtime={runtime} /><button className="icon-button home-theme" onClick={toggleTheme} aria-label={dark ? "Switch to light theme" : "Switch to dark theme"} title={dark ? "Light appearance" : "Dark appearance"}>{dark ? <Sun size={18} /> : <Moon size={18} />}</button><Link className="home-settings" href="/settings" aria-label="Open settings"><Settings2 size={17} /><span>Settings</span></Link><AccountMenu /></div>
    </header>
    <section className="home-content" aria-labelledby="home-heading">
      <div className="home-intro"><span className="home-eyebrow">YOUR PRIVATE AI PLATFORM</span><h1 id="home-heading">Welcome to DocuMind AI.</h1><h2>One intelligent platform. Four specialized worlds.</h2><p>Choose a workspace and let your local AI help you think, explore and create.</p></div>
      <nav className="world-grid" aria-label="Choose an assistant">
        {worlds.map((entry) => {
          const world = entry.accent === "health" ? {
            ...entry,
            availability: medicalAvailability === "enabled" || medicalAvailability === "review" ? "synthetic" : "preview",
            action: medicalAvailability === "enabled" ? "Open synthetic workspace" : medicalAvailability === "review" ? "Open document review" : medicalAvailability === "checking" ? "Checking availability" : "Open workspace details",
            description: medicalAvailability === "review" ? "Upload and review synthetic medical documents." : entry.description,
          } : entry;
          const Icon = world.icon;
          const preview = world.availability === "preview";
          const limited = world.availability === "synthetic";
          const checking = entry.accent === "health" && medicalAvailability === "checking";
          const unavailable = entry.accent === "health" && medicalAvailability === "unavailable";
          const StateIcon = preview || unavailable ? CircleAlert : checking ? LoaderCircle : CircleCheck;
          const status = limited ? medicalAvailability === "enabled" ? "SYNTHETIC · DEV ONLY" : "SYNTHETIC · REVIEW ONLY" : checking ? "CHECKING AVAILABILITY" : unavailable ? "STATUS UNAVAILABLE" : preview ? "PREVIEW · NOT OPERATIONAL" : "READY TO USE";
          const titleId = `world-title-${world.accent}`;
          const descriptionId = `world-description-${world.accent}`;
          const statusId = `world-status-${world.accent}`;
          return <Link key={world.name} className={`world-card world-${world.accent}`} href={world.href} aria-labelledby={titleId} aria-describedby={`${descriptionId} ${statusId}`} data-testid="assistant-card">
            <div className="world-card-top"><span className="world-icon"><Icon size={21} aria-hidden="true" /></span><span id={statusId} className={`world-state ${preview || unavailable ? "preview" : "available"}`}><StateIcon size={12} aria-hidden="true" />{status}</span></div>
            <h3 id={titleId}>{world.name}</h3><p id={descriptionId}>{world.description}</p><span className="world-card-action">{world.action}<ArrowUpRight size={15} aria-hidden="true" /></span>
          </Link>;
        })}
      </nav>
      <footer className="home-footer"><span className="home-footer-local">Current chat and document inference runs locally through Ollama.</span><span className="home-footer-preview">Medical Assistant is synthetic-development only. Finance Assistant remains a preview.</span></footer>
    </section>
  </main>;
}
