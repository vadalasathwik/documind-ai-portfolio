type RuntimeIdentity = {
  environment: "personal" | "development" | "testing";
  isolated: boolean;
  rag_enabled: boolean;
  runtime_id: string;
};

let identityCheck: Promise<string> | undefined;
let csrfToken: string | null = null;

export function setCsrfToken(value: string | null): void { csrfToken = value; }

function configuration(): { base: string; expected: string } {
  const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL;
  const expectedEnvironment = process.env.NEXT_PUBLIC_RUNTIME_ENV;
  if (!apiBase || !expectedEnvironment) {
    throw new Error("Set NEXT_PUBLIC_API_BASE_URL and NEXT_PUBLIC_RUNTIME_ENV before using DocuMind.");
  }
  const parsed = new URL(apiBase);
  if (parsed.protocol !== "http:" || !["127.0.0.1", "localhost"].includes(parsed.hostname)) {
    throw new Error("DocuMind can only connect to a local runtime.");
  }
  return { base: apiBase.replace(/\/$/, ""), expected: expectedEnvironment };
}

async function verifyRuntime(): Promise<string> {
  if (!identityCheck) {
    identityCheck = (async () => {
      const { base, expected } = configuration();
      const response = await fetch(`${base}/api/runtime`, { cache: "no-store" });
      if (!response.ok) throw new Error("DocuMind runtime identity could not be verified.");
      const identity = (await response.json()) as RuntimeIdentity;
      if (identity.environment !== expected) {
        throw new Error(`Refusing API access: expected ${expected} runtime but found ${identity.environment}.`);
      }
      if (expected !== "personal" && identity.isolated !== true) {
        throw new Error("Refusing API access: the selected runtime is not marked as isolated.");
      }
      if (typeof identity.runtime_id !== "string" || !identity.runtime_id) {
        throw new Error("Refusing API access: the selected runtime has no valid identity.");
      }
      return identity.runtime_id;
    })().catch((error: unknown) => {
      identityCheck = undefined;
      throw error;
    });
  }
  return identityCheck;
}

export async function runtimeFetch(path: string, init?: RequestInit): Promise<Response> {
  const runtimeId = await verifyRuntime();
  const headers = new Headers(init?.headers);
  if (path !== "/api/runtime") headers.set("X-DocuMind-Runtime-ID", runtimeId);
  const unsafe = !["GET", "HEAD", "OPTIONS"].includes((init?.method ?? "GET").toUpperCase());
  const publicAuth = path === "/api/auth/login" || path === "/api/auth/register";
  if (unsafe && !publicAuth && csrfToken) headers.set("X-DocuMind-CSRF", csrfToken);
  const response = await fetch(`${configuration().base}${path}`, { ...init, headers, credentials: "include" });
  if (response.status === 401 && !path.startsWith("/api/auth/")) {
    csrfToken = null;
    window.dispatchEvent(new CustomEvent("documind:auth-expired"));
  }
  return response;
}

export function runtimeUrl(path: string): string {
  return `${configuration().base}${path}`;
}

export function resetRuntimeIdentityForTests(): void {
  identityCheck = undefined;
  csrfToken = null;
}
