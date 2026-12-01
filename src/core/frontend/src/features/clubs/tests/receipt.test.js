import { webcrypto } from "node:crypto";
import { cleanup, fireEvent, render, screen } from "@testing-library/svelte";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { MAX_RECEIPT_BYTES, uploadReceipts } from "../../../../../../clubs/frontend/lib/receipt.js";
import ClubFinancesView from "../../../../../../clubs/frontend/views/ClubFinancesView.svelte";

const receipts = "/api/clubs/c1/receipts";
const bucket = `${receipts}/bucket`;
const transactions = "/api/clubs/c1/transactions";
const url = "https://receipts.example.test/object?signature=example";
const headers = { "Content-Type": "application/octet-stream", "x-amz-checksum-sha256": "signed-checksum", "If-None-Match": "*" };
const raw = new TextEncoder().encode("%PDF-1.7 receipt");
const receipt = () => new File([raw], "receipt.pdf", { type: "application/pdf" });
const json = body => ({ ok: true, status: 200, json: async () => body });
let keys, publicKey, fetchMock;

beforeAll(async () => {
  keys = await webcrypto.subtle.generateKey({
    name: "RSA-OAEP", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256",
  }, true, ["wrapKey", "unwrapKey"]);
  publicKey = Buffer.from(await webcrypto.subtle.exportKey("spki", keys.publicKey)).toString("base64");
});

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("crypto", webcrypto);
  sessionStorage.setItem("token", "portal-token");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  sessionStorage.removeItem("token");
  vi.unstubAllGlobals();
});

it("uses the legacy data URL upload only when the bucket is explicitly disabled", async () => {
  fetchMock.mockResolvedValueOnce(json({ enabled: false })).mockResolvedValueOnce(json({ id: "legacy" }));
  expect(await uploadReceipts("c1", [receipt()])).toEqual(["legacy"]);
  expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([bucket, receipts]);
  expect(fetchMock.mock.calls[1][1]).toMatchObject({ method: "POST", body: JSON.stringify({
    data_url: `data:application/pdf;base64,${Buffer.from(raw).toString("base64")}`,
  }) });
});

it.each([false, true])("waits for the receipt worker before returning an ID (times out: %s)", async timesOut => {
  vi.useFakeTimers();
  let markCompletion;
  const completionStarted = new Promise(resolve => { markCompletion = resolve; });
  let id, completionCalls = 0;
  fetchMock.mockImplementation(async (path, init) => {
    if (path === bucket && !init.method) return json({ enabled: true, public_key: publicKey });
    if (path === bucket) {
      id = JSON.parse(init.body).id;
      return json({ url, headers });
    }
    if (path === url) return { ok: true };
    if (path === `${bucket}/${id}/complete`) {
      completionCalls++;
      markCompletion();
      return timesOut || completionCalls < 3
        ? { ...json({ status: "verifying" }), status: 202 }
        : json({ id: "worker-verified-receipt" });
    }
    throw new Error(`Unexpected request: ${path}`);
  });
  const outcome = uploadReceipts("c1", [receipt()]).then(result => ({ result }), error => ({ error }));
  await completionStarted;
  await vi.advanceTimersByTimeAsync(timesOut ? 60_000 : 2_000);
  const settled = await outcome;
  if (timesOut) {
    expect(settled.error?.message).toMatch(/timed out.*no plaintext fallback/i);
    expect(completionCalls).toBe(60);
  } else {
    expect(settled).toEqual({ result: ["worker-verified-receipt"] });
    expect(completionCalls).toBe(3);
  }
  const completions = fetchMock.mock.calls.filter(([path]) => path.endsWith("/complete"));
  for (const [path, init] of completions) {
    expect(path).toBe(`${bucket}/${id}/complete`);
    expect(init).toMatchObject({ method: "POST", body: "{}", headers: { Authorization: "Bearer portal-token" } });
  }
  expect(fetchMock.mock.calls.filter(([path]) => path === url)).toHaveLength(1);
  expect(fetchMock.mock.calls.map(([path]) => path)).not.toContain(receipts);
  expect(vi.getTimerCount()).toBe(0);
});

