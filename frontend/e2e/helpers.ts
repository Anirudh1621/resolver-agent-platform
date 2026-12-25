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

/** The seeded cases (e2e/seed.py), by the order they are created. */
export const CASE = { bugWithPr: 1, prdForApproval: 2, conflict: 3, compliance: 4, tickets: 5, incompleteFix: 6, awaitingConfirmation: 7 } as const;
