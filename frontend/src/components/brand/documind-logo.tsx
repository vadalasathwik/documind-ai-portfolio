import { brand } from "./brand-config";
import type { CSSProperties } from "react";

type Props = {
  size?: number;
  className?: string;
  variant?: "icon" | "compact" | "wordmark" | "lockup";
  monochrome?: boolean;
  title?: string;
  decorative?: boolean;
};

/** Original compact mark; replace the SVG path group here for future brand revisions. */
export function DocuMindLogo({
  size = 34,
  className,
  variant = "wordmark",
  monochrome = false,
  title = brand.name,
  decorative = false,
}: Props) {
  const label = decorative || variant !== "icon" ? undefined : title;
  return (
    <span className={`documind-logo brand-${variant} ${monochrome ? "monochrome" : ""} ${className ?? ""}`} style={{ "--logo-size": `${size}px` } as CSSProperties}>
      <svg width={size} height={size} viewBox="0 0 40 40" role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true} focusable="false">
        {label && <title>{title}</title>}
        <rect className="logo-tile" x="1" y="1" width="38" height="38" rx="12" />
        <path className="logo-page-back" d="M12 9.5h10l7 7V29a2.5 2.5 0 0 1-2.5 2.5h-14A2.5 2.5 0 0 1 10 29V12a2.5 2.5 0 0 1 2-2.5Z" />
        <path className="logo-page" d="M13 7.5h9l6 6V27a2.5 2.5 0 0 1-2.5 2.5h-12A2.5 2.5 0 0 1 11 27V10a2.5 2.5 0 0 1 2-2.5Z" />
        <path className="logo-fold" d="M22 7.5v4a2 2 0 0 0 2 2h4" />
        <path className="logo-line" d="M15 17h6M15 20.5h4" />
        <path className="logo-spark" d="m27.8 17 .8 2.3 2.4.8-2.4.8-.8 2.4-.8-2.4-2.3-.8 2.3-.8.8-2.3Z" />
        <path className="logo-spark-small" d="m31.5 13.5.4 1.1 1.1.4-1.1.4-.4 1.1-.4-1.1-1.1-.4 1.1-.4.4-1.1Z" />
      </svg>
      {(variant === "wordmark" || variant === "compact") && <span className="logo-wordmark">DocuMind <b>AI</b></span>}
      {variant === "lockup" && <span className="logo-lockup"><strong>DocuMind AI</strong><small>{brand.tagline}</small></span>}
    </span>
  );
}
