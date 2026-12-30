import { expect, test } from "@playwright/test";
import { CASE, openAs, REGISTERED_ADMIN, showChangingAnswer, showCutOffDeployment, signInAccount } from "./helpers";

// Serial on purpose: later tests rely on state earlier ones create (a merged PR, a moved ticket).
test.describe.configure({ mode: "serial" });

// The page may still be loading when a test ends. Let the answers that a test rewrites arrive first, or closing the browser breaks them.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "wait" }));

test("sign-in lists the personas and lands on the overview", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Explore as guest" }).click();      // the personas are one step behind the sign-in form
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

test("a page that shows an older answer cannot confirm the new one", async ({ page }) => {
  const url = `**/api/cases/${CASE.awaitingConfirmation}`;
  await page.route(url, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({ response, json: { ...body, to_confirm: { text: "Please send the reminders by hand.", version: "older" } } });
  });
  await openAs(page, "riya", `/cases/${CASE.awaitingConfirmation}`);
  await expect(page.getByRole("group", { name: "Answer to confirm" })).toContainText("by hand");
  await page.unroute(url);
  await page.getByRole("button", { name: "Yes, it's solved" }).click();
  await expect(page.getByText(/The answer has changed since this page was loaded/i)).toBeVisible();
  await expect(page.getByRole("group", { name: "Answer to confirm" })).toContainText("re-approved by the provider"); // loaded again
  await expect(page.getByRole("button", { name: "Yes, it's solved" })).toBeVisible(); // and nothing was confirmed
});

test("an answer that changes on an open page has to be read before it can be confirmed", async ({ page }) => {
  const answers = await showChangingAnswer(page, CASE.awaitingConfirmation, "Please send the reminders by hand.");
  await openAs(page, "riya", `/cases/${CASE.awaitingConfirmation}`);
  const shown = page.getByRole("group", { name: "Answer to confirm" });
  const yes = page.getByRole("button", { name: "Yes, it's solved" });
  await expect(shown).toContainText("by hand");
  answers.now = "Please wait until tomorrow.";
  await yes.click(); // refused, and the page loads the new answer
  await expect(shown).toContainText("until tomorrow");
  await expect(page.getByText("The answer has just changed. Please read it first.")).toBeVisible();
  await expect(yes).toBeDisabled(); // a second click that was meant for the first answer goes nowhere
  await expect(yes).toBeEnabled({ timeout: 8000 });
  await yes.click();
  await expect.poll(() => answers.clicks).toEqual(["Please send the reminders by hand.", "Please wait until tomorrow."]);
});

test("a typed reply says which answer was on the page when it was begun", async ({ page }) => {
  const answers = await showChangingAnswer(page, CASE.awaitingConfirmation, "Please send the reminders by hand.");
  await openAs(page, "riya", `/cases/${CASE.awaitingConfirmation}`);
  const reply = page.getByRole("textbox", { name: "Reply to Resolver" });
  await reply.pressSequentially("Yes, it is");
  answers.now = "Please wait until tomorrow.";
  await page.reload(); // the draft is kept, and so is what it was about
  await expect(page.getByRole("group", { name: "Answer to confirm" })).toContainText("until tomorrow");
  await expect(reply).toHaveValue("Yes, it is");
  await reply.press("End");
  await reply.pressSequentially(" solved.");
  await reply.press("Enter");
  await expect(reply).toHaveValue("");
  await reply.fill("Yes, this one solved it.");
  await reply.press("Enter");
  await expect.poll(() => answers.replies).toEqual([
    { text: "Yes, it is solved.", version: "Please send the reminders by hand." },
    { text: "Yes, this one solved it.", version: "Please wait until tomorrow." },
  ]);
});

