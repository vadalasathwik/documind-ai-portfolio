import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DocuMindLogo } from "./documind-logo";

describe("DocuMindLogo", () => {
  it("renders an accessible wordmark without duplicating the symbol's accessible name", () => {
    const { container } = render(<DocuMindLogo />);
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(container.querySelector(".logo-wordmark")).toHaveTextContent("DocuMind AI");
    expect(container.querySelector(".logo-spark")).toBeInTheDocument();
  });

  it("renders a full lockup with one visible name and the brand tagline", () => {
    const { container } = render(<DocuMindLogo variant="lockup" />);
    expect(container.querySelectorAll(".logo-lockup strong")).toHaveLength(1);
    expect(container.querySelector(".logo-lockup strong")).toHaveTextContent("DocuMind AI");
    expect(container).toHaveTextContent("Your knowledge. Your AI. Your privacy.");
    expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });

  it("supports decorative monochrome icon-only mode", () => {
    const { container } = render(<DocuMindLogo variant="icon" monochrome decorative size={16} />);
    expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(container.querySelector(".documind-logo")).toHaveClass("monochrome");
    expect(container).not.toHaveTextContent("DocuMind");
  });
});
