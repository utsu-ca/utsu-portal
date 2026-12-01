import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import RecoveryView from "./RecoveryView.svelte";
import { api } from "../lib/api.js";
import * as bucket from "../lib/bucket.js";

vi.mock("../lib/api.js", async importOriginal => ({ ...(await importOriginal()), api: vi.fn() }));

afterEach(() => {
  cleanup();
  api.mockReset();
  vi.restoreAllMocks();
  sessionStorage.clear();
});

it.each([false, true])("authorizes recovery scan uploads with the challenge and target proof (upload fails: %s)", async fails => {
  sessionStorage.clear();
  api.mockResolvedValue({ challenge: "recovery-challenge", phrase: "ABC123" });
  const upload = vi.spyOn(bucket, "uploadScanShots");
  if (fails) upload.mockRejectedValue(new Error("Encrypted upload failed."));
  else upload.mockResolvedValue({ face: "bucket:face", id_card: "bucket:id" });
  render(RecoveryView, { identifier: "ada@example.test", legalFirst: "Ada", legalLast: "Lovelace" });
  await fireEvent.input(screen.getByLabelText("Last 4 digits of student number"), { target: { value: "0123" } });
  await fireEvent.click(screen.getByRole("button", { name: "Upload photos instead" }));
  await screen.findByText("ABC123");
  for (const label of ["face", "ID card"]) {
    await fireEvent.change(screen.getByLabelText(`Upload ${label} photo`), {
      target: { files: [new File(["photo"], "photo.png", { type: "image/png" })] },
    });
    await screen.findByAltText(`${label} photo preview`);
  }
  await fireEvent.click(screen.getByRole("button", { name: "Submit request" }));
  await waitFor(() => expect(upload).toHaveBeenCalledWith("recovery", {
    face: "data:image/png;base64,cGhvdG8=", id_card: "data:image/png;base64,cGhvdG8=",
  }, { authorization: { challenge: "recovery-challenge", username: "ada@example.test", student_number_trunc: "0123" } }));
  if (fails) {
    expect(await screen.findByText("Encrypted upload failed.")).toBeInTheDocument();
    expect(api.mock.calls.some(([path]) => path === "/recovery/request")).toBe(false);
  } else {
    await waitFor(() => expect(api).toHaveBeenCalledWith("/recovery/request", { method: "POST", body: {
      username: "ada@example.test", student_number_trunc: "0123", new_email: null, otp: null,
      first_name: "Ada", last_name: "Lovelace", division_codes: [""],
      challenge: "recovery-challenge", face: "bucket:face", id_card: "bucket:id",
    } }));
  }
});
