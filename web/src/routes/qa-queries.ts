// 問答頁的查詢：我的狀態（Story 5.4）、我的問答紀錄（Story 5.5）。送出一題不是查詢（每次都要真的送），由 QaPage 直接叫 qaSource().ask。
import { infiniteQueryOptions, queryOptions, type QueryClient } from "@tanstack/react-query";

import { datasource } from "../datasource";
import type { QaSource } from "../datasource/types";

/** 成員版才有的問答讀寫函式；示範站沒有問答。 */
export function qaSource(): QaSource {
  const source = datasource.qa;
  if (source === null) {
    throw new Error("qa source is only available in the member build");
  }
  return source;
}

/**
 * 我的狀態：今天還能問幾題、每天的上限、本月是否只檢索。每次打開問答頁與切回視窗都重讀（別的分頁也會用掉題數、
 * 過了午夜也靠這個恢復；一直停在這一頁不動的話要切走再切回來）。鍵最後一段是讀的那一位（ADR-0055）。
 */
export const memberStatusQuery = (memberId: string) =>
  queryOptions({
    queryKey: ["member-status", memberId],
    queryFn: () => qaSource().status(memberId),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: true,
  });

// --- 我的問答紀錄（Story 5.5）------------------------------------------------------------------------
// 鍵都帶讀的那一位（ADR-0055）。離開問答頁、切回視窗都重讀：別的分頁也會多一筆或刪掉。

/** 紀錄清單：一頁 20 筆、新到舊，`next_cursor` 接下一頁。重讀時從第一頁依序讀到目前載入的那一頁，不會有重複的列。 */
export const qaHistoryQuery = (memberId: string) =>
  infiniteQueryOptions({
    queryKey: ["qa-history", memberId],
    queryFn: ({ pageParam }) => qaSource().history(memberId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => (last.kind === "found" ? last.page.next_cursor : null),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: true,
    // 離線時馬上當成沒讀到，不停在等連線（「全部刪除」的視窗才不會一直等）；恢復連線會重讀。
    networkMode: "always",
    refetchOnReconnect: true,
  });

/** 一筆紀錄當時的回答。 */
export const qaRecordQuery = (recordId: string, memberId: string) =>
  queryOptions({
    queryKey: ["qa-record", memberId, recordId],
    queryFn: () => qaSource().record(recordId, memberId),
    retry: false,
    staleTime: 0,
    // 不在了的（404）不會再回來：切回視窗不再問一次。
    refetchOnWindowFocus: (query) => query.state.data?.kind !== "notFound",
  });

/**
 * 後端刪好之後把它從快取拿掉：一筆（`recordId`）或全部（null），再重讀清單。先停掉還在路上的讀取，
 * 刪除之前開始的那一次才不會把刪掉的列又寫回來。
 */
export async function dropQaRecords(queryClient: QueryClient, memberId: string, recordId: string | null): Promise<void> {
  const { queryKey } = qaHistoryQuery(memberId);
  await queryClient.cancelQueries({ queryKey });
  queryClient.setQueryData(queryKey, (data) => {
    if (data === undefined) return data;
    if (recordId === null) return { pages: [{ kind: "found" as const, page: { items: [], next_cursor: null, total: 0 } }], pageParams: [null] };
    const listed = data.pages.some((page) => page.kind === "found" && page.page.items.some((item) => item.id === recordId));
    return {
      ...data,
      pages: data.pages.map((page) =>
        page.kind === "found"
          ? { ...page, page: { ...page.page, items: page.page.items.filter((item) => item.id !== recordId), total: listed ? Math.max(0, page.page.total - 1) : page.page.total } }
          : page,
      ),
    };
  });
  queryClient.removeQueries({ queryKey: recordId === null ? ["qa-record", memberId] : qaRecordQuery(recordId, memberId).queryKey });
  void queryClient.invalidateQueries({ queryKey });
}
