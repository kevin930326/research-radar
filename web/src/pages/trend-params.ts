// 趨勢頁（Story 9.3～9.5）看的狀態寫進網址（AR-24；epic-9d TASK 決定 13）：參數的寫法照 search-filters.ts。
// - 預設值不寫進網址（主題趨勢分頁、主題趨勢的占比與主題交集的原始篇數、全部論文一起算、圖、沒有放大、沒有展開、全部期刊、
//   主題交集的第一名組合）。
// - 兩個分頁各有自己的參數：主題趨勢是 view、topic、topic_view、by_journal；主題交集是 pair、view、by_journal。
//   換分頁時只留期刊與算法（TrendPage），其他回到那個分頁的預設。
// - 網址上不認得的值當成沒寫（路由的 validateSearch 先丟掉格式不對的；期刊與主題代號在頁面上再對顯示名稱與六個重點主題，
//   對完之後頁面把網址換成整理過的樣子：canonicalTrendParams）。
// - 讀數目前對著哪一年不寫進網址。
// 只處理資料，畫面上的字由 i18n 提供。
import { selectedKeys } from "./search-filters";

/** 一本期刊都沒選（「選了 0 本期刊」）在網址上的寫法：省略 journal 是全部期刊，所以要另外一個值。 */
export const NO_JOURNALS = "none";

/** 主題交集分頁在網址上的寫法（`tab=pair`）；省略是主題趨勢。 */
export const PAIR_TAB = "pair";

/** 期刊、主題代號：英數字、底線、連字號（同 search-filters.ts 的 KEY）。 */
const KEY = /^[a-z0-9_-]{1,64}$/;
/**
 * 網址上一個欄位最多幾個值（同 search-filters.ts 的 50）。期刊要先對過顯示名稱才知道認不認得，
 * 所以這裡放寬到 1000：不認得的代號不會把認得的擠掉（審查 P5），網址再長也有上限。
 */
const MAX_VALUES = 1000;

