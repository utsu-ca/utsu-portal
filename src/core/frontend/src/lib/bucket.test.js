import { webcrypto } from "node:crypto";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { completeBucketUpload, uploadBucketFile, uploadScanShots } from "./bucket.js";

const url = "https://files.example.test/object?signature=test";
const headers = { "Content-Type": "application/octet-stream", "If-None-Match": "*" };
const raw = new TextEncoder().encode("private photo");
const dataUrl = `data:image/png;base64,${Buffer.from(raw).toString("base64")}`;
const file = () => new File([raw], "photo.png", { type: "image/png" });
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
  sessionStorage.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it.each(["identity", "recovery", "agm", "cheque"])("encrypts %s files with fresh authenticated keys and returns references", async purpose => {
  const bucket = ["identity", "recovery"].includes(purpose) ? "/api/auth/files/bucket" : "/api/files/bucket";
  const uploads = [];
  const authorization = purpose === "recovery" ? { challenge: "proof +/=", username: "ada@example.test", student_number_trunc: "0123" } : {};
  if (purpose === "recovery") sessionStorage.clear();
  fetchMock.mockImplementation(async (path, init) => {
    if (path.startsWith(`${bucket}?`)) {
      expect(Object.fromEntries(new URLSearchParams(path.split("?")[1]))).toEqual({ purpose });
      return json({ enabled: true, public_key: publicKey, key_id: "a".repeat(64) });
    }
    if (path === bucket) {
      uploads.push(JSON.parse(init.body));
      return json({ url, headers, ...(purpose === "recovery" && { completion_token: "scoped-recovery-capability" }) });
    }
    if (path === url) return { ok: true };
    if (path === `${bucket}/${uploads.at(-1).id}/complete`) {
      expect(JSON.parse(init.body)).toEqual({
        ...authorization, ...(purpose === "recovery" && { completion_token: "scoped-recovery-capability" }),
      });
      return json({ reference: `bucket:reference-${uploads.length}` });
    }
    throw new Error(`Unexpected request: ${path}`);
  });

  const options = { authorization };
  if (purpose === "cheque") {
    expect(await uploadBucketFile(purpose, file(), options)).toBe("bucket:reference-1");
    expect(await uploadBucketFile(purpose, file(), options)).toBe("bucket:reference-2");
  } else {
    expect(await uploadScanShots(purpose, { face: dataUrl, id_card: dataUrl }, options)).toEqual({
      face: "bucket:reference-1", id_card: "bucket:reference-2",
    });
    expect(fetchMock.mock.calls.filter(([path]) => path.startsWith(`${bucket}?`))).toHaveLength(1);
  }
  const rawKeys = [];
  const puts = fetchMock.mock.calls.filter(([path]) => path === url);
  for (const [index, [, put]] of puts.entries()) {
    const payload = uploads[index];
    const { body, ...init } = put;
    expect(init).toEqual({ method: "PUT", headers, credentials: "omit", redirect: "error" });
    expect(body).toBeInstanceOf(Blob);
    expect(body.size).toBe(raw.byteLength + 16);
    const ciphertext = await body.arrayBuffer();
    expect(payload).toEqual({
      ...authorization, purpose, id: expect.stringMatching(/^[0-9a-f-]{36}$/),
      size: raw.byteLength, media_type: "image/png", nonce: expect.stringMatching(/^[A-Za-z0-9+/]{16}$/),
      wrapped_key: expect.any(String),
      key_id: "a".repeat(64),
      checksum: Buffer.from(await webcrypto.subtle.digest("SHA-256", ciphertext)).toString("base64"),
    });
    const key = await webcrypto.subtle.unwrapKey("raw", Buffer.from(payload.wrapped_key, "base64"), keys.privateKey,
      "RSA-OAEP", "AES-GCM", true, ["decrypt"]);
    rawKeys.push(Buffer.from(await webcrypto.subtle.exportKey("raw", key)));
    const params = {
      name: "AES-GCM", iv: Buffer.from(payload.nonce, "base64"),
      additionalData: new TextEncoder().encode(`utsu-file-v1:${purpose}:${payload.id}`),
    };
    const plaintext = await webcrypto.subtle.decrypt(params, key, ciphertext);
    expect(Buffer.from(plaintext)).toEqual(Buffer.from(raw));
    await expect(webcrypto.subtle.decrypt({ ...params, additionalData: new TextEncoder().encode("wrong-purpose-or-id") }, key, ciphertext)).rejects.toThrow();
  }
  expect(rawKeys[0]).toHaveLength(32);
  expect(rawKeys[1]).toHaveLength(32);
  expect(rawKeys[0]).not.toEqual(rawKeys[1]);
  expect(uploads[0].id).not.toBe(uploads[1].id);
  expect(uploads[0].nonce).not.toBe(uploads[1].nonce);
  for (const [path, init] of fetchMock.mock.calls.filter(([path]) => path !== url)) {
    expect(path.startsWith("/api/")).toBe(true);
    expect(init.headers.Authorization).toBe(purpose === "recovery" ? undefined : "Bearer portal-token");
  }
});

