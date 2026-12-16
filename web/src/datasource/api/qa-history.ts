// 我的問答紀錄的讀寫（Story 5.5）：一頁 20 筆（新到舊）、一筆當時的回答、刪一筆、全部刪除。只有成員版有（同 qa.ts）。
// 每一個請求都帶預期成員（ADR-0055）：另一個分頁換了人時後端回 409，不會讀到或刪到別人的。
import { deleteAllQaHistory, deleteQaHistoryEntry, getQaHistoryEntry, listQaHistory } from "../../generated/api";
import type { QaHistoryEntry, QaHistoryPage } from "../../generated/model";
import { API_BASE, expecting, memberChanged } from "./request";

type NotMine = { kind: "signedOut" } | { kind: "memberChanged" };
export type QaHistoryPageResult = { kind: "found"; page: QaHistoryPage } | NotMine;
/** `notFound`：刪掉了（例如在另一個分頁）。 */
export type QaRecordResult = { kind: "found"; entry: QaHistoryEntry } | { kind: "notFound" } | NotMine;
export type QaHistoryDeleteResult = { kind: "done" } | NotMine;

/** 401、換了人；其他狀態丟例外。 */
function notMine(response: { status: number; data: unknown }, what: string): NotMine {
  if (response.status === 401) return { kind: "signedOut" };
  if (memberChanged(response)) return { kind: "memberChanged" };
  throw new Error(`${what} ${API_BASE}/qa/history: HTTP ${response.status}`);
}

async function history(expectedMemberId: string, cursor: string | null): Promise<QaHistoryPageResult> {
  const response = await listQaHistory(cursor === null ? {} : { cursor }, expecting(expectedMemberId));
  return response.status === 200 ? { kind: "found", page: response.data } : notMine(response, "GET");
}

async function record(recordId: string, expectedMemberId: string): Promise<QaRecordResult> {
  const response = await getQaHistoryEntry(encodeURIComponent(recordId), expecting(expectedMemberId));
  if (response.status === 200) return { kind: "found", entry: response.data };
  return response.status === 404 ? { kind: "notFound" } : notMine(response, "GET");
}

/** 刪一筆。404 是已經不在了（另一個分頁刪的）：結果一樣，當成刪好。 */
async function deleteRecord(recordId: string, expectedMemberId: string): Promise<QaHistoryDeleteResult> {
  const response = await deleteQaHistoryEntry(encodeURIComponent(recordId), expecting(expectedMemberId));
  return response.status === 200 || response.status === 404 ? { kind: "done" } : notMine(response, "DELETE");
}

/** 全部刪除：包含還沒列到畫面上的。 */
async function deleteHistory(expectedMemberId: string): Promise<QaHistoryDeleteResult> {
  const response = await deleteAllQaHistory(expecting(expectedMemberId));
  return response.status === 200 ? { kind: "done" } : notMine(response, "DELETE");
}

export const qaHistory = { history, record, deleteRecord, deleteHistory };
