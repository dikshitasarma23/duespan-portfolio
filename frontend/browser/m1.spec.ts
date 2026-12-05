import { expect, test } from "@playwright/test";

const password = process.env.DUESPAN_FIXTURE_PASSWORD;
if (!password) throw new Error("Set DUESPAN_FIXTURE_PASSWORD for the synthetic browser suite.");

for (const viewport of [{ width: 1440, height: 900 }, { width: 360, height: 800 }]) {
  test(`same-origin borrower flow at ${viewport.width}px`, async ({ page, context }, testInfo) => {
    await page.setViewportSize(viewport);
    await page.route("**/api/v1/session", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 350));
      await route.continue();
    }, { times: 1 });
    await page.goto("/sign-in");
    await expect(page.getByRole("status")).toHaveText("Loading secure session…");
    await expect(page.getByRole("heading", { name: "Sign in to Duespan" })).toBeVisible();
    await expect(page.getByLabel("Username")).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByLabel("Username")).toBeFocused();
    const outline = await page.getByLabel("Username").evaluate((field) => getComputedStyle(field).outlineStyle);
    expect(outline).toBe("solid");
    await page.screenshot({ path: testInfo.outputPath("sign-in.png") });

    await page.getByLabel("Username").fill("borrower-a");
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Application overview" })).toBeVisible();
    await expect(page.getByText("₹2,500.00")).toBeVisible();
    const navigation = page.getByRole("navigation", { name: "Workspace navigation" });
    await expect(navigation.getByRole("link", { name: "Applications" })).toHaveAttribute("aria-current", "page");
    await expect(navigation.getByRole("link", { name: /reconciliation|audit|case workspace/i })).toHaveCount(0);
    const session = (await context.cookies()).find((cookie) => cookie.name === "__Host-lending-session");
    expect(session).toMatchObject({ secure: true, httpOnly: true, sameSite: "Lax", path: "/" });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath("portal.png") });
    const denied = await page.evaluate(async () => {
      const response = await fetch("/api/v1/applications/00000000-0000-0000-0000-000000000002");
      return { status: response.status, cacheControl: response.headers.get("cache-control") };
    });
    expect(denied).toEqual({ status: 404, cacheControl: "private, no-store" });
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("heading", { name: "Sign in to Duespan" })).toBeVisible();
    await page.goto("/portal");
    await expect(page).toHaveURL(/\/sign-in\?expired=1/);
    await expect(page.getByRole("status")).toHaveText("Sign in again to continue to your application.");
    await expect(page.getByText("₹2,500.00")).not.toBeVisible();
  });
}

test("generic login error and unauthorized role", async ({ page }) => {
  await page.goto("/sign-in");
  await page.getByLabel("Username").fill("operations-a");
  await page.getByLabel("Password").fill("incorrect synthetic password");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  const error = page.getByRole("main").getByRole("alert");
  await expect(error).toHaveText("Username or password is incorrect.");
  await expect(error).toBeFocused();
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/operations$/);
  await page.goto("/portal");
  await expect(error).toHaveText("This workspace is available to borrower accounts.");
  await expect(page.getByRole("navigation", { name: "Workspace navigation" })).toHaveCount(0);
  await expect(page.getByText("₹2,500.00")).not.toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in to Duespan" })).toBeVisible();
});
