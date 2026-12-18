import { execSync } from "node:child_process";

import { expect, test, type Page } from "@playwright/test";

// Research workflow against the `e2e` Compose profile (SYNTHETIC data in <POSTGRES_DB>_e2e_test, loaded by
// `python -m tests.e2e_fixtures load`). Skipped unless E2E_RESEARCH_BASE_URL is set.
// E2E_PASSWORD: the test-only password given to the fixture loader. E2E_RERUN_CMD (optional): a shell command
// that reruns matching (e.g. `docker compose --profile e2e exec -T e2e-backend python -m tests.e2e_fixtures rematch`).
const base = process.env.E2E_RESEARCH_BASE_URL;
const password = process.env.E2E_PASSWORD ?? "";
const creatorA = process.env.E2E_CREATOR_A_EMAIL ?? "e2e-research-a@example.com";
const creatorB = process.env.E2E_CREATOR_B_EMAIL ?? "e2e-research-b@example.com";

test.skip(!base || !password, "E2E_RESEARCH_BASE_URL and E2E_PASSWORD are required (e2e profile)");
test.use({ baseURL: base, permissions: ["clipboard-read", "clipboard-write"] });
test.describe.configure({ mode: "serial" });

const visible = (page: Page, sel: string) => page.locator(sel).filter({ visible: true });

