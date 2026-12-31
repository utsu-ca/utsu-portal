import assert from "node:assert/strict";

export function portalOrigin(env = process.env) {
  const url = new URL(env.PORTAL_E2E_URL || "http://127.0.0.1:5173");
  assert(
    ["http:", "https:"].includes(url.protocol) &&
    ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname) &&
    !url.username && !url.password && url.pathname === "/" && !url.search && !url.hash,
    "PORTAL_E2E_URL must be a loopback HTTP(S) origin without credentials or a path.",
  );
  return url.origin;
}

export function requireModelOptIn(env = process.env) {
  assert.equal(
    env.PORTAL_VISUAL_MODEL_ENABLED,
    "1",
    "Set PORTAL_VISUAL_MODEL_ENABLED=1 only after approving the model endpoint and using synthetic data.",
  );
}

export async function checkPortal(request) {
  for (const path of ["/readyz", "/static/index.html", "/branding/theme.json"]) {
    const response = await request.get(path, { timeout: 10000, maxRedirects: 0 });
    assert(response.ok(), `Local portal preflight failed: ${path} (${response.status()}).`);
  }
  const response = await request.get("/api/version", { timeout: 10000, maxRedirects: 0 });
  assert(response.ok(), `Local portal version failed (${response.status()}).`);
  assert.equal((await response.json()).dev_local, true, "A synthetic local development portal is required.");
}
