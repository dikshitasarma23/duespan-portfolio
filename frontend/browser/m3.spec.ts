import { expect, test, type Page } from "@playwright/test";

const password = process.env.DUESPAN_FIXTURE_PASSWORD;
if (!password) throw new Error("Set DUESPAN_FIXTURE_PASSWORD for the synthetic browser suite.");

async function login(page: Page, username: string, path: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password!);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(path);
}

async function logout(page: Page) {
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL("/sign-in");
}

async function command(page: Page, path: string, body: object) {
  return page.evaluate(async ({ path, body }) => {
    const session = await fetch("/api/v1/session").then((response) => response.json());
    const response = await fetch(`/api/v1/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": session.csrf_token,
        "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify(body),
    });
    return { status: response.status, payload: await response.json() };
  }, { path, body });
}

async function acceptedLoan(page: Page) {
  await login(page, "borrower-c", "/portal");
  const created = await command(page, "applications", { draft: {
    requested_principal_paise: 1_200_000, monthly_income_paise: 5_000_000, monthly_obligations_paise: 300_000,
  } });
  expect(created.status).toBe(201);
  const id = created.payload.target_id;
  expect((await command(page, `applications/${id}/submit`, { expected_revision: 0 })).status).toBe(200);
  await logout(page);
  await login(page, "reviewer-a", "/review");
  expect((await command(page, `applications/${id}/claim`, { expected_revision: 1 })).status).toBe(200);
  const submitted = await page.evaluate(async (id) => fetch(`/api/v1/applications/${id}`).then((r) => r.json()), id);
  const decision = await command(page, `applications/${id}/decision`, {
    expected_revision: 2, submission_id: submitted.submission_id, decision: "approve", reason: "Synthetic browser journey",
  });
  expect(decision.status).toBe(200);
  await logout(page);
  await login(page, "borrower-c", "/portal");
  const offered = await page.evaluate(async (id) => fetch(`/api/v1/applications/${id}`).then((r) => r.json()), id);
  const acceptance = await command(page, `applications/${id}/accept`, {
    expected_revision: 3, offer_id: offered.offer.id, terms_version: offered.offer.terms_version,
  });
  expect(acceptance.status).toBe(201);
  return acceptance.payload.linked_id as string;
}

for (const width of [1440, 360]) {
  test(`funding activates the loan after independent settlement at ${width}px`, async ({ page }, testInfo) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height: 900 });
    const id = await acceptedLoan(page);
    await page.goto(`/portal/loans/${id}`);
    await expect(page.getByText("Awaiting disbursement", { exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Repayment schedule" })).toHaveCount(0);
    await logout(page);
    await login(page, "operations-a", "/operations");
    await page.getByRole("button", { name: `Review funding for ${id}` }).click();
    await expect(page.getByRole("heading", { name: "Confirm simulated disbursement" })).toBeFocused();
    await page.screenshot({ path: testInfo.outputPath("authorize.png"), fullPage: true });
    let original: string | undefined;
    if (width === 360) {
      await page.route(`**/api/v1/loans/${id}/disbursements`, async (route) => {
        const response = await route.fetch();
        expect(response.status()).toBe(202);
        original = (await response.json()).operation_id;
        await route.abort("failed");
      }, { times: 1 });
    }
    await page.getByRole("button", { name: "Authorize simulated transfer" }).click();
    if (width === 360) {
      await expect(page.getByRole("main").getByRole("alert")).toBeFocused();
      await page.reload();
      await page.getByRole("button", { name: "Resume original request" }).click();
    }
    await expect(page).toHaveURL(/\/operations\/transfers\//);
    if (width === 360) {
      expect(original).toBeTruthy();
      await expect(page).toHaveURL(`/operations/transfers/${original}`);
    }
    const status = page.getByRole("region", { name: "Disbursement status" });
    await expect(status.getByText("Confirmed", { exact: true })).toBeVisible({ timeout: 20_000 });
    await expect(status.getByText("Funding journal", { exact: true })).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("transfer-confirmed.png"), fullPage: true });
    await logout(page);
    await login(page, "borrower-c", "/portal");
    await page.goto(`/portal/loans/${id}`);
    await expect(page.getByRole("heading", { name: "Repayment schedule" })).toBeVisible();
    await expect(page.getByRole("row")).toHaveCount(4);
    await page.getByText("Principal and interest by installment", { exact: true }).click();
    await expect(page.getByRole("region", { name: "Contractual installment amounts" }).getByText("₹4,080.26", { exact: true })).toBeVisible();
    await expect(page.getByText("Funding journal", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Installments" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath("active-loan.png"), fullPage: true });
    await logout(page);
  });
}
