// 論文頁「我的 PDF」的送出（Story 6.10）：聲明只收勾選框做出來、而且勾了的（不是就丟例外、什麼都不送）；上傳後等辨認、
// 每一種結果對到畫面的哪一個樣子；選的 PDF 能不能傳；移出要先擋下的原因；移出被拒時把原因交給畫面；手填書目刪掉後清快取。
import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import type { LibraryChangeResult, LibrarySource, PaperPage, UploadSource } from "../datasource/types";
import { sendLibraryChange } from "./library-change";
import { forgetDeletedEntry, pickProblem, removeBlockedBy, sendPaperUpload } from "./paper-my-pdf";
import { declarationFromCheckbox, type Declaration } from "./upload-session";

const MEMBER = "00000000-0000-4000-8000-00000000000a";
const PAPER = "00000000-0000-4000-8000-0000000000a1";

type Status = "received" | "identifying" | "matched" | "duplicate" | "mismatch_confirm" | "over_quota" | "needs_manual" | "failed" | "replace_confirm";

/** 假的上傳來源：建一批、收檔回 `sent`，之後每讀一次那一批回 `later` 的下一個狀態。 */
function fakeSource({
  batch = { kind: "done", data: { id: "b-1" } },
  sent = { kind: "done", item: { id: "i-1", batch_id: "b-1", status: "received", size_bytes: 10 } },
  later = [] as Status[],
}: {
  batch?: unknown;
  sent?: unknown;
  later?: Status[];
} = {}) {
  const queue = [...later];
  const source = {
    createBatch: vi.fn(async () => batch),
    sendFile: vi.fn<(...args: unknown[]) => Promise<typeof sent>>(async () => sent),
    batchItems: vi.fn(async () => {
      const status = queue.shift() ?? "identifying";
      return { kind: "found", data: { items: [{ id: "i-1", status }], total: 1 } };
    }),
  };
  return source as typeof source & UploadSource;
}

const FILE = new File(["%PDF-1.4"], "paper.pdf", { type: "application/pdf" });

function run(source: UploadSource, declaration: Declaration, signal = new AbortController().signal) {
  return sendPaperUpload(source, {
    memberId: MEMBER,
    paperId: PAPER,
    file: FILE,
    declaration,
    signal,
    pollMs: () => 1,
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

describe("sendPaperUpload: outcomes", () => {
  const ticked = () => declarationFromCheckbox(true, false);

  it.each([
    [["identifying", "matched"], { kind: "placed" }],
    [["duplicate"], { kind: "placed" }],
    [["mismatch_confirm"], { kind: "mismatch", itemId: "i-1" }],
    [["over_quota"], { kind: "noSpace" }],
    [["needs_manual"], { kind: "failed", itemId: "i-1" }],
    [["failed"], { kind: "failed", itemId: "i-1" }],
    [["replace_confirm"], { kind: "failed", itemId: null }],
  ] as [Status[], unknown][])("waits through processing, then %j → %j", async (later, outcome) => {
    const source = fakeSource({ later });
    expect(await run(source, ticked())).toEqual({ kind: "done", outcome });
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
  it("a manual entry is always blocked; a PDF blocks; otherwise not", () => {
    expect(removeBlockedBy(page(true), false)).toBe("manualEntry");
    expect(removeBlockedBy(page(true), true)).toBe("manualEntry");
    expect(removeBlockedBy(page(false), true)).toBe("hasPdf");
    expect(removeBlockedBy(page(false), false)).toBeNull();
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
