import { afterEach, describe, expect, it, vi } from "vitest";

describe("runtime API identity guard", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it("refuses document requests when the backend environment differs", async () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://127.0.0.1:8000");
    vi.stubEnv("NEXT_PUBLIC_RUNTIME_ENV", "testing");
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ environment: "personal", isolated: false, rag_enabled: true, runtime_id: "hidden" }));
    vi.stubGlobal("fetch", fetchMock);
    const { runtimeFetch } = await import("./runtime-api");
    await expect(runtimeFetch("/api/documents")).rejects.toThrow("expected testing runtime");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/api\/runtime$/);
  });

  it("allows API requests after matching environment verification", async () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://127.0.0.1:8000");
    vi.stubEnv("NEXT_PUBLIC_RUNTIME_ENV", "testing");
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }))
      .mockResolvedValueOnce(Response.json({ documents: [] }));
    vi.stubGlobal("fetch", fetchMock);
    const { runtimeFetch } = await import("./runtime-api");
    await runtimeFetch("/api/documents");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[1][0])).toMatch(/\/api\/documents$/);
    expect(new Headers(fetchMock.mock.calls[1][1]?.headers).get("X-DocuMind-Runtime-ID")).toBe("unit-test");
  });
});
