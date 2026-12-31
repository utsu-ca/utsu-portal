import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import RefundBanking from "../components/RefundBanking.svelte";
import FeeOptOutView from "../views/FeeOptOutView.svelte";
import FeeRefundsView from "../views/FeeRefundsView.svelte";
import { formatCents, parseDollars } from "../lib/money.js";

vi.mock("../../../lib/api.js", async importOriginal => ({ ...(await importOriginal()), api: vi.fn(), apiAllPages: vi.fn(), downloadReport: vi.fn() }));
import { api, apiAllPages, downloadReport } from "../../../lib/api.js";

afterEach(() => { cleanup(); api.mockReset(); apiAllPages.mockReset(); downloadReport.mockReset(); vi.restoreAllMocks(); });

const fee = { id: "f1", name: "Radio levy", description: "", amount_cents: 1000, refundable: true, request: null };
const offer = (banking_status = "not_submitted") => ({
  banking_status, requests: [],
  windows: [
    { id: "fall", open: true, session_label: "Fall-Winter Session 2027-28", opens_at: 0, closes_at: 2_000_000_000, fees: [fee] },
    { id: "summer", open: false, session_label: "Summer Session 2028", opens_at: 2_000_000_000, closes_at: 2_100_000_000, fees: [] },
  ],
});

it("parses and formats money in cents", () => {
  expect(parseDollars("$25.5")).toBe(2550);
  expect(parseDollars("0")).toBeNull();
  expect(parseDollars("1.234")).toBeNull();
  expect(formatCents(1250)).toBe("$12.50");
});

it("requires banking information before a refund can be requested", async () => {
  api.mockResolvedValueOnce(offer());
  render(FeeOptOutView);
  await fireEvent.click(await screen.findByLabelText("Opt out of Radio levy"));
  await fireEvent.click(screen.getByLabelText(/already paid this fee/));
  expect(screen.getByRole("alert")).toHaveTextContent("banking information");
  expect(screen.getByRole("button", { name: "Submit opt-out" })).toBeDisabled();
});

it("submits an opt-out for an unpaid fee", async () => {
  api.mockResolvedValueOnce(offer()).mockResolvedValueOnce({ requests: [] }).mockResolvedValueOnce(offer());
  render(FeeOptOutView);
  await fireEvent.click(await screen.findByLabelText("Opt out of Radio levy"));
  await fireEvent.click(screen.getByRole("button", { name: "Submit opt-out" }));
  await screen.findByText("Your request was recorded.");
  expect(api).toHaveBeenCalledWith("/fees/optout", {
    method: "POST", body: { window: "fall", items: [{ fee_id: "f1", already_paid: false }] },
  });
});

it("tells members their refund is on hold while banking is re-verified", async () => {
  const request = { id: "r1", fee_name: "Radio levy", session_label: "Fall-Winter Session 2027-28", amount_cents: 1000,
    status: "refund_approved", requested_at: 0 };
  api.mockResolvedValueOnce({ ...offer("reverify_requested"), requests: [request] });
  render(FeeOptOutView);
  expect(await screen.findByRole("alert")).toHaveTextContent("refund is on hold");
  expect(screen.getByText(/Payout confirmed/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open banking information" })).toBeInTheDocument();
});

it("lets finance flag incorrect banking and holds the payout until it is verified", async () => {
  const item = { id: "fall:2027:f1:ann", uuid: "ann", name: "Ann Test", fee_name: "Radio levy",
    session_label: "Fall-Winter Session 2027-28", amount_cents: 1000, status: "refund_approved", requested_at: 0,
    banking_status: "on_file", emails: { approved: { status: "not_configured" } } };
  apiAllPages.mockResolvedValueOnce([item]).mockResolvedValueOnce([{ ...item, banking_status: "reverify_requested" }]);
  api.mockResolvedValueOnce({});
  render(FeeRefundsView);
  expect(await screen.findByText(/approved: email not sent/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Mark payout sent" })).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: "Banking details are incorrect" }));
  expect(await screen.findByText(/Payout on hold/)).toBeInTheDocument();
  expect(api).toHaveBeenCalledWith("/finance/fees/refunds/fall%3A2027%3Af1%3Aann/banking/reverify", { method: "POST" });
  expect(screen.queryByRole("button", { name: "Mark payout sent" })).toBeNull();
  expect(screen.getByRole("button", { name: "Send the banking link again" })).toBeInTheDocument();
});

it("reviews refund banking with encoded paths, eligibility and confirmation", async () => {
  const item = { id: "a/b:c", name: "Ann", status: "refund_approved", banking_status: "reverify_received" };
  const onchange = vi.fn();
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  api.mockResolvedValue({ active: { institution_number: "001", transit_number: "12345", account_number: "111" },
    pending: { institution_number: "002", transit_number: "54321", account_number: "222" }, revision: 7 });
  const { rerender } = render(RefundBanking, { item, onchange });
  await fireEvent.click(screen.getByRole("button", { name: "Review new banking details" }));
  expect(await screen.findByText("222")).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: "Download void cheque (PDF)" }));
  expect(downloadReport).toHaveBeenCalledWith("/finance/fees/refunds/a%2Fb%3Ac/banking/cheque", "void-cheque.pdf");
  await fireEvent.click(screen.getByRole("button", { name: "Accept new details" }));
  expect(confirm).toHaveBeenCalledWith("Replace the banking details on file with the new details?");
  expect(api).toHaveBeenCalledTimes(1);
  confirm.mockReturnValue(true);
  await fireEvent.click(screen.getByRole("button", { name: "Accept new details" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/finance/fees/refunds/a%2Fb%3Ac/banking/accept", {
    method: "POST", body: { confirm: true, revision: 7 },
  }));
  expect(onchange).toHaveBeenCalled();
  await rerender({ item: { ...item, status: "paid", banking_status: "on_file" } });
  expect(screen.getByRole("button", { name: "Show banking details" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Banking details are incorrect" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review new banking details" })).not.toBeInTheDocument();
});

it("clears displayed refund banking details after requesting verification", async () => {
  api.mockResolvedValueOnce({ institution_number: "001", transit_number: "12345", account_number: "999" }).mockResolvedValueOnce({});
  render(RefundBanking, { item: { id: "r1", status: "refund_requested", banking_status: "on_file" } });
  await fireEvent.click(screen.getByRole("button", { name: "Show banking details" }));
  expect(await screen.findByText(/account 999/)).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: "Banking details are incorrect" }));
  expect(await screen.findByText(/The member was emailed a link/)).toBeInTheDocument();
  expect(screen.queryByText(/account 999/)).not.toBeInTheDocument();
});
