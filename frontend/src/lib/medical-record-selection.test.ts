import { beforeEach, describe, expect, it } from "vitest";
import { resolveMedicalRecord } from "@/lib/medical-record-selection";

describe("medical collection selection", () => {
  beforeEach(() => window.sessionStorage.clear());

  it("does not silently restore an old collection when several are populated", () => {
    window.sessionStorage.setItem("documind-medical-active-record", "collection-old");
    const records = [
      { record_id: "collection-old", report_count: 3, document_count: 3 },
      { record_id: "collection-new", report_count: 1, document_count: 1 },
    ];
    expect(resolveMedicalRecord(records)).toBe("");
  });

  it("selects the only populated collection without merging empty collections", () => {
    const records = [
      { record_id: "collection-populated", report_count: 3, document_count: 3 },
      { record_id: "collection-empty", report_count: 0, document_count: 0 },
    ];
    expect(resolveMedicalRecord(records)).toBe("collection-populated");
  });
});