async function login(page: Page, email: string) {
  await page.goto("/login");
  await page.getByRole("textbox", { name: "Email" }).fill(email);
  await visible(page, 'input[name="password"]').fill(password);
  await page.getByRole("button", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
}

let leadUrl = "";

test("creator explores, researches and records CRM progress", async ({ page }) => {
  // 1-2. login, dashboard, opportunities
  await login(page, creatorA);
  await expect(visible(page, '[data-testid="metric-new_this_week"]')).toBeVisible(); // overview first
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Opportunities" }).click();
  await expect(page).toHaveURL(/\/dashboard\/opportunities$/);
  const cards = visible(page, '[data-testid="opportunity-card"]');
  await expect(cards.first()).toBeVisible();
  expect(await cards.count()).toBeGreaterThanOrEqual(3);
  await expect(visible(page, ".opps")).not.toContainText("%");
  const recruit = cards.filter({ hasText: "invites skincare creators" });
  await expect(recruit).toContainText("Explicit collaboration");
  await expect(cards.filter({ hasText: "launches vitamin C sunscreen" })).toContainText("Potential opportunity");
  await expect(recruit).toContainText("CRM: New");

  // 3. open the detail page
  await recruit.getByRole("link", { name: /View details/ }).click();
  await expect(page).toHaveURL(/\/dashboard\/opportunities\/[0-9a-f-]{36}$/);
  leadUrl = page.url();
  const detail = visible(page, '[data-testid="lead-detail"]');
  await expect(detail.getByRole("heading", { level: 1 })).toHaveText(/Glowleaf Organics invites skincare creators/);

  // 4. description and dates (known event date vs first observed)
  await expect(detail).toContainText("SYNTHETIC: the organic skincare brand calls for beauty creators");
  await expect(visible(page, '[data-testid="event-date"]')).toContainText("known");

  // 5. evidence links are safe external links
  const evLink = visible(page, '[data-testid="evidence"] a').first();
  await expect(evLink).toHaveAttribute("href", /^https:\/\/fixtures\.example\.com\//);
  await expect(evLink).toHaveAttribute("rel", "noopener noreferrer");
  await expect(evLink).toHaveAttribute("target", "_blank");

  // 6. score breakdown: experimental indicator, not a probability
  const why = visible(page, '[data-testid="why-matches"]');
  await expect(why).toContainText("Experimental ranking indicator");
  await expect(why).toContainText("not a probability");
  await expect(why).toContainText("Category relationship");
  await expect(why).not.toContainText("%");

  // 7. contacts ranked, with provenance; support contact flagged; stale flagged
  const contacts = visible(page, '[data-testid="contact"]');
  await expect(contacts).toHaveCount(3);
  await expect(contacts.nth(0)).toContainText("creators@glowleaforganics.example.com");
  await expect(contacts.nth(0)).toContainText("Influencer partnerships");
  await expect(contacts.nth(2)).toContainText("Customer support");
  await expect(contacts.nth(2)).toContainText(/90 days|may be outdated/);

  // 8. copy an email and check an "open page" link; neither changes the stage
  await contacts.nth(0).getByRole("button", { name: /Copy email address/ }).click();
  await expect(contacts.nth(0).getByRole("button", { name: /Copy email address/ })).toHaveText("Copied");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("creators@glowleaforganics.example.com");
  const open = contacts.nth(1).getByRole("link", { name: /Open page/ });
  await expect(open).toHaveAttribute("rel", "noopener noreferrer");
  await expect(visible(page, '[data-testid="crm-stage"]')).toHaveText("New");

  // 9. New -> Researching -> Contacted
  const crm = visible(page, '[data-testid="crm"]');
  await crm.getByLabel("Stage").selectOption("researching");
  await crm.getByRole("button", { name: "Update stage" }).click();
  await expect(crm).toContainText("Stage set to Researching.");
  await expect(visible(page, '[data-testid="crm-stage"]')).toHaveText("Researching");
  await crm.getByLabel("Stage").selectOption("contacted");
  await crm.getByLabel("Reason (optional)").fill("SYNTHETIC: emailed the partnerships address");
  await crm.getByRole("button", { name: "Update stage" }).click();
  await expect(visible(page, '[data-testid="crm-stage"]')).toHaveText("Contacted");
  await expect(visible(page, '[data-testid="crm-history"] li')).toHaveCount(2);
  await expect(crm).toContainText("(reported by you)");

  // 10. private note (rendered as text, not HTML)
  await crm.getByLabel("New research note").fill("<b>SYNTHETIC</b> note: ask about serum launch timeline");
  await crm.getByRole("button", { name: "Add note" }).click();
  await expect(visible(page, '[data-testid="crm-notes"] li').first())
    .toContainText("<b>SYNTHETIC</b> note: ask about serum launch timeline");

  // 11. refresh: persisted
  await page.reload();
  await expect(visible(page, '[data-testid="crm-stage"]')).toHaveText("Contacted");
  await expect(visible(page, '[data-testid="crm-notes"]')).toContainText("ask about serum launch timeline");

  // 12. the brand's other opportunity shows the same stage and notes
  await page.goto("/dashboard/opportunities");
  const other = visible(page, '[data-testid="opportunity-card"]').filter({ hasText: "launches vitamin C sunscreen" });
  await expect(other).toContainText("CRM: Contacted");
  await other.getByRole("link", { name: /View details/ }).click();
  await expect(visible(page, '[data-testid="crm-stage"]')).toHaveText("Contacted");
  await expect(visible(page, '[data-testid="crm-notes"]')).toContainText("ask about serum launch timeline");

  // Lumina has no contacts: honest empty state, no fake discovery button
  await page.goto("/dashboard/opportunities");
  await visible(page, '[data-testid="opportunity-card"]').filter({ hasText: "Lumina" })
    .getByRole("link", { name: /View details/ }).click();
  await expect(visible(page, '[data-testid="contacts-empty"]')).toBeVisible();
  await expect(page.getByRole("button", { name: /discover/i })).toHaveCount(0);
});

test("matching rerun keeps the CRM stage and notes", async ({ page }) => {
  test.skip(!process.env.E2E_RERUN_CMD, "E2E_RERUN_CMD not set");
  execSync(process.env.E2E_RERUN_CMD!, { stdio: "inherit" });
  await login(page, creatorA);
  await page.goto(leadUrl);
  await expect(visible(page, '[data-testid="crm-stage"]')).toHaveText("Contacted");
  await expect(visible(page, '[data-testid="crm-notes"]')).toContainText("ask about serum launch timeline");
});

test("another creator cannot see the first creator's opportunity or CRM data", async ({ page }) => {
  await login(page, creatorB);
  await page.goto(leadUrl);
  await expect(page.getByRole("heading", { name: "Opportunity not found" })).toBeVisible();
  await expect(page.locator("body")).not.toContainText("ask about serum launch timeline");
  await page.goto("/dashboard/opportunities");
  const own = visible(page, '[data-testid="opportunity-card"]');
  await expect(own).toHaveCount(1);
  await expect(own.first()).toContainText("Voltix Audio");
  await expect(own.first()).toContainText("CRM: New");
});
