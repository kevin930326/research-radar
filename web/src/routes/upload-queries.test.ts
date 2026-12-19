// 導覽列與上傳頁的輪詢（Story 6.8；Kevin 2026-12-19 決定 11）：只有處理中大於 0 才定時讀；401、409、讀不到就停，
// 不叫登出或換人的流程；鍵不和問答頁共用、不在 ["library", …] 底下。
import { environmentManager, focusManager, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { datasource } from "../datasource";
import { DEFAULT_POLL_SECONDS, isUploadPath, pollInterval, uploadItemsQuery, uploadStatusQuery, uploadStorageQuery } from "./upload-queries";

const MEMBER = "00000000-0000-4000-8000-00000000000a";
const processing = (data: { n: number }) => data.n > 0;

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  // 測試中途失敗也還原（下面的輪詢測試把環境當成瀏覽器）。
  focusManager.setFocused(undefined);
  environmentManager.setIsServer(() => typeof window === "undefined");
});

describe("pollInterval", () => {
  it("polls every N seconds only while something is processing", () => {
    expect(pollInterval({ kind: "found", data: { n: 2 } }, processing, 7, false)).toBe(7000);
    expect(pollInterval({ kind: "found", data: { n: 0 } }, processing, 7, false)).toBe(false);
  });

  it("stops on 401, 409, an error or no data", () => {
    expect(pollInterval({ kind: "signedOut" }, processing, 5, false)).toBe(false);
    expect(pollInterval({ kind: "memberChanged" }, processing, 5, false)).toBe(false);
    expect(pollInterval({ kind: "found", data: { n: 1 } }, processing, 5, true)).toBe(false);
    expect(pollInterval(undefined, processing, 5, false)).toBe(false);
  });

  it("defaults to 5 seconds", () => {
    expect(DEFAULT_POLL_SECONDS).toBe(5);
  });
});

describe("upload list polling", () => {
  const interval = (statuses: string[]) => {
    const refetchInterval = uploadItemsQuery(MEMBER, 7).refetchInterval as (query: unknown) => number | false;
    const data = { kind: "found", data: { items: statuses.map((status) => ({ status })), total: statuses.length } };
    return refetchInterval({ state: { data, status: "success" } });
  };

  it("keeps reading while something is identifying or only looked up later (lookup_deferred)", () => {
    expect(interval(["matched", "identifying"])).toBe(7000);
    expect(interval(["matched", "received"])).toBe(7000);
    expect(interval(["matched", "lookup_deferred"])).toBe(7000);
    expect(interval(["matched", "failed", "needs_manual", "over_quota"])).toBe(false);
  });
});

describe("query keys", () => {
  it("are per member and stay away from the QA status and the library keys", () => {
    for (const { queryKey } of [uploadStatusQuery(MEMBER, 5), uploadItemsQuery(MEMBER, 5), uploadStorageQuery(MEMBER)]) {
      expect(queryKey.at(-1)).toBe(MEMBER);
      expect(queryKey[0]).not.toBe("member-status");
      expect(queryKey[0]).not.toBe("library");
    }
  });

  it("the upload page path", () => {
    expect(isUploadPath("/upload")).toBe(true);
    expect(isUploadPath("/upload/")).toBe(true);
    expect(isUploadPath("/library")).toBe(false);
  });
});

describe("status polling", () => {
  const STATUS = { remaining_questions: 1, daily_question_limit: 1, qa_retrieval_only: false, awaiting_confirmation: 0 };

  it("keeps reading while processing, then stops; a 409 stops it silently", async () => {
    vi.useFakeTimers();
    // 測試跑在 node（沒有 window）：TanStack Query 預設當成伺服器、不排定時讀；這裡當成瀏覽器。
    environmentManager.setIsServer(() => false);
    focusManager.setFocused(true);
    const status = vi
      .spyOn(datasource.uploads!, "status")
      .mockResolvedValueOnce({ kind: "found", data: { ...STATUS, processing_uploads: 1, unseen_uploads: 0 } })
      .mockResolvedValueOnce({ kind: "found", data: { ...STATUS, processing_uploads: 0, unseen_uploads: 1 } })
      .mockResolvedValue({ kind: "memberChanged" });
    const queryClient = new QueryClient();
    const observer = new QueryObserver(queryClient, uploadStatusQuery(MEMBER, 5));
    const unsubscribe = observer.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);
    expect(status).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5000);
    expect(status).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(status).toHaveBeenCalledTimes(2);
    // 換頁時再讀一次（導覽列）讀到 409：資料記下來、不再定時讀，也沒有別的動作。
    await observer.refetch();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(status).toHaveBeenCalledTimes(3);
    expect(observer.getCurrentResult().data).toEqual({ kind: "memberChanged" });
    unsubscribe();
  });
});
