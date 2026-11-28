// 回報中文重點錯誤（Story 3.12；API 是 `POST /api/v1/papers/{id}/summary-reports`）：成員版論文頁用。
// 寫入的規則和修正分類一樣（paper-write.ts：預期成員、409、401、422、404、換人；ADR-0055）：
// - 沒有成功時回 null，畫面顯示「沒有送出成功，再試一次」。
// - 409 `summary_changed`（送出的那一筆中文重點已經不是現在有效的，送出前重新產生了；ADR-0064）：sendSummaryReport 同樣回 null，
//   useSendSummaryReport 回 `"summaryChanged"`（畫面清掉選的與寫的，epic-3i D5）；另外重讀這一篇的論文頁資料（快取標成過期、
//   論文頁的 loader 重跑，畫面換上新的一筆）。不新增畫面上的字。
// - 成功：回 API 給的中文重點區塊（那一欄多了回報的標記）；快取裡這一篇的論文頁換上新的中文重點區塊。
//   回應回來時世代號不同（送出之後換了人）就不改快取、回 null。找論文的清單沒有回報的標記，不用動。
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { useCallback } from "react";

import type { PaperResult, PaperSource, ReadAs, SummaryReportBody } from "../datasource/types";
import type { ZhSummaryBlock } from "../generated/model";
import { paperSource } from "./paper-queries";
import { sendPaperWrite, usePaperWrite, type PaperWrite, type PaperWriteMember } from "./paper-write";

/**
 * 一次回報：送出，成功之後快取裡的論文頁換上新的中文重點區塊。中文重點換了（`summaryChanged`）時快取裡這一篇標成過期，
 * 再呼叫 `reload`（論文頁的資料由路由的 loader 讀，要它重跑畫面才會換）。
 */
function summaryReportWrite(
  queryClient: QueryClient,
  source: PaperSource,
  paperId: string,
  body: SummaryReportBody,
  reload: () => Promise<void> | void,
  onStale?: () => void,
): PaperWrite<{ zhSummary: ZhSummaryBlock }, ZhSummaryBlock> {
  return {
    write: async (expected) => {
      const result = await source.reportSummary(paperId, body, expected);
      return result.kind === "summaryChanged" ? { kind: "stale" } : result;
    },
    refresh: async () => {
      // 在第一個 await 之前同步呼叫：paper-write.ts 的 stale 是 `void refresh()` 之後馬上回 null，這樣回之前一定已經記下。
      onStale?.();
      await queryClient.invalidateQueries({ queryKey: ["papers", paperId], refetchType: "none" });
      await reload();
    },
    apply: ({ zhSummary }) => {
      queryClient.setQueriesData<PaperResult>({ queryKey: ["papers", paperId] }, (data) =>
        data?.kind === "found" ? { ...data, page: { ...data.page, zh_summary: zhSummary } } : data,
      );
      return zhSummary;
    },
  };
}

/**
 * 送出一次回報，照結果改快取。不丟例外；成功回新的中文重點區塊，其他（見 paper-write.ts）回 null。`reload` 見 summaryReportWrite
 * （畫面一律經 useSendSummaryReport 送，一定會給）。
 */
export function sendSummaryReport(
  queryClient: QueryClient,
  source: PaperSource,
  paperId: string,
  body: SummaryReportBody,
  onSignedOut: () => Promise<void> | void,
  member: PaperWriteMember,
  reload: () => Promise<void> | void = () => {},
): Promise<ZhSummaryBlock | null> {
  return sendPaperWrite(queryClient, summaryReportWrite(queryClient, source, paperId, body, reload), onSignedOut, member);
}

/**
 * 回一個函式：對 `paperId` 送出回報，成功回新的中文重點區塊；409 `summary_changed` 回 `"summaryChanged"`（畫面清掉草稿）；
 * 其他回 null。沒有 `readAs` 就不送、回 null
 * （同 useSendClassificationFix）。
 */
export function useSendSummaryReport(
  readAs: ReadAs,
): (paperId: string, body: SummaryReportBody) => Promise<ZhSummaryBlock | "summaryChanged" | null> {
  const queryClient = useQueryClient();
  const router = useRouter();
  const write = usePaperWrite(readAs);
  return useCallback(
    async (paperId, body) => {
      // `onStale` 只在 409 `summary_changed` 時被呼叫（paper-write.ts 的 stale，回 null 之前）：記下來，畫面才知道要清掉草稿。
      let changed = false;
      const markChanged = () => {
        changed = true;
      };
      const result = await write(summaryReportWrite(queryClient, paperSource(), paperId, body, () => router.invalidate(), markChanged));
      return result ?? (changed ? "summaryChanged" : null);
    },
    [queryClient, router, write],
  );
}
