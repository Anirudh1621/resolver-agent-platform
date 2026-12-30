import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { CASE, openAs, showCutOffDeployment } from "./helpers";

// Automated WCAG 2.1 A/AA checks with axe-core on every main screen, in both themes. Automated checks find a
// subset of problems (contrast, names, roles, structure); they do not replace testing with a screen reader.
const PAGES = [
  { name: "overview", path: "/" },
  { name: "case conversation", path: `/cases/${CASE.bugWithPr}` },
  { name: "case fix tab", path: `/cases/${CASE.bugWithPr}?tab=fix` },
  { name: "case fix tab, blocked repair", path: `/cases/${CASE.incompleteFix}?tab=fix` },
  { name: "case fix tab, failed live check", path: `/cases/${CASE.deployedButWrong}?tab=fix` },
  { name: "case awaiting confirmation", path: `/cases/${CASE.awaitingConfirmation}` },
  { name: "case PRD tab", path: `/cases/${CASE.prdForApproval}?tab=prd` },
  { name: "escalated case", path: `/cases/${CASE.escalated}` },
  { name: "escalated case, repair evidence", path: `/cases/${CASE.escalated}?tab=fix` },
  { name: "escalated case, work tab", path: `/cases/${CASE.escalated}?tab=work` },
  { name: "case with a proposal, PRD tab", path: `/cases/${CASE.unsureStakeholder}?tab=prd` },
  { name: "case with an unconfirmed difference", path: `/cases/${CASE.unconfirmedDifference}` },
  { name: "tickets", path: "/tickets" },
  { name: "knowledge", path: "/knowledge?q=calling%20hours" },
  { name: "analytics", path: "/analytics" },
  { name: "approvals", path: "/approvals" },
  { name: "admin roles", path: "/admin?tab=roles" },
  { name: "admin demo", path: "/admin?tab=demo" },
];

test.afterEach(({ page }) => page.unrouteAll({ behavior: "wait" })); // see app.spec.ts

async function scan(page: import("@playwright/test").Page) {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  return results.violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .map((v) => `${v.id} (${v.impact}): ${v.help} -> ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
}

for (const theme of ["dark", "light"] as const) {
  test.describe(`${theme} theme`, () => {
    test("sign-in screen", async ({ page }) => {
      await page.goto("/api/health");
      await page.evaluate((t) => { localStorage.removeItem("resolver.user"); localStorage.setItem("resolver.theme", t); }, theme);
      await page.goto("/");
      await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
      expect(await scan(page)).toEqual([]);
      await page.getByRole("button", { name: "Create an account" }).click();
      await expect(page.getByRole("heading", { name: "Create an account" })).toBeVisible();
      expect(await scan(page)).toEqual([]);
      await page.getByRole("button", { name: "Back to sign in" }).click();
      await page.getByRole("button", { name: "Explore as guest" }).click();
      await expect(page.getByRole("heading", { name: "Choose a persona" })).toBeVisible();
      expect(await scan(page)).toEqual([]);
    });

    test("case fix tab, deployment cut off", async ({ page }) => {
      await showCutOffDeployment(page, CASE.bugWithPr);
      await openAs(page, "admin", `/cases/${CASE.bugWithPr}?tab=fix`, theme);
      await expect(page.getByRole("button", { name: "Check production again" })).toBeVisible();
      await page.waitForTimeout(400);
      expect(await scan(page)).toEqual([]);
    });

    for (const p of PAGES) {
      test(p.name, async ({ page }) => {
        await openAs(page, "admin", p.path, theme);
        await page.waitForLoadState("networkidle");
        await page.waitForTimeout(400); // let charts and transitions settle
        expect(await scan(page)).toEqual([]);
      });
    }
  });
}
