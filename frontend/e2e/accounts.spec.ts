import { expect, test } from "@playwright/test";

// A registered account, next to the demo personas. It creates no case, so the seeded cases the other files rely on stay as they are.
test("a person creates an account, signs out and signs in again", async ({ page }) => {
  const email = `asha.${Date.now()}@example.com`;
  const password = "correct horse battery";
  await page.goto("/api/health");
  await page.evaluate(() => localStorage.removeItem("resolver.user"));
  await page.goto("/");
  // first screen: sign in, create an account, or explore as a guest; the personas only after choosing to
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Choose a persona" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Priya Nair/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Explore as guest" }).click();
  await expect(page.getByRole("button", { name: /Priya Nair/ })).toBeVisible();
  await page.getByRole("button", { name: "Back to sign in" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  // no email service and no local reset links: recovery says so instead of pretending to send a link
  await page.getByRole("button", { name: "Forgot password?" }).click();
  await expect(page.getByRole("status")).toContainText("cannot send email");
  await expect(page.getByRole("button", { name: "Send reset link" })).toHaveCount(0);

  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Full name").fill("Asha Iyer");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel(/New password/).fill(password);
  await page.getByLabel("Department (optional)").fill("Collections");
  await page.getByRole("button", { name: "Create account" }).click();

  await expect(page.getByRole("heading", { level: 1 })).toContainText("Asha");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: /Cases/ })).toBeVisible();
  await expect(nav.getByRole("link", { name: /Admin/ })).toHaveCount(0);                   // a new account is a requester

  await page.getByRole("button", { name: /Account menu/ }).click();
  await page.getByRole("menuitem", { name: "Account" }).click();
  await expect(page.getByLabel("Email")).toHaveValue(email);
  await expect(page.getByLabel("Department")).toHaveValue("Collections");

  await page.getByRole("button", { name: /Account menu/ }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();

  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("not the password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("not correct");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Asha");
});
