import { expect, test, type Page } from "@playwright/test";

type Fixture = { loans: string[]; users: { borrower: string; operations: string; auditor: string } };
const fixture = process.env.M4_BROWSER_FIXTURE ? JSON.parse(process.env.M4_BROWSER_FIXTURE) as Fixture : null;
test.skip(!fixture, "Seed a fresh local M4 browser fixture.");

async function signIn(page: Page, name: string, path: string) {
  if (new URL(page.url()).pathname !== "/sign-in") await page.goto("/sign-in");
  await page.getByLabel("Username").fill(name);
  await page.getByLabel("Password").fill(process.env.DUESPAN_FIXTURE_PASSWORD!);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(path);
}

for (const [index, width] of [1440, 360].entries()) {
  test(`pays partial and final installments, then closes after cutoff at ${width}px`, async ({ page }, info) => {
    test.setTimeout(120_000);
    const scope = fixture!;
    const loanId = scope.loans[index];
    await page.setViewportSize({ width, height: 900 });
    await signIn(page, scope.users.borrower, "/portal");
    await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Loans", exact: true }).click();
    await page.getByLabel("Selected loan").selectOption(loanId);
    await expect(page.getByLabel("Selected loan")).toHaveValue(loanId);
    await page.getByRole("link", { name: "Go to repayment", exact: true }).click();
    await expect(page).toHaveURL(`/portal/loans/${loanId}#repayments`);
    const payment = page.getByRole("region", { name: "Repayment servicing" });
    await expect(page.getByRole("heading", { name: "Repayment schedule" })).toBeVisible();
    await payment.getByLabel("Repayment amount (₹)").fill("999999");
    await payment.getByRole("button", { name: "Review repayment" }).click();
    await expect(payment.getByRole("alert")).toBeFocused();
    await payment.getByLabel("Repayment amount (₹)").fill("100.01");
    await payment.getByRole("button", { name: "Review repayment" }).click();
    await expect(payment.getByRole("heading", { name: "Confirm synthetic repayment" })).toBeFocused();
    if (width === 360) {
      await page.route(`**/loans/${loanId}/repayments`, async (route) => {
        expect((await route.fetch()).status()).toBe(202);
        await route.abort("failed");
      }, { times: 1 });
    }
    await payment.getByRole("button", { name: "Submit repayment" }).click();
    if (width === 360) {
      await expect(payment.getByRole("alert")).toBeFocused();
      await page.reload();
      await payment.getByRole("button", { name: "Resume original payment" }).click();
    }
    await payment.getByRole("button", { name: /View receipt/ }).click({ timeout: 30_000 });
    await expect(payment.getByRole("heading", { name: "Payment receipt" })).toBeFocused();
    await expect(payment.getByText("Interest ₹12.00 · Principal ₹88.01")).toBeVisible();
    await page.screenshot({ path: info.outputPath("partial-repayment.png"), fullPage: true });
    const due = await page.evaluate(async (id) => {
      const { current_due_paise } = await fetch(`/api/v1/loans/${id}`).then((r) => r.json());
      return (current_due_paise / 100).toFixed(2);
    }, loanId);
    await payment.getByLabel("Repayment amount (₹)").fill(due);
    await payment.getByRole("button", { name: "Review repayment" }).click();
    await payment.getByRole("button", { name: "Submit repayment" }).click();
    await expect(page.getByText(/Closed on .* statement position/)).toBeVisible({ timeout: 60_000 });
    await expect(payment.getByRole("button", { name: /View receipt/ })).toHaveCount(2);
    await expect(payment.getByRole("button", { name: "Review repayment" })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("closed-loan.png"), fullPage: true });
  });
}

test("operations attests an exception and auditor inspects the journal", async ({ page }, info) => {
  const scope = fixture!;
  await page.setViewportSize({ width: 360, height: 900 });
  await signIn(page, scope.users.operations, "/operations");
  await page.getByRole("link", { name: "Reconciliation" }).click();
  await expect(page.getByRole("heading", { name: "Reconciliation" })).toBeVisible();
  await page.getByRole("button", { name: /Inbound orphan/ }).click();
  await expect(page.getByRole("heading", { name: "Inbound orphan" })).toBeFocused();
  await expect(page.getByText("No record available.")).toBeVisible();
  await page.getByLabel("Evidence reason").fill("Verified the synthetic inbound statement reference.");
  await page.getByRole("button", { name: "Record evidence" }).click();
  await expect(page.getByText(/Evidence recorded/)).toBeVisible();
  await expect(page.getByText(/Needs review/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("reconciliation-exception.png"), fullPage: true });
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL("/sign-in");
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page, scope.users.auditor, "/audit");
  await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Journals" }).click();
  await page.getByRole("region", { name: "Journal entries" }).getByRole("link", { name: /Cash movement/ }).first().click();
  await expect(page.getByRole("region", { name: "Selected journal" }).getByRole("heading", { name: "Cash movement" })).toBeFocused();
  await expect(page.getByRole("region", { name: "Journal postings" }).getByRole("row").nth(1)).toBeVisible();
  await expect(page.getByRole("button", { name: "Record evidence" })).toHaveCount(0);
  await page.screenshot({ path: info.outputPath("auditor-journal.png"), fullPage: true });
});
