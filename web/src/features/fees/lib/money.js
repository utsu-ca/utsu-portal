// Fees are handled in integer cents, as the API does.
export const formatCents = cents => (cents == null ? "—" : (cents < 0 ? "-" : "") + "$" + (Math.abs(cents) / 100).toFixed(2));

// "12.5" -> 1250. Returns null for anything that is not a positive amount with at most two decimals.
export function parseDollars(text) {
  const value = String(text ?? "").trim().replace(/^\$/, "");
  if (!/^\d+(\.\d{1,2})?$/.test(value)) return null;
  const cents = Math.round(Number(value) * 100);
  return cents > 0 ? cents : null;
}

export const formatDate = seconds => new Date(seconds * 1000).toLocaleDateString(undefined, { dateStyle: "long" });

export const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
  "October", "November", "December"];

export const STATUS_LABELS = {
  opted_out: "Opted out", refund_requested: "Refund requested", refund_approved: "Refund approved",
  refunded: "Refund sent", denied: "Refund denied", withdrawn: "Withdrawn",
};

// Banking states that hold a refund payout, and what to tell the member about each.
export const BANKING_HOLDS = {
  reverify_requested: "We could not verify your banking information, so your refund is on hold. Open the link we emailed you to re-enter your details.",
  reverify_received: "We received your new banking details and will pay your refund once our finance team has checked them.",
  destroyed: "Your banking information was removed, so we cannot pay your refund until you submit it again.",
  not_submitted: "We need your banking information to pay your refund.",
};

export const EMAIL_OUTCOMES = {
  sent: "member emailed", not_configured: "email not sent: delivery is not configured",
  unknown: "email delivery could not be confirmed", no_email: "email not sent: no verified address",
  duplicate: "email already sent",
};
