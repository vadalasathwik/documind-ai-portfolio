import { expect, test, waitForConversationReady } from "./test";

test("legacy browser history imports only after consent and remains recoverable after storage clear", async ({ page }, testInfo) => {
  const conversationId = "synthetic-legacy-conversation";
  const messageId = "synthetic-legacy-message";
  const conversation = {
    id: conversationId,
    title: "Synthetic legacy history",
    nodes: {
      [messageId]: {
        id: messageId,
        parentId: null,
        conversationId,
        role: "user",
        content: "Synthetic legacy question for import verification",
        createdAt: "2026-12-10T00:00:00.000Z",
        childIds: [],
        selectedChildId: null,
      },
    },
    rootMessageIds: [messageId],
    selectedRootId: messageId,
  };
  const envelope = {
    version: 1,
    savedAt: "2026-12-10T00:00:00.000Z",
    state: {
      general: { items: [conversation], activeId: conversationId, draft: "Synthetic retained draft" },
      document: { items: [], activeId: null, draft: "", selectedByConversation: {}, pendingAutoSelectByConversation: {}, mode: "auto", strategy: "hybrid", topK: 4 },
    },
  };
  await page.addInitScript(({ value, testId }: { value: typeof envelope; testId: string }) => {
    const marker = `documind-legacy-fixture-seeded-${testId}`;
    if (sessionStorage.getItem(marker) !== "true") {
      localStorage.setItem("documind-conversations-v1", JSON.stringify(value));
      localStorage.removeItem("documind-conversations-import-state-v1");
      sessionStorage.setItem(marker, "true");
    }
  }, { value: envelope, testId: testInfo.testId });
  await page.goto("/general");

  await expect(page.getByRole("button", { name: "Import browser history" })).toBeVisible();
  const runtime = await page.request.get(`${process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002"}/api/runtime`);
  const headers = { "X-DocuMind-Runtime-ID": (await runtime.json() as { runtime_id: string }).runtime_id };
  const beforeImport = await page.request.get(`${process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002"}/api/conversations?assistant=general&limit=100`, { headers });
  expect((await beforeImport.json()).total).toBe(0);
  // Unassigned legacy drafts stay hidden until the user confirms import.
  await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toHaveValue("");

  await page.getByRole("button", { name: "Import browser history" }).click();
  await expect(page.getByTestId("conversation-storage-status")).toHaveAttribute("data-state", "ready");
  await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toHaveValue("Synthetic retained draft");
  await expect.poll(async () => {
    const response = await page.request.get(`${process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002"}/api/conversations?assistant=general&limit=100`, { headers });
    return (await response.json() as { total: number }).total;
  }).toBe(1);
  await expect(page.getByRole("heading", { name: "Synthetic legacy history" })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("documind-conversations-v1"))).toContain("Synthetic legacy question");

  await page.reload();
  await waitForConversationReady(page);
  await expect(page.getByRole("heading", { name: "Synthetic legacy history" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Import browser history" })).toHaveCount(0);
  const context = page.context();
  await page.close();
  const storageClearedPage = await context.newPage();
  await storageClearedPage.addInitScript(() => localStorage.clear());
  await storageClearedPage.goto("/general");
  await waitForConversationReady(storageClearedPage);
  await expect(storageClearedPage.getByRole("heading", { name: "Synthetic legacy history" })).toBeVisible();
  await storageClearedPage.close();
});
