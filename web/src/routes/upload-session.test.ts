// 全站共用的上傳狀態（Story 6.8）：下載聲明只能由上傳頁的勾選框做出來（紅線：開始上傳的那一層）；不接受的不送；
// 取消（建批次的期間也算、空出的名額接著傳）、網路中斷與繼續上傳（每一批各自停）、收檔回 401／409 整個佇列停下、
// 建批次沒有成功時列拿掉；換了人、登出就清掉；帶過來的 PDF 記下是誰的；只放記憶體。資料全是假的。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { datasource } from "../datasource";
import type { SendResult } from "../datasource/types";
import {
  cancelUpload,
  carryFiles,
  continueUpload,
  declarationFromCheckbox,
  dropPageOnlyRows,
  memberSwapInProgress,
  peekCarriedFiles,
  resetUploadsForTest,
  resumeUploads,
  startUpload,
  switchUploadsTo,
  takeCarriedFiles,
  uploadSnapshot,
  watchCachedMember,
} from "./upload-session";

const A = "00000000-0000-4000-8000-00000000000a";
const B = "00000000-0000-4000-8000-00000000000b";
const BATCH = "00000000-0000-4000-8000-0000000000b1";
const BATCH_2 = "00000000-0000-4000-8000-0000000000b2";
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

  it("files carried from the home page never start by themselves and are taken once", () => {
    carryFiles(A, [pdf("a.pdf")]);
    expect(uploads.createBatch).not.toHaveBeenCalled();
    expect(peekCarriedFiles(A)?.map((file) => file.name)).toEqual(["a.pdf"]);
    expect(peekCarriedFiles(A)?.map((file) => file.name)).toEqual(["a.pdf"]);
    expect(takeCarriedFiles(A)?.map((file) => file.name)).toEqual(["a.pdf"]);
    expect(takeCarriedFiles(A)).toBeNull();
  });

  it("files carried by another member are dropped, not handed over", () => {
    carryFiles(A, [pdf("a.pdf")]);
    expect(peekCarriedFiles(B)).toBeNull();
    expect(takeCarriedFiles(B)).toBeNull();
    expect(takeCarriedFiles(A)).toBeNull();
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
    await vi.waitFor(() => expect(uploadSnapshot().paused).toEqual(new Set([BATCH])));
    pending[1]!({ kind: "done", item: { id: "item-2" } as never });
    await vi.waitFor(() => expect(uploadSnapshot().rows[1]!.state).toBe("sent"));
    expect(spy).toHaveBeenCalledTimes(4);
    continueUpload(A);
    // 停住的第 1 份與還沒輪到的第 5 份：還在傳的有 2 份，再開 2 份。
    expect(spy).toHaveBeenCalledTimes(6);
    expect(uploadSnapshot().paused.size).toBe(0);
  });

  it("another batch started after a cut does not resume the cut batch; only 'continue' does", async () => {
    const { spy, pending } = holdSends();
    await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(false, false), () => {});
    pending[0]!({ kind: "network" });
    await vi.waitFor(() => expect(uploadSnapshot().paused).toEqual(new Set([BATCH])));
    vi.mocked(uploads.createBatch).mockResolvedValueOnce({ kind: "done", data: { id: BATCH_2 } as never });
    await startUpload(A, [pdf("b.pdf")], declarationFromCheckbox(false, false), () => {});
    expect(spy.mock.calls.map(([batch, , name]) => [batch, name])).toEqual([
      [BATCH, "a.pdf"],
      [BATCH_2, "b.pdf"],
    ]);
    expect(uploadSnapshot().paused).toEqual(new Set([BATCH]));
    continueUpload(A);
    expect(spy.mock.calls.at(-1)?.slice(0, 3)).toEqual([BATCH, expect.anything(), "a.pdf"]);
  });

  it("a refused or failed batch removes this start's rows (the PDFs stay on the page to start again)", async () => {
    vi.mocked(uploads.createBatch).mockResolvedValueOnce({ kind: "failed", status: 503, code: null });
    const note = new File(["x"], "note.docx", { type: "application/msword" });
    expect(await startUpload(A, [pdf("a.pdf"), note], declarationFromCheckbox(false, false), () => {})).toBe("failed");
    expect(uploadSnapshot().rows).toEqual([]);
    vi.mocked(uploads.createBatch).mockRejectedValueOnce(new TypeError("network"));
    expect(await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(false, false), () => {})).toBe("failed");
    expect(uploadSnapshot().rows).toEqual([]);
  });

  it("cancel while the batch is being created: that PDF is skipped when the batch comes back", async () => {
    const { spy } = holdSends();
    let created: (value: Awaited<ReturnType<typeof uploads.createBatch>>) => void = () => {};
    vi.mocked(uploads.createBatch).mockReturnValueOnce(new Promise((resolve) => (created = resolve)));
    const a = pdf("a.pdf");
    const started = startUpload(A, [a, pdf("b.pdf")], declarationFromCheckbox(false, false), () => {});
    // 建批次期間取消的交還那一份 PDF（上傳頁從已選的拿掉，建批失敗後再按「開始」不會再送）。
    expect(cancelUpload(uploadSnapshot().rows[0]!.key)).toBe(a);
    created({ kind: "done", data: { id: BATCH } as never });
    expect(await started).toBe("started");
    expect(spy.mock.calls.map(([, , name]) => name)).toEqual(["b.pdf"]);
    expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["cancelled", "uploading"]);
    // 批次建好之後取消的不交還（已選的早就清掉了）。
    expect(cancelUpload(uploadSnapshot().rows[1]!.key)).toBeNull();
  });

  it("this tab swapped members while the batch was being created: 'stale' (no second member-swap flow), nothing sent, B sees nothing", async () => {
    const { spy } = holdSends();
    let created: (value: Awaited<ReturnType<typeof uploads.createBatch>>) => void = () => {};
    vi.mocked(uploads.createBatch).mockReturnValueOnce(new Promise((resolve) => (created = resolve)));
    const started = startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(false, false), () => {});
    switchUploadsTo(B);
    created({ kind: "done", data: { id: BATCH } as never });
    expect(await started).toBe("stale");
    expect(spy).not.toHaveBeenCalled();
    expect(uploadSnapshot()).toMatchObject({ memberId: B, rows: [] });
  });

  it("cancelling every running upload starts the next ones", async () => {
    const { spy } = holdSends();
    await startUpload(A, ["1", "2", "3", "4", "5", "6"].map((name) => pdf(`${name}.pdf`)), declarationFromCheckbox(false, false), () => {});
    expect(spy).toHaveBeenCalledTimes(4);
    for (const row of uploadSnapshot().rows.slice(0, 4)) cancelUpload(row.key);
    expect(spy.mock.calls.map(([, , name]) => name)).toEqual(["1.pdf", "2.pdf", "3.pdf", "4.pdf", "5.pdf", "6.pdf"]);
    expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["cancelled", "cancelled", "cancelled", "cancelled", "uploading", "uploading"]);
  });

  it("401 or 409 while sending stops the whole queue and hands it to the page", async () => {
    for (const kind of ["signedOut", "memberChanged"] as const) {
      resetUploadsForTest();
      const { spy, pending } = holdSends();
      await startUpload(A, ["1", "2", "3", "4", "5", "6"].map((name) => pdf(`${name}.pdf`)), declarationFromCheckbox(false, false), () => {});
      const signals = spy.mock.calls.map((call) => call[3].signal);
      pending[0]!({ kind });
      await vi.waitFor(() => expect(uploadSnapshot().stopped).toBe(kind));
      // 還在傳的中止、沒有再送下一份，每一列都回到還沒傳（不是「沒有送出成功」）。
      expect(signals.map((signal) => signal.aborted)).toEqual([false, true, true, true]);
      await Promise.resolve();
      expect(spy).toHaveBeenCalledTimes(4);
      expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["queued", "queued", "queued", "queued", "queued", "queued"]);
      // 同一位再登入時從頭來。
      switchUploadsTo(A);
      expect(uploadSnapshot()).toMatchObject({ rows: [], stopped: null });
      spy.mockRestore();
    }
  });

  it("the server's 'not enough space' marks that row; the rest are still sent (each judged on its own)", async () => {
    const { spy, pending } = holdSends();
    await startUpload(A, ["1", "2", "3", "4", "5"].map((name) => pdf(`${name}.pdf`)), declarationFromCheckbox(true, false), () => {});
    pending[0]!({ kind: "failed", status: 409, code: "upload_quota_exceeded" });
    await vi.waitFor(() => expect(uploadSnapshot().rows[0]!.state).toBe("overQuota"));
    expect(spy).toHaveBeenCalledTimes(5);
  });

  it("upload progress goes into the row's percent", async () => {
    const { spy } = holdSends();
    await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(false, false), () => {});
    spy.mock.calls[0]![3].onProgress(37);
    expect(uploadSnapshot().rows[0]!.percent).toBe(37);
  });

  it("not accepted, cancelled and not-enough-space rows are only for the page they happened on", async () => {
    const { pending } = holdSends();
    const note = new File(["x"], "note.docx", { type: "application/msword" });
    await startUpload(A, [note, pdf("a.pdf"), pdf("b.pdf"), pdf("c.pdf"), pdf("d.pdf", 50 * 1024 * 1024 + 1)], declarationFromCheckbox(true, false), () => {});
    cancelUpload(uploadSnapshot().rows[1]!.key);
    pending[1]!({ kind: "failed", status: 409, code: "upload_quota_exceeded" });
    pending[2]!({ kind: "done", item: { id: "item-c" } as never });
    await vi.waitFor(() => expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["notPdf", "cancelled", "overQuota", "sent", "tooLarge"]));
    dropPageOnlyRows();
    expect(uploadSnapshot().rows.map((row) => row.filename)).toEqual(["c.pdf"]);
  });
});

