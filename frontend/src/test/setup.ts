import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import { resetRuntimeIdentityForTests } from "@/lib/runtime-api";

class TestStorage implements Storage {
  private values = new Map<string, string>();
  get length() { return this.values.size; }
  clear() { this.values.clear(); }
  getItem(key: string) { return this.values.get(String(key)) ?? null; }
  key(index: number) { return [...this.values.keys()][index] ?? null; }
  removeItem(key: string) { this.values.delete(String(key)); }
  setItem(key: string, value: string) { this.values.set(String(key), String(value)); }
}

Object.defineProperty(window, "localStorage", { configurable: true, value: new TestStorage() });

vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://127.0.0.1:8000");
vi.stubEnv("NEXT_PUBLIC_RUNTIME_ENV", "testing");

Object.defineProperty(window, "matchMedia", {
  configurable: true,
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
  }),
});

beforeEach(() => { resetRuntimeIdentityForTests(); window.localStorage.clear(); });

afterEach(() => { cleanup(); resetRuntimeIdentityForTests(); });
Object.defineProperty(HTMLElement.prototype, "scrollTo", { value: () => undefined, configurable: true });
