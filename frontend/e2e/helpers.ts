import type { Page } from "@playwright/test";

/** Pick a persona and theme the way the app remembers them, then open `path`. */
export async function openAs(page: Page, user: string, path = "/", theme: "dark" | "light" = "dark") {
  await page.goto("/api/health");
  await page.evaluate(([u, t]) => {
    localStorage.setItem("resolver.user", u);
    localStorage.setItem("resolver.theme", t);
  }, [user, theme]);
  await page.goto(path);
}

/** The registered administrator from e2e/seed.py (synthetic details). */
export const REGISTERED_ADMIN = { email: "ops.admin@example.test", password: "e2e-admin-password" };

/** Signs in with a registered account (session cookie) instead of a demo persona. */
export async function signInAccount(page: Page, account: { email: string; password: string }, path = "/") {
  await page.goto("/api/health");
  await page.evaluate(() => localStorage.removeItem("resolver.user"));
  const r = await page.request.post("/api/auth/login", { headers: { "X-Resolver-Client": "web" }, data: account });
  if (!r.ok()) throw new Error(`sign-in failed: ${r.status()}`);
  await page.goto(path);
}

/** The seeded cases (e2e/seed.py), by the order they are created. */
export const CASE = { bugWithPr: 1, prdForApproval: 2, conflict: 3, compliance: 4, tickets: 5, incompleteFix: 6, awaitingConfirmation: 7,
  dataAccess: 8, unsureStakeholder: 9, escalated: 10, deployedButWrong: 11, unconfirmedDifference: 12 } as const;

/** Show case `id` as after a deployment that was cut off. Only the answer of the API is changed: in the real state no test could deploy anything. */
export async function showCutOffDeployment(page: Page, id: number) {
  let recovered = false;
  await page.route(`**/api/cases/${id}`, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    if (!recovered) {
      body.pull_requests[0].recovery = { at: new Date().toISOString(), detail: "collections_app/dashboard.py: neither version; tests/test_month_end.py: new version" };
      body.status_items = [{ tone: "attention", text: "The deployment of the approved repair was cut off, so production may be only partly updated; an engineer has to put it right" }];
    }
    await route.fulfill({ response, json: body });
  });
  await page.route(`**/api/cases/${id}/check-live`, async (route) => {
    recovered = true;
    await route.fulfill({ json: { ok: true, status: "recovered", summary: "PR-1 is not installed and AP-1 is waiting again.", case_status: "awaiting_review" } });
  });
}

/** Case `id` waits for a confirmation of the answer `now`, which the test can change. What the page sends is collected and never reaches the server. */
export async function showChangingAnswer(page: Page, id: number, first: string) {
  const answers = { now: first, clicks: [] as string[], replies: [] as { text: string; version: string }[] };
  await page.route(`**/api/cases/${id}`, async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), to_confirm: { text: answers.now, version: answers.now } } });
  });
  await page.route(`**/api/cases/${id}/confirm`, async (route) => {
    answers.clicks.push(route.request().postDataJSON().version);
    await route.fulfill({ status: 409, json: { detail: "the answer has changed since this page was loaded. Please read the new one first." } });
  });
  await page.route(`**/api/cases/${id}/messages`, async (route) => {
    answers.replies.push(route.request().postDataJSON());
    await route.fulfill({ json: { ok: true } });
  });
  return answers;
}
