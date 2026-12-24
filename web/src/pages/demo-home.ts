import type { DemoGalaxy, DemoTitles } from "../datasource/types";
import { formatCount } from "./paper-format";

// 示範站首頁的判斷與格式化（只處理資料；畫面在 DemoHomePage.tsx）。

/**
 * 這份標題能不能配到這個星系上：要是同一次匯出的、列數一樣。任何一個不同就回 null（畫面當成標題沒有載入）；
 * 資料來源層讀檔時已經各自和 manifest 比過，這裡再比一次兩份彼此，配錯標題比沒有標題嚴重得多。
 */
export function matchingTitles(galaxy: DemoGalaxy, titles: DemoTitles): DemoTitles | null {
  const rows = galaxy.year.length;
  return titles.exportId === galaxy.exportId && titles.id.length === rows && titles.title.length === rows ? titles : null;
}

/** 平均每年被引用幾次：10 次以上四捨五入到整數，以下到小數一位（3.0 寫 3）。 */
export function formatPerYear(rate: number): string {
  return rate >= 10 ? formatCount(Math.round(rate)) : String(Math.round(rate * 10) / 10);
}
