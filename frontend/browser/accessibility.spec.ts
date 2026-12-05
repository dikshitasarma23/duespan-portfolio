import { expect, test, type Page } from "@playwright/test";
import axe from "axe-core";

type Fixture = { loans: string[]; users: Record<string, string> };
const fixture = process.env.M4_BROWSER_FIXTURE ? JSON.parse(process.env.M4_BROWSER_FIXTURE) as Fixture : null;
test.skip(!fixture, "Seed a fresh local M4 browser fixture.");

async function checkPage(page: Page) {
  await page.addScriptTag({ content: axe.source });
  const violations = await page.evaluate(async () => {
    const engine = (window as Window & { axe?: typeof axe }).axe!;
    const result = await engine.run({ runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] } });
    return result.violations.map(({ id, nodes }) => ({ id, targets: nodes.map(({ target }) => target) }));
  });
  expect.soft(violations, `axe violations on ${new URL(page.url()).pathname}`).toEqual([]);
  expect.soft(await page.evaluate(() => document.documentElement.scrollWidth), "document reflow")
    .toBeLessThanOrEqual(page.viewportSize()!.width);
}

for (const width of [1440, 320]) {
  for (const [role, home, ready] of [
    ["borrower", "/portal", "Application history"],
    ["reviewer", "/review", "Case workspace"],
    ["operations", "/operations", "Eligible loans"],
    ["auditor", "/audit", "Activity"],
  ]) {
    test(`${role} landmarks, keyboard focus and WCAG checks at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/sign-in");
      await page.getByLabel("Username").fill(fixture!.users[role]);
      await page.getByLabel("Password").fill(process.env.DUESPAN_FIXTURE_PASSWORD!);
      await page.getByRole("button", { name: "Sign in", exact: true }).click();
      await expect(page).toHaveURL(home);
      await expect(page.getByRole("heading", { name: ready, exact: true })).toBeVisible();
      await page.keyboard.press("Tab");
      const skip = page.getByRole("link", { name: "Skip to content" });
      await expect(skip).toBeFocused();
      expect(await skip.evaluate((el) => getComputedStyle(el).outlineStyle)).not.toBe("none");
      await page.keyboard.press("Enter");
      await expect.soft(page.getByRole("main")).toBeFocused({ timeout: 500 });
      await checkPage(page);

      if (role === "borrower") {
        await page.goto(`/portal/loans/${fixture!.loans[0]}`);
        await expect(page.getByRole("heading", { name: "Repayment schedule" })).toBeVisible();
        await checkPage(page);
      } else if (role === "reviewer") {
        const caseButton = page.getByRole("region", { name: "Assigned to me" }).getByRole("button").first();
        await caseButton.focus();
        await page.keyboard.press("Enter");
        await expect(page.getByRole("heading", { name: "Case detail" })).toBeFocused();
        await expect(page.getByRole("heading", { name: "Frozen underwriting evidence" })).toBeVisible();
        await checkPage(page);
      } else if (role === "operations") {
        await page.getByRole("link", { name: "Reconciliation" }).click();
        await expect(page.getByRole("heading", { name: "Reconciliation", exact: true })).toBeVisible();
        await page.getByRole("button", { name: /Inbound orphan/ }).first().click();
        await expect(page.getByRole("heading", { name: "Inbound orphan" })).toBeFocused();
        const fieldColumn = await page.getByRole("columnheader", { name: "Field", exact: true }).boundingBox();
        expect(fieldColumn?.width).toBeGreaterThan(60);
        await checkPage(page);
      } else if (role === "auditor") {
        await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Journals" }).click();
        await page.getByRole("region", { name: "Journal entries" }).getByRole("link", { name: /Cash movement/ }).first().click();
        await expect(page.getByRole("region", { name: "Selected journal" }).getByRole("heading", { name: "Cash movement" })).toBeFocused();
        await checkPage(page);
      }
    });
  }
}
