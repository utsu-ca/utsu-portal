import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { collectWorkflowDocument } from "@midscene/test";
import { loadTestProject } from "@midscene/test/config";
import { checkPortal, portalOrigin, requireModelOptIn } from "./portal.mjs";

test("requires explicit approval before enabling the visual model", () => {
  assert.throws(() => requireModelOptIn({}), /PORTAL_VISUAL_MODEL_ENABLED/);
  assert.throws(() => requireModelOptIn({ PORTAL_VISUAL_MODEL_ENABLED: "true" }), /PORTAL_VISUAL_MODEL_ENABLED/);
  requireModelOptIn({ PORTAL_VISUAL_MODEL_ENABLED: "1" });
});

test("accepts local origins and rejects remote, credentialed or path-bearing targets", () => {
  for (const url of ["http://127.0.0.1:5173", "http://localhost:8000", "http://[::1]:8000"]) {
    assert.equal(portalOrigin({ PORTAL_E2E_URL: url }), url);
  }
  for (const url of ["https://example.com", "http://localhost@evil.test", "http://user:pass@localhost",
    "http://localhost/static/", "http://localhost?token=x", "file:///tmp/index.html"]) {
    assert.throws(() => portalOrigin({ PORTAL_E2E_URL: url }));
  }
});

test("preflight requires successful real endpoints and the persisted development marker", async () => {
  const request = (failedPath, devLocal) => ({
    async get(path) {
      return {
        ok: () => path !== failedPath,
        status: () => path === failedPath ? 503 : 200,
        json: async () => ({ dev_local: devLocal }),
      };
    },
  });
  await checkPortal(request(null, true));
  await assert.rejects(checkPortal(request("/readyz", true)), /preflight failed/);
  await assert.rejects(checkPortal(request("/api/version", true)), /version failed/);
  await assert.rejects(checkPortal(request(null, false)), /development portal is required/);
});

test("the installed Midscene runtime accepts the sanity YAML and its registered checkpoint inputs", async () => {
  const project = await loadTestProject(fileURLToPath(new URL("./midscene.config.mjs", import.meta.url)));
  const document = collectWorkflowDocument({
    projectId: "chromium",
    sourcePath: "cases/public-sanity.yaml",
    absolutePath: fileURLToPath(new URL("./cases/public-sanity.yaml", import.meta.url)),
  }, { resolveNode: name => project.resolveNode(name) });
  assert.equal(document.cases.length, 1);
  const steps = document.cases[0].definition.steps;
  assert.equal(steps.filter(step => step.node === "portal.checkpoint").length, 3);
});
