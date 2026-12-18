import type { Metadata, Viewport } from "next";
import "./globals.css";
import { AccountSessionProvider } from "@/lib/session-context";
import { AuthBoundary, AuthProvider } from "@/lib/auth-context";

export const metadata: Metadata = {
  title: "DocuMind AI",
  description: "Your knowledge. Your AI. Your privacy. A privacy-first, local-first AI workspace powered by Ollama.",
  applicationName: "DocuMind AI",
  icons: { icon: [{ url: "/icon.svg", type: "image/svg+xml" }], apple: "/apple-touch-icon.svg" },
};

export const viewport: Viewport = { themeColor: "#F8FAFC" };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body><AuthProvider><AuthBoundary><AccountSessionProvider>{children}</AccountSessionProvider></AuthBoundary></AuthProvider></body>
    </html>
  );
}