it("polls recovery completion with the same proof and grant capability without putting secrets in URLs", async () => {
  vi.useFakeTimers();
  sessionStorage.clear();
  const authorization = {
    challenge: "challenge", username: "ada@example.test", student_number_trunc: "0123",
    completion_token: "scoped-completion-capability",
  };
  fetchMock.mockResolvedValueOnce({ ...json({ status: "verifying" }), status: 202 })
    .mockResolvedValueOnce({ ...json({ status: "verifying" }), status: 202 })
    .mockResolvedValueOnce(json({ reference: "bucket:v1:verified:42" }));
  const pending = completeBucketUpload("/auth/files/bucket/upload-id/complete", { authorization });
  await vi.advanceTimersByTimeAsync(999);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1_000);
  expect(await pending).toBe("bucket:v1:verified:42");
  expect(fetchMock).toHaveBeenCalledTimes(3);
  for (const [path, init] of fetchMock.mock.calls) {
    expect(path).toBe("/api/auth/files/bucket/upload-id/complete");
    expect(init).toMatchObject({ method: "POST", body: JSON.stringify(authorization) });
    expect(init.headers.Authorization).toBeUndefined();
  }
});

it("stops pending verification after 60 seconds with no plaintext fallback", async () => {
  vi.useFakeTimers();
  fetchMock.mockResolvedValue({ ...json({ status: "verifying" }), status: 202 });
  const outcome = completeBucketUpload("/files/bucket/upload-id/complete").catch(error => error);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(await outcome).toEqual(expect.objectContaining({
    message: expect.stringMatching(/timed out.*no plaintext fallback/i),
  }));
  expect(fetchMock).toHaveBeenCalledTimes(60);
  expect(vi.getTimerCount()).toBe(0);
  expect(fetchMock.mock.calls.every(([path, init]) =>
    path === "/api/files/bucket/upload-id/complete" && init.body === "{}")).toBe(true);
});

it("rejects uploads without a configured bucket", async () => {
  fetchMock.mockResolvedValue(json({ enabled: false }));
  vi.stubGlobal("crypto", undefined);
  await expect(uploadScanShots("identity", { face: dataUrl, id_card: dataUrl })).rejects.toThrow("not configured");
  await expect(uploadBucketFile("cheque", file())).rejects.toThrow("not configured");
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(fetchMock.mock.calls.map(([path]) => path)).toEqual([
    "/api/auth/files/bucket?purpose=identity", "/api/files/bucket?purpose=cheque",
  ]);
});

it.each([
  ["configuration request", 1], ["missing public key", 1], ["invalid config", 1], ["invalid public key", 1],
  ["insecure context", 1], ["grant", 2], ["PUT response", 3], ["PUT rejection", 3],
  ["completion", 4], ["missing reference", 4],
])("never falls back to plaintext after %s failure", async (stage, calls) => {
  const failure = { ok: false, status: 403, json: async () => ({ detail: "Denied." }) };
  let config = { enabled: true, public_key: publicKey };
  if (stage === "missing public key") config = { enabled: true };
  if (stage === "invalid config") config = {};
  if (stage === "invalid public key") config.public_key = "bad";
  if (stage === "insecure context") vi.stubGlobal("crypto", undefined);
  fetchMock.mockResolvedValueOnce(stage === "configuration request" ? failure : json(config));
  fetchMock.mockResolvedValueOnce(stage === "grant" ? failure : json({ url, headers }));
  if (stage === "PUT rejection") fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  else fetchMock.mockResolvedValueOnce(stage === "PUT response" ? failure : { ok: true });
  fetchMock.mockResolvedValueOnce(stage === "missing reference" ? json({}) : failure);
  await expect(uploadBucketFile("identity", file())).rejects.toThrow();
  expect(fetchMock).toHaveBeenCalledTimes(calls);
  expect(fetchMock.mock.calls.filter(([, init]) => init.body).every(([, init]) =>
    typeof init.body !== "string" || !init.body.includes("data:"))).toBe(true);
});
