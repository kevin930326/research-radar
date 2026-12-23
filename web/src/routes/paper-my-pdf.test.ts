// 論文頁「我的 PDF」的送出（Story 6.10）：聲明只收勾選框做出來、而且勾了的（不是就丟例外、什麼都不送）；上傳後等辨認、
// 每一種結果對到畫面的哪一個樣子；選的 PDF 能不能傳；移出要先擋下的原因；移出被拒時把原因交給畫面；手填書目刪掉後清快取。
import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { LibraryChangeResult, LibrarySource, PaperPage, UploadSource } from "../datasource/types";
import { sendLibraryChange } from "./library-change";
import {
  confirmTargetListed,
  forgetDeletedEntry,
  formDeclaration,
  pickProblem,
  removeBlockedBy,
  sendDelete,
  sendPaperUpload,
  uploadFromForm,
  type Mode,
} from "./paper-my-pdf";
import { declarationFromCheckbox, type Declaration } from "./upload-session";

const MEMBER = "00000000-0000-4000-8000-00000000000a";
const PAPER = "00000000-0000-4000-8000-0000000000a1";

type Status = "received" | "identifying" | "matched" | "duplicate" | "mismatch_confirm" | "over_quota" | "needs_manual" | "failed" | "replace_confirm";

/**
 * 假的上傳來源：建一批、收檔回 `sent`，之後每讀一次那一批回 `later` 的下一個狀態；`"throw"` 是那一次讀取失敗（網路、伺服器錯誤：
 * 資料來源層丟例外）。
 */
function fakeSource({
  batch = { kind: "done", data: { id: "b-1" } },
  sent = { kind: "done", item: { id: "i-1", batch_id: "b-1", status: "received", size_bytes: 10 } },
  later = [] as (Status | "throw")[],
  title,
}: {
  batch?: unknown;
  sent?: unknown;
  later?: (Status | "throw")[];
  /** 從 PDF 讀出的標題（那一項的 `pdf_title`）；沒給是沒有這一欄。 */
  title?: string | null;
} = {}) {
  const queue = [...later];
  const source = {
    createBatch: vi.fn(async () => batch),
    sendFile: vi.fn<(...args: unknown[]) => Promise<typeof sent>>(async () => sent),
    batchItems: vi.fn(async () => {
      const status = queue.shift() ?? "identifying";
      if (status === "throw") throw new Error("GET upload-items: HTTP 503");
      return { kind: "found", data: { items: [{ id: "i-1", status, ...(title === undefined ? {} : { pdf_title: title }) }], total: 1 } };
    }),
  };
  return source as typeof source & UploadSource;
}

const FILE = new File(["%PDF-1.4"], "paper.pdf", { type: "application/pdf" });

function run(source: UploadSource, declaration: Declaration, signal = new AbortController().signal, pollMs = 1) {
  return sendPaperUpload(source, {
    memberId: MEMBER,
    paperId: PAPER,
    file: FILE,
    declaration,
    signal,
    pollMs: () => pollMs,
    onProgress: () => {},
    onIdentifying: () => {},
  });
}

describe("sendPaperUpload: the declaration", () => {
  it("throws and sends nothing when the declaration is not from the checkbox", async () => {
    const source = fakeSource();
    const forged = Object.freeze({ declared: true, share: false });
    await expect(run(source, forged)).rejects.toThrow();
    expect(source.createBatch).not.toHaveBeenCalled();
    expect(source.sendFile).not.toHaveBeenCalled();
  });

  it("throws and sends nothing when the checkbox was not ticked", async () => {
    const source = fakeSource();
    await expect(run(source, declarationFromCheckbox(false, false))).rejects.toThrow();
    expect(source.createBatch).not.toHaveBeenCalled();
  });

  it("with the ticked checkbox: one declared, unshared file aimed at this paper", async () => {
    const source = fakeSource({ later: ["matched"] });
    expect(await run(source, declarationFromCheckbox(true, false))).toEqual({ kind: "done", outcome: { kind: "placed" } });
    expect(source.createBatch).toHaveBeenCalledWith({ declared: true, share_out_of_scope: false, file_count: 1, target_paper_id: PAPER }, MEMBER);
    expect(source.sendFile.mock.calls[0]![0]).toBe("b-1");
    expect(source.sendFile.mock.calls[0]![2]).toBe("paper.pdf");
  });
});

