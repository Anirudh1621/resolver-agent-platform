import { expect, test } from "@playwright/test";
import { CASE, openAs } from "./helpers";

// Serial on purpose: later tests rely on state earlier ones create (a merged PR, a moved ticket).
test.describe.configure({ mode: "serial" });

test("sign-in lists the personas and lands on the overview", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Choose a persona" })).toBeVisible();
  await page.getByRole("button", { name: /Priya Nair/ }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Priya");
  await expect(page.getByText("Active cases")).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /Admin/ })).toBeVisible();
});

test("a deep link opens a case on the requested tab", async ({ page }) => {
  await openAs(page, "priya", `/cases/${CASE.bugWithPr}?tab=fix`);
  await expect(page.getByRole("tab", { name: /Fix & PRs/ })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByText("Count SUCCESS payments by IST business day").first()).toBeVisible();
  await page.getByRole("tab", { name: /Activity/ }).click();
  await expect(page).toHaveURL(/tab=activity/);
  await expect(page.getByText("Lifecycle")).toBeVisible();
});

test("the fix tab separates passing tests from a verified outcome", async ({ page }) => {
  await openAs(page, "priya", `/cases/${CASE.bugWithPr}?tab=fix`);
  const evidence = page.getByLabel("Evidence for this attempt").first();
  await expect(evidence.getByText("Tests passed")).toBeVisible();
  await expect(evidence.getByText("Regression test proves the bug")).toBeVisible();
  await expect(evidence.getByText("Outcome verified")).toBeVisible();
  await expect(page.getByText("Evidence recorded by the platform")).toBeVisible();

  await page.goto(`/cases/${CASE.incompleteFix}?tab=fix`);
  await expect(page.getByLabel("Evidence for this attempt").getByText("Tests passed")).toBeVisible();
  await expect(page.getByText("Outcome not verified")).toBeVisible();
  await expect(page.getByText("Repair request blocked:")).toBeVisible();
  await expect(page.getByText("Remaining differences (examples)")).toBeVisible();
});

test("messages written by the seed script are not labelled as AI output", async ({ page }) => {
  await openAs(page, "priya", `/cases/${CASE.bugWithPr}`);
  await expect(page.getByText("Test fixture, no model").first()).toBeVisible();
  await expect(page.getByText("AI agent", { exact: true })).toHaveCount(0);
});

test("a requester confirms the answer, then can reopen the case", async ({ page }) => {
  await openAs(page, "riya", `/cases/${CASE.awaitingConfirmation}`);
  await expect(page.getByText("Did this solve your problem?")).toBeVisible();
  await page.getByRole("button", { name: "Yes, it's solved" }).click();
  await expect(page.getByText(/This case is resolved/)).toBeVisible();
  await page.getByRole("button", { name: "Reopen" }).click();
  await expect(page.getByRole("button", { name: "Reopen case" })).toBeDisabled(); // a reason is required
});

test("closing a case requires a reason", async ({ page }) => {
  await openAs(page, "priya", `/cases/${CASE.incompleteFix}?tab=work`);
  await page.getByRole("button", { name: "Close case" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Close case" })).toBeDisabled();
  await dialog.getByLabel(/Reason/).fill("Handled by the finance team");
  await expect(dialog.getByRole("button", { name: "Close case" })).toBeEnabled();
  await dialog.getByRole("button", { name: "Cancel" }).click();
});

test("a requester sees only their own cases and no admin area", async ({ page }) => {
  await openAs(page, "riya", "/cases");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: /Cases/ })).toBeVisible();
  await expect(nav.getByRole("link", { name: /Admin/ })).toHaveCount(0);
  await page.getByRole("tab", { name: /All/ }).click();
  await expect(page.getByText("The collection dashboard total for 2026-12-09").first()).toBeVisible();
  await expect(page.getByText("AI-drafted call summaries")).toHaveCount(0);
  await page.goto("/admin");
  await expect(page.getByText("No access")).toBeVisible();
  // The server is the authority, not the UI.
  const other = await page.request.get(`/api/cases/${CASE.prdForApproval}`, { headers: { "X-User-Id": "riya" } });
  expect([403, 404]).toContain(other.status());
  const faults = await page.request.post("/api/admin/faults", { headers: { "X-User-Id": "riya" }, data: { name: "llm_down", enabled: true } });
  expect(faults.status()).toBe(403);
});

test("an engineer merges the pull request from the approvals inbox", async ({ page }) => {
  await openAs(page, "dev", "/approvals");
  await expect(page.getByText("AP-1 · Merge pull request")).toBeVisible();
  await page.getByRole("button", { name: "Approve" }).first().click();
  await expect(page.getByText("AP-1 approved")).toBeVisible();
  await expect(page.getByText("Recently decided")).toBeVisible();
  await page.goto(`/cases/${CASE.bugWithPr}?tab=fix`);
  await expect(page.getByText("merged", { exact: true }).first()).toBeVisible();
});

