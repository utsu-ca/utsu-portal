import { expect, test } from "@playwright/test";

test("Public visitor: home, sign-in, registration", async ({ page, request }, testInfo) => {
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(error.message));

  async function checkpoint(name) {
    await expect(page.getByRole("alert")).toHaveCount(0);
    expect(pageErrors, "Browser JavaScript errors").toEqual([]);
    await page.evaluate(() => document.fonts.ready);
    const path = testInfo.outputPath(`${name}.png`);
    await page.screenshot({ path, fullPage: true, animations: "disabled", caret: "hide" });
    await testInfo.attach(name, { path, contentType: "image/png" });
  }

  await test.step("Preflight: verify a healthy local development portal", async () => {
    const ready = await request.get("/readyz");
    expect(ready.ok(), "Start the local portal stack before running this test").toBe(true);
    const version = await request.get("/api/version");
    expect(version.ok()).toBe(true);
    expect((await version.json()).dev_local, "Use a synthetic local development environment").toBe(true);
    const frontend = await request.get("/static/index.html");
    expect(frontend.ok(), "The target must serve the frontend as well as the API").toBe(true);
  });

  await test.step("01: Open the public home page", async () => {
    const content = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/api/content");
    const plugins = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/api/plugins");
    const version = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/api/version");
    const branding = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/branding/theme.json");
    await page.goto("/static/index.html");
    for (const response of await Promise.all([content, plugins, version, branding])) {
      expect(response.ok(), `Load ${new URL(response.url()).pathname}`).toBe(true);
    }
    await expect(page).toHaveTitle(/-dev$/);
    await expect(page.getByRole("heading", { name: /Learn more about the/ })).toBeVisible();
    await expect(page.getByRole("contentinfo")).toContainText("local development");
    await checkpoint("01-home");
  });

  await test.step("02: Open the email-code sign-in page", async () => {
    const google = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/api/auth/google");
    await page.getByRole("button", { name: "Sign in or create an account", exact: true }).click();
    expect((await google).ok(), "Load sign-in configuration").toBe(true);
    await expect(page.getByRole("heading", { name: "Sign in", exact: true })).toBeVisible();
    await expect(page.getByLabel("Primary email")).toBeEditable();
    await expect(page.getByRole("button", { name: "Email me a code", exact: true })).toBeEnabled();
    await checkpoint("02-sign-in");
  });

  await test.step("03: Open the registration form without submitting data", async () => {
    const challenge = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/api/auth/registration-challenge");
    await page.getByRole("button", { name: "Create an account", exact: true }).click();
    expect((await challenge).ok(), "Load registration configuration").toBe(true);
    await expect(page.getByRole("heading", { name: "Create an account", exact: true })).toBeVisible();
    await expect(page.getByLabel("Legal first name", { exact: true })).toBeEditable();
    await expect(page.getByRole("button", { name: "Register", exact: true })).toBeEnabled();
    await checkpoint("03-registration");
  });
});
