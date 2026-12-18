import { expect, test, type Page } from "@playwright/test";

// Admin intelligence pages (Phase 15C/15D) against the `e2e` Compose profile: SYNTHETIC administrator and data
// from `python -m tests.e2e_fixtures load`. Read-only smoke: pages load, render their sections, no console errors.
const base = process.env.E2E_RESEARCH_BASE_URL;
const password = process.env.E2E_PASSWORD ?? "";
const admin = process.env.E2E_ADMIN_EMAIL ?? "e2e-admin@example.com";

test.skip(!base || !password, "E2E_RESEARCH_BASE_URL and E2E_PASSWORD are required (e2e profile)");
test.use({ baseURL: base });
test.describe.configure({ mode: "serial" });

const visible = (page: Page, sel: string) => page.locator(sel).filter({ visible: true });

test("an administrator can open the signals, research and health pages", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto("/login");
  await page.getByRole("textbox", { name: "Email" }).fill(admin);
  await visible(page, 'input[name="password"]').fill(password);
  await page.getByRole("button", { name: "Log in" }).click();
  await page.waitForURL((u) => !u.pathname.startsWith("/login"));

  await page.goto("/admin/signals");
  await expect(page.getByRole("heading", { name: "Signals & events" })).toBeVisible();
  await expect(visible(page, '[data-testid="signals-summary"]')).toBeVisible();
  await expect(visible(page, '[data-testid="events-table"]')).toBeVisible();

  await page.goto("/admin/research");
  await expect(page.getByRole("heading", { name: "Research" })).toBeVisible();
  await expect(visible(page, '[data-testid="research-summary"]')).toBeVisible();

  await page.goto("/admin/health");
  await expect(visible(page, '[data-testid="source-health-table"]')).toBeVisible();
  const pipeline = visible(page, '[data-testid="pipeline-health"]');
  await expect(pipeline).toBeVisible();
  await expect(pipeline.getByRole("heading", { name: "Providers" })).toBeVisible();
  await expect(pipeline).toContainText("Creator matching requests");
  await expect(pipeline).toContainText("request→match latency");

  // `next dev` instant-navigation validation notices (dev-only diagnostics, not runtime errors) are reported
  // separately in docs/LIMITATIONS.md; every other console error fails the smoke test.
  const devOnly = /favicon|Could not validate that a segment in your UI has instant navigation/i;
  expect(errors.filter((e) => !devOnly.test(e))).toEqual([]);
});
