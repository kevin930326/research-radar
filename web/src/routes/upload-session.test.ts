// 全站共用的上傳狀態（Story 6.8）：下載聲明只能由上傳頁的勾選框做出來（紅線：開始上傳的那一層）；不接受的不送；
// 取消、網路中斷與繼續上傳；換了人就清掉；只放記憶體。資料全是假的。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { datasource } from "../datasource";
import type { SendResult } from "../datasource/types";
import {
  cancelUpload,
  carryFiles,
  continueUpload,
  declarationFromCheckbox,
  resetUploadsForTest,
  startUpload,
  switchUploadsTo,
  takeCarriedFiles,
  uploadSnapshot,
} from "./upload-session";

const A = "00000000-0000-4000-8000-00000000000a";
const B = "00000000-0000-4000-8000-00000000000b";
const BATCH = "00000000-0000-4000-8000-0000000000b1";
const uploads = datasource.uploads!;

function pdf(name: string, size = 10): File {
  return new File([new Uint8Array(size)], name, { type: "application/pdf" });
}

/** 收一份 PDF 的假實作：每一份都等測試放行。 */
function holdSends() {
  const pending: ((result: SendResult) => void)[] = [];
  const spy = vi.spyOn(uploads, "sendFile").mockImplementation((_batch, _file, _name, { signal }) => {
    return new Promise((resolve) => {
      signal.addEventListener("abort", () => resolve({ kind: "aborted" }));
      pending.push(resolve);
    });
  });
  return { spy, pending };
}

beforeEach(() => {
  resetUploadsForTest();
  vi.spyOn(uploads, "createBatch").mockResolvedValue({ kind: "done", data: { id: BATCH } as never });
});

afterEach(() => {
  vi.restoreAllMocks();
  resetUploadsForTest();
});

describe("declaration (red line: no upload as declared without the checkbox)", () => {
  it("a declaration not made by the checkbox is refused before any request", async () => {
    await expect(startUpload(A, [pdf("a.pdf")], { declared: true, share: false }, () => {})).rejects.toThrow();
    expect(uploads.createBatch).not.toHaveBeenCalled();
  });

  it("the batch carries exactly what the checkbox said; declared never shares", async () => {
    holdSends();
    await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(false, true), () => {});
    await startUpload(A, [pdf("b.pdf")], declarationFromCheckbox(true, true), () => {});
    expect(vi.mocked(uploads.createBatch).mock.calls.map(([body]) => body)).toEqual([
      { declared: false, share_out_of_scope: true, file_count: 1 },
      { declared: true, share_out_of_scope: false, file_count: 1 },
    ]);
  });

  it("files carried from the home page never start by themselves", () => {
    carryFiles([pdf("a.pdf")]);
    expect(uploads.createBatch).not.toHaveBeenCalled();
    expect(takeCarriedFiles()?.map((file) => file.name)).toEqual(["a.pdf"]);
    expect(takeCarriedFiles()).toBeNull();
  });
});

describe("rows", () => {
  it("not a PDF and over 50 MB are listed but not sent", async () => {
    const { spy } = holdSends();
    const note = new File(["x"], "note.docx", { type: "application/msword" });
    const big = pdf("big.pdf", 50 * 1024 * 1024 + 1);
    expect(await startUpload(A, [note, big], declarationFromCheckbox(false, false), () => {})).toBe("nothing");
    expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["notPdf", "tooLarge"]);
    expect(uploads.createBatch).not.toHaveBeenCalled();
    expect(spy).not.toHaveBeenCalled();
  });

  it("sends four at a time; done rows keep the item id; cancel stops one", async () => {
    const { spy, pending } = holdSends();
    const sent = vi.fn();
    await startUpload(A, ["1", "2", "3", "4", "5"].map((name) => pdf(`${name}.pdf`)), declarationFromCheckbox(true, false), sent);
    expect(spy).toHaveBeenCalledTimes(4);
    cancelUpload(uploadSnapshot().rows[4]!.key);
    pending[0]!({ kind: "done", item: { id: "item-1" } as never });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["sent", "uploading", "uploading", "uploading", "cancelled"]);
    expect(uploadSnapshot().rows[0]!.itemId).toBe("item-1");
    expect(spy).toHaveBeenCalledTimes(4);
  });

  it("a network cut stops the rest until 'continue'", async () => {
    const { spy, pending } = holdSends();
    await startUpload(A, ["1", "2", "3", "4", "5"].map((name) => pdf(`${name}.pdf`)), declarationFromCheckbox(false, false), () => {});
    pending[0]!({ kind: "network" });
    await vi.waitFor(() => expect(uploadSnapshot().interrupted).toBe(true));
    pending[1]!({ kind: "done", item: { id: "item-2" } as never });
    await vi.waitFor(() => expect(uploadSnapshot().rows[1]!.state).toBe("sent"));
    expect(spy).toHaveBeenCalledTimes(4);
    continueUpload(A, () => {});
    // 停住的第 1 份與還沒輪到的第 5 份：還在傳的有 2 份，再開 2 份。
    expect(spy).toHaveBeenCalledTimes(6);
    expect(uploadSnapshot().interrupted).toBe(false);
  });

  it("a refused batch marks the rows as not sent", async () => {
    vi.mocked(uploads.createBatch).mockResolvedValueOnce({ kind: "failed", status: 503, code: null });
    expect(await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(false, false), () => {})).toBe("failed");
    expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["failed"]);
  });
});

describe("member change", () => {
  it("another member starts from nothing and the previous uploads are aborted", async () => {
    holdSends();
    await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(true, false), () => {});
    carryFiles([pdf("b.pdf")]);
    const signal = vi.mocked(uploads.sendFile).mock.calls[0]![3].signal;
    switchUploadsTo(B);
    expect(signal.aborted).toBe(true);
    expect(uploadSnapshot()).toMatchObject({ memberId: B, rows: [], interrupted: false, carried: null });
  });

  it("keeps nothing in browser storage (memory only, decision 7)", () => {
    const code = readFileSync(fileURLToPath(new URL("./upload-session.ts", import.meta.url)), "utf-8").replace(/^\s*\/\/.*$/gm, "");
    expect(code).not.toMatch(/localStorage|sessionStorage|indexedDB|document\.cookie/);
  });
});
