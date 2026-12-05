// Run inside the Playwright verification image on the private router network.
const { chromium, firefox, webkit, expect } = require("@playwright/test");
const { existsSync, readFileSync } = require("node:fs");

const origin = "https://localhost:8443";
const fixture = JSON.parse(readFileSync("/run/rehearsal/fixture.json", "utf8"));
const password = readFileSync("/run/rehearsal/fixture_password", "utf8").trim();
const workspaces = [
  ["borrower", "/portal", "Application overview", ["Applications", "Loans"]],
  ["reviewer", "/review", "Underwriting", ["Case workspace"]],
  ["operations", "/operations", "Disbursements", ["Transfers", "Reconciliation"]],
  ["auditor", "/audit", "Audit evidence", ["Activity", "Journals"]],
];

async function signIn(browser, engine, width, workspace) {
  const [role, path, title, navigation] = workspace;
  // Chromium and the health probe verify the embedded CA. Other engines exercise rendering.
  const page = await browser.newPage({ baseURL: origin, viewport: { width, height: 900 },
    ignoreHTTPSErrors: engine !== "Chromium" });
  await page.goto("/sign-in");
  await page.getByLabel("Username").fill(fixture.users[role]);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(path);
  await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
  const links = page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link");
  await expect(links).toHaveText(navigation);
  const cookie = (await page.context().cookies()).find((entry) => entry.name === "__Host-lending-session");
  expect(cookie).toMatchObject({ secure: true, httpOnly: true, sameSite: "Lax", domain: "localhost", path: "/" });
  return page;
}

async function verifyWorkspace(page, role) {
  const nav = page.getByRole("navigation", { name: "Workspace navigation" });
  if (role === "borrower") {
    await page.getByRole("link", { name: "View linked loan" }).click();
    const balance = page.getByRole("region", { name: "Loan balance and status" });
    await expect(balance.getByRole("heading", { name: "Amount due" })).toBeVisible();
    const loan = (await (await page.request.get(`/api/v1/loans/${page.url().split("/").at(-1)}`)).json());
    await expect(balance.locator(".money")).toHaveText(
      new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(loan.current_due_paise / 100),
    );
    expect((await page.request.get("/api/v1/audit/events")).status()).toBe(403);
  } else if (role === "reviewer") {
    await page.getByRole("region", { name: "Assigned to me" }).getByRole("button").first().click();
    await expect(page.getByRole("heading", { name: "Frozen underwriting evidence" })).toBeVisible();
  } else if (role === "operations") {
    await nav.getByRole("link", { name: "Reconciliation" }).click();
    await page.getByRole("button", { name: /Inbound orphan/ }).first().click();
    await expect(page.getByRole("heading", { name: "Inbound orphan" })).toBeVisible();
  } else {
    await nav.getByRole("link", { name: "Journals" }).click();
    await page.getByRole("region", { name: "Journal entries" }).getByRole("link", { name: /Cash movement/ }).first().click();
    await expect(page.getByRole("region", { name: "Journal postings" }).getByRole("row").nth(1)).toBeVisible();
  }
}

async function checkAccessAndReflow(page, zoom = false) {
  const viewport = page.viewportSize();
  const scrollWidth = () => page.evaluate(() => document.documentElement.scrollWidth);
  expect(await scrollWidth()).toBeLessThanOrEqual(viewport.width);
  let zoomOverflow = 0;
  if (zoom) {
    await page.evaluate(() => { document.documentElement.style.zoom = "2"; });
    expect(await page.evaluate(() => document.body.clientWidth)).toBeLessThanOrEqual(viewport.width / 2);
    zoomOverflow = Math.max(0, await scrollWidth() - viewport.width);
    await page.evaluate(() => { document.documentElement.style.zoom = ""; });
    await page.setViewportSize({ width: viewport.width / 2, height: viewport.height });
    expect(await scrollWidth()).toBeLessThanOrEqual(viewport.width / 2);
    await page.setViewportSize(viewport);
  }
  const skip = page.getByRole("link", { name: "Skip to content" });
  await skip.focus();
  await expect(skip).toBeFocused();
  await skip.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  expect(await page.getByRole("main").ariaSnapshot()).toContain("heading");
  return zoomOverflow;
}

async function main() {
  const health = await fetch(`${origin}/api/v1/health`);
  expect(health.status).toBe(200);
  expect(health.headers.get("strict-transport-security")).toContain("max-age=");
  const signInResponse = await fetch(`${origin}/sign-in`);
  expect(signInResponse.status).toBe(200);
  expect(signInResponse.headers.get("x-frame-options")).toBe("DENY");
  console.log("Trusted HTTPS and API readiness passed");
  const rollback = process.env.DUESPAN_SMOKE_MODE === "rollback";
  const engines = rollback ? [["Chromium", chromium]] : [["Chromium", chromium], ["Firefox", firefox], ["WebKit", webkit]];
  const roles = rollback ? [workspaces[0], workspaces.at(-1)] : workspaces;
  for (const [label, launcher] of engines) {
    if (!existsSync(launcher.executablePath())) {
      console.log(`${label} skipped: browser binary unavailable`);
      continue;
    }
    const browser = await launcher.launch();
    try {
      for (const width of (rollback ? [1440] : label === "Chromium" ? [1440, 390] : [390])) {
        for (const workspace of roles) {
          const page = await signIn(browser, label, width, workspace);
          try {
            await verifyWorkspace(page, workspace[0]);
            const zoomOverflow = await checkAccessAndReflow(page, width > 1000);
            console.log(`${label} ${width}px ${workspace[0]} passed`);
            if (zoomOverflow) console.log(`CSS zoom 200% ${workspace[0]} overflow: ${zoomOverflow}px`);
          } finally {
            await page.context().close();
          }
        }
      }
    } finally {
      await browser.close();
    }
  }
}

main().catch((error) => {
  console.error(String(error.message).replaceAll(password, "[redacted]"));
  process.exitCode = 1;
});
