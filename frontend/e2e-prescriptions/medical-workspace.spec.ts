import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { expect, test } from "@playwright/test";

const apiUrl = "http://127.0.0.1:8038";
const evidenceDir = process.env.DOCUMIND_MILESTONE_B_EVIDENCE_DIR ?? process.env.MEDICAL_WORKSPACE_EVIDENCE_ROOT ?? "/private/tmp/documind-medical-milestone-a";

function syntheticPdf(text: string): Buffer {
  const escaped = text.replaceAll("\\", "\\\\").replaceAll("(", "\\(").replaceAll(")", "\\)");
  const lines = escaped.split("\n");
  const stream = `BT /F1 9 Tf 55 760 Td 11 TL ${lines.map((line) => `(${line}) Tj T*`).join(" ")} ET\n`;
  const objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${Buffer.byteLength(stream, "ascii")} >>\nstream\n${stream}endstream`];
  let body = "%PDF-1.4\n"; const offsets = [0];
  for (const [index, object] of objects.entries()) { offsets.push(Buffer.byteLength(body, "ascii")); body += `${index + 1} 0 obj\n${object}\nendobj\n`; }
  const xref = Buffer.byteLength(body, "ascii"); body += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets.slice(1)) body += `${String(offset).padStart(10, "0")} 00000 n \n`;
  body += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(body, "ascii");
}

const labText = (date: string, value: string, specimen: string, method = "enzymatic") => [
  "Synthetic laboratory report", "Category: laboratory", `Report date: ${date}`,
  `Sodium: ${value} mmol/L (Reference range: 135-145 mmol/L); Specimen: ${specimen}; Method: ${method}; Fasting: fasting; Collected at: ${date}T08:00:00+00:00; Conditions: none documented`,
].join("\n");

const rxText = ["Prescription date: 2026-02-14", "Prescriber: Dr. Fictional Example",
  "Medicine: Fictional Compound Alpha", "Strength: 24 mg/capsule", "Dose: 1 capsule", "Form: capsule", "Route: oral",
  "Frequency: once each fictional morning", "Duration: 5 days", "Instructions: Take with the fictional morning meal.",
  "Medicine: Fictional Compound Beta", "Strength: missing", "Dose: 2 mL", "Form: liquid", "Route: missing",
  "Frequency: twice daily", "Duration: missing", "Instructions: Store upright. No other medicine instructions apply."].join("\n");

test("unified synthetic Medical workspace ingests, classifies, scopes and summarizes a patient journey", async ({ page, browser }) => {
  test.setTimeout(300_000);
  const errors: string[] = [];
  let duplicateConflictExpected = false;
  let duplicateConflictSeen = false;
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error" && !(duplicateConflictExpected && message.text().includes("409 (Conflict)"))) errors.push(message.text());
  });
  page.on("response", (response) => {
    if (duplicateConflictExpected && response.status() === 409 && response.url().includes("/api/medical/documents/upload-to-record")) duplicateConflictSeen = true;
  });
  const runtimeResponse = await page.request.get(`${apiUrl}/api/runtime`);
  expect(runtimeResponse.ok()).toBe(true);
  const runtime = await runtimeResponse.json() as { environment: string; isolated: boolean; rag_enabled: boolean; runtime_id: string };
  expect(runtime).toMatchObject({ environment: "testing", isolated: true, rag_enabled: false });
  await mkdir(evidenceDir, { recursive: true });

  await page.goto("/");
  await page.getByRole("button", { name: "Create an account" }).click();
  const username = `synthetic-medical-${randomUUID().slice(0, 10)}`;
  const password = `Synthetic-Medical-${randomUUID()}!`;
  await page.getByLabel("Username").fill(username);
  await page.locator("#auth-password").fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await expect(page.getByRole("link", { name: "Overview" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Medical Assistant pages" }).getByRole("link")).toHaveCount(5);

  await page.getByRole("link", { name: "My Documents" }).click();
  const workspace = page.locator(".medical-document-intake");
  await workspace.getByRole("button", { name: "Create synthetic record" }).click();
  await expect(workspace.getByRole("combobox", { name: "Medical record for uploads" })).toHaveValue(/.+/);

  const docxPath = join(evidenceDir, "synthetic-medical-summary.docx");
  execFileSync(resolve(process.cwd(), "../.venv/bin/python"), ["-c",
    "from docx import Document; import sys; d=Document(); d.add_heading('Synthetic medical summary', level=1); d.add_paragraph(sys.argv[2]); d.save(sys.argv[1])",
    docxPath, "Fictional follow-up notes retained as source text only. No diagnosis is asserted."], { stdio: "ignore" });
  const docx = await readFile(docxPath);
  const files = [
    { name: "synthetic-lab-results-april.txt", mimeType: "text/plain", buffer: Buffer.from(labText("2026-04-10", "139", "serum")) },
    { name: "synthetic-lab-results-may.txt", mimeType: "text/plain", buffer: Buffer.from(labText("2026-05-10", "142", "serum")) },
    { name: "synthetic-lab-history-june.txt", mimeType: "text/plain", buffer: Buffer.from(labText("2026-06-10", "151", "urine")) },
    { name: "synthetic-rx-prescription.txt", mimeType: "text/plain", buffer: Buffer.from(rxText) },
    { name: "synthetic-medical-summary.docx", mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer: docx },
    { name: "uncertain-mixed-source.pdf", mimeType: "application/pdf", buffer: syntheticPdf("Synthetic mixed source. Category requires human selection. No patient facts are asserted.") },
  ];
  const uploadBatchStarted = performance.now();
  await workspace.locator('input[type="file"]').setInputFiles(files);
  await expect(workspace.getByRole("combobox", { name: "Document type for uncertain-mixed-source.pdf" })).toHaveValue("");
  await workspace.getByRole("combobox", { name: "Document type for uncertain-mixed-source.pdf" }).selectOption("other");
  await workspace.getByRole("button", { name: "Upload documents", exact: true }).click();
  await expect(workspace.getByRole("status")).toContainText("added", { timeout: 120_000 });

  const savedRows = workspace.locator(".medical-unified-document-list article");
  await expect(savedRows).toHaveCount(6, { timeout: 120_000 });
  for (const filename of files.map((file) => file.name)) {
    await expect(savedRows.filter({ hasText: filename })).toContainText("ready", { timeout: 120_000 });
  }
  const uploadBatchElapsedMs = Math.round(performance.now() - uploadBatchStarted);

  const ownerRecords = await page.evaluate(async ({ apiUrl, runtimeId }) => {
    const response = await fetch(`${apiUrl}/api/medical/laboratory/records`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    return (await response.json() as { records: Array<{ record_id: string }> }).records;
  }, { apiUrl, runtimeId: runtime.runtime_id });
  expect(ownerRecords).toHaveLength(1);
  const recordId = ownerRecords[0].record_id;
  const workspaceRows = await page.evaluate(async ({ apiUrl, runtimeId, recordId }) => {
    const response = await fetch(`${apiUrl}/api/medical/documents/workspace?record_id=${recordId}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    return (await response.json() as { documents: Array<{ document_id: string; original_filename: string; classification: string; report_id: string | null; prescription_id: string | null }> }).documents;
  }, { apiUrl, runtimeId: runtime.runtime_id, recordId });
  expect(workspaceRows).toHaveLength(6);
  expect(workspaceRows.filter((item) => item.classification === "laboratory")).toHaveLength(3);
  expect(workspaceRows.filter((item) => item.classification === "prescription")).toHaveLength(1);
  expect(workspaceRows.filter((item) => item.classification === "visit_note" || item.classification === "other")).toHaveLength(2);

  const labReports = await page.evaluate(async ({ apiUrl, runtimeId }) => {
    const response = await fetch(`${apiUrl}/api/medical/reports`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    return (await response.json() as { reports: Array<{ report_id: string; source_document_id: string; model_calls: number }> }).reports;
  }, { apiUrl, runtimeId: runtime.runtime_id });
  expect(labReports).toHaveLength(5);
  const labDocs = workspaceRows.filter((item) => item.classification === "laboratory");
  const aprilLab = labDocs.find((item) => item.original_filename.includes("april"));
  const juneLab = labDocs.find((item) => item.original_filename.includes("june"));
  expect(aprilLab).toBeDefined();
  expect(juneLab).toBeDefined();
  for (const doc of labDocs) {
    const report = labReports.find((entry) => entry.source_document_id === doc.document_id);
    if (report) expect(report.model_calls).toBe(0);
  }

  await workspace.locator('input[type="file"]').setInputFiles(files[0]);
  duplicateConflictExpected = true;
  await workspace.getByRole("button", { name: "Upload documents", exact: true }).click();
  await expect(workspace.getByRole("status")).toContainText("This report has already been uploaded.");
  duplicateConflictExpected = false;
  expect(duplicateConflictSeen).toBe(true);
  await expect(workspace.locator(".medical-unified-document-list article")).toHaveCount(6);

  const aprilReportId = labReports.find((item) => item.source_document_id === aprilLab?.document_id)?.report_id ?? "";
  const juneReportId = labReports.find((item) => item.source_document_id === juneLab?.document_id)?.report_id ?? "";
  const detail = await page.evaluate(async ({ apiUrl, runtimeId, reportId }) => {
    const response = await fetch(`${apiUrl}/api/medical/reports/${reportId}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    return response.json() as Promise<{ model_calls: number; actual_provider_input_tokens: number | null; output_tokens: number | null; inference_duration_ms: number; text_extraction_duration_ms: number; total_processing_duration_ms: number; observations: Array<{ comparison_outcome: string }> }>;
  }, { apiUrl, runtimeId: runtime.runtime_id, reportId: aprilReportId });
  expect(detail.model_calls).toBe(0);
  expect(detail.actual_provider_input_tokens).toBeNull();
  expect(detail.output_tokens).toBeNull();
  expect(detail.inference_duration_ms).toBe(0);
  expect(detail.observations[0]?.comparison_outcome).toBe("within_supplied_range");
  const processingMetrics = await page.evaluate(async ({ apiUrl, runtimeId, reportIds }) => Promise.all(reportIds.map(async (reportId) => {
    const response = await fetch(`${apiUrl}/api/medical/reports/${reportId}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const report = await response.json() as { source_filename: string; model_calls: number; text_extraction_duration_ms: number; inference_duration_ms: number; total_processing_duration_ms: number };
    return { model_calls: report.model_calls, text_extraction_duration_ms: report.text_extraction_duration_ms,
      inference_duration_ms: report.inference_duration_ms, total_processing_duration_ms: report.total_processing_duration_ms };
  })), { apiUrl, runtimeId: runtime.runtime_id, reportIds: [aprilReportId,
    labReports.find((item) => workspaceRows.some((doc) => doc.original_filename.includes("may") && doc.document_id === item.source_document_id))?.report_id ?? ""] });
  await writeFile(join(evidenceDir, "medical-milestone-a-processing-metrics.json"), JSON.stringify({
    method: "one six-file synthetic batch; Playwright wall time from selection through all six ready rows; backend times are persisted processing durations",
    upload_batch_elapsed_ms: uploadBatchElapsedMs,
    reports: processingMetrics.map((metric, index) => ({ filename: index === 0 ? "synthetic-lab-results-april.txt" : "synthetic-lab-results-may.txt", ...metric })),
  }, null, 2));
  const outOfRangeDetail = await page.evaluate(async ({ apiUrl, runtimeId, reportId }) => {
    const response = await fetch(`${apiUrl}/api/medical/reports/${reportId}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    return response.json() as Promise<{ observations: Array<{ comparison_outcome: string }> }>;
  }, { apiUrl, runtimeId: runtime.runtime_id, reportId: juneReportId });
  expect(outOfRangeDetail.observations[0]?.comparison_outcome).toBe("above_supplied_range");

  const comparison = await page.evaluate(async ({ apiUrl, runtimeId, recordId, reports }) => {
    const session = await fetch(`${apiUrl}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const { csrf_token: csrf } = await session.json() as { csrf_token: string };
    const headers = { "Content-Type": "application/json", "X-DocuMind-Runtime-ID": runtimeId, "X-DocuMind-CSRF": csrf };
    for (const { reportId, specimen, date } of reports) {
      const response = await fetch(`${apiUrl}/api/medical/reports/${reportId}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
      const report = await response.json() as { observations: Array<{ observation_id: string; evidence: Array<{ evidence_id: string; original_extracted_text: string }> }> };
      const observation = report.observations[0];
      const evidence = observation.evidence[0];
      const confirmed = await fetch(`${apiUrl}/api/medical/observations/${observation.observation_id}/confirm`, { method: "POST", credentials: "include", headers });
      if (!confirmed.ok) throw new Error(`Synthetic observation confirmation failed: ${confirmed.status}`);
      const values: Array<[string, string, string]> = [
        ["specimen", specimen, evidence.original_extracted_text],
        ["measurement_method", "enzymatic", evidence.original_extracted_text],
        ["fasting_state", "fasting", evidence.original_extracted_text],
        ["collected_at", `${date}T08:00:00+00:00`, evidence.original_extracted_text],
        ["documented_conditions", "none documented", evidence.original_extracted_text],
      ];
      for (const [contextKey, value, sourceText] of values) {
        const path = `${apiUrl}/api/medical/records/${recordId}/observations/${observation.observation_id}/context/${contextKey}`;
        const saved = await fetch(path, { method: "PUT", credentials: "include", headers, body: JSON.stringify({ context_key: contextKey, state: "present", value, origin: "source_document", evidence_id: evidence.evidence_id, source_text: sourceText, reason: null }) });
        if (!saved.ok) throw new Error(`Synthetic ${contextKey} evidence save failed: ${saved.status} ${(await saved.text()).slice(0, 180)}`);
        const reviewed = await fetch(`${path}/confirm`, { method: "POST", credentials: "include", headers });
        if (!reviewed.ok) throw new Error(`Synthetic ${contextKey} confirmation failed: ${reviewed.status}`);
      }
    }
    const params = new URLSearchParams({ report_id_a: reports[0].reportId, report_id_b: reports[1].reportId });
    const compatible = await fetch(`${apiUrl}/api/medical/history/records/${recordId}/compare?${params}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const compatibleBody = await compatible.json() as { comparison: { entries: Array<{ status: string; delta_later_minus_earlier: string | null }> } };
    const incompatibleParams = new URLSearchParams({ report_id_a: reports[0].reportId, report_id_b: reports[2].reportId });
    const incompatible = await fetch(`${apiUrl}/api/medical/history/records/${recordId}/compare?${incompatibleParams}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const incompatibleBody = await incompatible.json() as { comparison: { entries: Array<{ status: string; delta_later_minus_earlier: string | null }> } };
    return { compatible: compatibleBody.comparison.entries[0], incompatible: incompatibleBody.comparison.entries[0] };
  }, {
    apiUrl, runtimeId: runtime.runtime_id, recordId,
    reports: [
      { reportId: aprilReportId, specimen: "serum", date: "2026-04-10" },
      { reportId: labReports.find((item) => workspaceRows.some((doc) => doc.original_filename.includes("may") && doc.document_id === item.source_document_id))?.report_id ?? "", specimen: "serum", date: "2026-05-10" },
      { reportId: juneReportId, specimen: "urine", date: "2026-06-10" },
    ],
  });
  expect(comparison.compatible.status).toBe("compatible_measurement_context");
  expect(comparison.compatible.delta_later_minus_earlier).toBe("3");
  expect(comparison.incompatible.status).toBe("incompatible_measurement_context");
  expect(comparison.incompatible.delta_later_minus_earlier).toBeNull();

  await page.getByRole("link", { name: "Overview" }).click();
  const patientSummary = page.locator(".medical-patient-summary");
  await expect(patientSummary).toContainText("Sodium: 142 mmol/L");
  await expect(patientSummary).toContainText("difference from previous: 3");
  await expect(patientSummary).not.toContainText("Fictional Compound Alpha");
  await page.screenshot({ path: join(evidenceDir, "patient-summary-before-corrections.png"), fullPage: false });

  const mayLab = labDocs.find((item) => item.original_filename.includes("may"));
  const rxDocument = workspaceRows.find((item) => item.classification === "prescription");
  expect(mayLab?.report_id).toBeTruthy();
  expect(rxDocument?.prescription_id).toBeTruthy();
  const extractionCalls = await page.evaluate(async ({ apiUrl, runtimeId, recordId, prescriptionId }) => {
    const response = await fetch(`${apiUrl}/api/medical/prescriptions/${prescriptionId}?record_id=${recordId}`, {
      credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId },
    });
    const body = await response.json() as { prescription: { extraction_diagnostics: { model_calls: number } } };
    return body.prescription.extraction_diagnostics.model_calls;
  }, { apiUrl, runtimeId: runtime.runtime_id, recordId, prescriptionId: rxDocument?.prescription_id ?? "" });
  expect(extractionCalls).toBe(0);
  const labCorrection = await page.evaluate(async ({ apiUrl, runtimeId, reportId }) => {
    const sessionResponse = await fetch(`${apiUrl}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const session = await sessionResponse.json() as { csrf_token: string };
    const reportResponse = await fetch(`${apiUrl}/api/medical/reports/${reportId}`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const report = await reportResponse.json() as { observations: Array<{ observation_id: string }> };
    const observationId = report.observations[0]?.observation_id;
    if (!observationId) throw new Error("Synthetic May observation was not found.");
    const response = await fetch(`${apiUrl}/api/medical/observations/${observationId}/correct`, {
      method: "POST", credentials: "include",
      headers: { "Content-Type": "application/json", "X-DocuMind-Runtime-ID": runtimeId, "X-DocuMind-CSRF": session.csrf_token },
      body: JSON.stringify({ analyte_name: "Sodium", measurement_text: "143 mmol/L", numeric_value: "143",
        qualitative_term: null, unit_state: "present", unit_text: "mmol/L", reason: "Synthetic owner review correction" }),
    });
    if (!response.ok) throw new Error(`Synthetic laboratory correction failed: ${response.status} ${(await response.text()).slice(0, 160)}`);
    window.dispatchEvent(new Event("documind:medical-observations-changed"));
    return response.json() as Promise<{ confirmation_state: string }>;
  }, { apiUrl, runtimeId: runtime.runtime_id, reportId: mayLab?.report_id ?? "" });
  expect(labCorrection.confirmation_state).toBe("corrected");
  await expect(patientSummary).toContainText("Sodium: 143 mmol/L");
  await expect(patientSummary.getByText("Sodium: 142 mmol/L", { exact: true })).not.toBeVisible();
  await expect(patientSummary).toContainText("No eligible compatible historical difference is available.");
  await expect(patientSummary).not.toContainText("difference from previous: 3");
  await expect(patientSummary).not.toContainText("difference from previous: 4");
  await page.screenshot({ path: join(evidenceDir, "patient-summary-after-lab-correction.png"), fullPage: false });

  const deleteLabResult = await page.evaluate(async ({ apiUrl, runtimeId, documentId }) => {
    const sessionResponse = await fetch(`${apiUrl}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const session = await sessionResponse.json() as { csrf_token: string };
    const response = await fetch(`${apiUrl}/api/medical/documents/${documentId}`, {
      method: "DELETE", credentials: "include",
      headers: { "X-DocuMind-Runtime-ID": runtimeId, "X-DocuMind-CSRF": session.csrf_token },
    });
    if (!response.ok) throw new Error(`Synthetic document deletion failed: ${response.status}`);
    window.dispatchEvent(new Event("documind:medical-documents-changed"));
    return response.status;
  }, { apiUrl, runtimeId: runtime.runtime_id, documentId: juneLab?.document_id ?? "" });
  expect(deleteLabResult).toBe(204);
  await expect(patientSummary).not.toContainText("Sodium: 151 mmol/L");
  await expect(patientSummary).not.toContainText("synthetic-lab-history-june.txt");

  await page.getByRole("link", { name: "My Medicines" }).click();
  await page.getByRole("button", { name: /synthetic-rx-prescription\.txt/ }).click();
  const medicineSummary = page.getByRole("region", { name: "Patient summary for medicine candidate 1" });
  await expect(medicineSummary.getByText("Verified generic identity is unavailable; it is not inferred from the recorded name.", { exact: true })).toBeVisible({ timeout: 30_000 });
  await expect(medicineSummary).toContainText("Verified general uses are unavailable.");
  await expect(medicineSummary).toContainText("Verified general precautions are unavailable.");
  const reviewedMedicine = page.locator(".medical-prescription-medicine").first();
  await reviewedMedicine.getByRole("button", { name: "Confirm reviewed fields" }).click();
  await expect(reviewedMedicine).toContainText("confirmed");
  await reviewedMedicine.getByRole("combobox", { name: "Correction field for candidate 1" }).selectOption("frequency");
  await reviewedMedicine.getByLabel("Corrected value").fill("once each synthetic evening");
  await reviewedMedicine.getByLabel("Reason").fill("Synthetic patient review correction");
  await reviewedMedicine.getByRole("button", { name: "Save correction" }).click();
  await expect(reviewedMedicine).toContainText("user supplied");
  await expect(reviewedMedicine).toContainText("corrected");
  await page.getByRole("link", { name: "Overview" }).click();
  await expect(patientSummary).toContainText("Sodium: 143 mmol/L");
  await expect(patientSummary.getByText("Sodium: 142 mmol/L", { exact: true })).not.toBeVisible();
  await expect(patientSummary).toContainText("No eligible compatible historical difference is available.");
  await expect(patientSummary).not.toContainText("difference from previous: 3");
  await expect(patientSummary).not.toContainText("difference from previous: 4");
  await expect(patientSummary).toContainText("Fictional Compound Alpha");
  await expect(patientSummary).toContainText("once each synthetic evening");
  await expect(patientSummary.getByText("once each fictional morning", { exact: true })).not.toBeVisible();
  await expect(patientSummary).toContainText("1 capsule");
  await expect(patientSummary).toContainText("5 source references");
  const compatibleHistory = patientSummary.locator("section").filter({ hasText: "Compatible historical differences" });
  await expect(compatibleHistory.locator("li")).toHaveCount(0);
  await expect(compatibleHistory).not.toContainText("synthetic-lab-history-june.txt");
  await page.screenshot({ path: join(evidenceDir, "patient-summary-after-corrections-confirmation.png"), fullPage: false });

  await page.getByRole("link", { name: "My Medicines" }).click();
  await page.getByRole("button", { name: /synthetic-rx-prescription\.txt/ }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator(".medical-prescriptions-workspace").getByRole("button", { name: "Delete prescription" }).click();
  await expect(page.locator(".medical-prescriptions-workspace")).toContainText("Prescription entry and source file deleted.");
  await page.getByRole("link", { name: "Overview" }).click();
  await expect(patientSummary).not.toContainText("Fictional Compound Alpha");
  await expect(patientSummary).not.toContainText("once each synthetic evening");
  await expect(patientSummary).not.toContainText("synthetic-rx-prescription.txt");
  await page.screenshot({ path: join(evidenceDir, "patient-summary-after-deletions.png"), fullPage: false });

  await page.getByRole("link", { name: "Health Timeline" }).click();
  await expect(page.locator(".medical-history-workspace")).toBeVisible();

  const owner2 = await browser.newContext();
  const secondPage = await owner2.newPage();
  await secondPage.goto("/");
  await secondPage.getByRole("button", { name: "Create an account" }).click();
  await secondPage.getByLabel("Username").fill(`synthetic-medical-${randomUUID().slice(0, 10)}`);
  await secondPage.locator("#auth-password").fill(`Synthetic-Medical-${randomUUID()}!`);
  await secondPage.getByRole("button", { name: "Create account" }).click();
  await secondPage.getByRole("link", { name: "Medical Assistant" }).click();
  await secondPage.getByRole("link", { name: "My Documents" }).click();
  await expect(secondPage.locator(".medical-unified-document-list article")).toHaveCount(0);
  await owner2.close();

  await page.getByRole("link", { name: "Overview" }).click();
  await expect(page.locator(".medical-overview-cards")).toBeVisible();
  await page.getByLabel("Interface language").selectOption("te");
  await expect(page.getByRole("link", { name: "నా పత్రాలు" })).toBeVisible();
  await page.getByLabel("ఇంటర్‌ఫేస్ భాష").selectOption("en", { timeout: 10_000 });
  await page.locator(".preview-scroll").evaluate((element) => { element.scrollTop = 0; });
  await expect(page.getByRole("heading", { name: "Understand your health information" })).toBeVisible();
  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await page.screenshot({ path: join(evidenceDir, "medical-milestone-a-overview-dark.png"), fullPage: true, animations: "disabled" });
  await page.getByRole("button", { name: "Switch to light theme" }).click();
  await page.screenshot({ path: join(evidenceDir, "medical-milestone-a-overview-light.png"), fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 375, height: 812 });
  await page.screenshot({ path: join(evidenceDir, "medical-milestone-a-mobile-375.png"), fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator(".account-menu summary").click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await page.getByLabel("Username").fill(username);
  await page.locator("#auth-password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.locator(".account-menu summary")).toContainText(username);
  await expect(page.getByRole("navigation", { name: "Medical Assistant pages" }).getByRole("link")).toHaveCount(5);
  expect(errors).toEqual([]);
});
