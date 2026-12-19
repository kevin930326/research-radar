// 上傳頁與導覽列的讀寫（Story 6.8）：上傳項目清單、已用空間、我的狀態（導覽列的小圓點與輪詢）、建一批、收一份 PDF、
// 記「看過了」、重試、刪除（「不加入」同一個端點）。只有成員版有；示範站的資料來源是 null（e2e/build-output.spec.ts 檢查）。
// Story 6.9 加第三段「要你確認的」：是這一篇、不是、存手填書目、換成新的，與關頁時送的「不加入」（fetch 加 keepalive）。
// Story 6.10 加論文頁的「我的 PDF」：開啟 PDF 的網址（只產生網址，不用程式抓 PDF；ADR-0013「開啟 PDF」第 5 點）、刪 PDF、
// 刪手填書目、論文頁上傳（建一批時帶 `target_paper_id`）、讀那一批的項目、對不上時「放在這一篇」。
// 還沒有第二種實作，不另外寫 interface：型別由這裡的函式推出來（datasource/types.ts 只 import type）。
// 收一份 PDF 要看上傳的進度，fetch 給不了，所以用 XMLHttpRequest（只准在資料來源層，eslint.config.js）。
import {
  confirmUploadCandidate,
  confirmUploadReplace,
  createUploadBatch,
  declineUploadItems,
  deleteManualEntry as deleteManualEntryRequest,
  deletePdfFile,
  getOpenPdfFileUrl,
  getUploadItemUrl,
  listUploadItems,
  markUploadBatchSeen,
  placeUploadOnPaper,
  rejectUploadCandidate,
  retryUploadItem,
  saveUploadManualEntry,
  storageUsage,
} from "../../generated/api";
import type {
  ManualEntryDeletedResponse,
  MemberStatus,
  PdfFileDeletedResponse,
  StorageUsageResponse,
  UploadBatchResponse,
  UploadItemDecisionResponse,
  UploadItemListResponse,
  UploadItemResponse,
  UploadManualEntryBody,
} from "../../generated/model";
import { declineBatches } from "../decline-batches";
import { qa } from "./qa";
import { API_BASE, EXPECTED_MEMBER_HEADER, expecting, memberChanged } from "./request";

/** 讀取的結果：`found`／`signedOut`（401）／`memberChanged`（409）。其他錯誤丟出例外。 */
export type UploadRead<T> = { kind: "found"; data: T } | { kind: "signedOut" } | { kind: "memberChanged" };

/** 寫入的結果：`done`／`signedOut`／`memberChanged`／`failed`（其他狀態；`code` 是後端的錯誤代碼，沒有是 null）。 */
export type UploadWrite<T> =
  | { kind: "done"; data: T }
  | { kind: "signedOut" }
  | { kind: "memberChanged" }
  | { kind: "failed"; status: number; code: string | null };

function codeOf(data: unknown): string | null {
  const code = (data as { code?: unknown } | null)?.code;
  return typeof code === "string" ? code : null;
}

function read<T>(name: string, response: { status: number; data: unknown }): UploadRead<T> {
  if (response.status === 200) return { kind: "found", data: response.data as T };
  if (response.status === 401) return { kind: "signedOut" };
  if (memberChanged(response)) return { kind: "memberChanged" };
  throw new Error(`GET ${API_BASE}/${name}: HTTP ${response.status}`);
}

function write<T>(ok: number, response: { status: number; data: unknown }): UploadWrite<T> {
  if (response.status === ok) return { kind: "done", data: response.data as T };
  if (response.status === 401) return { kind: "signedOut" };
  if (memberChanged(response)) return { kind: "memberChanged" };
  return { kind: "failed", status: response.status, code: codeOf(response.data) };
}

async function items(expectedMemberId: string): Promise<UploadRead<UploadItemListResponse>> {
  return read("upload-items", await listUploadItems(undefined, expecting(expectedMemberId)));
}

async function storage(expectedMemberId: string): Promise<UploadRead<StorageUsageResponse>> {
  return read("me/storage", await storageUsage(expecting(expectedMemberId)));
}

/** 那一批的全部項目（`?batch_id=`；論文頁上傳之後看辨認的結果）。不存在、別人的回 404，這裡丟例外。 */
async function batchItems(batchId: string, expectedMemberId: string): Promise<UploadRead<UploadItemListResponse>> {
  return read("upload-items", await listUploadItems({ batch_id: batchId }, expecting(expectedMemberId)));
}

