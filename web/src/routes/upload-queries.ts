// 上傳頁與導覽列小圓點的查詢（Story 6.8）。鍵都帶讀的那一位（ADR-0055），也都不在 ["library", …] 底下
// （文獻庫的變動不用連帶重讀這些）。
//
// 輪詢（Kevin 2026-12-19 決定 11）：只有「處理中」大於 0 才每隔 client-config 的秒數讀一次我的狀態；其他時候只在換頁時讀一次。
// 用自己的鍵（["upload-status", …]），不和問答頁的 ["member-status", …] 共用：問答頁會看那份資料裡的登出、換人，
// 也會取消、改寫那份快取；分開才不會改到問答頁（PR 5 決定紀錄「輪詢怎麼避開問答與換人」）。
// 讀到 401、409（登入過期、換了人）就安靜地停：不叫換人、登出的流程（那些由其他讀取發現）。
import { queryOptions, useQuery } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { datasource } from "../datasource";
import type { UploadRead, UploadSource } from "../datasource/types";
import { clientConfigQuery } from "./paper-queries";
import { isQaPath } from "./qa-member";
import { awaitingAfterDeclines, pendingDeclinesOf, subscribeUploads, uploadSnapshot } from "./upload-session";

/** 成員版才有的上傳讀寫函式；示範站沒有上傳。 */
export function uploadSource(): UploadSource {
  const source = datasource.uploads;
  if (source === null) {
    throw new Error("upload source is only available in the member build");
  }
  return source;
}

/** client-config 沒給秒數時（舊的後端）：5 秒（ADR-0013 12-19 補充）。 */
export const DEFAULT_POLL_SECONDS = 5;

/** 下一次多久之後讀（毫秒）；false 是不再自己讀：讀不到、401、409、沒有東西在處理。 */
export function pollInterval<T>(data: UploadRead<T> | undefined, processing: (data: T) => boolean, seconds: number, failed: boolean): number | false {
  if (failed || data === undefined || data.kind !== "found") return false;
  return processing(data.data) ? seconds * 1000 : false;
}

/** 我的狀態（導覽列的小圓點）：處理中大於 0 才輪詢。 */
export const uploadStatusQuery = (memberId: string, seconds: number) =>
  queryOptions({
    queryKey: ["upload-status", memberId],
    queryFn: () => uploadSource().status(memberId),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchInterval: (query) =>
      pollInterval(query.state.data, (data) => data.processing_uploads > 0, seconds, query.state.status === "error"),
  });

/**
 * 上傳項目清單（第二段）：有東西還在處理、或有「暫時查不到」（之後自動查到時那一列和總結要自己更新，EXPERIENCE.md 畫面 14）
 * 才輪詢。只在上傳頁；導覽列讀我的狀態的條件（處理中大於 0）不變。
 */
export const uploadItemsQuery = (memberId: string, seconds: number) =>
  queryOptions({
    queryKey: ["upload-items", memberId],
    queryFn: () => uploadSource().items(memberId),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchInterval: (query) =>
      pollInterval(
        query.state.data,
        (data) => data.items.some((item) => item.status === "received" || item.status === "identifying" || item.status === "lookup_deferred"),
        seconds,
        query.state.status === "error",
      ),
  });

/** 已用空間（側欄、選好 PDF 時比剩多少）。 */
export const uploadStorageQuery = (memberId: string) =>
  queryOptions({
    queryKey: ["upload-storage", memberId],
    queryFn: () => uploadSource().storage(memberId),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
  });

/** 上傳頁的網址（導覽列在這一頁不畫小圓點：進到上傳頁就算看過了）。 */
export function isUploadPath(pathname: string): boolean {
  return /^\/upload\/*$/i.test(pathname);
}

/**
 * 輪詢的秒數：有東西在處理才讀 client-config（平常不多一個請求；已經讀過就用快取）。讀不到、舊的後端沒給時是 5 秒。
 */
export function usePollSeconds(processing: boolean): number {
  const config = useQuery({ ...clientConfigQuery, enabled: processing });
  const seconds = config.data?.kind === "found" ? config.data.config.upload_status_poll_seconds : undefined;
  return seconds !== undefined && seconds > 0 ? seconds : DEFAULT_POLL_SECONDS;
}

/**
 * 導覽列要不要畫小圓點（只掛在 routes/member.tsx 的外框）：讀我的狀態，有做完還沒看的上傳、而且不在上傳頁。
 * - 換頁時讀一次；處理中大於 0 時每隔 client-config 的秒數讀一次（uploadStatusQuery）。
 * - 問答頁一律不讀、也不輪詢（問答頁自己讀同一個端點，那一次照舊是問答頁的）：在問答頁時小圓點不更新，
 *   換到別頁時才讀（PR 5 決定紀錄）。
 * - 讀到 401、409 或讀不到：不畫、不再自己讀，也不叫登出或換人的流程（Kevin 2026-12-19 決定 11）。
 */
export function useUploadsDone(memberId: string): boolean {
  const pathname = useLocation({ select: (location) => location.pathname });
  const onQa = isQaPath(pathname);
  // 上一次讀到的「處理中大於 0」：決定要不要讀 client-config 的秒數（照「從 props 推狀態」的寫法在畫的時候更新）。
  const [processing, setProcessing] = useState(false);
  const seconds = usePollSeconds(processing);
  const status = useQuery({
    ...uploadStatusQuery(memberId, seconds),
    enabled: !onQa,
  });
  const found = status.data?.kind === "found" ? status.data.data : null;
  const nowProcessing = found !== null && found.processing_uploads > 0;
  if (nowProcessing !== processing) setProcessing(nowProcessing);
  // 換頁時讀一次（第一次掛上由 useQuery 自己讀）。已經在讀的就等那一次，不另外送。
  const { refetch } = status;
  const previous = useRef(pathname);
  useEffect(() => {
    if (previous.current === pathname) return;
    previous.current = pathname;
    if (!isQaPath(pathname)) void refetch({ cancelRefetch: false });
  }, [pathname, refetch]);
  return found !== null && found.unseen_uploads > 0 && !isUploadPath(pathname);
}

/**
 * 等確認的篇數（Story 6.9；全站只有一個算法 awaitingAfterDeclines）：導覽列讀的那一份我的狀態（["upload-status", …]，導覽列換頁時讀、
 * 處理中時輪詢；這裡只看、不自己讀，不多送請求）扣掉這一位還沒送出的「不加入」。上傳頁「要你確認的」標題旁、
 * 我的文獻庫上方的「有 N 篇等你確認」（6.11）都用它。還沒讀到是 null。
 */
export function useAwaitingConfirmation(memberId: string): number | null {
  const status = useQuery({ ...uploadStatusQuery(memberId, DEFAULT_POLL_SECONDS), enabled: false });
  const pending = useSyncExternalStore(
    subscribeUploads,
    () => pendingDeclinesOf(uploadSnapshot(), memberId),
    () => pendingDeclinesOf(uploadSnapshot(), memberId),
  );
  return status.data?.kind === "found" ? awaitingAfterDeclines(status.data.data.awaiting_confirmation, status.dataUpdatedAt, pending) : null;
}
