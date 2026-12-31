// Money is handled in integer cents, as the API does.
export const formatCents = cents => (cents < 0 ? "-" : "") + "$" + (Math.abs(cents) / 100).toFixed(2);

export { parseDollars } from "@utsu/portal";