/** 趨勢頁的網址參數（路由驗證過的）。省略的欄位是預設值。 */
export interface TrendSearch {
  /** 「主題交集」分頁；省略是「主題趨勢」。 */
  tab?: typeof PAIR_TAB;
  /** 期刊代號，逗號分隔（多選）；`none` 是一本都沒選。省略是全部期刊。 */
  journal?: string;
  /**
   * 不是這個分頁預設的那一個：主題趨勢是「原始篇數」（`count`，省略是占比）；主題交集是「占比」（`share`，省略是原始篇數，
   * EXPERIENCE 畫面 5 第 125 項）。
   */
  mode?: "count" | "share";
  /** 「各期刊平均」；省略是「全部論文一起算」。選「原始篇數」時照樣留著（切回占比時還是這個算法）。 */
  weight?: "equal";
  /** 主題趨勢的總覽、主題交集用「表格」看；省略是「圖」。 */
  view?: "table";
  /** 放大看的主題代號；省略是總覽（六張小圖）。 */
  topic?: string;
  /** 放大後用「表格」看；省略是「圖」（和總覽的分開記：回到總覽時總覽照原本的看法，設計稿 trend_v5.js 的 otable／table）。 */
  topic_view?: "table";
  /** 放大後、主題交集「展開各期刊」。 */
  by_journal?: true;
  /** 主題交集選的組合：兩個主題代號，照六個主題的設定順序、逗號分隔；省略是清單的第一名。 */
  pair?: string;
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

/** 組合的寫法：兩個代號、逗號分隔（還沒對六個主題；對過的在 pairKeys）。 */
function pairText(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const keys = value.split(",").map((key) => key.trim());
  return keys.length === 2 && keys.every((key) => KEY.test(key)) && keys[0] !== keys[1] ? keys.join(",") : undefined;
}

/**
 * 路由的 validateSearch：只留看得懂的值，其他丟掉（每個欄位都寫出來：不認得的參數值寫成 undefined，路由把它從網址拿掉，
 * 例如 `tab=亂寫`，tests2 B-T1）。另一個分頁的參數也丟掉（主題交集沒有 topic、topic_view；主題趨勢沒有 pair）。
 */
export function validateTrendParams(search: Record<string, unknown>): TrendSearch {
  const pairTab = search.tab === PAIR_TAB;
  const journals = keyList(search.journal);
  const topic = !pairTab && typeof search.topic === "string" && KEY.test(search.topic) ? search.topic : undefined;
  const journal = search.journal === NO_JOURNALS ? NO_JOURNALS : journals.length > 0 ? journals.join(",") : undefined;
  return {
    tab: pairTab ? PAIR_TAB : undefined,
    journal,
    mode: pairTab ? (search.mode === "share" ? "share" : undefined) : search.mode === "count" ? "count" : undefined,
    weight: search.weight === "equal" ? "equal" : undefined,
    view: search.view === "table" ? "table" : undefined,
    topic,
    topic_view: topic !== undefined && search.topic_view === "table" ? "table" : undefined,
    by_journal: (pairTab || topic !== undefined) && flag(search.by_journal) ? true : undefined,
    pair: pairTab ? pairText(search.pair) : undefined,
  };
}

/** 這一頁是不是「原始篇數」：主題趨勢寫了 `mode=count`、主題交集沒寫 `mode=share`（各分頁自己的預設）。 */
export function countMode(params: TrendSearch): boolean {
  return params.tab === PAIR_TAB ? params.mode !== "share" : params.mode === "count";
}

/** 換成「原始篇數」或「占比」時網址的 `mode`（這個分頁的預設寫成省略）。 */
export function modeParam(params: TrendSearch, count: boolean): TrendSearch["mode"] {
  if (params.tab === PAIR_TAB) return count ? undefined : "share";
  return count ? "count" : undefined;
}

/** 六個重點主題兩兩一組（15 組）：照設定的順序（`topics` 的順序），前面的主題在前（pairRanking 一樣多時照這個順序）。 */
export function focusPairs(topics: readonly string[]): [string, string][] {
  const pairs: [string, string][] = [];
  topics.forEach((first, at) => {
    for (const second of topics.slice(at + 1)) pairs.push([first, second]);
  });
  return pairs;
}

/**
 * 網址上的組合：兩個都是六個重點主題、不一樣時回傳（照設定的順序排，寫反了也認得）；否則 null（當成沒寫，選清單的第一名）。
 */
export function pairKeys(params: TrendSearch, topics: readonly string[]): [string, string] | null {
  if (params.pair === undefined) return null;
  const keys = params.pair.split(",");
  if (keys.length !== 2 || keys[0] === keys[1] || !keys.every((key) => topics.includes(key))) return null;
  const [first, second] = topics.filter((key) => keys.includes(key));
  return [first!, second!];
}

/**
 * 組合寫回網址（照設定的順序、逗號分隔）。是清單的第一名（`first`：當下期刊篩選後 pairRanking 的第一名）時是預設值，
 * 不寫（決定 13；審查 Q2）。
 */
export function pairParam(keys: readonly [string, string], first: readonly [string, string] | null = null): string | undefined {
  return first !== null && keys[0] === first[0] && keys[1] === first[1] ? undefined : keys.join(",");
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
 * 主題交集：組合不是兩個不同的重點主題時拿掉（選清單的第一名），寫反了的照設定的順序寫回去；是清單的第一名（`firstPair`，
 * 還不知道時是 null）時也拿掉（預設值不寫，審查 Q2）。
 * `known` 是空的（顯示名稱還沒讀到）時原樣回傳。
 */
export function canonicalTrendParams(
  params: TrendSearch,
  known: readonly string[],
  topics: readonly string[],
  firstPair: readonly [string, string] | null = null,
): TrendSearch {
  if (known.length === 0) return params;
  const journal = params.journal === NO_JOURNALS ? NO_JOURNALS : journalParam(selectedJournals(params, known), known);
  if (params.tab === PAIR_TAB) {
    const keys = pairKeys(params, topics);
    return { ...params, journal, pair: keys === null ? undefined : pairParam(keys, firstPair) };
  }
  const topic = focusTopic(params, topics) ?? undefined;
  return {
    ...params,
    journal,
    topic,
    topic_view: topic === undefined ? undefined : params.topic_view,
    by_journal: topic === undefined ? undefined : params.by_journal,
  };
}
