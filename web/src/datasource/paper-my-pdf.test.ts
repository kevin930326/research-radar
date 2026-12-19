// 論文頁「我的 PDF」用的資料來源（Story 6.10）：開啟 PDF 的網址只產生、不送請求；刪 PDF、刪手填書目、放在這一篇、讀那一批的
// 路徑與方法、帶預期成員；論文頁上傳一定要勾聲明、只收一份（不是就什麼都不送）；移出被拒的兩種 409。資料全是假的。
import { afterEach, describe, expect, it, vi } from "vitest";

import { datasource } from "./api";

const MEMBER = "00000000-0000-4000-8000-00000000000a";
const PAPER = "00000000-0000-4000-8000-0000000000a1";
const PDF = "00000000-0000-4000-8000-0000000000f1";
const ITEM = "00000000-0000-4000-8000-0000000000c1";
const BATCH = "00000000-0000-4000-8000-0000000000b1";
const uploads = datasource.uploads!;
const library = datasource.library!;

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("open PDF address", () => {
  it("is the content endpoint, with the id encoded, and sends nothing", () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    expect(uploads.pdfContentUrl(PDF)).toBe(`/api/v1/pdf-files/${PDF}/content`);
    expect(uploads.pdfContentUrl("a/b")).toBe("/api/v1/pdf-files/a%2Fb/content");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("paper-page upload batch", () => {
  it("sends target_paper_id with the declaration and one file", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(201, { id: BATCH }));
    vi.stubGlobal("fetch", fetchMock);
    const body = { declared: true, share_out_of_scope: false, file_count: 1, target_paper_id: PAPER };
    expect(await uploads.createBatch(body, MEMBER)).toEqual({ kind: "done", data: { id: BATCH } });
    const [url, init] = fetchMock.mock.calls[0]! as [string, RequestInit];
    expect(url).toBe("/api/v1/uploads");
    expect(JSON.parse(init.body as string)).toEqual(body);
    expect(new Headers(init.headers).get("X-Radar-Expected-Member")).toBe(MEMBER);
  });

  it("refuses an undeclared upload or more than one file, before any request", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    await expect(uploads.createBatch({ declared: false, share_out_of_scope: false, file_count: 1, target_paper_id: PAPER }, MEMBER)).rejects.toThrow();
    await expect(uploads.createBatch({ declared: true, share_out_of_scope: false, file_count: 2, target_paper_id: PAPER }, MEMBER)).rejects.toThrow();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("my PDF writes", () => {
  it.each([
    ["deletePdf", () => uploads.deletePdf(PDF, MEMBER), "DELETE", `/api/v1/pdf-files/${PDF}`],
    ["deleteManualEntry", () => uploads.deleteManualEntry(PAPER, MEMBER), "DELETE", `/api/v1/manual-entries/${PAPER}`],
    ["placeOnPaper", () => uploads.placeOnPaper(ITEM, MEMBER), "POST", `/api/v1/upload-items/${ITEM}/place-on-paper`],
  ])("%s: path, method, expected member; 200, 401, 409, other", async (_name, call, method, path) => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json(200, { ok: 1 }))
      .mockResolvedValueOnce(json(401, { code: "not_authenticated" }))
      .mockResolvedValueOnce(json(409, { code: "member_changed" }))
      .mockResolvedValueOnce(json(404, { code: "not_found" }));
    vi.stubGlobal("fetch", fetchMock);
    expect(await call()).toEqual({ kind: "done", data: { ok: 1 } });
    expect(await call()).toEqual({ kind: "signedOut" });
    expect(await call()).toEqual({ kind: "memberChanged" });
    expect(await call()).toEqual({ kind: "failed", status: 404, code: "not_found" });
    const [url, init] = fetchMock.mock.calls[0]! as [string, RequestInit];
    expect(url).toBe(path);
    expect(init.method).toBe(method);
    expect(new Headers(init.headers).get("X-Radar-Expected-Member")).toBe(MEMBER);
  });

  it("reads one batch's items", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(json(200, { items: [], total: 0 }));
    vi.stubGlobal("fetch", fetchMock);
    expect(await uploads.batchItems(BATCH, MEMBER)).toEqual({ kind: "found", data: { items: [], total: 0 } });
    expect(String(fetchMock.mock.calls[0]![0])).toBe(`/api/v1/upload-items?batch_id=${BATCH}`);
  });
});

describe("library remove refused (Story 6.7)", () => {
  it.each([
    ["library_item_has_pdf", "hasPdf"],
    ["library_item_manual_entry", "manualEntry"],
  ])("409 %s is refused with the reason", async (code, reason) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json(409, { code })));
    expect(await library.remove(PAPER, MEMBER)).toEqual({ kind: "refused", reason });
  });

  it("other 409 codes still throw", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json(409, { code: "something_else" })));
    await expect(library.remove(PAPER, MEMBER)).rejects.toThrow();
  });

  // 第一輪修正（審查 B L1、Haiku L4）：代碼是外部輸入，物件原型上的名字不算；加入、復原不會是「移出被拒」。
  it.each(["constructor", "toString", "__proto__"])("409 %s still throws", async (code) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json(409, { code })));
    await expect(library.remove(PAPER, MEMBER)).rejects.toThrow();
  });

  it("adding or restoring is never a refused remove", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(409, { code: "library_item_has_pdf" })));
    await expect(library.add(PAPER, MEMBER)).rejects.toThrow();
    await expect(library.restore(PAPER, MEMBER)).rejects.toThrow();
  });
});
