// 第三段的寫入（Story 6.9）：是這一篇、不是、存手填書目、換成新的、關頁時的「不加入」（keepalive）。每一個都帶預期成員
// （ADR-0055）；空間不夠、狀態變了照伺服器的代碼回來。示範站沒有上傳。資料全是假的。
import { afterEach, describe, expect, it, vi } from "vitest";

import { datasource } from "./api";

const MEMBER = "00000000-0000-4000-8000-00000000000a";
const ITEM = "00000000-0000-4000-8000-000000000507";
const PAPER = "00000000-0000-4000-8000-000000000607";
const uploads = datasource.uploads!;

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

function call(fetchMock: ReturnType<typeof vi.fn>, index = 0): { url: string; init: RequestInit; header: string | null } {
  const [url, init] = fetchMock.mock.calls[index]! as [string, RequestInit];
  return { url, init, header: new Headers(init.headers).get("X-Radar-Expected-Member") };
}

describe("decisions", () => {
  const decided = { id: ITEM, status: "matched", prior_status: "needs_confirm" };

  it("'this one' sends the candidate shown; 'not it' and 'swap' send no body", async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(json(200, decided)));
    vi.stubGlobal("fetch", fetchMock);
    expect(await uploads.confirmCandidate(ITEM, PAPER, MEMBER)).toEqual({ kind: "done", data: decided });
    await uploads.rejectCandidate(ITEM, MEMBER);
    await uploads.confirmReplace(ITEM, MEMBER);
    expect(call(fetchMock, 0)).toMatchObject({ url: `/api/v1/upload-items/${ITEM}/confirm-candidate`, header: MEMBER });
    expect(JSON.parse(call(fetchMock, 0).init.body as string)).toEqual({ paper_id: PAPER });
    expect(call(fetchMock, 1)).toMatchObject({ url: `/api/v1/upload-items/${ITEM}/reject-candidate`, header: MEMBER });
    expect(call(fetchMock, 2)).toMatchObject({ url: `/api/v1/upload-items/${ITEM}/confirm-replace`, header: MEMBER });
    // 「不是」「換成新的」沒有本文。
    expect(call(fetchMock, 1).init.body).toBeUndefined();
    expect(call(fetchMock, 2).init.body).toBeUndefined();
    for (const index of [0, 1, 2]) expect(call(fetchMock, index).init.method).toBe("POST");
  });

  it("the manual entry goes only to our own API, as typed", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json(200, decided));
    vi.stubGlobal("fetch", fetchMock);
    await uploads.saveManual(ITEM, { title: "Platform trust", authors: ["Author A"], year: 2024, venue: null, doi: null }, MEMBER);
    const { url, init, header } = call(fetchMock);
    expect(url).toBe(`/api/v1/upload-items/${ITEM}/manual-entry`);
    expect(header).toBe(MEMBER);
    expect(JSON.parse(init.body as string)).toEqual({ title: "Platform trust", authors: ["Author A"], year: 2024, venue: null, doi: null });
  });

  it("not enough space, status changed, 401 and member_changed", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json(409, { code: "upload_quota_exceeded" }))
      .mockResolvedValueOnce(json(409, { code: "upload_item_status_changed" }))
      .mockResolvedValueOnce(json(401, { code: "not_authenticated" }))
      .mockResolvedValueOnce(json(409, { code: "member_changed" }));
    vi.stubGlobal("fetch", fetchMock);
    expect(await uploads.confirmReplace(ITEM, MEMBER)).toEqual({ kind: "failed", status: 409, code: "upload_quota_exceeded" });
    expect(await uploads.confirmCandidate(ITEM, PAPER, MEMBER)).toEqual({ kind: "failed", status: 409, code: "upload_item_status_changed" });
    expect(await uploads.rejectCandidate(ITEM, MEMBER)).toEqual({ kind: "signedOut" });
    expect(await uploads.saveManual(ITEM, { title: "T" }, MEMBER)).toEqual({ kind: "memberChanged" });
  });
});

describe("declineOnLeave (pagehide)", () => {
  it("fetch with keepalive and the pressing member's header, at most 200 items a request", () => {
    const fetchMock = vi.fn().mockResolvedValue(json(200, { items: [] }));
    vi.stubGlobal("fetch", fetchMock);
    const ids = Array.from({ length: 201 }, (_, index) => `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`);
    uploads.declineOnLeave(ids, MEMBER);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (const index of [0, 1]) {
      const { url, init, header } = call(fetchMock, index);
      expect(url).toBe("/api/v1/upload-items/decline");
      expect(init.keepalive).toBe(true);
      expect(header).toBe(MEMBER);
    }
    expect(JSON.parse(call(fetchMock, 0).init.body as string).item_ids).toHaveLength(200);
    expect(JSON.parse(call(fetchMock, 1).init.body as string).item_ids).toEqual([ids[200]]);
  });

  it("a failed keepalive request is swallowed (nothing to show on a closing page)", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("network"));
    vi.stubGlobal("fetch", fetchMock);
    expect(() => uploads.declineOnLeave([ITEM], MEMBER)).not.toThrow();
    // 真的送了（keepalive），只是失敗被吞掉。
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(call(fetchMock).init.keepalive).toBe(true);
    await Promise.resolve();
  });
});
