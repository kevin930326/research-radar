// 上傳的資料來源（Story 6.8）：建一批要明寫下載聲明、勾了就不能分享（紅線的一層）；收一份 PDF 的路徑、標頭與每一種結果；
// 讀清單、空間、狀態時 401／409 的結果。示範站沒有上傳。資料全是假的。
import { afterEach, describe, expect, it, vi } from "vitest";

import { datasource } from "./api";
import { datasource as demo } from "./static";

const MEMBER = "00000000-0000-4000-8000-00000000000a";
const BATCH = "00000000-0000-4000-8000-0000000000b1";
const uploads = datasource.uploads!;

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("uploads.createBatch", () => {
  it("sends the declaration as chosen, with the expected member", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(201, { id: BATCH }));
    vi.stubGlobal("fetch", fetchMock);
    const result = await uploads.createBatch({ declared: false, share_out_of_scope: true, file_count: 2 }, MEMBER);
    expect(result).toEqual({ kind: "done", data: { id: BATCH } });
    const [url, init] = fetchMock.mock.calls[0]! as [string, RequestInit];
    expect(url).toBe("/api/v1/uploads");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ declared: false, share_out_of_scope: true, file_count: 2 });
    expect(new Headers(init.headers).get("X-Radar-Expected-Member")).toBe(MEMBER);
  });

  it("refuses without an explicit declaration, and refuses declared + shared, before any request", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await expect(uploads.createBatch({ share_out_of_scope: false, file_count: 1 } as never, MEMBER)).rejects.toThrow();
    await expect(uploads.createBatch({ declared: true, share_out_of_scope: true, file_count: 1 }, MEMBER)).rejects.toThrow();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("401, 409 member_changed and other refusals", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(json(401, { code: "not_authenticated" }))
        .mockResolvedValueOnce(json(409, { code: "member_changed" }))
        .mockResolvedValueOnce(json(503, { code: "upload_unavailable" })),
    );
    const body = { declared: true, share_out_of_scope: false, file_count: 1 };
    expect(await uploads.createBatch(body, MEMBER)).toEqual({ kind: "signedOut" });
    expect(await uploads.createBatch(body, MEMBER)).toEqual({ kind: "memberChanged" });
    expect(await uploads.createBatch(body, MEMBER)).toEqual({ kind: "failed", status: 503, code: "upload_unavailable" });
  });
});

describe("uploads reads", () => {
  it("items, storage and status: found, signedOut, memberChanged", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(json(200, { items: [], total: 0 }))
        .mockResolvedValueOnce(json(401, { code: "not_authenticated" }))
        .mockResolvedValueOnce(json(409, { code: "member_changed" }))
        .mockResolvedValueOnce(json(200, { remaining_questions: 1, daily_question_limit: 1, qa_retrieval_only: false, processing_uploads: 2, unseen_uploads: 1, awaiting_confirmation: 0 })),
    );
    expect(await uploads.items(MEMBER)).toEqual({ kind: "found", data: { items: [], total: 0 } });
    expect(await uploads.storage(MEMBER)).toEqual({ kind: "signedOut" });
    expect(await uploads.items(MEMBER)).toEqual({ kind: "memberChanged" });
    const status = await uploads.status(MEMBER);
    expect(status.kind === "found" && status.data.processing_uploads).toBe(2);
  });
});

/** 假的 XMLHttpRequest：記下送了什麼，由測試決定怎麼結束。 */
class FakeRequest {
  static last: FakeRequest | null = null;
  method = "";
  url = "";
  headers: Record<string, string> = {};
  body: unknown = null;
  status = 0;
  responseText = "";
  upload: { onprogress: ((event: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  onabort: (() => void) | null = null;
  constructor() {
    FakeRequest.last = this;
  }
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send(body: unknown) {
    this.body = body;
  }
  abort() {
    this.onabort?.();
  }
  finish(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
}

function send(signal = new AbortController().signal, onProgress = vi.fn()) {
  vi.stubGlobal("XMLHttpRequest", FakeRequest);
  const file = new Blob(["%PDF-1.4 fake"], { type: "application/pdf" });
  const result = uploads.sendFile(BATCH, file, "a fake résumé.pdf", { expectedMemberId: MEMBER, onProgress, signal });
  return { result, request: FakeRequest.last!, file, onProgress };
}

describe("uploads.sendFile", () => {
  it("PUT the raw PDF with the percent-encoded filename and the expected member; reports progress", async () => {
    const { result, request, file, onProgress } = send();
    expect(request.method).toBe("PUT");
    expect(request.url).toBe(`/api/v1/uploads/${BATCH}/items`);
    expect(request.headers["X-Radar-Filename"]).toBe(encodeURIComponent("a fake résumé.pdf"));
    expect(request.headers["X-Radar-Expected-Member"]).toBe(MEMBER);
    expect(request.body).toBe(file);
    request.upload.onprogress?.({ lengthComputable: true, loaded: 41, total: 100 });
    expect(onProgress).toHaveBeenCalledWith(41);
    request.finish(201, { id: "item-1" });
    expect(await result).toEqual({ kind: "done", item: { id: "item-1" } });
  });

  it.each([
    [401, { code: "not_authenticated" }, { kind: "signedOut" }],
    [409, { code: "member_changed" }, { kind: "memberChanged" }],
    [422, { code: "upload_not_pdf" }, { kind: "failed", status: 422, code: "upload_not_pdf" }],
    [413, { code: "upload_too_large" }, { kind: "failed", status: 413, code: "upload_too_large" }],
    [409, { code: "upload_quota_exceeded" }, { kind: "failed", status: 409, code: "upload_quota_exceeded" }],
    [400, { code: "request_rejected" }, { kind: "network" }],
  ])("HTTP %i %o", async (status, body, expected) => {
    const { result, request } = send();
    request.finish(status, body);
    expect(await result).toEqual(expected);
  });

  it("a dropped connection is network; cancel is aborted", async () => {
    const first = send();
    first.request.onerror?.();
    expect(await first.result).toEqual({ kind: "network" });
    const controller = new AbortController();
    const second = send(controller.signal);
    controller.abort();
    expect(await second.result).toEqual({ kind: "aborted" });
  });
});

describe("demo site", () => {
  it("has no uploads", () => {
    expect(demo.uploads).toBeNull();
  });
});
