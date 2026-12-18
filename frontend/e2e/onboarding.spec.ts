import { expect, test, type Page } from "@playwright/test";

// One creator journey: signup -> login -> onboarding -> dashboard, then refresh and re-login.
// Credentials are random per run (test-only values).
const suffix = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
const email = `e2e-${suffix}@example.com`;
const password = `e2e passphrase ${suffix}`;

// Next.js (cacheComponents) keeps previously visited routes mounted but hidden, so use
// role-based locators (which skip hidden elements) or filter to visible elements.
const textbox = (page: Page, name: string | RegExp) => page.getByRole("textbox", { name });
const visibleInput = (page: Page, name: string) => page.locator(`input[name="${name}"]`).filter({ visible: true });

async function login(page: Page) {
  await page.goto("/login");
  await textbox(page, "Email").fill(email);
  await visibleInput(page, "password").fill(password);
  await page.getByRole("button", { name: "Log in" }).click();
}

test.describe.configure({ mode: "serial" });

test("unauthenticated users are sent to /login", async ({ page }) => {
  await page.goto("/onboarding");
  await expect(page).toHaveURL(/\/login$/);
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/login$/);
});

test("signup, login, onboarding, dashboard, refresh and re-login", async ({ page }) => {
  // Signup -> login page
  await page.goto("/signup");
  await textbox(page, "Email").fill(email);
  // The password label also contains the length hint, so target inputs by name.
  await visibleInput(page, "password").fill(password);
  await visibleInput(page, "confirm").fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL(/\/login\?registered=1$/);
  await expect(page.getByText("Account created. Please log in.")).toBeVisible();

  // Login with incomplete onboarding -> /onboarding
  await textbox(page, "Email").fill(email);
  await visibleInput(page, "password").fill(password);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/onboarding$/);
  await expect(page.getByRole("heading", { name: "Set up your creator profile" })).toBeVisible();

  // Direct dashboard navigation with incomplete onboarding -> /onboarding
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/onboarding$/);
  await expect(textbox(page, "Display name")).toBeVisible();

  // Client-side validation
  await page.getByRole("button", { name: "Complete onboarding" }).click();
  await expect(page.getByText("Display name is required.")).toBeVisible();
  await expect(page.getByText("Choose at least one category.")).toBeVisible();
  await expect(page.getByText("You must accept the terms and privacy notice to continue.")).toBeVisible();

  // Instagram placeholder explains future verified connection; no OAuth
  await page.getByRole("button", { name: "Connect Instagram (coming soon)" }).click();
  await expect(page.getByRole("status")).toContainText("Meta's official APIs");
  await expect(page).toHaveURL(/\/onboarding$/);

  // Terms links point to the placeholder documents
  await expect(page.getByRole("link", { name: "terms", exact: true })).toHaveAttribute("href", "/legal/terms");
  await expect(page.getByRole("link", { name: "privacy notice" })).toHaveAttribute("href", "/legal/privacy");

  // Fill and submit
  await textbox(page, "Display name").fill("E2E Creator");
  await page.getByRole("checkbox", { name: "Technology" }).check();
  await page.getByRole("checkbox", { name: "Health & Wellness" }).check();
  await textbox(page, "Instagram username").fill("  @E2E.Creator_ ");
  await textbox(page, "Instagram followers").fill("12,500");
  await page.getByRole("checkbox", { name: /I accept the/ }).check();
  await page.getByRole("button", { name: "Complete onboarding" }).click();

  // Dashboard shows the saved (self-reported) profile
  await expect(page).toHaveURL(/\/dashboard$/);
  const expectProfile = async () => {
    await expect(page.getByTestId("user-email")).toHaveText(email);
    await page.goto("/dashboard/settings");
    await expect(page.getByTestId("profile-display-name")).toHaveText("E2E Creator");
    await expect(page.getByTestId("profile-categories")).toHaveText("Technology, Health & Wellness");
    await expect(page.getByTestId("profile-ig-handle")).toHaveText("@e2e.creator_");
    await expect(page.getByTestId("profile-audience-size")).toHaveText("12,500");
    await expect(page.getByText("Self-reported · unverified").first()).toBeVisible();
  };
  await expectProfile();

  // Persists across a browser refresh
  await page.reload();
  await expectProfile();

  // Completed users are sent from /onboarding to /dashboard
  await page.goto("/onboarding");
  await expect(page).toHaveURL(/\/dashboard$/);

  // Logout, then login again goes straight to the dashboard with the same profile
  await page.getByRole("button", { name: new RegExp(email.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) }).click();
  await page.getByRole("menuitem", { name: "Log out" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/login$/);
  await login(page);
  await expect(page).toHaveURL(/\/dashboard$/);
  await expectProfile();
});

test("legal pages are clearly marked as development placeholders", async ({ page }) => {
  for (const path of ["/legal/terms", "/legal/privacy"]) {
    await page.goto(path);
    await expect(page.getByRole("note")).toContainText("Development placeholder, not a legal agreement.");
    await expect(page.getByRole("note")).toContainText("dev-placeholder-");
  }
});
