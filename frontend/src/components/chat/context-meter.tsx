import { Gauge } from "lucide-react";
import type { ContextBudget } from "@/lib/chat/context-budget";

type Props = { budget: ContextBudget; actualPromptTokens?: number | null };

export function ContextMeter({ budget, actualPromptTokens }: Props) {
  const hasActual = typeof actualPromptTokens === "number";
  const percent = hasActual ? Math.min(100, Math.round((actualPromptTokens / budget.usableInputBudget) * 100)) : budget.usagePercent;
  const level = percent >= 90 ? "high" : percent >= 70 ? "approaching" : "normal";
  const displayed = hasActual ? actualPromptTokens : budget.estimatedPromptTokens;
  const remaining = Math.max(0, budget.usableInputBudget - displayed);
  return (
    <div className={`context-meter ${level}`} title="Token counts are estimates based on UTF-8 bytes unless identified as provider-reported.">
      <div className="context-meter-top">
        <span className="context-meter-label"><Gauge size={13} /> Context</span>
        <span className="context-meter-count"><strong>{displayed.toLocaleString()}</strong> / {budget.usableInputBudget.toLocaleString()} input tokens {hasActual ? "· provider reported" : "· estimated"}</span>
      </div>
      <div className="context-track" role="meter" aria-label={hasActual ? "Provider-reported prompt context usage" : "Estimated prompt context usage"} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <span style={{ width: `${Math.min(100, percent)}%` }} />
      </div>
      <div className="context-meter-bottom"><span>{remaining.toLocaleString()} {hasActual ? "provider-reported" : "estimated"} input tokens remaining</span><span>{budget.outputReservation.toLocaleString()} reserved output{budget.safetyMargin ? ` · ${budget.safetyMargin.toLocaleString()} safety margin` : ""} · {budget.contextLimit.toLocaleString()} total</span></div>
      <details className="context-meter-breakdown"><summary>Estimated prompt parts</summary><div><span>System instructions {budget.breakdown.system.toLocaleString()}</span><span>Conversation history {budget.breakdown.history.toLocaleString()}</span><span>Retrieved evidence {budget.breakdown.evidence.toLocaleString()}</span><span>Current input {budget.breakdown.input.toLocaleString()}</span><span>Tool context {budget.breakdown.tools.toLocaleString()}</span><span>Reserved output {budget.outputReservation.toLocaleString()}</span><span>Safety margin {budget.safetyMargin.toLocaleString()}</span></div></details>
    </div>
  );
}
