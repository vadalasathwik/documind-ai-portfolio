import { expect, test, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";

const apiUrl = process.env.DOCUMIND_MEDICAL_API_URL!;

async function createAccount(page: Page, prefix: string): Promise<void> {
  await page.goto("/");
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`${prefix}-${randomUUID().slice(0, 12)}`);
  await page.locator("#auth-password").fill(`Synthetic-${randomUUID()}!`);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
}

async function sessionHeaders(page: Page): Promise<Record<string, string>> {
  const runtime = await page.request.get(`${apiUrl}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
  const session = await page.request.get(`${apiUrl}/api/auth/session`, {
    headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id },
  }).then((response) => response.json()) as { csrf_token: string };
  return {
    Origin: new URL(page.url()).origin,
    "X-DocuMind-Runtime-ID": runtime.runtime_id,
    "X-DocuMind-CSRF": session.csrf_token,
  };
}

async function uploadText(page: Page, name: string, text: string, category: "laboratory" | "prescription"): Promise<void> {
  const input = page.locator('input[type="file"]');
  await input.setInputFiles({ name, mimeType: "text/plain", buffer: Buffer.from(text, "utf8") });
  await page.getByLabel(`Document type for ${name}`).selectOption(category);
  await page.getByRole("button", { name: "Upload documents", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: name })).toContainText("saved for processing", { timeout: 60_000 });
  await expect(page.locator(".medical-library-row").filter({ hasText: name })).toContainText("Extracted", { timeout: 120_000 });
}

test("synthetic Medical journey keeps labs, prescription review, Ask AI, summary and owner scope aligned", async ({ page, browser }) => {
  test.setTimeout(600_000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  const runtime = await page.request.get(`${apiUrl}/api/runtime`).then((response) => response.json()) as Record<string, unknown>;
  expect(runtime).toMatchObject({ environment: "testing", isolated: true, rag_enabled: true });
  await createAccount(page, "synthetic-medical-closure");
  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await expect(page.getByText("SYNTHETIC DEVELOPMENT · LIMITED", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Medical Assistant pages" }).getByRole("link")).toHaveCount(3);
  await page.getByRole("link", { name: "Documents", exact: true }).click();
  await page.getByRole("button", { name: "Create synthetic record" }).click();
  await expect(page.getByText(/new uploads and questions use this collection only/i)).toBeVisible();

  const labA = [
    "Synthetic laboratory report", "Report date: 2026-04-10",
    "Sodium: 139 mmol/L (reference interval 135-145 mmol/L; specimen: serum; method: enzymatic; fasting state: fasting; collected at: 2026-04-10T08:00:00+00:00; documented conditions: no additional conditions reported).",
  ].join("\n");
  const labB = [
    "Synthetic laboratory report", "Report date: 2026-05-10",
    "Sodium: 142 mmol/L (reference interval 135-145 mmol/L; specimen: serum; method: enzymatic; fasting state: fasting; collected at: 2026-05-10T08:00:00+00:00; documented conditions: no additional conditions reported).",
  ].join("\n");
  const prescription = [
    "Prescription date: 2026-05-11", "Prescriber: Dr. Fictional Example",
    "Medicine: Fictional Compound Alpha", "Strength: 24 mg/capsule", "Dose: 1 capsule", "Form: capsule",
    "Route: oral", "Frequency: once each fictional morning", "Duration: 5 days",
    "Instructions: Take with the fictional morning meal. These values are synthetic test data only.",
  ].join("\n");
  await uploadText(page, "synthetic-lab-a.txt", labA, "laboratory");
  await uploadText(page, "synthetic-lab-b.txt", labB, "laboratory");
  await uploadText(page, "synthetic-prescription.txt", prescription, "prescription");

  const headers = await sessionHeaders(page);
  const documents = await page.request.get(`${apiUrl}/api/medical/documents/workspace`, { headers })
    .then((response) => response.json()) as { documents: Array<{ document_id: string; record_id: string; original_filename: string; report_id: string | null; prescription_id: string | null }> };
  expect(documents.documents).toHaveLength(3);
  expect(new Set(documents.documents.map((item) => item.record_id)).size).toBe(1);
  const recordId = documents.documents[0].record_id;
  const reports = await page.request.get(`${apiUrl}/api/medical/reports`, { headers })
    .then((response) => response.json()) as { reports: Array<{ report_id: string; source_document_id: string }> };
  const labADocument = documents.documents.find((item) => item.original_filename === "synthetic-lab-a.txt")!;
  const labBDocument = documents.documents.find((item) => item.original_filename === "synthetic-lab-b.txt")!;
  const reportA = reports.reports.find((item) => item.source_document_id === labADocument.document_id)!;
  const reportB = reports.reports.find((item) => item.source_document_id === labBDocument.document_id)!;
  expect(reportA).toBeTruthy();
  expect(reportB).toBeTruthy();

  const compatibility = await page.evaluate(async ({ base, headers, recordId, reportIds }) => {
    const header = { ...headers, "Content-Type": "application/json" };
    for (const [reportId, specimen, date] of reportIds) {
      const detail = await fetch(`${base}/api/medical/reports/${reportId}`, { credentials: "include", headers });
      const report = await detail.json() as { observations: Array<{ observation_id: string; evidence: Array<{ evidence_id: string; original_extracted_text: string }> }> };
      const observation = report.observations[0];
      const evidence = observation.evidence[0];
      const confirmed = await fetch(`${base}/api/medical/observations/${observation.observation_id}/confirm`, {
        method: "POST", credentials: "include", headers: header,
      });
      if (!confirmed.ok) throw new Error(`synthetic observation confirmation failed: ${confirmed.status}`);
      const values: Array<[string, string]> = [
        ["specimen", specimen], ["measurement_method", "enzymatic"], ["fasting_state", "fasting"],
        ["collected_at", `${date}T08:00:00+00:00`], ["documented_conditions", "No additional conditions reported"],
      ];
      for (const [key, value] of values) {
        const url = `${base}/api/medical/records/${recordId}/observations/${observation.observation_id}/context/${key}`;
        const saved = await fetch(url, { method: "PUT", credentials: "include", headers: header,
          body: JSON.stringify({ context_key: key, state: "present", value, origin: "source_document",
            evidence_id: evidence.evidence_id, source_text: evidence.original_extracted_text, reason: null }) });
        if (!saved.ok) throw new Error(`synthetic ${key} evidence save failed: ${saved.status}`);
        const reviewed = await fetch(`${url}/confirm`, { method: "POST", credentials: "include", headers: header });
        if (!reviewed.ok) throw new Error(`synthetic ${key} confirmation failed: ${reviewed.status}`);
      }
    }
    const comparisonUrl = new URL(`${base}/api/medical/history/records/${recordId}/compare`);
    comparisonUrl.searchParams.set("report_id_a", reportIds[0][0]);
    comparisonUrl.searchParams.set("report_id_b", reportIds[1][0]);
    const response = await fetch(comparisonUrl, { credentials: "include", headers });
    const body = await response.json() as { comparison: { entries: Array<{ status: string; delta_later_minus_earlier: string | null }> } };
    return { status: response.status, entry: body.comparison.entries[0] };
  }, { base: apiUrl, headers, recordId, reportIds: [
    [reportA.report_id, "serum", "2026-04-10"], [reportB.report_id, "serum", "2026-05-10"],
  ] as [string, string, string][] });
  expect(compatibility).toMatchObject({ status: 200, entry: { status: "compatible_measurement_context", delta_later_minus_earlier: "3" } });

  const prescriptions = await page.request.get(`${apiUrl}/api/medical/prescriptions?record_id=${recordId}`, { headers })
    .then((response) => response.json()) as { prescriptions: Array<{ prescription_id: string; medications: Array<{ medication_candidate_id: string }> }> };
  expect(prescriptions.prescriptions).toHaveLength(1);
  const prescriptionRecord = prescriptions.prescriptions[0];
  const medication = prescriptionRecord.medications[0];
  expect(medication).toBeTruthy();
  const reviewedFields = ["original_medicine_name", "strength", "prescribed_dose", "dosage_form", "route", "frequency", "duration", "explicit_start_date", "explicit_end_date", "doctor_instructions"];
  const confirmed = await page.request.post(`${apiUrl}/api/medical/prescriptions/${prescriptionRecord.prescription_id}/medications/${medication.medication_candidate_id}/confirm?record_id=${recordId}`, {
    headers, data: { reviewed_fields: reviewedFields },
  });
  expect(confirmed.ok(), `medication confirmation returned ${confirmed.status()}: ${await confirmed.text()}`).toBeTruthy();
  const corrected = await page.request.put(`${apiUrl}/api/medical/prescriptions/${prescriptionRecord.prescription_id}/medications/${medication.medication_candidate_id}?record_id=${recordId}`, {
    headers, data: { field_name: "frequency", value: "once each synthetic evening", reason: "Synthetic review correction" },
  });
  expect(corrected.ok()).toBeTruthy();

  await page.getByRole("link", { name: "Health Summary", exact: true }).click();
  const summary = page.locator(".medical-patient-summary");
  await expect(summary).toContainText("Sodium: 142 mmol/L");
  await expect(summary).toContainText("Fictional Compound Alpha");
  await expect(summary).toContainText("once each synthetic evening");
  await page.reload();
  await page.getByRole("link", { name: "Health Summary", exact: true }).click();
  await expect(summary).toContainText("Sodium: 142 mmol/L");

  await page.getByRole("link", { name: "Ask AI", exact: true }).click();
  const prepareDocuments = page.getByRole("button", { name: "Prepare documents for questions" });
  if (await prepareDocuments.isVisible().catch(() => false)) await prepareDocuments.click();
  await expect(page.locator(".medical-chat-index-status")).toContainText("3 documents are ready for questions.", { timeout: 180_000 });
  await page.locator("#medical-question").fill("What sodium value is listed in synthetic laboratory report A?");
  await page.getByRole("button", { name: "Send question" }).click();
  const answer = page.locator("article.medical-chat-message.assistant").last();
  await expect(answer).toContainText("140 mmol/L", { timeout: 60_000 });
  await expect(answer.getByRole("button", { name: /S\d+ · synthetic-lab-a\.txt/ })).toBeVisible();
  await page.reload();
  await page.getByRole("link", { name: "Ask AI", exact: true }).click();
  await page.getByRole("button", { name: "What sodium value is listed in synthetic laboratory report A?", exact: true }).click();
  await expect(page.locator("article.medical-chat-message.assistant").last()).toContainText("140 mmol/L");

  const ownerB = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  try {
    const secondPage = await ownerB.newPage();
    await createAccount(secondPage, "synthetic-medical-other-owner");
    const secondHeaders = await sessionHeaders(secondPage);
    const foreignDocument = await secondPage.request.get(`${apiUrl}/api/medical/documents/${labADocument.document_id}`, { headers: secondHeaders });
    expect(foreignDocument.status()).toBe(404);
    const foreignRecord = await secondPage.request.get(`${apiUrl}/api/medical/records/${recordId}/understanding`, { headers: secondHeaders });
    expect(foreignRecord.status()).toBe(404);
  } finally {
    await ownerB.close();
  }

  const errorsBeforeEnd = [...errors];
  expect(errorsBeforeEnd).toEqual([]);
});
