// 趨勢計算模組（trend.ts）對外的型別（ADR-0011「趨勢的年度規則」第 1～8 點；Story 9.1）。
// 型別和實作分開放：答案檔（tests/golden/stats/trend-*.json）照 ADR 與這個檔手算，不看實作。
//
// 共同的約定：
// - 占比、平均、成長量、基準都是 0 到 1 的比例（不是百分比），不四捨五入；顯示幾位由 format.ts 決定。
//   成長量 0.15 就是「+15 個百分點」。
// - 算不出來的值是 null，旁邊的 reason 帶原因代碼（規則 8）；不回 0。
// - 模組裡沒有給人看的字：原因代碼與當年度狀態都是字串代碼，畫面的字由 i18n `stats.reason.<代碼>` 決定（9.3～9.6）。
// - 運算順序固定（答案檔要逐位元相等，第二份實作也要照這個順序）：
//   - 占比（全部一起算）＝ 篇數 ÷ 總篇數，一次除法。
//   - 期刊等權＝照 `journals` 的順序（重複的只算第一次），把那一年有論文的期刊各自的「篇數 ÷ 總篇數」從 0 開始
//     由左到右相加，再除以這些期刊的本數。
//   - 一組年度的平均、對照值的基準＝把留下來的年度的占比照年份遞增從 0 開始相加，再除以留下來的年數。
//   - 成長量＝後一組的平均 − 前一組的平均。對照值＝基準 × 那一年的總篇數。

import type { CubeRow, TrendParams } from "../generated/model";

export type { CubeRow, TrendParams };

/**
 * 算不出來的原因（ADR-0011 規則 8 的表；一個代碼只有一個意思）。
 * `topic_empty_year`：那一年選的期刊有論文、但這個主題 0 篇，算不出「兩個主題都有的占這個主題幾成」（只有這個意思）。
 */
export type TrendReason = "empty_year" | "group_all_empty" | "baseline_all_empty" | "no_papers" | "topic_empty_year";

/** 當年度有沒有納入「成長最快」（規則 3；先看分界日）。 */
export type CurrentYearStatus = "included" | "before_cutoff" | "current_year_empty";

/** `pooled`：選的期刊的論文全部一起算；`journal_equal`：期刊等權（規則 1）。 */
export type TrendMode = "pooled" | "journal_equal";

/**
 * 要看的是哪一個：一個主題、一個方法，或兩個主題的組合（主題交叉）。
 * 組合的兩個代號順序不影響結果（計數方塊的 `topic_pair` 列把字母順序在前的放 `key_a`）。
 */
export type TrendSubject =
  | { dim: "topic"; key: string }
  | { dim: "method"; key: string }
  | { dim: "topic_pair"; keys: [string, string] };

/** 年份的骨架：資料截止日、當年度、年份軸、當年度的狀態、「成長最快」的最後一年。 */
export interface TrendYears {
  /** 資料截止日：快照的截至時間在 `params.timezone` 的日期（YYYY-MM-DD），不看機器的時區。 */
  asOfDate: string;
  /** 當年度：資料截止日所在的那一年。 */
  currentYear: number;
  /** 年份軸：`params.tracking_start_year` 到當年度，遞增。出版年比當年度晚的不在軸上。 */
  years: number[];
  /**
   * 規則 3：資料截止日早於當年的 `params.current_year_cutoff`（月-日，含當天算到了）→ `before_cutoff`（不管當年度有沒有論文）；
   * 到了、但選的期刊當年度總篇數是 0 → `current_year_empty`；到了而且大於 0 → `included`。
   */
  currentYearStatus: CurrentYearStatus;
  /** 「成長最快」的最後一年：`included` 時是當年度，其他兩種是當年度減 1（最近一個完整年度）。 */
  lastYear: number;
}

/** 一條趨勢線的一年（規則 1、2、5）。 */
export interface TrendPoint {
  year: number;
  /** 選的期刊那一年的總篇數（`total` 列加總，含未分類與還沒分類的）。 */
  total: number;
  /** 這個主題（方法、組合）那一年在選的期刊的篇數加總（兩種模式都是加總）。 */
  count: number;
  /**
   * 占比：`pooled` 是 count ÷ total；`journal_equal` 是那一年有論文的期刊各自的占比的平均（運算順序見檔頭）。
   * 空年（total 是 0）是 null。total 大於 0、這個主題 0 篇是 0（規則 2）。
   */
  share: number | null;
  /** share 是 null 時是 `empty_year`，否則 null。 */
  reason: "empty_year" | null;
  /** `journal_equal`：那一年算進平均的期刊數（空年是 0）。`pooled`：null（全部一起算的模式不回這個數，情境 23）。 */
  journalsAveraged: number | null;
  /** 原始篇數的對照值＝基準 × total（含當年度）。基準算不出來時 null（規則 5）；空年也是 null（不顯示成 0）。 */
  baseline: number | null;
}

