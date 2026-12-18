import { CircleOff, ShieldCheck } from "lucide-react";
import type { Health } from "@/lib/api";

type Props = { health: Health | null };

export function LocalSessionStatus({ health }: Props) {
  const connected = Boolean(health?.ollama_available && health.model_available);
  const providerReady = Boolean(health?.ollama_available);
  const details = "Inference runs locally through Ollama. Conversation history, branches, document selections and retrieval preferences are stored by this device's local backend. An older browser copy remains available until explicitly imported.";
  return (
    <div className={`local-session-status ${connected ? "connected" : "disconnected"}`}>
      {connected ? <ShieldCheck size={15} aria-hidden="true" /> : <CircleOff size={15} aria-hidden="true" />}
      <span className="local-session-label">Local Private Session</span>
      <span className={`provider-status ${connected ? "online" : "offline"}`}><i />{!health ? "Checking" : connected ? "Connected" : providerReady ? "Model unavailable" : "Ollama disconnected"}</span>
      <span className="local-model-name">{health?.configured_model ?? "qwen3.5:9b"}</span>
      <span className="session-info" title={details} tabIndex={0} role="note" aria-label={details}>i</span>
    </div>
  );
}
