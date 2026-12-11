// 趨勢頁（Story 9.3、9.4）看的狀態寫進網址（AR-24；epic-9d TASK 決定 13）：參數的寫法照 search-filters.ts。
// - 預設值不寫進網址（占比、全部論文一起算、圖、沒有放大、沒有展開、全部期刊）。
// - 網址上不認得的值當成沒寫（路由的 validateSearch 先丟掉格式不對的；期刊與主題代號在頁面上再對顯示名稱與六個重點主題，
//   對完之後頁面把網址換成整理過的樣子：canonicalTrendParams）。
// - 讀數目前對著哪一年不寫進網址。
// 只處理資料，畫面上的字由 i18n 提供。
import { selectedKeys } from "./search-filters";

/** 一本期刊都沒選（「選了 0 本期刊」）在網址上的寫法：省略 journal 是全部期刊，所以要另外一個值。 */
export const NO_JOURNALS = "none";

/** 期刊、主題代號：英數字、底線、連字號（同 search-filters.ts 的 KEY）。 */
const KEY = /^[a-z0-9_-]{1,64}$/;
/**
 * 網址上一個欄位最多幾個值（同 search-filters.ts 的 50）。期刊要先對過顯示名稱才知道認不認得，
 * 所以這裡放寬到 1000：不認得的代號不會把認得的擠掉（審查 P5），網址再長也有上限。
 */
const MAX_VALUES = 1000;

/** 趨勢頁的網址參數（路由驗證過的）。省略的欄位是預設值。 */
export interface TrendSearch {
  /** 期刊代號，逗號分隔（多選）；`none` 是一本都沒選。省略是全部期刊。 */
  journal?: string;
  /** 「原始篇數」；省略是「占比」。 */
  mode?: "count";
  /** 「各期刊平均」；省略是「全部論文一起算」。選「原始篇數」時照樣留著（切回占比時還是這個算法）。 */
  weight?: "equal";
  /** 總覽用「表格」看；省略是「圖」。 */
  view?: "table";
  /** 放大看的主題代號；省略是總覽（六張小圖）。 */
  topic?: string;
  /** 放大後用「表格」看；省略是「圖」（和總覽的分開記：回到總覽時總覽照原本的看法，設計稿 trend_v5.js 的 otable／table）。 */
  topic_view?: "table";
  /** 放大後「展開各期刊」。 */
  by_journal?: true;
}

/** 逗號分隔的代號：格式不對的丟掉、重複的只留一個；`none` 只有單獨寫才算數（和別的值寫在一起時當成沒寫）。 */
function keyList(value: unknown): string[] {
  if (typeof value !== "string") return [];
  const keys = value
    .split(",")
    .map((key) => key.trim())
    .filter((key) => KEY.test(key) && key !== NO_JOURNALS);
  return [...new Set(keys)].slice(0, MAX_VALUES);
}

function flag(value: unknown): boolean {
  return value === true || value === "true";
}

/** 路由的 validateSearch：只留看得懂的值，其他丟掉（每個欄位都寫出來）。 */
export function validateTrendParams(search: Record<string, unknown>): TrendSearch {
  const journals = keyList(search.journal);
  const topic = typeof search.topic === "string" && KEY.test(search.topic) ? search.topic : undefined;
  const journal = search.journal === NO_JOURNALS ? NO_JOURNALS : journals.length > 0 ? journals.join(",") : undefined;
  return {
    journal,
    mode: search.mode === "count" ? "count" : undefined,
    weight: search.weight === "equal" ? "equal" : undefined,
    view: search.view === "table" ? "table" : undefined,
    topic,
    topic_view: topic !== undefined && search.topic_view === "table" ? "table" : undefined,
    by_journal: topic !== undefined && flag(search.by_journal) ? true : undefined,
  };
}

/**
 * 網址上的期刊換成這一頁用的選擇（照 `known` 的順序）：省略或沒有一本認得的是全部期刊；`none` 是一本都沒選。
 * `known` 是顯示名稱的期刊代號（設定檔的順序）。
 */
export function selectedJournals(params: TrendSearch, known: readonly string[]): string[] {
  if (params.journal === NO_JOURNALS) return [];
  const wanted = new Set(selectedKeys(params.journal));
  const picked = known.filter((key) => wanted.has(key));
  return picked.length === 0 ? [...known] : picked;
}

/**
 * 選的期刊寫回網址（照 `known` 的順序，不認得的代號丟掉）：全部是省略、一本都沒有是 `none`。
 * 還不知道有哪些期刊（`known` 是空的）時回 undefined（不寫 `none`；頁面在這時候也不改期刊）。
 */
export function journalParam(selected: readonly string[], known: readonly string[]): string | undefined {
  if (known.length === 0) return undefined;
  const picked = known.filter((key) => selected.includes(key));
  if (picked.length === 0) return NO_JOURNALS;
  if (picked.length === known.length) return undefined;
  return picked.join(",");
}

/** 放大看的主題：網址上的代號不是六個重點主題之一時當成沒寫（回總覽）。 */
export function focusTopic(params: TrendSearch, topics: readonly string[]): string | null {
  return params.topic !== undefined && topics.includes(params.topic) ? params.topic : null;
}

/**
 * 對過顯示名稱之後的網址（審查 P5：不認得的值當成沒寫，也不留在網址上）：期刊只留認得的（照 `known` 的順序；
 * 一本都不認得是全部期刊），主題不是六個重點主題之一時拿掉（連同 `topic_view`、`by_journal`）。
 * `known` 是空的（顯示名稱還沒讀到）時原樣回傳。
 */
export function canonicalTrendParams(params: TrendSearch, known: readonly string[], topics: readonly string[]): TrendSearch {
  if (known.length === 0) return params;
  const journal = params.journal === NO_JOURNALS ? NO_JOURNALS : journalParam(selectedJournals(params, known), known);
  const topic = focusTopic(params, topics) ?? undefined;
  return {
    ...params,
    journal,
    topic,
    topic_view: topic === undefined ? undefined : params.topic_view,
    by_journal: topic === undefined ? undefined : params.by_journal,
  };
}