it("uploads authenticated ciphertext with fresh keys and attaches completed IDs to the transaction", async () => {
  const uploads = [];
  fetchMock.mockImplementation(async (path, init) => {
    if (path.startsWith("/api/clubs/mine?")) return json({ items: [{ id: "c1", name: "Chess", status: "approved" }], next_cursor: null });
    if (path === "/api/clubs/c1") return json({ members: { ada: "treasurer" }, balance_cents: 0 });
    if (path === "/api/clubs/c1/summary") return json({});
    if (path.startsWith(`${transactions}?`)) return json({ items: [], next_cursor: null });
    if (path === "/api/me") return json({ user: { uuid: "ada" } });
    if (path === bucket && !init.method) return json({ enabled: true, public_key: publicKey });
    if (path === bucket && init.method === "POST") {
      expect(init.headers.Authorization).toBe("Bearer portal-token");
      uploads.push(JSON.parse(init.body));
      return json({ url, headers });
    }
    if (path === url) return { ok: true };
    if (path === `${bucket}/${uploads.at(-1)?.id}/complete` && init.method === "POST") return json({ id: `completed-${uploads.length}` });
    if (path === transactions && init.method === "POST") return json({ id: "tx" });
    throw new Error(`Unexpected request: ${path}`);
  });

  render(ClubFinancesView);
  await fireEvent.input(await screen.findByLabelText("Amount (CAD)"), { target: { value: "25.50" } });
  await fireEvent.change(screen.getByLabelText(/Receipts/), { target: { files: [receipt(), receipt()] } });
  await fireEvent.click(screen.getByRole("button", { name: "Record transaction" }));
  expect(await screen.findByText(/Transaction recorded/)).toBeInTheDocument();

  const transferCalls = fetchMock.mock.calls.filter(([path]) => [bucket, url, transactions].includes(path) || path.endsWith("/complete"));
  expect(transferCalls.map(([path]) => path)).toEqual([
    bucket, bucket, url, `${bucket}/${uploads[0].id}/complete`, bucket, url, `${bucket}/${uploads[1].id}/complete`, transactions,
  ]);
  expect(JSON.parse(transferCalls.at(-1)[1].body).receipt_ids).toEqual(["completed-1", "completed-2"]);
  const rawKeys = [];
  for (const [index, [, put]] of transferCalls.filter(([path]) => path === url).entries()) {
    const payload = uploads[index];
    const { body, ...options } = put;
    expect(options).toEqual({ method: "PUT", headers, credentials: "omit", redirect: "error" });
    expect(body).toBeInstanceOf(Blob);
    expect(body.size).toBe(raw.byteLength + 16);
    const ciphertext = await body.arrayBuffer();
    expect(payload).toEqual({
      id: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/),
      size: raw.byteLength, media_type: "application/pdf", nonce: expect.stringMatching(/^[A-Za-z0-9+/]{16}$/),
      wrapped_key: expect.stringMatching(/^[A-Za-z0-9+/]{342}==$/),
      checksum: Buffer.from(await webcrypto.subtle.digest("SHA-256", ciphertext)).toString("base64"),
    });
    const aesKey = await webcrypto.subtle.unwrapKey("raw", Buffer.from(payload.wrapped_key, "base64"), keys.privateKey,
      "RSA-OAEP", "AES-GCM", true, ["decrypt"]);
    rawKeys.push(Buffer.from(await webcrypto.subtle.exportKey("raw", aesKey)));
    const plaintext = await webcrypto.subtle.decrypt({
      name: "AES-GCM", iv: Buffer.from(payload.nonce, "base64"), additionalData: new TextEncoder().encode(`utsu-receipt-v1:${payload.id}`),
    }, aesKey, ciphertext);
    expect(Buffer.from(plaintext).equals(Buffer.from(raw))).toBe(true);
  }
  expect(uploads[0].id).not.toBe(uploads[1].id);
  expect(uploads[0].nonce).not.toBe(uploads[1].nonce);
  expect(rawKeys[0]).toHaveLength(32);
  expect(rawKeys[1]).toHaveLength(32);
  expect(rawKeys[0]).not.toEqual(rawKeys[1]);
});

it.each([
  { name: "unsupported media type", type: "text/html", size: 1, error: /must be JPEG/ },
  { name: "oversized file", type: "application/pdf", size: MAX_RECEIPT_BYTES + 1, error: /under 3 MB/ },
])("rejects an $name before uploading any receipt", async ({ type, size, error }) => {
  await expect(uploadReceipts("c1", [receipt(), { name: "bad", type, size }])).rejects.toThrow(error);
  expect(fetchMock).not.toHaveBeenCalled();
});

it.each([
  ["configuration request", 1], ["missing public key", 1], ["presign request", 2],
  ["PUT response", 3], ["PUT rejection", 3], ["completion request", 4],
])("does not fall back to plaintext after failure: %s", async (stage, calls) => {
  const failure = { ok: false, status: 403, json: async () => ({ detail: "Request denied." }) };
  fetchMock.mockResolvedValueOnce(stage === "configuration request" ? failure : json({
    enabled: true, ...(stage !== "missing public key" && { public_key: publicKey }),
  }));
  fetchMock.mockResolvedValueOnce(stage === "presign request" ? failure : json({ url, headers }));
  if (stage === "PUT rejection") fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  else fetchMock.mockResolvedValueOnce(stage === "PUT response" ? failure : { ok: true });
  fetchMock.mockResolvedValueOnce(failure);
  await expect(uploadReceipts("c1", [receipt()])).rejects.toThrow();
  expect(fetchMock).toHaveBeenCalledTimes(calls);
  expect(fetchMock.mock.calls.map(([path]) => path)).not.toContain(receipts);
});
