import { afterEach, describe, expect, it, vi } from "vitest";
import { readVoidCheque } from "../../profile/lib/cheque.js";
import { api } from "../../../lib/api.js";
import * as bucket from "../../../lib/bucket.js";

vi.mock("../../../lib/api.js", () => ({ api: vi.fn() }));
afterEach(() => { api.mockReset(); vi.restoreAllMocks(); });

const pdf = (bytes, name = "cheque.pdf") => new File([bytes], name, { type: "application/pdf" });

describe("void cheque", () => {
  it("accepts a PDF and returns it as a data URL", async () => {
    api.mockResolvedValue({ enabled: false });
    expect(await readVoidCheque(pdf("%PDF-1.4\n%%EOF"))).toMatch(/^data:application\/pdf;base64,/);
  });

  it("returns an encrypted cheque reference after validating the PDF", async () => {
    const upload = vi.spyOn(bucket, "uploadBucketFile").mockResolvedValue("bucket:cheque");
    const file = pdf("%PDF-1.4\n%%EOF");
    expect(await readVoidCheque(file)).toBe("bucket:cheque");
    expect(upload).toHaveBeenCalledWith("cheque", file);
  });

  it("tells the person what to fix", async () => {
    await expect(readVoidCheque(null)).rejects.toThrow("Choose a PDF");
    await expect(readVoidCheque(pdf("not a pdf"))).rejects.toThrow("must be a PDF");
    await expect(readVoidCheque(pdf("%PDF-" + "0".repeat(3_000_001)))).rejects.toThrow("too large");
    expect(api).not.toHaveBeenCalled();
  });
});
