import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import SapAdminView from "../views/SapAdminView.svelte";

vi.mock("@utsu/portal", async importOriginal => ({
  ...(await importOriginal()),
  api: vi.fn(),
  apiAllPages: vi.fn(),
  downloadReport: vi.fn(),
}));
import { api, apiAllPages } from "@utsu/portal";

afterEach(() => { cleanup(); api.mockReset(); apiAllPages.mockReset(); vi.restoreAllMocks(); });

const post = path => api.mock.calls.find(([p, o]) => p.endsWith(path) && o?.method);

describe("SABP administration", () => {
  it("previews historical rows and requires confirmation for each account", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const items = [
      { line: 2, source: "legacy-1", terms: ["Fall 2020"], decision: "approved", amount_cents: 5000,
        decided_on: "2020-12-01", candidate_uuid: "student", candidate_email: "student@example.test",
        candidate_status: "verified", revision: 0, digest: "row-1", historical_payment: false, errors: [] },
      { line: 3, source: "legacy-2", terms: ["Winter 2021"], decision: "", amount_cents: 0,
        decided_on: "2021-03-01", candidate_uuid: null, digest: "row-2", historical_payment: false,
        errors: ["decision must be approved or rejected"] },
    ];
    apiAllPages.mockResolvedValue([]);
    api.mockImplementation(async (path, opts) => {
      if (path === "/admin/sap/history/preview") return { items, import_available: true };
      if (path === "/admin/sap/history/commit") return { status: "imported", revision: 1 };
      if (path === "/admin/sap/weights") return { csv: "field,answer,points" };
      if (path.startsWith("/admin/sap/applications?")) return { items: [], next_cursor: null };
      return {};
    });
    render(SapAdminView);
    const file = new File(["synthetic csv"], "history.csv", { type: "text/csv" });
    file.text = async () => "synthetic csv";
    await fireEvent.change(screen.getByLabelText("Historical applications CSV"), { target: { files: [file] } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Preview historical applications" })).toBeEnabled());
    await fireEvent.click(screen.getByRole("button", { name: "Preview historical applications" }));
    const button = await screen.findByRole("button", { name: "Confirm and import row 2" });
    expect(screen.getByText(/student@example.test/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Confirm and import row 3" })).toBeDisabled();
    await fireEvent.click(button);
    expect(post("/admin/sap/history/commit")).toBeUndefined();
    confirm.mockReturnValue(true);
    await fireEvent.click(button);
    await waitFor(() => expect(post("/admin/sap/history/commit")).toBeDefined());
    expect(post("/admin/sap/history/commit")[1].body).toMatchObject({
      csv: "synthetic csv", line: 2, digest: "row-1", candidate_uuid: "student", revision: 0, confirm: true,
    });
    expect(await screen.findByText("Result: imported")).toBeInTheDocument();
    expect(button).toBeDisabled();
  });

  it("shows already-imported, retry-pending, active-application notices and account history", async () => {
    const items = [
      { line: 2, source: "legacy-done", terms: ["Fall 2020"], decision: "approved", amount_cents: 5000,
        decided_on: "2020-12-01", candidate_uuid: "u1", candidate_email: "one@example.test",
        candidate_status: "verified", revision: 1, digest: "d1", historical_payment: true,
        status: "already_imported", already_imported: true, retry_pending: false,
        has_active_application: true, has_history: true, errors: [] },
      { line: 3, source: "legacy-retry", terms: ["Winter 2021"], decision: "rejected", amount_cents: 0,
        decided_on: "2021-03-01", candidate_uuid: "u2", candidate_email: "two@example.test",
        candidate_status: "verified", revision: 0, digest: "d2", historical_payment: false,
        status: "ready", already_imported: false, retry_pending: true,
        has_active_application: false, has_history: false, errors: [] },
    ];
    apiAllPages.mockResolvedValue([]);
    api.mockImplementation(async path => {
      if (path === "/admin/sap/history/preview") return { items, import_available: true };
      if (path === "/admin/sap/applications/u1/history") return [{ legacy: { source: "legacy-done" }, past_payment: { amount_cents: 5000 } }];
      if (path === "/admin/sap/weights") return { csv: "field,answer,points" };
      if (path.startsWith("/admin/sap/applications?")) return { items: [], next_cursor: null };
      return {};
    });
    render(SapAdminView);
    const file = new File(["csv"], "history.csv", { type: "text/csv" });
    file.text = async () => "csv";
    await fireEvent.change(screen.getByLabelText("Historical applications CSV"), { target: { files: [file] } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Preview historical applications" })).toBeEnabled());
    await fireEvent.click(screen.getByRole("button", { name: "Preview historical applications" }));
    expect(await screen.findByText("Already imported.")).toBeInTheDocument();
    expect(screen.getByText("Interrupted import — ready to retry.")).toBeInTheDocument();
    expect(screen.getByText(/Attaches to existing active application/)).toBeInTheDocument();
    expect(screen.getByText(/History-only record:/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Confirm and import row 2" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Confirm and import row 3" })).toBeEnabled();
    await fireEvent.click(screen.getByRole("button", { name: "View history for row 2" }));
    expect(await screen.findByText(/"legacy-done"/)).toBeInTheDocument();
  });

  it("saves weights, validates the review count, requires a reason to resolve, and imports history", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    apiAllPages.mockImplementation(async (path, collection = "items") => (await api(path))[collection]);
    api.mockImplementation(async (path, opts) => {
      if (path.startsWith("/admin/sap/applications?")) return { items: [{
        uuid: "student", name: "Student", eligible: true, roster_reason: "", submission_status: "submitted",
        review_stage: "discuss", revision: 7, data: {}, wfni: {}, review_hardship_prepared: true }], next_cursor: null };
      if (path === "/admin/sap/review-report") return {
        items: [{ uuid: "student", review_id: "r1", stage: "discuss", reviews: [], decision: null }],
        next_cursor: null,
      };
      if (path === "/admin/sap/weights") return opts?.method
        ? { hash: "weights-hash" } : { csv: "field,answer,points\nsaved,answer,1" };
      return {};
    });
    render(SapAdminView);
    await screen.findByRole("heading", { name: "Student" });
    await waitFor(() => expect(screen.getByLabelText("WFNI weights CSV")).toHaveValue("field,answer,points\nsaved,answer,1"));

    await fireEvent.input(screen.getByLabelText("WFNI weights CSV"), { target: { value: "field,answer,points" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save WFNI weights" }));
    expect(await screen.findByText("Weights saved (SHA-256: weights-hash). Reload applications to see updated scores.")).toBeInTheDocument();
    expect(post("/admin/sap/weights")[1].body.csv).toBe("field,answer,points");

    const count = screen.getByLabelText("Required reviews (increase only, 2–5)");
    await fireEvent.input(count, { target: { value: "2.5" } });
    await fireEvent.click(screen.getByRole("button", { name: "Increase required reviews" }));
    expect(await screen.findByText("Enter a whole number between 2 and 5.")).toBeInTheDocument();
    expect(post("/review-count")).toBeUndefined();
    await fireEvent.input(count, { target: { value: "3" } });
    await fireEvent.click(screen.getByRole("button", { name: "Increase required reviews" }));
    await waitFor(() => expect(post("/review-count")).toBeDefined());
    expect(post("/review-count")[0]).toBe("/admin/sap/applications/student/review-count");
    expect(post("/review-count")[1].body.required_reviews).toBe(3);

    await fireEvent.click(await screen.findByRole("button", { name: "Resolve disagreement" }));
    expect(await screen.findByText("Enter a reason for resolving the disagreement.")).toBeInTheDocument();
    expect(post("/resolve-review")).toBeUndefined();
    const reason = screen.getByPlaceholderText("Reason for resolving the disagreement");
    await fireEvent.input(reason, { target: { value: "Committee reviewed the disagreement." } });
    await fireEvent.click(screen.getByRole("button", { name: "Resolve disagreement" }));
    await waitFor(() => expect(post("/resolve-review")).toBeDefined());
    expect(post("/resolve-review")[1].body).toEqual({ reason: "Committee reviewed the disagreement.", revision: 7 });

    await fireEvent.input(screen.getByLabelText("Historical source reference"), { target: { value: "B012-01" } });
    await fireEvent.input(screen.getByLabelText("Historical terms (semicolon-separated)"), { target: { value: "Fall 2025; Winter 2026" } });
    await fireEvent.input(screen.getByLabelText("Historical decision date"), { target: { value: "2025-11-01" } });
    await fireEvent.input(screen.getByLabelText("Historical awarded amount"), { target: { value: "500" } });
    await fireEvent.click(screen.getByLabelText("Approved"));
    const ratings = screen.getByLabelText("Historical ratings (optional JSON)");
    await fireEvent.input(ratings, { target: { value: "not json" } });
    await fireEvent.click(screen.getByRole("button", { name: "Import historical decision" }));
    expect(await screen.findByText("Historical ratings must be a JSON array.")).toBeInTheDocument();
    expect(post("/history")).toBeUndefined();
    await fireEvent.input(ratings, { target: { value: '[{"reviewer":"Reviewer","level":3}]' } });
    await fireEvent.click(screen.getByRole("button", { name: "Import historical decision" }));
    await waitFor(() => expect(post("/history")).toBeDefined());
    expect(post("/history")[1].body).toMatchObject({
      source: "B012-01", terms: ["Fall 2025", "Winter 2026"], decided_on: "2025-11-01", amount: 500,
      approved: true, revision: 7, ratings: [{ reviewer: "Reviewer", level: 3 }], confirm: true });
  });

  it("shows the bundled weights as an inactive draft when no configuration exists", async () => {
    apiAllPages.mockImplementation(async (path, collection = "items") => (await api(path))[collection]);
    api.mockImplementation(async path => {
      if (path === "/admin/sap/weights") throw Object.assign(new Error("not configured"), { status: 404 });
      if (path.startsWith("/admin/sap/applications?")) return { items: [], next_cursor: null };
      return { items: [], next_cursor: null };
    });
    render(SapAdminView);
    expect(await screen.findByText(/draft default weights/)).toBeInTheDocument();
    expect(screen.getByLabelText("WFNI weights CSV").value).toContain("disability_mobility,Yes,2");
    expect(post("/admin/sap/weights")).toBeUndefined();
  });

  it("does not substitute defaults or permit saving when loading weights fails", async () => {
    apiAllPages.mockImplementation(async (path, collection = "items") => (await api(path))[collection]);
    api.mockImplementation(async path => {
      if (path === "/admin/sap/weights") throw Object.assign(new Error("Service unavailable"), { status: 503 });
      if (path.startsWith("/admin/sap/applications?")) return { items: [], next_cursor: null };
      return { items: [], next_cursor: null };
    });
    render(SapAdminView);
    expect(await screen.findByText("Service unavailable")).toBeInTheDocument();
    expect(screen.getByLabelText("WFNI weights CSV")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save WFNI weights" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Retry loading weights" })).toBeInTheDocument();
  });
});