/**
 * 建一批。`declared` 一定要由呼叫端明寫（沒有預設值）：只有畫面上「這是我自己用學校權限下載的」勾了才是 true
 * （紅線：沒勾聲明的 PDF 不能被當成勾了聲明保存；兩層檢查的另一層在 routes/upload-session.ts）。
 * 勾了聲明時不能分享（後端也擋，ADR-0013「兩個旗標的關係」）。
 * 論文頁上傳（Story 6.10，`target_paper_id`）一定要勾了聲明（`declared` 是 true；EXPERIENCE.md 畫面 8「沒勾不能上傳」，後端也回 422）、
 * 只收一份；不是就丟例外、什麼都不送。
 */
async function createBatch(
  body: { declared: boolean; share_out_of_scope: boolean; file_count: number; target_paper_id?: string },
  expectedMemberId: string,
): Promise<UploadWrite<UploadBatchResponse>> {
  if (typeof body.declared !== "boolean" || (body.declared && body.share_out_of_scope)) {
    throw new Error("upload batch: declared must be an explicit choice and cannot be shared");
  }
  if (body.target_paper_id !== undefined && (body.declared !== true || body.file_count !== 1)) {
    throw new Error("upload batch: an upload from the paper page must be declared and carry one PDF");
  }
  return write(201, await createUploadBatch(body, expecting(expectedMemberId)));
}

/** 收一份 PDF 的結果：`done`、`failed`（後端回了錯誤）、`network`（連線斷了、沒有回應）、`aborted`（按了「取消」）。 */
export type SendResult =
  | { kind: "done"; item: UploadItemResponse }
  | { kind: "signedOut" }
  | { kind: "memberChanged" }
  | { kind: "failed"; status: number; code: string | null }
  | { kind: "network" }
  | { kind: "aborted" };

interface SendOptions {
  expectedMemberId: string;
  /** 上傳的百分比（0～100）。 */
  onProgress: (percent: number) => void;
  signal: AbortSignal;
}

function parseBody(text: string): unknown {
  if (text === "") return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

/** 收一份 PDF（`PUT /api/v1/uploads/{batch}/items`，原始檔名百分比編碼後放 `X-Radar-Filename`）。不丟例外。 */
function sendFile(batchId: string, file: Blob, filename: string, { expectedMemberId, onProgress, signal }: SendOptions): Promise<SendResult> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve({ kind: "aborted" });
      return;
    }
    const request = new XMLHttpRequest();
    request.open("PUT", getUploadItemUrl(encodeURIComponent(batchId)));
    request.setRequestHeader("Content-Type", "application/pdf");
    request.setRequestHeader("X-Radar-Filename", encodeURIComponent(filename));
    request.setRequestHeader(EXPECTED_MEMBER_HEADER, expectedMemberId);
    request.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onProgress(Math.min(100, Math.floor((event.loaded / event.total) * 100)));
    };
    const onAbort = () => request.abort();
    signal.addEventListener("abort", onAbort, { once: true });
    const finish = (result: SendResult) => {
      signal.removeEventListener("abort", onAbort);
      resolve(result);
    };
    request.onabort = () => finish({ kind: "aborted" });
    request.onerror = () => finish({ kind: "network" });
    request.ontimeout = () => finish({ kind: "network" });
    request.onload = () => {
      const data = parseBody(request.responseText);
      if (request.status === 201) finish({ kind: "done", item: data as UploadItemResponse });
      else if (request.status === 401) finish({ kind: "signedOut" });
      else if (memberChanged({ status: request.status, data })) finish({ kind: "memberChanged" });
      // 中途斷線、太久沒收到下一塊：後端回 400 request_rejected，當成網路中斷（可以「繼續上傳」）。
      else if (request.status === 400 && codeOf(data) === "request_rejected") finish({ kind: "network" });
      else finish({ kind: "failed", status: request.status, code: codeOf(data) });
    };
    request.send(file);
  });
}

async function markSeen(batchId: string, expectedMemberId: string): Promise<UploadWrite<unknown>> {
  return write(200, await markUploadBatchSeen(encodeURIComponent(batchId), expecting(expectedMemberId)));
}

async function retry(itemId: string, expectedMemberId: string): Promise<UploadWrite<unknown>> {
  return write(200, await retryUploadItem(encodeURIComponent(itemId), expecting(expectedMemberId)));
}

/** 「刪除」處理失敗的那一列（和「不加入」同一個端點，ADR-0013「保留 7 天」第 3 點）。 */
async function decline(itemIds: string[], expectedMemberId: string): Promise<UploadWrite<unknown>> {
  return write(200, await declineUploadItems({ item_ids: itemIds }, expecting(expectedMemberId)));
}

