import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/svelte";
import Finance from "../views/Finance.svelte";
import BankingControls from "../components/BankingControls.svelte";

vi.mock("../../../../web/src/lib/api.js", async importOriginal => ({ ...(await importOriginal()), api: vi.fn(), downloadReport: vi.fn() }));
import { api, downloadReport } from "@utsu/portal";

const ada = { uuid: "u-ada", name: "Ada Lovelace", status: "on_file", approved: true, awarded_amount: 750, request_expires: null, has_cheque: false };
const bob = { uuid: "u-bob", name: "Bob Test", status: "reverify_received", approved: true, awarded_amount: 500, request_expires: null, has_cheque: true };

beforeEach(() => sessionStorage.setItem("token", "t"));
afterEach(() => { cleanup(); api.mockReset(); downloadReport.mockReset(); sessionStorage.clear(); vi.restoreAllMocks(); });

const card = name => screen.getByRole("heading", { name }).closest(".card");

describe("finance portal", () => {
  it("reserves and confirms a batch while keeping EFT export blocked", async () => {
    const batchId = "11111111-1111-4111-8111-111111111111";
    vi.spyOn(crypto, "randomUUID").mockReturnValue(batchId);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let batch = null;
    const candidate = { uid: "u-ada", name: "Ada Lovelace", amount_cents: 75000, bank_status: "on_file",
      application_revision: 4, reserved: false, errors: [] };
    api.mockImplementation(async (path, opts = {}) => {
      if (path.startsWith("/finance/sap/banking?")) return { items: [], next_cursor: null };
      if (path.startsWith("/finance/sap/payouts/candidates?")) return { items: [candidate], next_cursor: null };
      if (path.startsWith("/finance/sap/payouts/batches?")) return { items: batch ? [batch] : [], next_cursor: null };
      if (path === `/finance/sap/payouts/batches/${batchId}` && opts.method === "PUT") {
        batch = { id: batchId, status: "ready", revision: 2, stale: false, total_cents: 75000, unresolved: 1,
          effective_date: opts.body.effective_date, items: [{ uid: "u-ada", amount_cents: 75000, award_id: "award",
            state: "reserved", history: [] }] };
        return batch;
      }
      if (path === `/finance/sap/payouts/batches/${batchId}/confirm`) {
        batch = { ...batch, status: "confirmed", revision: 3 };
        return batch;
      }
      return {};
    });
    render(Finance);
    await fireEvent.click(screen.getByRole("button", { name: "Manage payout batches" }));
    expect(await screen.findByText(/EFT export is blocked/)).toBeInTheDocument();
    const checkbox = await screen.findByRole("checkbox", { name: /Ada Lovelace/ });
    await fireEvent.click(checkbox);
    await fireEvent.click(screen.getByRole("button", { name: "Prepare payout batch" }));
    const confirmButton = await screen.findByRole("button", { name: "Confirm batch" });
    const put = api.mock.calls.find(([path, opts]) => path.endsWith(batchId) && opts?.method === "PUT");
    expect(put[1].body.items).toEqual([{ uid: "u-ada", revision: 4 }]);
    await fireEvent.click(confirmButton);
    await screen.findByText(/Status: confirmed/);
    expect(api.mock.calls.find(([path]) => path.endsWith("/confirm"))[1].body).toEqual({ revision: 2, confirm: true });
    expect(api.mock.calls.some(([path]) => path.endsWith("/export"))).toBe(false);
  });

  it("holds unknown outcomes and resolves returned items with evidence", async () => {
    const batchId = "22222222-2222-4222-8222-222222222222";
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let batch = {
      id: batchId, status: "submitted", revision: 4, stale: false, item_count: 2,
      total_cents: 10000, paid_count: 0, paid_cents: 0, unresolved: 2, unresolved_cents: 10000,
      held_count: 2, effective_date: "2026-12-31",
      export_blocked_reason: "EFT export is blocked pending TD bank channel specification",
      items: [
        { uid: "u-unknown", amount_cents: 4000, award_id: "aw-unk", state: "unknown", history: [] },
        { uid: "u-return", amount_cents: 6000, award_id: "aw-ret", state: "returned", history: [] },
      ],
    };
    api.mockImplementation(async (path, opts = {}) => {
      if (path.startsWith("/finance/sap/banking?")) return { items: [], next_cursor: null };
      if (path.startsWith("/finance/sap/payouts/candidates?")) return { items: [{
        uid: "u-return", name: "Ret User", amount_cents: 6000, bank_status: "on_file",
        application_revision: 1, reserved: true, reservation_state: "returned", prior_attempts: 1, errors: [],
      }], next_cursor: null };
      if (path.startsWith("/finance/sap/payouts/batches?")) return { items: [batch], next_cursor: null };
      if (path === `/finance/sap/payouts/batches/${batchId}/items/aw-ret/resolve` && opts.method === "POST") {
        batch = { ...batch, revision: 5, unresolved: 1, unresolved_cents: 4000, held_count: 1,
          items: [batch.items[0], { ...batch.items[1], state: "released_for_retry" }] };
        return batch;
      }
      return {};
    });
    render(Finance);
    await fireEvent.click(screen.getByRole("button", { name: "Manage payout batches" }));
    expect(await screen.findByText(/prior attempts: 1/)).toBeInTheDocument();
    expect(screen.getByText(/Outcome is uncertain; this payment stays on hold/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Resolve held item" })).toHaveLength(1);
    await fireEvent.change(screen.getByLabelText("Resolution action"), { target: { value: "release_for_retry" } });
    await fireEvent.input(screen.getByLabelText("Resolution evidence reference"), { target: { value: "nsf-notice-1" } });
    await fireEvent.click(screen.getByRole("button", { name: "Resolve held item" }));
    await waitFor(() => expect(api.mock.calls.some(([path]) => path.endsWith("/aw-ret/resolve"))).toBe(true));
    expect(api.mock.calls.find(([path]) => path.endsWith("/aw-ret/resolve"))[1].body).toEqual({
      revision: 4, action: "release_for_retry", reference: "nsf-notice-1", confirm: true,
    });
    expect(await screen.findByText(/u-return: \$60\.00 — released_for_retry/)).toBeInTheDocument();
  });

  it("asks for sign-in when there is no session", () => {
    sessionStorage.clear();
    render(Finance);
    expect(screen.getByText(/Sign in to the portal with your finance account/)).toBeInTheDocument();
    expect(api).not.toHaveBeenCalled();
  });

  it("flags failed validation with one click and tells the controller the applicant was notified", async () => {
    let items = [ada, bob];
    api.mockImplementation(async (path, opts = {}) => {
      if (path.startsWith("/finance/sap/banking?")) return { items, next_cursor: null };
      if (path === "/finance/sap/banking/u-ada/validation-failed") {
        items = [{ ...ada, status: "reverify_requested", request_expires: 2e9 }, bob];
        return { status: "reverify_requested" };
      }
    });
    render(Finance);
    const adaCard = within(await screen.findByRole("heading", { name: "Ada Lovelace" }).then(h => h.closest(".card")));
    expect(adaCard.getByText("On file")).toBeInTheDocument();

    await fireEvent.click(adaCard.getByRole("button", { name: "Banking failed validation" }));  // no confirmation step
    expect(await screen.findByText(/Ada Lovelace was emailed a link/)).toBeInTheDocument();
    const posts = api.mock.calls.filter(([, o]) => o?.method === "POST");
    expect(posts).toHaveLength(1);
    expect(posts[0][0]).toBe("/finance/sap/banking/u-ada/validation-failed");
    await waitFor(() => expect(within(card("Ada Lovelace")).getByText("Waiting for applicant")).toBeInTheDocument());
    expect(within(card("Ada Lovelace")).getByRole("button", { name: "Send the request again" })).toBeInTheDocument();
  });

  it("reviews newly submitted details and the void cheque before accepting", async () => {
    api.mockImplementation(async (path, opts = {}) => {
      if (path.startsWith("/finance/sap/banking?")) return { items: [bob], next_cursor: null };
      if (path === "/finance/sap/banking/u-bob/pending") return {
        active: { institution_number: "001", transit_number: "00023", account_number: "0000456" },
        pending: { institution_number: "002", transit_number: "12345", account_number: "999888" },
        void_cheque: { sha256: "abcdef0123456789", size: 2048, uploaded_at: 1 }, revision: 3 };
      return { status: "on_file" };
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(Finance);
    const bobCard = within(await screen.findByRole("heading", { name: "Bob Test" }).then(h => h.closest(".card")));
    expect(bobCard.queryByRole("button", { name: "Banking failed validation" })).not.toBeInTheDocument();

    await fireEvent.click(bobCard.getByRole("button", { name: "Review new details" }));
    expect(await bobCard.findByText("999888")).toBeInTheDocument();
    expect(bobCard.getByText("Void cheque: PDF, 2 KB, SHA-256 abcdef012345…")).toBeInTheDocument();
    await fireEvent.click(bobCard.getByRole("button", { name: "Download void cheque (PDF)" }));
    expect(downloadReport).toHaveBeenCalledWith("/finance/sap/banking/u-bob/cheque", "void-cheque.pdf");

    await fireEvent.click(bobCard.getByRole("button", { name: "Accept new details" }));
    await waitFor(() => expect(api.mock.calls.some(([p]) => p === "/finance/sap/banking/u-bob/accept")).toBe(true));
    expect(api.mock.calls.find(([p]) => p === "/finance/sap/banking/u-bob/accept")[1].body).toEqual({ confirm: true, revision: 3 });
  });

  it("filters to the records waiting for review", async () => {
    api.mockResolvedValue({ items: [ada, bob], next_cursor: null });
    render(Finance);
    await screen.findByRole("heading", { name: "Ada Lovelace" });
    await fireEvent.change(screen.getByLabelText("Show"), { target: { value: "reverify_received" } });
    expect(screen.queryByRole("heading", { name: "Ada Lovelace" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Bob Test" })).toBeInTheDocument();
  });
});

it("keeps optional SABP destruction and status-dependent controls", async () => {
  const paths = { details: "/admin/banking", flag: "/admin/reverify", pending: "/admin/pending",
    cheque: "/admin/cheque", accept: "/admin/accept", destroy: true };
  const onchange = vi.fn();
  api.mockResolvedValue({ institution_number: "001", transit_number: "12345", account_number: "999" });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const { rerender } = render(BankingControls, { paths, onchange });
  expect(screen.getByRole("button", { name: "Banking failed validation" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Review new details" })).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: "View banking details" }));
  expect(await screen.findByText("999")).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: "Destroy banking details" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/admin/banking", { method: "DELETE", body: { confirm: true } }));
  expect(onchange).toHaveBeenCalled();
  expect(screen.queryByText("999")).not.toBeInTheDocument();
  expect(screen.getByText("Banking details removed from the active store.")).toBeInTheDocument();
  await rerender({ paths: { ...paths, destroy: false }, status: "reverify_received" });
  expect(screen.queryByRole("button", { name: "Destroy banking details" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Banking failed validation" })).not.toBeInTheDocument();
  await rerender({ paths, status: "destroyed" });
  expect(screen.queryByRole("button", { name: "View banking details" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review new details" })).not.toBeInTheDocument();
});

it("retains viewed SABP details after sending a verification request", async () => {
  const paths = { details: "/sap/banking", flag: "/sap/reverify", pending: "/sap/pending",
    cheque: "/sap/cheque", accept: "/sap/accept" };
  api.mockResolvedValueOnce({ institution_number: "001", transit_number: "12345", account_number: "999" }).mockResolvedValueOnce({});
  render(BankingControls, { paths, status: "on_file" });
  await fireEvent.click(screen.getByRole("button", { name: "View banking details" }));
  expect(await screen.findByText("999")).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: "Banking failed validation" }));
  expect(await screen.findByText(/The applicant was emailed a link/)).toBeInTheDocument();
  expect(screen.getByText("999")).toBeInTheDocument();
});
