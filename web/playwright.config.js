import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.PORTAL_E2E_URL || "http://127.0.0.1:5173";
const target = new URL(baseURL);
if (!["http:", "https:"].includes(target.protocol) ||
    !["localhost", "127.0.0.1", "[::1]"].includes(target.hostname) ||
    target.username || target.password || target.pathname !== "/" || target.search || target.hash) {
  throw new Error("PORTAL_E2E_URL must be a loopback HTTP(S) origin, e.g. http://127.0.0.1:5173.");
}

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL,
    locale: "en-CA",
    timezoneId: "America/Toronto",
    reducedMotion: "reduce",
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  projects: [{
    name: "chromium",
    use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 900 } },
  }],
});
