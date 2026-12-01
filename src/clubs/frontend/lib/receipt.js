import { api, completeBucketUpload, encryptBucketFile, readFileAsDataUrl } from "@utsu/portal";

export const MAX_RECEIPT_BYTES = 3_000_000;
const TYPES = ["image/jpeg", "image/png", "image/webp", "application/pdf"];

function validateReceipt(file) {
  if (!TYPES.includes(file.type)) throw new Error(`${file.name}: receipts must be JPEG, PNG, WebP or PDF files.`);
  if (file.size > MAX_RECEIPT_BYTES) throw new Error(`${file.name}: receipts must be under 3 MB.`);
}

async function uploadEncryptedReceipt(bucket, file, publicKey) {
  const { ciphertext, ...envelope } = await encryptBucketFile(file, publicKey, "utsu-receipt-v1");
  const { url, headers } = await api(bucket, { method: "POST", body: envelope });
  const response = await fetch(url, { method: "PUT", headers, body: ciphertext, credentials: "omit", redirect: "error" });
  if (!response.ok) throw new Error(`${file.name}: encrypted receipt upload failed (${response.status}).`);
  return completeBucketUpload(`${bucket}/${envelope.id}/complete`, { resultField: "id" });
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
