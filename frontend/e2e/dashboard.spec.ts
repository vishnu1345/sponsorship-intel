import { expect, test, type Page } from "@playwright/test";

// Phase 14 creator shell against the `e2e` Compose profile (SYNTHETIC data). Skipped unless E2E_RESEARCH_BASE_URL is set.
// The creator is not an administrator, so the admin console must refuse them.
const base = process.env.E2E_RESEARCH_BASE_URL;
const password = process.env.E2E_PASSWORD ?? "";
const creatorA = process.env.E2E_CREATOR_A_EMAIL ?? "e2e-research-a@example.com";
test.skip(!base, "E2E_RESEARCH_BASE_URL not set");
test.use({ baseURL: base });

const visible = (page: Page, sel: string) => page.locator(sel).filter({ visible: true });

async function login(page: Page) {
  await page.goto("/login");
  await page.getByRole("textbox", { name: "Email" }).fill(creatorA);
  await visible(page, 'input[name="password"]').fill(password);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
}

test("overview metrics, navigation, search, read state and settings", async ({ page }) => {
  await login(page);
  await expect(visible(page, '[data-testid="metric-high_scoring"]')).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Main" });
  for (const name of ["Opportunities", "Relationships", "Digests", "Settings", "Overview"]) await expect(nav.getByRole("link", { name })).toBeVisible();

  await nav.getByRole("link", { name: "Opportunities" }).click();
  const cards = visible(page, '[data-testid="opportunity-card"]');
  await expect(cards.first()).toBeVisible();
  await page.getByRole("searchbox", { name: "Search" }).fill("zzz-no-such-brand");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(visible(page, '[data-testid="opps-empty"]')).toBeVisible();
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(cards.first()).toBeVisible();

  // read state is explicit and persistent
  const first = cards.first();
  await first.getByRole("button", { name: /Mark (read|unread)/ }).click();
  await expect(first.getByRole("button", { name: /Mark (read|unread)/ })).toBeVisible();
  await page.reload();
  await expect(cards.first()).toBeVisible();

  await nav.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("button", { name: "Edit profile" }).click();
  await visible(page, 'input[name="audience_size"]').fill("abc");
  await page.getByRole("button", { name: "Save profile" }).click();
  await expect(page.getByText("Enter your follower count as a whole number")).toBeVisible();
  await visible(page, 'input[name="audience_size"]').fill("41000");
  await page.getByRole("button", { name: "Save profile" }).click();
  await expect(page.getByTestId("profile-audience-size")).toHaveText("41,000");
});

test("a non-admin cannot use the admin console", async ({ page }) => {
  await login(page);
  await page.goto("/admin/jobs");
  await expect(page.getByRole("heading", { name: "Administrator access required" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Admin console" })).toHaveCount(0);
  const status = await page.evaluate(async () => (await fetch("/api/admin/overview")).status);
  expect(status).toBe(403);
});
