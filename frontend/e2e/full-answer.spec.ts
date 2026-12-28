import { expect, test } from "@playwright/test";
import { CASE, openAs } from "./helpers";

test("the confirmation panel includes the final instruction of a long reply", async ({ page }) => {
  const id = CASE.awaitingConfirmation;
  const full = "Review the transaction history. ".repeat(55) + "Use the corrected ledger export instead.";
  await page.route(`**/api/cases/${id}`, async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    // Another flow may already have closed the shared example. This fixture models a pending answer.
    data.case.status = "awaiting_validation";
    data.case.confirmed_by = null;
    data.case.confirmed_at = null;
    data.to_confirm = { text: full.slice(0, 1498) + " …", full_text: full, version: "sample" };
    await route.fulfill({ response, json: data });
  });
  try {
    await openAs(page, "riya", `/cases/${id}`);
    await expect(page.getByRole("group", { name: "Answer to confirm" })).toContainText(full);
  } finally {
    await page.unrouteAll({ behavior: "wait" });
  }
});
