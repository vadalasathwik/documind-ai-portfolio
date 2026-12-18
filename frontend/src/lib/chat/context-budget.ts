export type ContextBudget = {
  estimatedPromptTokens: number;
  contextLimit: number;
  outputReservation: number;
  safetyMargin: number;
  usableInputBudget: number;
  remainingTokens: number;
  usagePercent: number;
  level: "normal" | "approaching" | "high";
  breakdown: { system: number; history: number; evidence: number; input: number; tools: number };
};

export function calculateContextBudget(estimatedPromptTokens: number, contextLimit: number, outputReservation: number, breakdown = { system: 0, history: 0, evidence: 0, input: 0, tools: 0 }, safetyMarginPercent = 0): ContextBudget {
  const safetyMargin = Math.ceil(contextLimit * safetyMarginPercent / 100);
  const usableInputBudget = Math.max(0, contextLimit - outputReservation - safetyMargin);
  const remainingTokens = Math.max(0, usableInputBudget - estimatedPromptTokens);
  const usagePercent = usableInputBudget ? Math.min(100, Math.round((estimatedPromptTokens / usableInputBudget) * 100)) : 100;
  const level = usagePercent >= 90 ? "high" : usagePercent >= 70 ? "approaching" : "normal";
  return { estimatedPromptTokens, contextLimit, outputReservation, safetyMargin, usableInputBudget, remainingTokens, usagePercent, level, breakdown };
}
