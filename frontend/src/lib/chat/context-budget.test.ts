import { describe, expect, it } from "vitest";
import { calculateContextBudget } from "./context-budget";

describe("context budget", () => {
  it("reserves output tokens before calculating remaining input and warning level", () => {
    expect(calculateContextBudget(2100, 4096, 1024)).toMatchObject({
      usableInputBudget: 3072, remainingTokens: 972, usagePercent: 68, level: "normal",
    });
    expect(calculateContextBudget(2200, 4096, 1024).level).toBe("approaching");
    expect(calculateContextBudget(2800, 4096, 1024).level).toBe("high");
  });

  it("caps display at the usable budget when a long prompt exceeds capacity", () => {
    expect(calculateContextBudget(4000, 4096, 1024)).toMatchObject({ remainingTokens: 0, usagePercent: 100, level: "high" });
  });

  it("subtracts the server-configured safety margin from estimated input capacity", () => {
    expect(calculateContextBudget(2000, 4096, 1024, undefined, 8)).toMatchObject({
      safetyMargin: 328, usableInputBudget: 2744,
    });
  });
});
