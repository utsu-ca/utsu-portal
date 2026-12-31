import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { defineNode, z } from "@midscene/test";
import { defineProjectSetup, defineTestProject } from "@midscene/test/config";
import { createMidsceneNodes } from "@midscene/test/midscene";
import { PlaywrightAgent } from "@midscene/web/playwright/agent";
import { chromium } from "playwright";
import { checkPortal, portalOrigin, requireModelOptIn } from "./portal.mjs";

const setup = defineProjectSetup({
  name: "local-portal",
  async setup({ onTeardown }) {
    requireModelOptIn();
    const baseURL = portalOrigin();
    const browser = await chromium.launch({ headless: true });
    onTeardown(() => browser.close());
    const session = await browser.newContext({
      baseURL,
      viewport: { width: 1280, height: 900 },
      locale: "en-CA",
      timezoneId: "America/Toronto",
      reducedMotion: "reduce",
    });
    await checkPortal(session.request);
    const violations = [];
    await session.route("**/*", async route => {
      const request = route.request();
      if (new URL(request.url()).origin !== baseURL || !["GET", "HEAD"].includes(request.method())) {
        violations.push(`${request.method()} ${new URL(request.url()).pathname}`);
        await route.abort("blockedbyclient");
        return;
      }
      await route.continue();
    });
    const page = await session.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const agent = new PlaywrightAgent(page, {
      replanningCycleLimit: 8,
      forceChromeSelectRendering: false,
    });
    onTeardown(() => agent.destroy());
    onTeardown(() => {
      assert.deepEqual(violations, [], "The read-only sanity journey attempted a write or external navigation.");
      assert.deepEqual(errors, [], "Browser JavaScript errors occurred.");
    });
    return { page, agent, violations, errors };
  },
});

const open = defineNode({
  name: "portal.open",
  description: "Open the local portal and wait for its real startup API responses.",
  inputSchema: z.strictObject({}),
  async execute({ context }) {
    const paths = ["/api/content", "/api/plugins", "/api/version", "/branding/theme.json"];
    const responses = paths.map(path => context.page.waitForResponse(response =>
      new URL(response.url()).pathname === path));
    await context.page.goto("/static/index.html");
    for (const response of await Promise.all(responses)) {
      assert(response.ok(), `Portal startup failed: ${new URL(response.url()).pathname}.`);
    }
    await context.page.getByRole("heading", { name: /Learn more about the/ }).waitFor();
  },
});

const checkpoint = defineNode({
  name: "portal.checkpoint",
  description: "Save a full-page PNG after checking the dev marker, browser errors and read-only request policy.",
  inputSchema: z.strictObject({
    name: z.enum(["01-home", "02-sign-in", "03-registration"]),
  }),
  async execute({ input, context }) {
    assert.deepEqual(context.violations, [], "The sanity journey attempted a write or external navigation.");
    assert.deepEqual(context.errors, [], "Browser JavaScript errors occurred.");
    assert.equal(await context.page.getByRole("alert").count(), 0, "The page contains an error alert.");
    assert.match(await context.page.title(), /-dev$/);
    await context.page.evaluate(() => document.fonts.ready);
    await mkdir("midscene_run/screenshots", { recursive: true });
    await context.page.screenshot({
      path: `midscene_run/screenshots/${input.name}.png`,
      fullPage: true,
      animations: "disabled",
      caret: "hide",
    });
  },
});

export default defineTestProject({
  projects: [{ name: "chromium", setup, files: { include: ["cases/*.yaml"] } }],
  nodes: [
    ...createMidsceneNodes({ agentClass: PlaywrightAgent, getAgent: ({ context }) => context.agent }),
    open,
    checkpoint,
  ],
  test: { maxConcurrentFiles: 1, testTimeout: 60000, bail: 1 },
});
