// 我的文獻庫的篩選（Story 6.11；EXPERIENCE.md 畫面 13 第 2 點）：網址參數怎麼讀、怎麼換成查詢鍵。只處理資料。
// 篩選寫進網址（AR-24、AD-21），參數名和 API 一樣（同 search-filters.ts：`scope`、`topic_match=all` 這種寫法）：
// `added_via=upload|shared_list|manual`（一次選一個；省略是「全部」）、`has_my_pdf=true`、`out_of_scope=true`（兩個獨立的開關）。
import type { LibraryFilters } from "../datasource/types";
import type { AddedVia } from "../generated/model";

/** 「怎麼加入的」的選項，照畫面上的順序（全部、我上傳的、別人分享的、我自己加入的）；`undefined` 是全部。 */
export const LIBRARY_VIAS: readonly (AddedVia | undefined)[] = [undefined, "upload", "shared_list", "manual"];

/** 我的文獻庫的網址參數：篩選＋「目前顯示幾篇」（按過「再載入」才有；正整數）。 */
export interface LibrarySearch extends LibraryFilters {
  shown?: number;
}

function on(value: unknown): true | undefined {
  return value === true || value === "true" ? true : undefined;
}

/** 路由的 validateSearch：只留看得懂的值，其他丟掉（不認得的 `added_via` 當作「全部」）。 */
export function validateLibrarySearch(search: Record<string, unknown>): LibrarySearch {
  const shown = search.shown;
  const via = LIBRARY_VIAS.find((value) => value !== undefined && value === search.added_via);
  return {
    ...(via === undefined ? {} : { added_via: via }),
    ...(on(search.has_my_pdf) === undefined ? {} : { has_my_pdf: true as const }),
    ...(on(search.out_of_scope) === undefined ? {} : { out_of_scope: true as const }),
    ...(typeof shown === "number" && Number.isInteger(shown) && shown > 0 ? { shown } : {}),
  };
}

/** 網址參數裡的篩選（不含「目前顯示幾篇」）。 */
export function libraryFiltersOf(search: LibrarySearch): LibraryFilters {
  return {
    ...(search.added_via === undefined ? {} : { added_via: search.added_via }),
    ...(search.has_my_pdf === true ? { has_my_pdf: true as const } : {}),
    ...(search.out_of_scope === true ? { out_of_scope: true as const } : {}),
  };
}

/** 有沒有任何篩選（「清除篩選」只在有的時候出現）。 */
export function hasLibraryFilters(filters: LibraryFilters): boolean {
  return filters.added_via !== undefined || filters.has_my_pdf === true || filters.out_of_scope === true;
}

/**
 * 查詢鍵裡的篩選那一段：沒有篩選是空字串（查詢鍵不加這一段，和 6.11 之前的鍵一樣；INVENTORY F22）。
 * 順序固定（同一組篩選一定是同一個字串）。
 */
export function libraryFiltersKey(filters: LibraryFilters): string {
  const parts: string[] = [];
  if (filters.added_via !== undefined) parts.push(`added_via=${filters.added_via}`);
  if (filters.has_my_pdf === true) parts.push("has_my_pdf=true");
  if (filters.out_of_scope === true) parts.push("out_of_scope=true");
  return parts.join("&");
}
