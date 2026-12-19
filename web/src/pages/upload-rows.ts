// 上傳頁第二段（Story 6.8）：每一列顯示哪一句、算進總結的哪一項，由這裡的一個函式（uploadRowView）從 `status` 與
// `prior_status` 決定，表格與總結共用（ADR-0013「畫面怎麼分得出」第 3 點；對照表逐列在 upload-rows.test.ts）。
// 還沒進系統的（上傳中、已取消、不接受）不是後端的狀態，只在這一頁有（EXPERIENCE.md 畫面 14、決定第 36 項）。
import type { UploadStatus } from "../generated/model";

/** 總結的各項（照畫面 14 的順序：加入、重複、換了 PDF、沒有換 PDF、等你確認、暫時查不到、處理失敗、空間不夠、沒有加入）。 */
export const SUMMARY_ORDER = ["added", "duplicate", "replaced", "kept", "awaiting", "deferred", "failed", "overQuota", "declined"] as const;
export type SummaryItem = (typeof SUMMARY_ORDER)[number];

/** 一列的分類：總結的一項，或還沒有結果（上傳中、辨認中），或不算進總結（已取消、不接受）。 */
export type RowCategory = SummaryItem | "uploading" | "processing" | "cancelled" | "rejected";

/**
 * 那一列的樣子：
 * - `title`：論文標題＋下面一行的標記（已加入、重複、已換成新的 PDF、沒有換）。
 * - `card`：連到第三段那一張的連結（要你確認、查不到、要換嗎）。
 * - `text`：一句字；`tone` 是字的顏色（主要、次要、更淡）。
 * - `failed`：處理失敗＋「重試」「刪除」。`overQuota`：空間不夠＋到我的文獻庫。`identifying`：辨認中…。
 * - `blank`：EXPERIENCE.md 沒有這一句（論文頁上傳讀出來不符，Story 6.10 才有），不自己寫。
 */
export type RowView =
  | { shape: "identifying" }
  | { shape: "title"; mark: "added" | "duplicate" | "replaced" | "kept" }
  | { shape: "card"; text: "confirm" | "manual" | "replace" }
  | { shape: "text"; text: "declined" | "expired" | "deferred"; tone: "primary" | "secondary" | "tertiary" }
  | { shape: "failed" }
  | { shape: "overQuota" }
  | { shape: "blank" };

/** 一個後端狀態的列：字的樣子與算進哪一項（一個 PDF 只算一項）。 */
export function uploadRowView(status: UploadStatus, prior: UploadStatus | null): { view: RowView; category: RowCategory } {
  switch (status) {
    case "received":
    case "identifying":
      return { view: { shape: "identifying" }, category: "processing" };
    case "matched":
      // 按「換成新的」之後（ADR 對照表第 1 列）。
      return prior === "replace_confirm"
        ? { view: { shape: "title", mark: "replaced" }, category: "replaced" }
        : { view: { shape: "title", mark: "added" }, category: "added" };
    case "duplicate":
      return { view: { shape: "title", mark: "duplicate" }, category: "duplicate" };
    case "needs_confirm":
      return { view: { shape: "card", text: "confirm" }, category: "awaiting" };
    case "needs_manual":
      return { view: { shape: "card", text: "manual" }, category: "awaiting" };
    case "replace_confirm":
      return { view: { shape: "card", text: "replace" }, category: "awaiting" };
    case "mismatch_confirm":
      return { view: { shape: "blank" }, category: "awaiting" };
    case "declined":
      // 不換（第 2 列）；不加入、失敗按了刪除、論文頁換一個 PDF（第 4～6 列）。
      return prior === "replace_confirm"
        ? { view: { shape: "title", mark: "kept" }, category: "kept" }
        : { view: { shape: "text", text: "declined", tone: "tertiary" }, category: "declined" };
    case "expired":
      // 等確認取代 7 天沒決定（第 3 列）；其他是 PDF 已經不在了（第 7 列，總結「照原本的」：算處理失敗）。
      return prior === "replace_confirm"
        ? { view: { shape: "title", mark: "kept" }, category: "kept" }
        : { view: { shape: "text", text: "expired", tone: "primary" }, category: "failed" };
    case "over_quota":
      return { view: { shape: "overQuota" }, category: "overQuota" };
    case "lookup_deferred":
      return { view: { shape: "text", text: "deferred", tone: "secondary" }, category: "deferred" };
    case "failed":
      return { view: { shape: "failed" }, category: "failed" };
  }
}

/** 「沒加入的」列哪些：還沒進文獻庫的（已加入、重複、換了、沒有換、已取消以外的都算；重試中的、新一批的也算）。 */
export function notAdded(category: RowCategory): boolean {
  return !["added", "duplicate", "replaced", "kept", "cancelled"].includes(category);
}

/** 還沒有結果（上傳中、辨認中）。 */
export function inProgress(category: RowCategory): boolean {
  return category === "uploading" || category === "processing";
}

/** 總結：各項幾個（照順序、0 的不列）＋加入的裡面幾篇追蹤範圍外。已取消、不接受不算。 */
export function summarize(rows: readonly { category: RowCategory; outOfScope: boolean }[]): {
  total: number;
  parts: { item: SummaryItem; count: number }[];
  outOfScope: number;
} {
  const counted = rows.filter((row) => row.category !== "cancelled" && row.category !== "rejected");
  const parts = SUMMARY_ORDER.map((item) => ({ item, count: counted.filter((row) => row.category === item).length })).filter(
    (part) => part.count > 0,
  );
  const outOfScope = counted.filter((row) => row.category === "added" && row.outOfScope).length;
  return { total: counted.length, parts, outOfScope };
}

/** 「全部」的 N 超過這個數時，切換預設選「沒加入的」（畫面 14）。 */
export const TOGGLE_DEFAULT_LIMIT = 20;
/** 一次最多幾個 PDF（畫面 14）。 */
export const MAX_FILES = 100;
/** 每個 PDF 的上限：50 MB（後端 `config/uploads.yaml` 的單檔上限，MiB）。 */
export const MAX_FILE_BYTES = 50 * 1024 * 1024;

const MIB = 1024 * 1024;
const GIB = 1024 * MIB;

/**
 * 空間的數字與單位：1 GB 以下寫整數 MB（無條件捨去），以上寫 GB 到小數兩位（去掉尾巴的 0）。
 * 上傳頁與我的文獻庫右欄共用（全站只有這一個寫法；我的文獻庫要把數字和單位分開放進句子，Story 6.11）。
 */
export function bytesParts(bytes: number): { value: string; unit: "MB" | "GB" } {
  if (bytes < GIB) return { value: String(Math.floor(bytes / MIB)), unit: "MB" };
  return { value: String(Number((bytes / GIB).toFixed(2))), unit: "GB" };
}

/** 用量條的長度（0～1）：已用÷上限，超過上限算滿；上限是 0 時算滿。上傳頁與我的文獻庫右欄共用（Story 6.11）。 */
export function storageRatio(used: number, limit: number): number {
  return limit > 0 ? Math.min(1, used / limit) : 1;
}

/** 空間的數字（bytesParts 的數字＋空格＋單位）。 */
export function formatBytes(bytes: number): string {
  const { value, unit } = bytesParts(bytes);
  return `${value} ${unit}`;
}

/** 剩幾 MB（無條件捨去，不會是負的）。 */
export function remainingMb(used: number, limit: number): number {
  return Math.max(0, Math.floor((limit - used) / MIB));
}