test("a requester confirms the answer, then can reopen the case", async ({ page, context }) => {
  const secondTab = await context.newPage();
  await secondTab.route("**/api/events**", (route) => route.abort()); // this tab does not hear about the change
  await openAs(secondTab, "riya", `/cases/${CASE.awaitingConfirmation}`);
  await expect(secondTab.getByRole("button", { name: "Yes, it's solved" })).toBeEnabled();
  await openAs(page, "riya", `/cases/${CASE.awaitingConfirmation}`);
  await expect(page.getByText("Did this solve your problem?")).toBeVisible();
  await expect(page.getByRole("group", { name: "Answer to confirm" })).toContainText("The reminder template was re-approved by the provider");
  await page.getByRole("button", { name: "Yes, it's solved" }).click();
  await expect(page.getByText(/This case is resolved/)).toBeVisible();
  await secondTab.getByRole("button", { name: "Yes, it's solved" }).click();
  await expect(secondTab.getByText(/there is nothing to confirm: the case is resolved/i)).toBeVisible();
  await expect(secondTab.getByText(/This case is resolved/)).toBeVisible(); // it shows the current state again
  await secondTab.close();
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

test("a deployment that was cut off is explained, and an engineer has production checked again", async ({ page }) => {
  await showCutOffDeployment(page, CASE.bugWithPr);
  await openAs(page, "riya", `/cases/${CASE.bugWithPr}?tab=fix`);
  const recovery = page.getByRole("group", { name: "Recovery after the deployment of PR-1" });
  await expect(recovery.getByText("Production needs recovery")).toBeVisible();
  await expect(recovery.getByText("collections_app/dashboard.py: neither version")).toBeVisible();
  await expect(page.getByText(/production may be only partly updated/)).toBeVisible();
  await expect(recovery.getByRole("button")).toHaveCount(0);                       // engineers only
  await openAs(page, "dev", `/cases/${CASE.bugWithPr}?tab=fix`);
  await recovery.getByRole("button", { name: "Check production again" }).click();
  await expect(page.getByText("Production is one complete version again")).toBeVisible();
  await expect(recovery).toHaveCount(0);
});

test("an engineer merges the pull request from the approvals inbox", async ({ page }) => {
  await openAs(page, "dev", "/approvals");
  await expect(page.getByText("AP-1 · Merge pull request")).toBeVisible();
  await page.getByRole("button", { name: "Approve" }).first().click();
  await expect(page.getByText("AP-1 approved")).toBeVisible({ timeout: 40_000 });   // deploys and checks the live service
  await expect(page.getByText("The requester can confirm now.")).toBeVisible();
  await expect(page.getByText("Recently decided")).toBeVisible();
  await page.goto(`/cases/${CASE.bugWithPr}?tab=fix`);
  await expect(page.getByText("merged", { exact: true }).first()).toBeVisible();
  const live = page.getByRole("group", { name: "Live check of PR-1" });
  await expect(live.getByText("Passed", { exact: true })).toBeVisible();
  await expect(live.getByText(/match the finance ledger/)).toBeVisible();
  await expect(live.getByRole("button", { name: "Check again" })).toHaveCount(0);
});

test("a repair that is not right in production waits for a passed live check", async ({ page }) => {
  await openAs(page, "riya", `/cases/${CASE.deployedButWrong}`);
  await expect(page.getByText("Fix deployed").first()).toBeVisible();
  await expect(page.getByText(/The live check after the deployment failed/).first()).toBeVisible();
  await expect(page.getByText("Did this solve your problem?")).toHaveCount(0);
  await page.goto(`/cases/${CASE.deployedButWrong}?tab=fix`);
  const live = page.getByRole("group", { name: "Live check of PR-2" });
  await expect(live.getByText("Failed", { exact: true })).toBeVisible();
  await expect(live.getByRole("button", { name: "Check again" })).toHaveCount(0);   // engineers only

  // PR-1 has put the same correction into production by now, so the check can pass.
  await openAs(page, "dev", `/cases/${CASE.deployedButWrong}?tab=fix`);
  await live.getByRole("button", { name: "Check again" }).click();
  await expect(live.getByText("Passed", { exact: true })).toBeVisible({ timeout: 40_000 });
  await openAs(page, "riya", `/cases/${CASE.deployedButWrong}`);
  await expect(page.getByText("Did this solve your problem?")).toBeVisible();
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

test("only Finance decides who sees payment data, on an exact change", async ({ page }) => {
  await openAs(page, "dev", "/approvals");
  await expect(page.getByText(/Data access/)).toHaveCount(0);
  await openAs(page, "neha", "/approvals");
  const card = page.getByText("AP-3 · Data access");
  await expect(card).toBeVisible();
  await expect(page.getByText("reports.export_allowed_roles")).toBeVisible();
  await expect(page.getByText("manager, admin, ops_executive")).toBeVisible();
  await expect(page.getByText("from a case you cannot open")).toBeVisible();   // she decides the request without reading the case
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("AP-3 approved")).toBeVisible();
});

test("an uncertain answer becomes a decision only when the person confirms it", async ({ page }) => {
  await openAs(page, "priya", `/cases/${CASE.unsureStakeholder}`);
  await expect(page.getByText(/Not agreed yet: waiting for confirmation/)).toBeVisible();
  await expect(page.getByRole("region", { name: "Decisions to confirm" })).toHaveCount(0);  // not hers to answer
  await openAs(page, "arjun", `/cases/${CASE.unsureStakeholder}`);
  const panel = page.getByRole("region", { name: "Decisions to confirm" });
  await expect(panel.getByText(/Maybe WhatsApp and SMS\?/)).toBeVisible();
  await panel.getByRole("button", { name: /^Confirm D-/ }).click();
  await expect(panel).toHaveCount(0);
  await expect(page.getByText(/confirmed decision D-/).first()).toBeVisible();
});

test("a difference nobody described waits until staff compare the two reports", async ({ page }) => {
  const url = `/cases/${CASE.unconfirmedDifference}`;
  await openAs(page, "riya", url); // the requester learns that something is open, but nothing about the other report
  await expect(page.getByText(/what is different here/).first()).toBeVisible();
  await expect(page.getByText("Duplicate check")).toHaveCount(0);
  await expect(page.getByText(/wrong language in the SMS template/)).toHaveCount(0);

  await openAs(page, "priya", url);
  await expect(page.getByText("Not confirmed", { exact: true })).toBeVisible();
  await expect(page.getByText(/No repair can start until they do/)).toBeVisible();
  const reason = page.getByRole("textbox", { name: /What is different from case/ });
  await reason.fill("Both reminders show the same number.");
  await page.getByRole("button", { name: "Do not accept" }).click();
  await expect(page.getByText("Difference not accepted", { exact: true })).toBeVisible();
  await expect(page.getByText("Comment: Both reminders show the same number.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Do not accept" })).toHaveCount(0);

  await reason.fill("The second one is about the SMS template after all.");
  await page.getByRole("button", { name: "Confirm it is different" }).click();
  await expect(page.getByText("Different problem", { exact: true })).toBeVisible();
  await expect(page.getByText("Confirmed by Priya Nair.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm it is different" })).toHaveCount(0);
});

test("an escalation separates a promising attempt from a verified repair", async ({ page }) => {
  await openAs(page, "dev", `/cases/${CASE.escalated}?tab=fix`);
  await expect(page.getByText("Promising but unverified: this code matches the reference").first()).toBeVisible();
  await expect(page.getByText("Outcome verified", { exact: true })).toHaveCount(0);   // the summary line says "0 outcome verified"
  await expect(page.getByText(/The agent corrected its own test once/)).toBeVisible();
  await expect(page.getByText(/Refused edits · 1/)).toBeVisible();
  await page.getByRole("tab", { name: /Work|Tickets/ }).click();
  await page.getByText("Escalation report").click();
  await expect(page.getByRole("region", { name: /TKT-\d+ description/ }).getByRole("heading", { name: "Recorded by the platform" })).toBeVisible();
});

test("a requester reads a conversation, not a build log", async ({ page }) => {
  await openAs(page, "neha", `/cases/${CASE.escalated}`);
  await expect(page.getByText("No verified repair was found; nothing was changed in production")).toBeInViewport();   // opens at the newest message
  await expect(page.getByText(/Fix attempt #1 prepared/)).toBeHidden();
  await page.getByText(/technical steps/).first().click();
  await expect(page.getByText(/Fix attempt #1 prepared/)).toBeVisible();
  await openAs(page, "dev", `/cases/${CASE.escalated}`);
  await expect(page.getByText(/Fix attempt #1 prepared/)).toBeVisible();   // engineers see every step at once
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
  // Registered accounts use this installation, so the passwordless demo administrator may not inject faults
  await openAs(page, "admin", "/admin?tab=demo");
  await expect(page.getByText(/demo administrator cannot change installation-wide settings/).first()).toBeVisible();
  await expect(page.getByRole("switch", { name: "llm_down" })).toHaveCount(0);
  const refused = await page.request.post("/api/admin/faults", { headers: { "X-User-Id": "admin" }, data: { name: "llm_down", enabled: true } });
  expect(refused.status()).toBe(403);

  await signInAccount(page, REGISTERED_ADMIN, "/admin?tab=demo");
  await page.getByRole("switch", { name: "llm_down" }).click();
  await expect(page.getByText(/switches itself off in/)).toBeVisible();

  await openAs(page, "riya", `/cases/${CASE.compliance}`);
  await page.getByPlaceholder("Reply to Resolver…").fill("Can the window be extended for consenting borrowers?");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Can the window be extended for consenting borrowers?")).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("The last agent turn did not finish");

  await signInAccount(page, REGISTERED_ADMIN, "/admin?tab=demo");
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

// Last, because it closes the case that other tests open.
test("the requester confirms a merged repair although the agent never answered", async ({ page }) => {
  // The model address in these tests refuses connections, so no agent turn after the merge can succeed.
  await openAs(page, "riya", `/cases/${CASE.bugWithPr}`);
  const recorded = page.getByRole("region", { name: "Recorded by the platform" });
  await expect(recorded).toHaveCount(1);
  await expect(recorded.getByText(/Live service checked after the deployment/)).toBeInViewport();
  // The agent has not answered since the merge, so the state is shown after the newest events, not under its old reply.
  const event = await page.getByText(/^Live check after deploying PR-1: passed/).boundingBox();
  expect((await recorded.boundingBox())!.y).toBeGreaterThan(event!.y);
  await expect(page.getByText("Did this solve your problem?")).toBeVisible();
  await page.getByRole("button", { name: "Yes, it's solved" }).click();
  await expect(page.getByText(/This case is resolved/)).toBeVisible();
});

test("a requester reads the recorded status of a repair, and an engineer reads the proposal", async ({ page }) => {
  await openAs(page, "riya", `/cases/${CASE.bugWithPr}?tab=fix`);
  await expect(page.getByTestId("attempt-status").first()).toContainText("Repair attempt #1:");
  await expect(page.getByText("Hypothesis:", { exact: true })).toHaveCount(0);
  await expect(page.getByText("Root cause analysis", { exact: true })).toHaveCount(0);
  await expect(page.getByText("pytest output")).toHaveCount(0);
  await openAs(page, "dev", `/cases/${CASE.bugWithPr}?tab=fix`);
  await expect(page.getByText("Hypothesis:", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Root cause analysis", { exact: true })).toBeVisible();
  await expect(page.getByTestId("attempt-status")).toHaveCount(0);
});

test("the conversation shows all five recorded repair checkpoints", async ({ page }) => {
  await openAs(page, "riya", `/cases/${CASE.bugWithPr}`);
  const card = page.getByRole("region", { name: "Repair progress" });
  await expect(card).toBeVisible();
  await expect(card.getByRole("listitem")).toHaveCount(5);
  await expect(card.getByRole("listitem").first()).toContainText("Tests, Done");
});