describe("sendDelete: what the confirm shows afterwards", () => {
  // usePaperWrite 的替身：照它的規則，成功回 apply 的結果，其他（含丟例外）回 null。
  const write = (async (request: { write: (expected: string) => Promise<{ kind: string }>; apply: (done: never, expected: string) => unknown }) => {
    try {
      const result = await request.write(MEMBER);
      return result.kind === "done" ? request.apply(result as never, MEMBER) : null;
    } catch {
      return null;
    }
  }) as unknown as Parameters<typeof sendDelete>[0];

  it.each([
    ["deleted", { kind: "done", data: {} }, "deleted"],
    ["a server error", { kind: "failed", status: 500 }, "failed"],
    ["the entry still has a PDF (409)", { kind: "failed", status: 409 }, "failed"],
    ["already gone (404)", { kind: "failed", status: 404 }, "unchanged"],
    ["signed out", { kind: "signedOut" }, "unchanged"],
    ["another member", { kind: "memberChanged" }, "unchanged"],
  ])("%s", async (_label, result, outcome) => {
    const request = vi.fn(async () => result as never);
    expect(await sendDelete(write, request)).toBe(outcome);
    expect(request).toHaveBeenCalledExactlyOnceWith(MEMBER);
  });

  it("the network drops: failed", async () => {
    expect(await sendDelete(write, () => Promise.reject(new TypeError("network")))).toBe("failed");
  });
});

