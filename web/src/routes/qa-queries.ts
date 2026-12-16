// 問答頁的查詢（Story 5.4）：我的狀態。送出一題不是查詢（每次都要真的送），由 QaPage 直接叫 qaSource().ask。
import { queryOptions } from "@tanstack/react-query";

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
