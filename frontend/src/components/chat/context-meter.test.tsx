import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ContextMeter } from "./context-meter";
import { calculateContextBudget } from "@/lib/chat/context-budget";

describe("ContextMeter", () => {
  it("shows provider-reported prompt use and recalculates remaining input", () => {
    render(<ContextMeter budget={calculateContextBudget(1400, 4096, 1024)} actualPromptTokens={2000} />);
    expect(document.querySelector(".context-meter-count")?.textContent).toContain("2,000 / 3,072 input tokens · provider reported");
    expect(document.querySelector(".context-meter-bottom span:first-child")?.textContent).toContain("1,072 provider-reported input tokens remaining");
  });

  it("labels estimates and reserves configured output tokens", () => {
    render(<ContextMeter budget={calculateContextBudget(2100, 4096, 1024)} />);
    expect(document.querySelector(".context-meter-count")?.textContent).toContain("estimated");
    expect(document.querySelector(".context-meter-bottom span:last-child")?.textContent).toContain("1,024 reserved output · 4,096 total");
  });
});