/** 一條趨勢線（一個主題、方法或組合；展開各期刊時每本期刊各叫一次，`journals` 只放那一本）。 */
export interface TrendSeries {
  /** 年份軸上每一年都是空年時是 `no_papers`（規則 6，畫面先看這個），否則 null。 */
  reason: "no_papers" | null;
  /** 年份軸上的每一年各一點，遞增。 */
  points: TrendPoint[];
  /**
   * 對照值的基準（規則 5）：用全部一起算的占比（不管 mode），取最早 `params.baseline_years` 個完整年度
   * （從追蹤起始年數起，只算比當年度早的年）拿掉空年後的平均；不改用後面的年份。
   */
  baselineShare: number | null;
  /** 基準用得到的年度一年都不剩（最早幾個完整年度全是空年，或還沒有完整年度）時是 `baseline_all_empty`，否則 null。 */
  baselineReason: "baseline_all_empty" | null;
  /** 基準實際用到的年度（拿掉空年之後），遞增。 */
  baselineYears: number[];
}

/** 「成長最快」的一組年度（規則 4）。 */
export interface GrowthGroup {
  /** 這一組固定的年度（`params.growth_window_years` 年），遞增；不因為空年移動或補年。 */
  years: number[];
  /** 拿掉空年後留下來算平均的年度，遞增。年份軸以外的年（早於追蹤起始年）當成空年。 */
  usedYears: number[];
  /** 留下來的年度的占比平均（運算順序見檔頭）；一年都不剩時 null。 */
  average: number | null;
  /** average 是 null 時是 `group_all_empty`，否則 null。 */
  reason: "group_all_empty" | null;
}

/** 「成長最快」清單的一列。 */
export interface GrowthEntry {
  subject: TrendSubject;
  /** 後一組的平均 − 前一組的平均（比例的差；×100 是百分點）。任何一組 average 是 null 時 null。 */
  growth: number | null;
  /** growth 是 null 時是 `group_all_empty`，否則 null。 */
  reason: "group_all_empty" | null;
  /** 後一組：最後一年與它的前 `growth_window_years − 1` 年。 */
  later: GrowthGroup;
  /** 前一組：再往前的 `growth_window_years` 年。 */
  earlier: GrowthGroup;
}

/** 「另有 N 篇」（ADR-0011「圖下的『另有 N 篇』」）：選的期刊裡出版年比當年度晚、算數的論文。 */
export interface LaterPapers {
  /** 篇數合計（只看 `total` 列，不分主題）。 */
  count: number;
  /** 有這種論文的最早的出版年。 */
  earliestYear: number;
  /** 有這種論文的最晚的出版年（和 earliestYear 相同時畫面用「出版年是 YYYY」那一句，不同時用「YYYY 以後」）。 */
  latestYear: number;
}

/** 用「另有 N 篇」的條件查論文清單時帶的條件（期刊與年份都是「或」）；篇數相等的那一半在 Story 9.2。 */
export interface LaterPapersFilter {
  /** 目前選的期刊（照傳進來的順序、去掉重複）。 */
  journal: string[];
  /** earliestYear 到 latestYear 的每一年，遞增。 */
  year: number[];
}

/** 兩個主題都有的論文占一個主題幾成（`pairShareOfTopics`）的一邊。 */
export interface PairShareSide {
  /** 主題代號（照 `keys` 傳進來的順序，不是字母順序）。 */
  key: string;
  /** 這個主題這一年在選的期刊的篇數（`topic` 列、`key_a` 是這個代號）。 */
  count: number;
  /** pairCount ÷ count，一次除法，不四捨五入。算不出來時 null。 */
  share: number | null;
  /** 那一年選的期刊沒有論文是 `empty_year`；有論文但這個主題 0 篇是 `topic_empty_year`；算得出來是 null。 */
  reason: Extract<TrendReason, "empty_year" | "topic_empty_year"> | null;
}

/** `pairShareOfTopics` 的一年。 */
export interface PairShareYear {
  /** 年份軸上的一年（遞增）。 */
  year: number;
  /** 選的期刊那一年的總篇數（`total` 列加總）。 */
  total: number;
  /** 兩個主題都有的篇數（`topic_pair` 列；`key_a` 是字母順序在前的代號）。 */
  pairCount: number;
  /** 照 `keys` 傳進來的順序，一個主題一份。 */
  sides: [PairShareSide, PairShareSide];
}

/** `pairRanking` 的一列。 */
export interface PairRankingEntry {
  /** 兩個主題代號，照傳進來的樣子（不重排）。 */
  keys: [string, string];
  /** `PairRanking.years` 這幾年、選的期刊的 `topic_pair` 篇數加總。 */
  count: number;
}

/** 兩個主題的組合照最近幾年的篇數排（`pairRanking`）。 */
export interface PairRanking {
  /** 加總的年份：`TrendYears.lastYear` 與它的前 `growth_window_years − 1` 年，遞增（和「成長最快」後一組的年份相同）。 */
  years: number[];
  /** 篇數由多到少；一樣多照 `pairs` 傳進來的順序。 */
  entries: PairRankingEntry[];
}

/** 年份軸上的合計（`axisTotals`）。 */
export interface AxisTotals {
  /** 年份軸第一年（`params.tracking_start_year`）。 */
  fromYear: number;
  /** 年份軸最後一年（當年度；不是 `TrendYears.lastYear`）。 */
  toYear: number;
  /** 選的期刊在年份軸上的總篇數（`total` 列加總）。 */
  total: number;
  /** 不屬於任何主題的篇數（`topic` 列、`key_a` 是 `unclassified`）。 */
  unclassified: number;
  /** 還沒分類的篇數（`pending_classification` 列）。 */
  pendingClassification: number;
}
