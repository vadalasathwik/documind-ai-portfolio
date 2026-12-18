"use client";

import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { DocuMindLogo } from "@/components/brand/documind-logo";
import { runtimeFetch, setCsrfToken } from "@/lib/runtime-api";

export type AuthUser = { id: string; username: string };
type AuthContextValue = {
  user: AuthUser | null;
  ready: boolean;
  error: string;
  login: (username: string, password: string) => Promise<void>;
  register: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
};
type AuthResponse = { authenticated: boolean; user: AuthUser | null; csrf_token: string | null; error?: { message?: string }; detail?: string };
const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const accept = useCallback((payload: AuthResponse) => {
    if (payload.authenticated && payload.user && payload.csrf_token) {
      setCsrfToken(payload.csrf_token);
      setUser(payload.user);
      setError("");
    } else {
      setCsrfToken(null);
      setUser(null);
    }
  }, []);
  const refresh = useCallback(async () => {
    try {
      const response = await runtimeFetch("/api/auth/session", { cache: "no-store" });
      if (!response.ok) throw new Error("Local sign-in could not be checked.");
      accept(await response.json() as AuthResponse);
    } catch {
      setCsrfToken(null);
      setUser(null);
      setError("The local sign-in service is unavailable. Check that the isolated backend is running.");
    } finally { setReady(true); }
  }, [accept]);
  const announceSessionChange = useCallback(() => {
    if (typeof BroadcastChannel !== "undefined") {
      const channel = new BroadcastChannel("documind-auth");
      channel.postMessage("session-changed");
      channel.close();
    }
  }, []);
  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh(); }, 0);
    const expired = () => {
      setCsrfToken(null); setUser(null); setError("Your session expired. Sign in again to continue.");
      announceSessionChange();
    };
    const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("documind-auth");
    const broadcast = (event: MessageEvent) => { if (event.data === "session-changed") void refresh(); };
    const refocus = () => { if (document.visibilityState === "visible") void refresh(); };
    window.addEventListener("documind:auth-expired", expired);
    channel?.addEventListener("message", broadcast);
    window.addEventListener("focus", refocus);
    document.addEventListener("visibilitychange", refocus);
    return () => { window.clearTimeout(timer); window.removeEventListener("documind:auth-expired", expired); channel?.removeEventListener("message", broadcast); channel?.close(); window.removeEventListener("focus", refocus); document.removeEventListener("visibilitychange", refocus); };
  }, [announceSessionChange, refresh]);
  const authenticate = useCallback(async (path: string, username: string, password: string) => {
    setError("");
    const response = await runtimeFetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username, password }) });
    const payload = await response.json().catch(() => null) as AuthResponse | null;
    if (!response.ok || !payload) throw new Error(payload?.error?.message ?? payload?.detail ?? "Sign-in could not be completed.");
    accept(payload);
    announceSessionChange();
  }, [accept, announceSessionChange]);
  const login = useCallback((username: string, password: string) => authenticate("/api/auth/login", username, password), [authenticate]);
  const register = useCallback((username: string, password: string) => authenticate("/api/auth/register", username, password), [authenticate]);
  const logout = useCallback(async () => {
    try { await runtimeFetch("/api/auth/logout", { method: "POST" }); } finally {
      setCsrfToken(null); setUser(null); setError("");
      announceSessionChange();
    }
  }, [announceSessionChange]);
  return <AuthContext.Provider value={{ user, ready, error, login, register, logout }}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}

export function useOptionalAuth(): AuthContextValue | null {
  return useContext(AuthContext);
}

function SignInScreen() {
  const { login, register, error: sessionError } = useAuth();
  const [createAccount, setCreateAccount] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState("");
  const [dark, setDark] = useState(false);
  useEffect(() => {
    let isDark = false;
    try { isDark = localStorage.getItem("documind-theme") === "dark"; } catch { /* Theme preference is optional. */ }
    document.documentElement.dataset.theme = isDark ? "dark" : "light";
    const timer = window.setTimeout(() => setDark(isDark), 0);
    return () => window.clearTimeout(timer);
  }, []);
  const toggleTheme = () => setDark((current) => {
    const next = !current; document.documentElement.dataset.theme = next ? "dark" : "light";
    try { localStorage.setItem("documind-theme", next ? "dark" : "light"); } catch { /* Theme preference is optional. */ }
    return next;
  });
  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault(); setBusy(true); setFormError("");
    try { await (createAccount ? register(username, password) : login(username, password)); }
    catch (reason) { setFormError(reason instanceof Error ? reason.message : "Sign-in could not be completed."); }
    finally { setBusy(false); }
  };
  return <main className="auth-page">
    <header className="auth-header"><DocuMindLogo size={38} variant="lockup" /><button type="button" className="auth-theme" onClick={toggleTheme} aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}>{dark ? "Light theme" : "Dark theme"}</button></header>
    <section className="auth-card" aria-labelledby="auth-heading">
      <span className="auth-eyebrow">PRIVATE · LOCAL-FIRST</span>
      <h1 id="auth-heading">{createAccount ? "Create your account" : "Welcome back"}</h1>
      <p>{createAccount ? "Create a local account to keep your workspace separate." : "Sign in to open your private DocuMind workspace."}</p>
      <form onSubmit={submit} noValidate>
        <label htmlFor="auth-username">Username</label>
        <input id="auth-username" name="username" autoComplete="username" minLength={3} maxLength={40} required value={username} onChange={(event) => setUsername(event.target.value)} />
        {createAccount && <small className="auth-hint">3–40 letters, numbers, periods, underscores or hyphens.</small>}
        <label htmlFor="auth-password">Password</label>
        <div className="auth-password"><input id="auth-password" name="password" type={visible ? "text" : "password"} autoComplete={createAccount ? "new-password" : "current-password"} minLength={createAccount ? 12 : 1} maxLength={128} required value={password} onChange={(event) => setPassword(event.target.value)} /><button type="button" onClick={() => setVisible((value) => !value)} aria-label={visible ? "Hide password" : "Show password"}>{visible ? "Hide" : "Show"}</button></div>
        {createAccount && <small className="auth-hint">Use at least 12 characters.</small>}
        {(formError || sessionError) && <p className="auth-error" role="alert">{formError || sessionError}</p>}
        <button className="auth-submit" type="submit" disabled={busy || !username || !password}>{busy ? "Please wait…" : createAccount ? "Create account" : "Sign in"}</button>
      </form>
      <div className="auth-switch">{createAccount ? "Already have an account?" : "New to DocuMind AI?"}<button type="button" onClick={() => { setCreateAccount((value) => !value); setFormError(""); }}>{createAccount ? "Sign in" : "Create an account"}</button></div>
      <p className="auth-local-note">Your session is stored on this device. Use this local HTTP app only on a trusted machine.</p>
    </section>
  </main>;
}

export function AuthBoundary({ children }: { children: ReactNode }) {
  const { user, ready } = useAuth();
  if (!ready) return <main className="auth-loading" role="status">Checking local session…</main>;
  if (!user) return <SignInScreen />;
  return <>{children}</>;
}

export function AccountMenu() {
  const auth = useOptionalAuth();
  const user = auth?.user;
  if (!user) return null;
  return <details className="account-menu">
    <summary aria-label={`Account menu for ${user.username}`}>{user.username}</summary>
    <div className="account-menu-popover"><strong>{user.username}</strong><button type="button" onClick={() => void auth.logout()}>Sign out</button></div>
  </details>;
}
