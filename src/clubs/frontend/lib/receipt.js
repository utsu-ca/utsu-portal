import { api, readFileAsDataUrl } from "@utsu/portal";

export const MAX_RECEIPT_BYTES = 3_000_000;
const TYPES = ["image/jpeg", "image/png", "image/webp", "application/pdf"];
const base64 = bytes => btoa(String.fromCharCode(...new Uint8Array(bytes)));

function validateReceipt(file) {
  if (!TYPES.includes(file.type)) throw new Error(`${file.name}: receipts must be JPEG, PNG, WebP or PDF files.`);
  if (file.size > MAX_RECEIPT_BYTES) throw new Error(`${file.name}: receipts must be under 3 MB.`);
}

async function uploadEncryptedReceipt(bucket, file, publicKey) {
  const id = crypto.randomUUID();
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const key = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, true, ["encrypt"]);
  const additionalData = new TextEncoder().encode(`utsu-receipt-v1:${id}`);
  const ciphertext = await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce, additionalData }, key, await file.arrayBuffer());
  const wrappedKey = await crypto.subtle.wrapKey("raw", key, publicKey, "RSA-OAEP");
  const checksum = await crypto.subtle.digest("SHA-256", ciphertext);
  const { url, headers } = await api(bucket, { method: "POST", body: {
    id, size: file.size, media_type: file.type, nonce: base64(nonce), wrapped_key: base64(wrappedKey), checksum: base64(checksum),
  } });
  const response = await fetch(url, { method: "PUT", headers, body: new Blob([ciphertext]), credentials: "omit", redirect: "error" });
  if (!response.ok) throw new Error(`${file.name}: encrypted receipt upload failed (${response.status}).`);
  return (await api(`${bucket}/${id}/complete`, { method: "POST" })).id;
}

export async function uploadReceipts(club, files) {
  for (const file of files) validateReceipt(file);
  const receipts = `/clubs/${club}/receipts`;
  const bucket = `${receipts}/bucket`;
  const config = await api(bucket);
  const ids = [];
  if (config?.enabled === false) {
    for (const file of files) {
      const data_url = await readFileAsDataUrl(file);
      ids.push((await api(receipts, { method: "POST", body: { data_url } })).id);
    }
    return ids;
  }
  if (config?.enabled !== true || !config.public_key) throw new Error("Receipt upload configuration is invalid.");
  if (!globalThis.crypto?.subtle || !crypto.randomUUID) throw new Error("Encrypted receipt uploads require a secure browser context.");
  const spki = Uint8Array.from(atob(config.public_key), char => char.charCodeAt(0));
  const publicKey = await crypto.subtle.importKey("spki", spki, { name: "RSA-OAEP", hash: "SHA-256" }, false, ["wrapKey"]);
  for (const file of files) ids.push(await uploadEncryptedReceipt(bucket, file, publicKey));
  return ids;
}
