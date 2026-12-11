// 趨勢頁（Story 9.3～9.5）要畫的數字：全部由 web/src/stats/ 的函式算（AD-19），這裡只把它們叫齊、整理成畫面要的形狀。
// 這裡沒有除法、不四捨五入；顯示的寫法由畫面用 stats/format.ts 的函式決定。
// 計數壞掉時 stats 的函式丟 RangeError：整頁當成「沒有載入成功」（回 null），不讓整頁崩掉（同 CoveragePage）。
import type { CubeRow, TrendParams } from "../generated/model";
import { axisTotals, growthRanking, laterPapers, pairRanking, pairShareOfTopics, trendSeries, trendYears } from "../stats/trend";
import { coverageByYear, coverageTable, type CoverageRow, type CoverageYear } from "../stats/coverage";
import type {
  AxisTotals,
  GrowthEntry,
  LaterPapers,
  PairRanking,
  PairShareYear,
  TrendMode,
  TrendSeries,
  TrendSubject,
  TrendYears,
} from "../stats/trend-types";

export interface TrendInput {
  rows: readonly CubeRow[];
  params: TrendParams;
  /** 快照的截止時間（ISO 8601）。 */
  asOf: string;
  /** 選的期刊（至少一本；一本都沒選時頁面不叫這裡）。 */
  journals: readonly string[];
  /** 六個重點主題的代號（設定檔的順序：成長一樣時照這個順序）。 */
  topics: readonly string[];
  /**
   * 「全部論文一起算」或「各期刊平均」：占比的線與成長排序都用它。選原始篇數時頁面一律傳 `pooled`
   * （排序照全部論文一起算的占比成長，設計稿；審查 P8）。
   */
  weight: TrendMode;
}

/** 一個主題的線。 */
export interface TopicTrend {
  key: string;
  /** 照 `weight` 算的占比（占比模式畫這條；成長與讀數的占比也是它）。 */
  weighted: TrendSeries;
  /** 全部論文一起算（原始篇數模式畫它的篇數與對照值；讀數的「占 18.3%」是它的占比）。 */
  pooled: TrendSeries;
  growth: GrowthEntry;
}

export interface TrendModel {
  years: TrendYears;
  /** 照成長由多到少（growthRanking 的順序；算不出來的排最後）。 */
  topics: TopicTrend[];
  /** 選的期刊合起來每一年的有摘要比例（頁尾說明、放大後表格的「全部論文有摘要」）。 */
  coverage: CoverageYear[];
  axis: AxisTotals;
  later: LaterPapers | null;
}

/** 算整頁的數字；計數壞掉（stats 丟 RangeError）時回 null。 */
export function trendModel(input: TrendInput): TrendModel | null {
  const { rows, params, asOf, journals, topics, weight } = input;
  try {
    const years = trendYears(rows, params, journals, asOf);
    const subjects = topics.map((key) => ({ dim: "topic" as const, key }));
    const ranking = growthRanking(rows, params, journals, asOf, subjects, weight);
    const ranked = ranking.map((growth) => {
      const key = growth.subject.dim === "topic" ? growth.subject.key : "";
      const pooled = trendSeries(rows, params, journals, asOf, { dim: "topic", key }, "pooled");
      const weighted = weight === "pooled" ? pooled : trendSeries(rows, params, journals, asOf, { dim: "topic", key }, weight);
      return { key, weighted, pooled, growth };
    });
    return {
      years,
      topics: ranked,
      coverage: coverageByYear(rows, params, journals, asOf),
      axis: axisTotals(rows, params, journals, asOf),
      later: laterPapers(rows, journals, years.currentYear),
    };
  } catch (error) {
    if (error instanceof RangeError) return null;
    throw error;
  }
}

/** 主題交集選的那一個組合（Story 9.5）。 */
export interface PairTrend {
  /** 兩個主題代號（照設定的順序）。 */
  keys: [string, string];
  /** 照 `weight` 算的占比（占比模式畫這條）。 */
  weighted: TrendSeries;
  /** 全部論文一起算（原始篇數模式畫它的篇數；讀數的「占 0.7%」是它的占比）。 */
  pooled: TrendSeries;
  /** 讀數第三行：同時有兩個主題的篇數占兩個主題各自的幾成（pairShareOfTopics；`sides` 照 `keys` 的順序）。 */
  shares: PairShareYear[];
}

export interface PairModel {
  /** 15 個組合照最近三年的篇數由多到少（pairRanking；一樣多照傳進去的順序）。 */
  ranking: PairRanking;
  /** 選的組合（網址上沒寫或不認得時是第一名）。 */
  current: PairTrend;
}

/**
 * 主題交集：組合的清單（pairRanking）與選的那一個組合的線、讀數第三行。`pairs` 照六個主題的設定順序兩兩一組；
 * `picked` 是網址上的組合（null 或不在 `pairs` 裡時選第一名）。計數壞掉（stats 丟 RangeError）或沒有組合時回 null。
 */
export function pairModel(
  input: Omit<TrendInput, "topics">,
  pairs: readonly [string, string][],
  picked: readonly [string, string] | null,
): PairModel | null {
  const { rows, params, asOf, journals, weight } = input;
  try {
    const ranking = pairRanking(rows, params, journals, asOf, pairs);
    const chosen = ranking.entries.find((entry) => picked !== null && entry.keys[0] === picked[0] && entry.keys[1] === picked[1]) ?? ranking.entries[0];
    if (chosen === undefined) return null;
    const keys: [string, string] = [chosen.keys[0], chosen.keys[1]];
    const subject: TrendSubject = { dim: "topic_pair", keys };
    const pooled = trendSeries(rows, params, journals, asOf, subject, "pooled");
    const weighted = weight === "pooled" ? pooled : trendSeries(rows, params, journals, asOf, subject, weight);
    return { ranking, current: { keys, weighted, pooled, shares: pairShareOfTopics(rows, params, journals, asOf, keys) } };
  } catch (error) {
    if (error instanceof RangeError) return null;
    throw error;
  }
}

/** 展開各期刊的一列：這本期刊自己的線（全部一起算；只放這一本）與每一年有摘要的比例偏低的格子。 */
export interface JournalTrend {
  journal: string;
  series: TrendSeries;
  coverage: CoverageRow;
}

/**
 * 展開各期刊：每本選的期刊各叫一次 trendSeries（stats/trend-types.ts 的寫法）；壞掉時回 null。
 * `subject` 是一個主題的代號，或主題交集的兩個主題代號。
 */
export function journalTrends(
  input: Pick<TrendInput, "rows" | "params" | "asOf" | "journals">,
  subject: string | readonly [string, string],
): JournalTrend[] | null {
  const { rows, params, asOf, journals } = input;
  const which: TrendSubject = typeof subject === "string" ? { dim: "topic", key: subject } : { dim: "topic_pair", keys: [subject[0], subject[1]] };
  try {
    const table = coverageTable(rows, params, journals, asOf);
    // 用期刊代號配覆蓋率的列（不靠陣列位置；審查 P16）。配不到是計數方塊和期刊清單對不上，當成壞掉。
    const byJournal = new Map(table.rows.map((row) => [row.journal, row]));
    return [...new Set(journals)].map((journal) => {
      const coverage = byJournal.get(journal);
      if (coverage === undefined) throw new RangeError("coverage row missing for a picked journal");
      return { journal, series: trendSeries(rows, params, [journal], asOf, which, "pooled"), coverage };
    });
  } catch (error) {
    if (error instanceof RangeError) return null;
    throw error;
  }
}
