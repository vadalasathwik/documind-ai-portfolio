import Link from "next/link";
import type { ReactNode } from "react";
import { DocuMindLogo } from "@/components/brand/documind-logo";

type ProductHeaderProps = {
  pageTitle: string;
  links: { href: string; label: string }[];
  dark: boolean;
  onToggleTheme: () => void;
  children?: ReactNode;
};

export function ProductHeader({ pageTitle, links, dark, onToggleTheme, children }: ProductHeaderProps) {
  return <header className="product-header">
    <Link href="/" className="product-header-brand" aria-label="DocuMind AI home">
      <DocuMindLogo size={30} variant="icon" decorative />
      <span><strong>DocuMind AI</strong><small>{pageTitle}</small></span>
    </Link>
    <nav className="product-header-nav" aria-label="Main navigation">
      {links.map((link) => <Link href={link.href} key={link.href}>{link.label}</Link>)}
    </nav>
    <div className="product-header-actions">
      <button className="product-theme" onClick={onToggleTheme} aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}>{dark ? "Light theme" : "Dark theme"}</button>
      {children}
    </div>
  </header>;
}
