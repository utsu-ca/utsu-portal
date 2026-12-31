// "12.5" -> 1250. Returns null for anything that is not a positive amount with at most two decimals.
export function parseDollars(text) {
  const value = String(text ?? "").trim().replace(/^\$/, "");
  if (!/^\d+(\.\d{1,2})?$/.test(value)) return null;
  const cents = Math.round(Number(value) * 100);
  return cents > 0 ? cents : null;
}