/**
 * 關掉分頁、重新整理、連到站外時送還沒送出的「不加入」（ADR-0013「不加入」決定 B 第 3 點）：`pagehide` 裡叫，`fetch` 加
 * `keepalive`（頁面關了也送得出去），一次最多 200 項分批（decline-batches.ts，站內送出同一個分批），讀不到回應（不等、不處理結果；沒送到時那一篇回來還在等確認，第 6 點）。
 * 帶按「不加入」的那一位的預期成員（ADR-0055）：伺服器上已經是別人時回 409、什麼都不改。
 */
function declineOnLeave(itemIds: readonly string[], expectedMemberId: string): void {
  for (const ids of declineBatches(itemIds)) {
    void declineUploadItems({ item_ids: ids }, { ...expecting(expectedMemberId), keepalive: true }).catch(() => undefined);
  }
}

/** 「是這一篇」：要給畫面上那一篇候選的 ID（伺服器重算的候選不是它時回 409 `upload_candidate_changed`）。 */
async function confirmCandidate(itemId: string, paperId: string, expectedMemberId: string): Promise<UploadWrite<UploadItemDecisionResponse>> {
  return write(200, await confirmUploadCandidate(encodeURIComponent(itemId), { paper_id: paperId }, expecting(expectedMemberId)));
}

/** 「不是」：當下就送（ADR-0013「不加入」第 1 點），伺服器改成要手填書目。 */
async function rejectCandidate(itemId: string, expectedMemberId: string): Promise<UploadWrite<UploadItemDecisionResponse>> {
  return write(200, await rejectUploadCandidate(encodeURIComponent(itemId), expecting(expectedMemberId)));
}

/** 「儲存」手填書目：只送自己的 API（標題、作者、年份、出處、DOI 是使用者填的，後端再驗一次）。 */
async function saveManual(itemId: string, body: UploadManualEntryBody, expectedMemberId: string): Promise<UploadWrite<UploadItemDecisionResponse>> {
  return write(200, await saveUploadManualEntry(encodeURIComponent(itemId), body, expecting(expectedMemberId)));
}

/** 「換成新的」：空間不夠時 409 `upload_quota_exceeded`（兩份都不動）。「不換」走 decline。 */
async function confirmReplace(itemId: string, expectedMemberId: string): Promise<UploadWrite<UploadItemDecisionResponse>> {
  return write(200, await confirmUploadReplace(encodeURIComponent(itemId), expecting(expectedMemberId)));
}

/**
 * 「開啟 PDF」的網址（論文頁的一般連結用，開新分頁；登入用的 cookie 照常帶上）。只產生網址，不送請求、不先把 PDF 抓下來
 * （ADR-0013「開啟 PDF」第 5 點）。打不開時後端轉到「找不到這份 PDF」或登入頁。
 */
function pdfContentUrl(pdfFileId: string): string {
  return getOpenPdfFileUrl(encodeURIComponent(pdfFileId));
}

/** 「確定刪除」自己的 PDF（論文留在文獻庫）。別人的、不存在回 404（`failed`）。 */
async function deletePdf(pdfFileId: string, expectedMemberId: string): Promise<UploadWrite<PdfFileDeletedResponse>> {
  return write(200, await deletePdfFile(encodeURIComponent(pdfFileId), expecting(expectedMemberId)));
}

/** 「確定刪除」自己的手填書目（同時移出文獻庫）。還有 PDF 409 `manual_entry_has_pdf`（`failed`）。 */
async function deleteManualEntry(paperId: string, expectedMemberId: string): Promise<UploadWrite<ManualEntryDeletedResponse>> {
  return write(200, await deleteManualEntryRequest(encodeURIComponent(paperId), expecting(expectedMemberId)));
}

/** 論文頁上傳、讀出來像是另一篇時的「放在這一篇」（論文取自批次，不送論文 ID）。「換一個 PDF」走 decline。 */
async function placeOnPaper(itemId: string, expectedMemberId: string): Promise<UploadWrite<UploadItemDecisionResponse>> {
  return write(200, await placeUploadOnPaper(encodeURIComponent(itemId), expecting(expectedMemberId)));
}

/** 我的狀態（和問答頁同一個端點，結果換成這裡的形狀）：處理中、做完還沒看、等你確認的數目。 */
async function status(expectedMemberId: string): Promise<UploadRead<MemberStatus>> {
  const result = await qa.status(expectedMemberId);
  return result.kind === "found" ? { kind: "found", data: result.status } : result;
}

export const uploads = {
  items,
  batchItems,
  storage,
  status,
  createBatch,
  sendFile,
  markSeen,
  retry,
  decline,
  declineOnLeave,
  confirmCandidate,
  rejectCandidate,
  saveManual,
  confirmReplace,
  pdfContentUrl,
  deletePdf,
  deleteManualEntry,
  placeOnPaper,
};