describe("member change", () => {
  it("another member starts from nothing and the previous uploads are aborted", async () => {
    holdSends();
    await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(true, false), () => {});
    carryFiles(A, [pdf("b.pdf")]);
    const signal = vi.mocked(uploads.sendFile).mock.calls[0]![3].signal;
    switchUploadsTo(B);
    expect(signal.aborted).toBe(true);
    expect(uploadSnapshot()).toMatchObject({ memberId: B, rows: [], paused: new Set(), stopped: null, carried: null });
  });

  it("logging out (no member) aborts and clears everything", async () => {
    holdSends();
    await startUpload(A, [pdf("a.pdf")], declarationFromCheckbox(true, false), () => {});
    const signal = vi.mocked(uploads.sendFile).mock.calls[0]![3].signal;
    switchUploadsTo(null);
    expect(signal.aborted).toBe(true);
    expect(uploadSnapshot()).toMatchObject({ memberId: null, rows: [] });
  });

  it("the swap check is the upload page's: the cached 'who am I' is not this member, none cached counts too", () => {
    expect(memberSwapInProgress(A, A)).toBe(false);
    expect(memberSwapInProgress(B, A)).toBe(true);
    expect(memberSwapInProgress(undefined, A)).toBe(true);
  });

  it("during a member swap a batch that comes back sends nothing; back to this member the rest are sent", async () => {
    const { spy } = holdSends();
    let cached: string | undefined = undefined;
    watchCachedMember(() => cached);
    expect(await startUpload(A, [pdf("a.pdf"), pdf("b.pdf")], declarationFromCheckbox(false, false), () => {})).toBe("started");
    expect(spy).not.toHaveBeenCalled();
    expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["queued", "queued"]);
    cached = B;
    resumeUploads(A);
    expect(spy).not.toHaveBeenCalled();
    cached = A;
    resumeUploads(A);
    expect(spy.mock.calls.map(([, , name]) => name)).toEqual(["a.pdf", "b.pdf"]);
  });

  it("cancel during a member swap does not start the next queued PDF", async () => {
    const { spy } = holdSends();
    let cached: string | undefined = A;
    watchCachedMember(() => cached);
    await startUpload(A, ["1", "2", "3", "4", "5"].map((name) => pdf(`${name}.pdf`)), declarationFromCheckbox(false, false), () => {});
    expect(spy).toHaveBeenCalledTimes(4);
    cached = undefined;
    cancelUpload(uploadSnapshot().rows[0]!.key);
    expect(spy).toHaveBeenCalledTimes(4);
    expect(uploadSnapshot().rows.map((row) => row.state)).toEqual(["cancelled", "uploading", "uploading", "uploading", "queued"]);
  });

  it("keeps nothing in browser storage (memory only, decision 7)", () => {
    const files = [
      "./upload-session.ts",
      "./upload-queries.ts",
      "../pages/UploadPage.tsx",
      "../pages/upload-rows.ts",
      "../components/upload/UploadTable.tsx",
      "../components/upload/UploadAlert.tsx",
      "../pages/UploadConfirm.tsx",
      "../pages/upload-confirm.ts",
      "../datasource/api/uploads.ts",
    ];
    for (const file of files) {
      const code = readFileSync(fileURLToPath(new URL(file, import.meta.url)), "utf-8").replace(/^\s*\/\/.*$/gm, "");
      expect(code, file).not.toMatch(/localStorage|sessionStorage|indexedDB|document\.cookie/);
    }
    // components/upload/ 底下的每一個檔都要在上面的清單裡（之後加的檔不會漏掃）。
    const folder = fileURLToPath(new URL("../components/upload/", import.meta.url));
    expect(readdirSync(folder).filter((name) => !name.includes(".test."))).toEqual(["UploadAlert.tsx", "UploadTable.tsx"]);
  });
});