test("the product manager settles a requirement conflict", async ({ page }) => {
  await openAs(page, "priya", "/approvals");
  await expect(page.getByText(/Requirement conflicts · 1/)).toBeVisible();
  await page.getByRole("button", { name: "Accept new" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Resolve conflict" }).click();
  await expect(page.getByText(/Requirement conflicts/)).toHaveCount(0);
  // The PRD approval for the other feature request is still waiting for this role.
  await expect(page.getByText("PRD approval").first()).toBeVisible();
});

test("tickets move by drag and drop and by the keyboard-friendly status menu", async ({ page }) => {
  await openAs(page, "priya", "/tickets");
  const inProgress = page.getByRole("region", { name: "In progress" });
  const done = page.getByRole("region", { name: "Done" });
  const first = page.locator("article", { hasText: "Update the helpline number" });
  await first.dragTo(inProgress);
  await expect(inProgress.locator("article", { hasText: "Update the helpline number" })).toBeVisible();

  const second = page.locator("article", { hasText: "Notify agents about the new helpline number" });
  await second.getByRole("combobox").click();
  await page.getByRole("option", { name: "Done" }).click();
  await expect(done.locator("article", { hasText: "Notify agents" })).toBeVisible();

  await page.reload();
  await expect(page.getByRole("region", { name: "In progress" }).locator("article", { hasText: "Update the helpline number" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Done" }).locator("article", { hasText: "Notify agents" })).toBeVisible();
});

test("the command palette finds a case and opens it", async ({ page }) => {
  await openAs(page, "priya", "/");
  await expect(page.getByText("Active cases")).toBeVisible(); // the shortcut is registered once the app has rendered
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("combobox").fill("helpline");
  await expect(dialog.getByRole("option", { name: /WhatsApp reminder template/ })).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/cases/${CASE.tickets}`));
});

test("the theme choice is applied and remembered", async ({ page }) => {
  await openAs(page, "priya", "/");
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.getByRole("button", { name: /Account menu/ }).click();
  await page.getByRole("menuitem", { name: "Light" }).click();
  await expect(page.locator("html")).not.toHaveClass(/dark/);
  await page.reload();
  await expect(page.locator("html")).not.toHaveClass(/dark/);
});

test("the audit log filters by action", async ({ page }) => {
  await openAs(page, "admin", "/admin?tab=audit");
  await page.getByPlaceholder(/Action prefix/).fill("case.");
  const actions = page.locator("tbody tr td:nth-child(3)");
  await expect(actions.first()).toContainText("case.");
  for (const text of await actions.allInnerTexts()) expect(text.trim().startsWith("case.")).toBeTruthy();
});

test("the case report downloads as Markdown", async ({ page }) => {
  await openAs(page, "priya", `/cases/${CASE.bugWithPr}`);
  await page.getByRole("button", { name: "Case actions" }).click();
  const download = page.waitForEvent("download");
  await page.getByRole("menuitem", { name: /Export case report/ }).click();
  expect((await download).suggestedFilename()).toBe(`case-${CASE.bugWithPr}-report.md`);
});

test("a model outage is explained, the message is kept, and the fault switches itself off", async ({ page }) => {
  await openAs(page, "admin", "/admin?tab=demo");
  await page.getByRole("switch", { name: "llm_down" }).click();
  await expect(page.getByText(/switches itself off in/)).toBeVisible();

  await openAs(page, "riya", `/cases/${CASE.compliance}`);
  await page.getByPlaceholder("Reply to Resolver…").fill("Can the window be extended for consenting borrowers?");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Can the window be extended for consenting borrowers?")).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("The last agent turn did not finish");

  await openAs(page, "admin", "/admin?tab=demo");
  await page.getByRole("switch", { name: "llm_down" }).click();
  await expect(page.getByText(/switches itself off in/)).toHaveCount(0);
});

test("live updates recover after the server goes away and comes back", async ({ page }) => {
  // Simulates a restart at the network layer: the first stream connects and then ends, the next attempt is refused
  // (the server is down), and the one after that reaches the real server again.
  let attempts = 0;
  await page.route("**/api/events**", async (route) => {
    attempts += 1;
    if (attempts === 1) {
      await route.fulfill({ status: 200, contentType: "text/event-stream", body: "retry: 500\nevent: ready\ndata: {}\n\n" });
    } else if (attempts === 2) {
      await route.fulfill({ status: 503, body: "restarting" });
    } else {
      await route.continue();
    }
  });
  await openAs(page, "priya", "/");
  const status = page.locator("header").getByText(/^(Live|Connecting|Offline)$/);
  await expect(status).toHaveText("Offline", { timeout: 15_000 }); // a refused stream is reported, not hidden
  await expect(status).toHaveText("Live", { timeout: 20_000 }); // ...and the client reconnects on its own
  expect(attempts).toBeGreaterThanOrEqual(3);
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

  test("navigation opens as a drawer and a case splits into two tabs", async ({ page }) => {
    await openAs(page, "priya", "/");
    await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("dialog").getByRole("link", { name: /Cases/ }).click();
    await page.getByText("The collection dashboard total for 2026-12-09").first().click();
    await expect(page.getByRole("tab", { name: "Conversation" })).toBeVisible();
    await page.getByRole("tab", { name: "Details & activity" }).click();
    await expect(page.getByRole("tab", { name: /Fix & PRs/ })).toBeVisible();
  });
});
