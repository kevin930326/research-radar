// 趨勢頁（Story 9.3～9.5）畫面共用的資料與小函式：哪些值要畫、刻度的字、篇數連結的條件。
// 顯示的數字只經過 stats/format.ts（formatPercent1、formatPoints、formatPercent）與整數的千分位（formatCount，不四捨五入）。
import { formatCount } from "../../pages/paper-format";
import type { TrendModel } from "../../pages/trend-model";
import { formatPercent, formatPercent1 } from "../../stats/format";
import type { TrendSeries } from "../../stats/trend-types";
import { SHARE_TICKS, countTicks, pickTick, type TickCandidate } from "./chart-geometry";
import type { CountLink, CountTarget } from "./trend-ui";

/** 算不出來的格子（State Patterns「某一年沒有論文」：寫「–」，不寫 0）。 */
export const MISSING = "–";

export interface TrendView {
  model: TrendModel;
  /** 主題代號 → 名稱（顯示名稱）。 */
  topicName: (key: string) => string;
  /** 選的期刊（設定檔的順序）。 */
  journals: readonly string[];
  /** 全部期刊（顯示名稱的順序）與全名。 */
  allJournals: readonly { key: string; name: string }[];
  /** 原始篇數。 */
  count: boolean;
  /** 占比＋各期刊平均（原始篇數時沒有算法的差別，是 false）。 */
  equal: boolean;
  /** 資料截止日的「月/日」（「到 11/12」的 11/12）。 */
  partial: string;
  phone: boolean;
  link: CountLink;
  /** 對照用的最早幾個完整年度的頭尾（「2016–2018」：追蹤起始年起 `params.baseline_years` 年）。 */
  baselineSpan: [number, number];
  /** 有摘要的比例低於這個值算偏低（`params.low_coverage_threshold`）。 */
  lowCoverage: number;
}

/**
 * 主題交集主圖的縱軸下限（EXPERIENCE 畫面 5「主題交集」第 4 點）：篇數的上限至少 10、占比的上限至少 2%。
 * 不是要顯示的數字：當成一個值和資料一起挑刻度（pickTick），刻度照樣從候選值清單挑。
 */
export const PAIR_COUNT_FLOOR = 10;
export const PAIR_SHARE_FLOOR = 0.02;

/**
 * 主題名稱放進中文句子時前後的空白（設計稿 sp()）：開頭是英數字時前面空一格、結尾是英數字時後面空一格
 * （「占 AI／資料分析論文的」「那一年沒有 ERP 的論文」；「占電子商務論文的」不空）。
 */
export function spaced(name: string): string {
  return `${/^[A-Za-z0-9]/.test(name) ? " " : ""}${name}${/[A-Za-z0-9]$/.test(name) ? " " : ""}`;
}

/** 選的是不是全部期刊（連到找論文時不帶期刊條件）。 */
export function allSelected(view: TrendView): boolean {
  return view.journals.length === view.allJournals.length;
}

/** 篇數連結的條件（一年；`topics` 空的是全部論文）。 */
export function countTarget(view: TrendView, year: number, topics: readonly string[], journals?: readonly string[]): CountTarget {
  return { journals: journals ?? (allSelected(view) ? null : view.journals), from: year, to: year, topics };
}

/** 一條線要畫的值：占比（0～1）或篇數；空年是 null（不畫、線斷開）。 */
export function chartValues(series: TrendSeries, count: boolean): (number | null)[] {
  return series.points.map((point) => (point.share === null ? null : count ? point.count : point.share));
}

/** 原始篇數的對照值；最早三年都沒有論文（baseline_all_empty）時是 null（不畫對照）。 */
export function referenceValues(series: TrendSeries): (number | null)[] | null {
  return series.baselineReason === null ? series.points.map((point) => point.baseline) : null;
}

/** 縱軸：從一組值的最大值挑刻度，配上兩個標籤（占比用 formatPercent／formatPercent1，篇數用千分位）。 */
export function axisTick(values: readonly (number | null)[], count: boolean): { tick: TickCandidate; half: string; top: string } {
  let max = 0;
  for (const value of values) if (value !== null && value > max) max = value;
  const tick = pickTick(max, count ? countTicks(max) : SHARE_TICKS);
  const label = (value: number, kind: "whole" | "tenth") =>
    count ? formatCount(value) : ((kind === "whole" ? formatPercent(value) : formatPercent1(value)) ?? MISSING);
  return { tick, half: label(tick.half, tick.halfFormat), top: label(tick.top, tick.topFormat) };
}

/** 占比的字（「18.3%」）；算不出來是「–」。 */
export function shareText(share: number | null): string {
  return formatPercent1(share) ?? MISSING;
}

/** 「18.3%」拆成數字與「%」（總覽表的格子：數字後面接小一號、淡色的「%」）。 */
export function splitPercent(text: string): [string, string] {
  return text.endsWith("%") ? [text.slice(0, -1), "%"] : [text, ""];
}

/** 年份軸上最後一年（當年度）與最近一個完整年度的位置（從 0 數；只有一年時兩個都是 0）。 */
export function lastIndexes(view: TrendView): { current: number; lastFull: number } {
  const current = view.model.years.years.length - 1;
  return { current, lastFull: Math.max(0, current - 1) };
}

/** 小圖與手機骨架的橫軸：頭、中間、尾（設計稿 [0, 5, 10]）。 */
export function sparseIndexes(count: number): number[] {
  const last = count - 1;
  return [...new Set([0, last >> 1, last])];
}

/** 每一年都寫（主圖）。 */
export function everyIndex(count: number): number[] {
  return Array.from({ length: count }, (_, index) => index);
}
