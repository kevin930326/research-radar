// 上傳頁第三段「要你確認的」（Story 6.9；EXPERIENCE.md 畫面 14 第三段、ADR-0013「不加入」「同一篇的第二份 PDF」）：
// 哪些項目有一張卡片、那一張現在畫成什麼樣子、手填書目送出去的內容、換成新的時空間不夠的兩個數字。只有判斷，沒有畫面。
import type { StorageUsageResponse, UploadListItemResponse, UploadManualEntryBody, UploadReplaceResponse } from "../generated/model";
import { declineApplies, undoable, type DeclineEntry } from "../routes/upload-session";
import { remainingMb } from "./upload-rows";

/** 第三段要有一張卡片的狀態（等你確認、查不到、要不要換）。論文頁上傳讀出來對不上的（mismatch_confirm）是 Story 6.10 的畫面，不在這裡。 */
export function needsCard(item: UploadListItemResponse): boolean {
  return item.status === "needs_confirm" || item.status === "needs_manual" || item.status === "replace_confirm";
}

/**
 * 一張卡片現在的樣子（照伺服器的狀態，再看這一頁按過的「不加入」；`readAt` 是清單讀到的時間，見 declineApplies）：
 * - `candidate`：是這一篇／不是；`manual`：手填書目；`replace`：要不要換。
 * - `declinedHere`：按了「不加入」、還沒送出（「沒有加入」＋「復原」）；`declined`：已經送出或別的地方不加入了（沒有「復原」）。
 * - 處理完的：`added`（已加入；這一頁剛存的手填書目多兩個標記）、`replaced`、`duplicate`、`kept`（沒有換）、`overQuota`。
 * - `gone`：其他（另一個分頁處理掉、7 天到期等）：卡片不畫。
 */
export type CardView =
  | { kind: "candidate" | "manual" | "replace" | "declinedHere" | "declined" | "replaced" | "duplicate" | "kept" | "overQuota" | "gone" }
  | { kind: "added"; manual: boolean };

export function cardView(item: UploadListItemResponse, decline: DeclineEntry | undefined, savedHere: boolean, readAt: number): CardView {
  if (item.status === "needs_manual" && declineApplies(decline, readAt)) return { kind: undoable(decline) ? "declinedHere" : "declined" };
  switch (item.status) {
    case "needs_confirm":
      return { kind: "candidate" };
    case "needs_manual":
      return { kind: "manual" };
    case "replace_confirm":
      return { kind: "replace" };
    case "matched":
      return item.prior_status === "replace_confirm" ? { kind: "replaced" } : { kind: "added", manual: savedHere };
    case "duplicate":
      return { kind: "duplicate" };
    case "declined":
    case "expired":
      return { kind: item.prior_status === "replace_confirm" ? "kept" : "declined" };
    case "over_quota":
      return { kind: "overQuota" };
    default:
      return { kind: "gone" };
  }
}

/** 手填書目的五個欄位（畫面上的字，送出前才整理）。 */
export interface ManualDraft {
  title: string;
  authors: string;
  year: string;
  venue: string;
  doi: string;
}

export const EMPTY_DRAFT: ManualDraft = { title: "", authors: "", year: "", venue: "", doi: "" };

/**
 * 作者欄的字拆成一位一位：有「、」「；」「;」或換行就照它們拆（「Author, A.; Author, B.」不會拆壞名字裡的逗號），
 * 都沒有才照逗號拆。前後空白拿掉、空的不算。
 */
export function splitAuthors(text: string): string[] {
  const separator = /[、；;\n]/.test(text) ? /[、；;\n]/ : /[,，]/;
  return text
    .split(separator)
    .map((name) => name.trim())
    .filter((name) => name !== "");
}

/** 年份欄只收數字（輸入時就濾掉別的字，最多 4 位）。 */
export function yearInput(value: string): string {
  return value.replace(/\D/g, "").slice(0, 4);
}

/** 送出去的手填書目；標題是空的（只有空白也算）回 null，不送（畫面寫「請填標題」）。其他欄空的不帶或是 null。 */
export function manualBody(draft: ManualDraft): UploadManualEntryBody | null {
  const title = draft.title.trim();
  if (title === "") return null;
  const authors = splitAuthors(draft.authors);
  const venue = draft.venue.trim();
  const doi = draft.doi.trim();
  return {
    title,
    ...(authors.length > 0 ? { authors } : {}),
    year: draft.year === "" ? null : Number(draft.year),
    venue: venue === "" ? null : venue,
    doi: doi === "" ? null : doi,
  };
}

const MIB = 1024 * 1024;

/**
 * 按「換成新的」時伺服器說空間不夠（409 upload_quota_exceeded）那一句的兩個數字，只用伺服器給的：新的比原本的多多少（項目的
 * `replace`：新的大小 − 原本的大小；等確認期間原本的被刪了是 0），你剩多少（/me/storage：上限 − 已用）。只在顯示時取整：
 * 多的無條件進位、剩的照第一段「空間剩 N MB」同一個函式（remainingMb，無條件捨去），所以寫出來的「多」一定比「剩」大。
 */
export function replaceShortfall(replace: UploadReplaceResponse, storage: StorageUsageResponse): { more: number; left: number } {
  const more = Math.max(0, replace.incoming.size_bytes - (replace.current?.size_bytes ?? 0));
  return { more: Math.ceil(more / MIB), left: remainingMb(storage.used_bytes, storage.limit_bytes) };
}
