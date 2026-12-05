import { expect, test, type Page } from "@playwright/test";

const fixturePassword = process.env.DUESPAN_FIXTURE_PASSWORD;
if (!fixturePassword) throw new Error("Set DUESPAN_FIXTURE_PASSWORD for the synthetic browser suite.");

async function login(page: Page, username: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(fixturePassword!);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

async function logout(page: Page) {
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in to Duespan" })).toBeVisible();
}

async function createAndSubmit(page: Page, checkValidation = false) {
  await login(page, "borrower-b");
  await page.getByRole("button", { name: "New application" }).click();
  if (checkValidation) {
    await page.getByLabel("Requested principal (₹)").fill("12000.001");
    await page.getByRole("button", { name: "Create draft" }).click();
    const error = page.getByRole("main").getByRole("alert");
    await expect(error).toHaveText("Requested principal: Use rupees with up to two decimal places.");
    await expect(error).toBeFocused();
  }
  await page.getByLabel("Requested principal (₹)").fill("12000");
  await page.getByLabel("Synthetic monthly income (₹)").fill("50000");
  await page.getByLabel("Synthetic monthly obligations (₹)").fill("3000");
  const result = page.waitForResponse((response) =>
    response.url().endsWith("/api/v1/applications") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Create draft" }).click();
  const response = await result;
  expect(response.status()).toBe(201);
  const { target_id: id } = await response.json() as { target_id: string };
  await expect(page.getByRole("heading", { name: "Indicative terms" })).toBeVisible();
  await page.getByRole("button", { name: "Submit for underwriting" }).click();
  await expect(page.getByRole("heading", { name: "Confirm submission" })).toBeFocused();
  await page.getByRole("button", { name: "Confirm submission" }).click();
  await expect(page.getByText("Application submitted for underwriting.")).toBeVisible();
  return id;
}

async function approve(page: Page, id: string, screenshot?: string) {
  await logout(page);
  await login(page, "reviewer-a");
  await expect(page.getByRole("heading", { name: "Underwriting", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Frozen underwriting evidence" })).not.toBeVisible();
  await page.getByRole("button", { name: `Claim case ${id}` }).click();
  await expect(page.getByRole("heading", { name: "Frozen underwriting evidence" })).toBeVisible();
  await expect(page.getByText("Policy v1 · Product v1")).toBeVisible();
  await page.getByLabel("Decision", { exact: true }).selectOption("approve");
  await page.getByLabel("Decision reason").fill("Synthetic review completed against policy v1.");
  if (screenshot) await page.screenshot({ path: screenshot, fullPage: true });
  await page.getByRole("button", { name: "Review decision" }).click();
  await expect(page.getByRole("heading", { name: "Confirm staff decision" })).toBeFocused();
  await page.getByRole("button", { name: "Record decision" }).click();
  await expect(page.getByText("Review decision recorded.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Decision history" })).toBeVisible();
}

async function reviewOffer(page: Page, id: string, deepLink = false) {
  await logout(page);
  await login(page, "borrower-b");
  await page.getByRole("region", { name: "Your cases" }).getByRole("button", { name: new RegExp(id.slice(-6), "i") }).click();
  await expect(page.getByRole("heading", { name: "Simulated loan terms" })).toBeVisible();
  if (deepLink) {
    await page.getByRole("link", { name: "Open offer page" }).click();
    await expect(page).toHaveURL(`/portal/applications/${id}/offer`);
  }
  await expect(page.getByRole("heading", { name: "Assessment explanation" })).toBeVisible();
  await expect(page.getByText("Synthetic review completed against policy v1.")).not.toBeVisible();
  await page.getByRole("button", { name: "Review acceptance" }).click();
  await expect(page.getByRole("heading", { name: "Review acceptance" })).toBeFocused();
}

for (const width of [1440, 360]) {
  test(`borrower and reviewer accept an offer at ${width}px`, async ({ page }, testInfo) => {
    test.setTimeout(60_000);
    await page.setViewportSize({ width, height: 900 });
    const id = await createAndSubmit(page, width === 360);
    await approve(page, id, testInfo.outputPath("underwriting.png"));
    await reviewOffer(page, id, width === 1440);
    await page.screenshot({ path: testInfo.outputPath("offer-review.png"), fullPage: true });
    await page.getByRole("button", { name: "Accept simulated offer" }).click();
    await expect(page.getByRole("region", { name: "Accepted loan" }).getByText("Awaiting disbursement")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath("accepted-loan.png"), fullPage: true });
    if (width === 1440) {
      await page.getByRole("link", { name: "Open loan page" }).click();
      await expect(page.getByRole("heading", { name: "Loan overview" })).toBeVisible();
      await expect(page.getByText("Awaiting disbursement")).toBeVisible();
    }
    await logout(page);
  });
}

test("a stale confirmation refreshes state without creating a loan", async ({ page }) => {
  test.setTimeout(60_000);
  const id = await createAndSubmit(page);
  await approve(page, id);
  await reviewOffer(page, id);
  const status = await page.evaluate(async (caseId) => {
    const session = await fetch("/api/v1/session").then((response) => response.json());
    const application = await fetch(`/api/v1/applications/${caseId}`).then((response) => response.json());
    const response = await fetch(`/api/v1/applications/${caseId}/withdraw`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": session.csrf_token, "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify({ expected_revision: application.revision }),
    });
    return response.status;
  }, id);
  expect(status).toBe(200);
  await page.getByRole("button", { name: "Accept simulated offer" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("This application has changed. Refresh and review it before continuing.");
  await expect(page.getByRole("region", { name: "Your cases" }).getByRole("button", { name: new RegExp(`${id.slice(-6)}.*Withdrawn`, "i") })).toBeVisible();
  await expect(page.getByRole("region", { name: "Accepted loan" })).not.toBeVisible();
  await logout(page);
});