describe("sendPaperUpload: outcomes", () => {
  const ticked = () => declarationFromCheckbox(true, false);

  it.each([
    [["identifying", "matched"], { kind: "placed" }],
    [["duplicate"], { kind: "placed" }],
    [["mismatch_confirm"], { kind: "mismatch", itemId: "i-1", pdfTitle: null }],
    [["over_quota"], { kind: "noSpace" }],
    [["needs_manual"], { kind: "failed", itemId: "i-1" }],
    [["failed"], { kind: "failed", itemId: "i-1" }],
    // 第一輪修正 P2：後端的 DECLINABLE_STATUSES 有 replace_confirm，帶著那一項（重試、取消時「不加入」）。
    [["replace_confirm"], { kind: "failed", itemId: "i-1" }],
  ] as [Status[], unknown][])("waits through processing, then %j → %j", async (later, outcome) => {
    const source = fakeSource({ later });
    expect(await run(source, ticked())).toEqual({ kind: "done", outcome });
  });

  it.each([
    ["a title", "A Title Read From the PDF"],
    ["none (null)", null],
  ])("another paper: the title read from the PDF comes along (%s)", async (_label, title) => {
    const source = fakeSource({ later: ["identifying", "mismatch_confirm"], title });
    expect(await run(source, ticked())).toEqual({ kind: "done", outcome: { kind: "mismatch", itemId: "i-1", pdfTitle: title } });
  });

  it("the quota is full when the file arrives (409 upload_quota_exceeded): no space", async () => {
    const source = fakeSource({ sent: { kind: "failed", status: 409, code: "upload_quota_exceeded" } });
    expect(await run(source, ticked())).toEqual({ kind: "done", outcome: { kind: "noSpace" } });
    expect(source.batchItems).not.toHaveBeenCalled();
  });

  it.each([
    ["the batch is refused", { batch: { kind: "failed", status: 503, code: null } }],
    ["the file is refused", { sent: { kind: "failed", status: 422, code: "upload_not_pdf" } }],
    ["the network drops", { sent: { kind: "network" } }],
  ])("%s: not uploaded", async (_label, options) => {
    expect(await run(fakeSource(options), ticked())).toEqual({ kind: "done", outcome: { kind: "failed", itemId: null } });
  });

  it("401 and 409 member_changed are passed on", async () => {
    expect(await run(fakeSource({ batch: { kind: "signedOut" } }), ticked())).toEqual({ kind: "signedOut" });
    expect(await run(fakeSource({ sent: { kind: "memberChanged" } }), ticked())).toEqual({ kind: "memberChanged" });
  });

  // 第一輪修正 P3、第二輪修正 Q3：辨認中讀那一批失敗不放棄（那一項還在辨認中、不能「不加入」），照設定的間隔一直再讀，
  // 讀到結果為止；不會因為連續失敗就回「沒有上傳成功」。
  it("a failed read while identifying is read again, and the result still comes through", async () => {
    const source = fakeSource({ later: ["throw", "identifying", "throw", "throw", "matched"] });
    expect(await run(source, ticked())).toEqual({ kind: "done", outcome: { kind: "placed" } });
    expect(source.batchItems).toHaveBeenCalledTimes(5);
  });

  describe("with fake timers", () => {
    afterEach(() => {
      vi.useRealTimers();
    });

    it("many failed reads in a row do not give up: each one waits the set interval, then the result comes through", async () => {
      vi.useFakeTimers();
      const source = fakeSource({ later: ["throw", "throw", "throw", "throw", "throw", "throw", "mismatch_confirm"] });
      let settled: unknown = null;
      void run(source, ticked(), new AbortController().signal, 5000).then((result) => {
        settled = result;
      });
      // 收下之後馬上先讀一次；之後每一次都等滿 5 秒才再讀。
      await vi.advanceTimersByTimeAsync(0);
      expect(source.batchItems).toHaveBeenCalledTimes(1);
      for (let reads = 2; reads <= 7; reads += 1) {
        await vi.advanceTimersByTimeAsync(4999);
        expect(source.batchItems).toHaveBeenCalledTimes(reads - 1);
        expect(settled).toBeNull();
        await vi.advanceTimersByTimeAsync(1);
        expect(source.batchItems).toHaveBeenCalledTimes(reads);
      }
      await vi.advanceTimersByTimeAsync(0);
      expect(settled).toEqual({ kind: "done", outcome: { kind: "mismatch", itemId: "i-1", pdfTitle: null } });
    });

    it("failing reads go on until the page is left (cancelled): aborted, nothing more is read", async () => {
      vi.useFakeTimers();
      const source = fakeSource({ later: Array.from({ length: 20 }, () => "throw" as const) });
      const controller = new AbortController();
      let settled: unknown = null;
      void run(source, ticked(), controller.signal, 5000).then((result) => {
        settled = result;
      });
      await vi.advanceTimersByTimeAsync(5000 * 10);
      expect(source.batchItems).toHaveBeenCalledTimes(11);
      expect(settled).toBeNull();
      controller.abort();
      await vi.advanceTimersByTimeAsync(5000 * 3);
      expect(settled).toEqual({ kind: "aborted" });
      expect(source.batchItems).toHaveBeenCalledTimes(11);
    });
  });

  // 第三輪修正 R1：讀那一批的請求已經送出、還沒回來時離開這一頁（取消）。之後才回來的回應一律不管：不把 401 交給呼叫端
  // （不回登入頁）、不跑換人、不當成辨認完，也不再讀。
  it.each([
    ["401", { kind: "signedOut" }],
    ["409 member_changed", { kind: "memberChanged" }],
    ["identified", { kind: "found", data: { items: [{ id: "i-1", status: "matched" }], total: 1 } }],
    ["still identifying", { kind: "found", data: { items: [{ id: "i-1", status: "identifying" }], total: 1 } }],
  ])("a read already sent when the page is left, answered afterwards (%s): aborted, nothing more is read", async (_label, answer) => {
    vi.useFakeTimers();
    try {
      const source = fakeSource();
      let answerRead: (value: unknown) => void = () => {};
      source.batchItems.mockImplementationOnce(() => new Promise((resolve) => (answerRead = resolve)) as never);
      const controller = new AbortController();
      let settled: unknown = null;
      void run(source, ticked(), controller.signal, 5000).then((result) => {
        settled = result;
      });
      await vi.advanceTimersByTimeAsync(0);
      expect(source.batchItems).toHaveBeenCalledTimes(1);
      controller.abort();
      await vi.advanceTimersByTimeAsync(0);
      expect(settled).toBeNull();
      answerRead(answer);
      await vi.advanceTimersByTimeAsync(5000 * 3);
      expect(settled).toEqual({ kind: "aborted" });
      expect(source.batchItems).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("cancelled while sending: aborted, nothing more is read", async () => {
    const controller = new AbortController();
    const source = fakeSource({ sent: { kind: "aborted" } });
    controller.abort();
    expect(await run(source, ticked(), controller.signal)).toEqual({ kind: "aborted" });
    expect(source.batchItems).not.toHaveBeenCalled();
  });
});

describe("pickProblem", () => {
  it("accepts a PDF up to 50 MB", () => {
    expect(pickProblem({ name: "a.pdf", type: "application/pdf", size: 50 * 1024 * 1024 })).toBeNull();
  });
  it("refuses what is not a PDF, and what is over 50 MB", () => {
    expect(pickProblem({ name: "slides.pptx", type: "application/vnd.ms-powerpoint", size: 10 })).toBe("notPdf");
    expect(pickProblem({ name: "scan.pdf", type: "application/pdf", size: 50 * 1024 * 1024 + 1 })).toBe("tooLarge");
  });
});

describe("removeBlockedBy", () => {
  const page = (manual: boolean) => ({ is_my_manual_entry: manual }) as unknown as PaperPage;
  // 第一輪修正 P4：兩種都符合時先說 PDF（EXPERIENCE.md「我的文獻庫」第 3 點；有 PDF 時沒有「刪除這筆書目」）。
  it("a PDF blocks first; a manual entry without a PDF is blocked; otherwise not", () => {
    expect(removeBlockedBy(page(true), false)).toBe("manualEntry");
    expect(removeBlockedBy(page(true), true)).toBe("hasPdf");
    expect(removeBlockedBy(page(false), true)).toBe("hasPdf");
    expect(removeBlockedBy(page(false), false)).toBeNull();
  });
});

// 第一輪修正 P6：「上傳」「重試」送的聲明照勾選框的狀態做。處理函式那一層的擋萬一漏了，沒勾的聲明到送出函式還是會被擋下來。
describe("formDeclaration", () => {
  it("is the checkbox's choice, so an unticked form is still refused by sendPaperUpload", async () => {
    const source = fakeSource({ later: ["matched"] });
    await expect(run(source, formDeclaration({ declared: false }))).rejects.toThrow();
    expect(source.createBatch).not.toHaveBeenCalled();
    expect(await run(source, formDeclaration({ declared: true }))).toEqual({ kind: "done", outcome: { kind: "placed" } });
  });
});

// 第三輪修正 R2：直接叫「上傳」實際的處理函式（MyPdfControl.onUpload 就是叫它），送出接到真的 sendPaperUpload。
// 沒勾聲明：不建批次、不收檔（處理函式的擋萬一漏了，送出的聲明照勾選框做，sendPaperUpload 也擋）；勾了：同一個處理函式送出一批。
describe("uploadFromForm (the upload handler)", () => {
  const form = (declared: boolean): Mode => ({ kind: "form", file: FILE, picked: { name: FILE.name, problem: null }, declared, noSpaceMb: null });

  function sender(source: UploadSource) {
    const sent: Promise<unknown>[] = [];
    const send = (file: File, declaration: Declaration) => {
      sent.push(
        sendPaperUpload(source, {
          memberId: MEMBER,
          paperId: PAPER,
          file,
          declaration,
          signal: new AbortController().signal,
          pollMs: () => 1,
          onProgress: () => {},
          onIdentifying: () => {},
        }).catch(() => "refused"),
      );
    };
    return { send, settled: () => Promise.all(sent) };
  }

  it("unticked: no batch is created and no file is sent; ticked: the same handler sends one declared batch", async () => {
    const source = fakeSource({ later: ["matched"] });
    const { send, settled } = sender(source);
    uploadFromForm(form(false), send);
    await settled();
    expect(source.createBatch).not.toHaveBeenCalled();
    expect(source.sendFile).not.toHaveBeenCalled();
    uploadFromForm(form(true), send);
    expect((await settled()).at(-1)).toEqual({ kind: "done", outcome: { kind: "placed" } });
    expect(source.createBatch).toHaveBeenCalledTimes(1);
    expect(source.createBatch).toHaveBeenCalledWith({ declared: true, share_out_of_scope: false, file_count: 1, target_paper_id: PAPER }, MEMBER);
  });

  it("nothing is sent without a usable PDF, or outside the form", async () => {
    const source = fakeSource();
    const { send, settled } = sender(source);
    uploadFromForm({ ...form(true), file: null, picked: null } as Mode, send);
    uploadFromForm({ ...form(true), picked: { name: FILE.name, problem: "notPdf" } } as Mode, send);
    uploadFromForm({ kind: "idle" }, send);
    await settled();
    expect(source.createBatch).not.toHaveBeenCalled();
  });
});

// 第一輪修正 P1：再確認刪除的是按下去時記下的那一份；重讀之後不在了就關掉。
describe("confirmTargetListed", () => {
  it("is true only while the remembered PDF is still listed", () => {
    expect(confirmTargetListed([{ id: "pdf-a" }], "pdf-a")).toBe(true);
    expect(confirmTargetListed([{ id: "pdf-b" }, { id: "pdf-a" }], "pdf-a")).toBe(true);
    expect(confirmTargetListed([{ id: "pdf-b" }], "pdf-a")).toBe(false);
    expect(confirmTargetListed([], "pdf-a")).toBe(false);
    expect(confirmTargetListed(undefined, "pdf-a")).toBe(false);
  });
});

describe("sendLibraryChange: remove refused", () => {
  it.each(["hasPdf", "manualEntry"] as const)("%s: the reason goes to onRefused, the cache is untouched", async (reason) => {
    const queryClient = new QueryClient();
    const answer: LibraryChangeResult = { kind: "refused", reason };
    const source = { remove: async () => answer } as unknown as LibrarySource;
    const onRefused = vi.fn();
    const before = JSON.stringify(queryClient.getQueryCache().getAll().map((query) => query.state.data));
    expect(await sendLibraryChange(queryClient, source, PAPER, "remove", () => {}, { expectedMemberId: MEMBER, onRefused })).toBe("failed");
    expect(onRefused).toHaveBeenCalledWith(reason);
    expect(JSON.stringify(queryClient.getQueryCache().getAll().map((query) => query.state.data))).toBe(before);
  });
});

describe("forgetDeletedEntry", () => {
  it("drops the paper and every cached list (no undo on the library page)", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(["papers", PAPER, MEMBER], { kind: "found" });
    queryClient.setQueryData(["paper-list", "[]", 20], { kind: "found" });
    queryClient.setQueryData(["papers", "other", MEMBER], { kind: "found" });
    forgetDeletedEntry(queryClient, PAPER);
    expect(queryClient.getQueryData(["papers", PAPER, MEMBER])).toBeUndefined();
    expect(queryClient.getQueryData(["paper-list", "[]", 20])).toBeUndefined();
    expect(queryClient.getQueryData(["papers", "other", MEMBER])).toEqual({ kind: "found" });
  });
});
