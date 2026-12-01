import { api } from "./api.js";
import { readFileAsDataUrl } from "./file.js";

const PURPOSES = ["identity", "recovery", "agm", "cheque"];
const base64 = bytes => btoa(String.fromCharCode(...new Uint8Array(bytes)));

export async function encryptBucketFile(file, publicKey, aadPrefix) {
  const id = crypto.randomUUID();
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const key = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, true, ["encrypt"]);
  const additionalData = new TextEncoder().encode(`${aadPrefix}:${id}`);
  const ciphertext = await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce, additionalData }, key, await file.arrayBuffer());
  const wrappedKey = await crypto.subtle.wrapKey("raw", key, publicKey, "RSA-OAEP");
  const checksum = await crypto.subtle.digest("SHA-256", ciphertext);
  return {
    id, size: file.size, media_type: file.type, nonce: base64(nonce),
    wrapped_key: base64(wrappedKey), checksum: base64(checksum), ciphertext: new Blob([ciphertext]),
  };
}

export async function completeBucketUpload(path, { authorization = {}, resultField = "reference" } = {}) {
  const body = { ...authorization };
  const deadline = Date.now() + 60_000;
  for (let attempt = 0; attempt <= 60; attempt++) {
    const result = await api(path, { method: "POST", body });
    if (result?.status !== "verifying") {
      if (typeof result?.[resultField] !== "string" || !result[resultField]) throw new Error("File upload completion is invalid.");
      return result[resultField];
    }
    const remaining = deadline - Date.now();
    if (remaining <= 0 || attempt === 60) break;
    await new Promise(resolve => setTimeout(resolve, Math.min(1_000, remaining)));
    if (Date.now() >= deadline) break;
  }
  throw new Error("Encrypted upload verification timed out. Please try submitting again later; no plaintext fallback was used.");
}

function asBlob(file) {
  if (typeof file !== "string") return file;
  const match = /^data:([^;,]+);base64,([A-Za-z0-9+/]*={0,2})$/.exec(file);
  if (!match) throw new Error("The scan could not be read. Capture it again.");
  return new Blob([Uint8Array.from(atob(match[2]), char => char.charCodeAt(0))], { type: match[1] });
}

async function uploadFiles(purpose, files, { authorization = {} } = {}) {
  if (!PURPOSES.includes(purpose)) throw new Error("Invalid file upload purpose.");
  const bucket = ["identity", "recovery"].includes(purpose) ? "/auth/files/bucket" : "/files/bucket";
  const query = new URLSearchParams({ purpose });
  const config = await api(`${bucket}?${query}`);
  if (config?.enabled === false) {
    return Promise.all(files.map(file => typeof file === "string" ? file : readFileAsDataUrl(file)));
  }
  if (config?.enabled !== true || !config.public_key) throw new Error("File upload configuration is invalid.");
  if (!globalThis.crypto?.subtle || !crypto.randomUUID) throw new Error("Encrypted uploads require a secure browser context.");
  const spki = Uint8Array.from(atob(config.public_key), char => char.charCodeAt(0));
  const publicKey = await crypto.subtle.importKey("spki", spki, { name: "RSA-OAEP", hash: "SHA-256" }, false, ["wrapKey"]);
  const references = [];
  for (const input of files) {
    const { ciphertext, ...envelope } = await encryptBucketFile(asBlob(input), publicKey, `utsu-file-v1:${purpose}`);
    const { url, headers, completion_token } = await api(bucket, { method: "POST", body: {
      ...authorization, ...envelope, purpose,
    } });
    const response = await fetch(url, { method: "PUT", headers, body: ciphertext, credentials: "omit", redirect: "error" });
    if (!response.ok) throw new Error(`Encrypted file upload failed (${response.status}).`);
    references.push(await completeBucketUpload(`${bucket}/${envelope.id}/complete`, { authorization: {
      ...authorization, ...(completion_token !== undefined && { completion_token }),
    } }));
  }
  return references;
}

// Only an explicitly disabled bucket falls back to the existing data URL fields.
export async function uploadBucketFile(purpose, file, options) {
  return (await uploadFiles(purpose, [file], options))[0];
}

export async function uploadScanShots(purpose, shots, options) {
  const [face, id_card] = await uploadFiles(purpose, [shots.face, shots.id_card], options);
  return { face, id_card };
}
