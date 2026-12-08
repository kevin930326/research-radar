// 趨勢的計算（AD-19：比例只在 web/src/stats/ 算；ADR-0011「趨勢的年度規則」第 1～8 點；Story 9.1）。
// 吃計數方塊的列、規則的設定值（params）、選的期刊與快照的截止時間；成員版與示範站用同一份。
// 回傳不四捨五入（顯示位數由 format.ts 決定）；算不出來的是 null 加原因代碼，不回 0；沒有給人看的字。
// 設定值只從 params 讀，時區只看 params.timezone。運算順序寫在 trend-types.ts 檔頭（答案檔要逐位元相等）。
// 驗收情境在 tests/golden/stats/trend-*.json（trend.test.ts 讀）。

import type {
  CubeRow,
  GrowthEntry,
  GrowthGroup,
  LaterPapers,
  LaterPapersFilter,
  TrendMode,
  TrendParams,
  TrendPoint,
  TrendSeries,
  TrendSubject,
  TrendYears,
} from "./trend-types";

const SEP = "\u0000";

/** 計數方塊整理成查表：每個（期刊, 年份）的總篇數，與每個（種類, 代號, 期刊, 年份）的篇數。 */
interface CubeIndex {
  totals: Map<string, number>;
  counts: Map<string, number>;
}

function cellKey(journal: string, year: number): string {
  return `${journal}${SEP}${year}`;
}

function countKey(dim: string, keyA: string | null, keyB: string | null, journal: string, year: number): string {
  return [dim, keyA ?? "", keyB ?? "", journal, String(year)].join(SEP);
}

/**
 * 同一格的列加總（計數方塊不會重複，保險起見）。計數壞掉（篇數不是非負整數、或某個主題、組合、方法的篇數比那一格的
 * 總篇數多）時丟 RangeError，不回大於 1 的占比（畫面當成「沒有載入成功」）。不在選的期刊裡的格子也檢查。
 */
function indexRows(rows: readonly CubeRow[]): CubeIndex {
  const totals = new Map<string, number>();
  const counts = new Map<string, number>();
  const parts = new Map<string, { journal: string; year: number }>();
  for (const row of rows) {
    if (!Number.isInteger(row.n) || row.n < 0) throw new RangeError(`bad count for ${row.journal} ${row.year}: ${row.n}`);
    if (row.dim === "total") {
      const key = cellKey(row.journal, row.year);
      totals.set(key, (totals.get(key) ?? 0) + row.n);
    } else if (row.dim === "topic" || row.dim === "topic_pair" || row.dim === "method") {
      const key = countKey(row.dim, row.key_a ?? null, row.key_b ?? null, row.journal, row.year);
      counts.set(key, (counts.get(key) ?? 0) + row.n);
      parts.set(key, { journal: row.journal, year: row.year });
    }
  }
  for (const [key, n] of counts) {
    const cell = parts.get(key)!;
    const total = totals.get(cellKey(cell.journal, cell.year)) ?? 0;
    if (n > total) throw new RangeError(`bad counts for ${cell.journal} ${cell.year}: ${n}/${total}`);
  }
  return { totals, counts };
}

/** 選的期刊去掉重複，留第一次出現的順序（期刊等權照這個順序相加）。 */
function selection(journals: readonly string[]): string[] {
  return [...new Set(journals)];
}

/** 組合的兩個代號照字母順序排（計數方塊把順序在前的放 key_a）。 */
function subjectKeys(subject: TrendSubject): [string, string, string | null] {
  if (subject.dim === "topic_pair") {
    const [first, second] = [...subject.keys].sort();
    return ["topic_pair", first!, second!];
  }
  return [subject.dim, subject.key, null];
}

/** 截止時間（ISO 8601）在 `timezone` 的日期，YYYY-MM-DD。不看機器的時區。 */
export function dateIn(asOf: string, timezone: string): string {
  const instant = new Date(asOf);
  if (Number.isNaN(instant.getTime())) throw new RangeError(`bad as_of: ${asOf}`);
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(instant);
  const part = (type: "year" | "month" | "day") => parts.find((item) => item.type === type)!.value;
  return `${part("year").padStart(4, "0")}-${part("month")}-${part("day")}`;
}

function range(from: number, to: number): number[] {
  const years: number[] = [];
  for (let year = from; year <= to; year += 1) years.push(year);
  return years;
}

function totalOf(index: CubeIndex, journals: readonly string[], year: number): number {
  let total = 0;
  for (const journal of journals) total += index.totals.get(cellKey(journal, year)) ?? 0;
  return total;
}

/** 年份的骨架（規則 3）：資料截止日、當年度、年份軸、當年度的狀態（先看分界日）、成長最快的最後一年。 */
export function trendYears(rows: readonly CubeRow[], params: TrendParams, journals: readonly string[], asOf: string): TrendYears {
  return yearsOf(indexRows(rows), params, selection(journals), asOf);
}

function yearsOf(index: CubeIndex, params: TrendParams, journals: readonly string[], asOf: string): TrendYears {
  const asOfDate = dateIn(asOf, params.timezone);
  const currentYear = Number(asOfDate.slice(0, 4));
  const cutoff = `${asOfDate.slice(0, 4)}-${params.current_year_cutoff}`;
  const currentYearStatus =
    asOfDate < cutoff ? "before_cutoff" : totalOf(index, journals, currentYear) === 0 ? "current_year_empty" : "included";
  return {
    asOfDate,
    currentYear,
    years: range(params.tracking_start_year, currentYear),
    currentYearStatus,
    lastYear: currentYearStatus === "included" ? currentYear : currentYear - 1,
  };
}

/** 一年的總篇數、篇數、占比與算進平均的期刊數（規則 1、2）。年份軸以外的年一律當成空年。 */
function yearShare(
  index: CubeIndex,
  journals: readonly string[],
  axis: TrendYears,
  subject: TrendSubject,
  mode: TrendMode,
  year: number,
): { total: number; count: number; share: number | null; journalsAveraged: number } {
  const [dim, keyA, keyB] = subjectKeys(subject);
  const onAxis = year >= (axis.years[0] ?? Infinity) && year <= axis.currentYear;
  let total = 0;
  let count = 0;
  let shareSum = 0;
  let journalsAveraged = 0;
  if (onAxis) {
    for (const journal of journals) {
      const journalTotal = index.totals.get(cellKey(journal, year)) ?? 0;
      const journalCount = index.counts.get(countKey(dim, keyA, keyB, journal, year)) ?? 0;
      total += journalTotal;
      count += journalCount;
      if (journalTotal > 0) {
        shareSum += journalCount / journalTotal;
        journalsAveraged += 1;
      }
    }
  }
  if (total === 0) return { total, count, share: null, journalsAveraged };
  return { total, count, share: mode === "pooled" ? count / total : shareSum / journalsAveraged, journalsAveraged };
}

/** 照年份遞增從 0 開始相加再除以年數；一年都沒有時是 null。 */
function average(values: readonly number[]): number | null {
  if (values.length === 0) return null;
  let sum = 0;
  for (const value of values) sum += value;
  return sum / values.length;
}

/**
 * 一條趨勢線（規則 1、2、5、6）：年份軸上每一年的總篇數、篇數、占比、算進平均的期刊數與原始篇數的對照值。
 * 展開各期刊時每本期刊各叫一次（`journals` 只放那一本）。
 */
export function trendSeries(
  rows: readonly CubeRow[],
  params: TrendParams,
  journals: readonly string[],
  asOf: string,
  subject: TrendSubject,
  mode: TrendMode,
): TrendSeries {
  const index = indexRows(rows);
  const selected = selection(journals);
  const axis = yearsOf(index, params, selected, asOf);
  // 規則 5：基準用全部一起算的占比，最早 baseline_years 個完整年度（比當年度早），拿掉空年，不改用後面的年份。
  const baselineYears: number[] = [];
  const baselineShares: number[] = [];
  for (const year of range(params.tracking_start_year, params.tracking_start_year + params.baseline_years - 1)) {
    if (year >= axis.currentYear) continue;
    const { share } = yearShare(index, selected, axis, subject, "pooled", year);
    if (share === null) continue;
    baselineYears.push(year);
    baselineShares.push(share);
  }
  const baselineShare = average(baselineShares);
  const points: TrendPoint[] = axis.years.map((year) => {
    const { total, count, share, journalsAveraged } = yearShare(index, selected, axis, subject, mode, year);
    return {
      year,
      total,
      count,
      share,
      reason: share === null ? "empty_year" : null,
      journalsAveraged: mode === "journal_equal" ? journalsAveraged : null,
      // 空年沒有對照值（保守的讀法：表格寫「–」不寫 0；列給 Kevin 決定，見 epic-9a SUMMARY）。
      baseline: baselineShare === null || share === null ? null : baselineShare * total,
    };
  });
  return {
    reason: points.every((point) => point.total === 0) ? "no_papers" : null,
    points,
    baselineShare,
    baselineReason: baselineShare === null ? "baseline_all_empty" : null,
    baselineYears,
  };
}

function growthGroup(
  index: CubeIndex,
  journals: readonly string[],
  axis: TrendYears,
  subject: TrendSubject,
  mode: TrendMode,
  years: number[],
): GrowthGroup {
  const usedYears: number[] = [];
  const shares: number[] = [];
  for (const year of years) {
    const { share } = yearShare(index, journals, axis, subject, mode, year);
    if (share === null) continue;
    usedYears.push(year);
    shares.push(share);
  }
  const groupAverage = average(shares);
  return { years, usedYears, average: groupAverage, reason: groupAverage === null ? "group_all_empty" : null };
}

/**
 * 「成長最快」清單（規則 4）：每個主題（方法、組合）的後一組平均 − 前一組平均，由大到小；一樣大時照 `subjects` 的順序
 * （呼叫的人照設定檔的主題順序給），算不出來的排最後。切換原始篇數不影響這個清單（呼叫的人照樣用占比的模式）。
 */
export function growthRanking(
  rows: readonly CubeRow[],
  params: TrendParams,
  journals: readonly string[],
  asOf: string,
  subjects: readonly TrendSubject[],
  mode: TrendMode,
): GrowthEntry[] {
  const index = indexRows(rows);
  const selected = selection(journals);
  const axis = yearsOf(index, params, selected, asOf);
  const window = params.growth_window_years;
  const laterYears = range(axis.lastYear - window + 1, axis.lastYear);
  const earlierYears = range(axis.lastYear - 2 * window + 1, axis.lastYear - window);
  const entries = subjects.map((subject): GrowthEntry => {
    const later = growthGroup(index, selected, axis, subject, mode, laterYears);
    const earlier = growthGroup(index, selected, axis, subject, mode, earlierYears);
    const growth = later.average === null || earlier.average === null ? null : later.average - earlier.average;
    return { subject, growth, reason: growth === null ? "group_all_empty" : null, later, earlier };
  });
  // Array.prototype.sort 是穩定的：一樣大的保持 subjects 的順序。
  return entries.sort((a, b) => {
    if (a.growth === null || b.growth === null) return (a.growth === null ? 1 : 0) - (b.growth === null ? 1 : 0);
    return b.growth - a.growth;
  });
}

/**
 * 「另有 N 篇」只由這個函式算（ADR-0011「圖下的『另有 N 篇』」第 2～5 點）：選的期刊裡出版年比當年度晚的 `total` 列加總，
 * 不分主題；回篇數、最早與最晚的出版年。沒有這種論文時回 null（畫面不顯示那一行）。
 */
export function laterPapers(rows: readonly CubeRow[], journals: readonly string[], currentYear: number): LaterPapers | null {
  // 和其他函式同一套檢查：計數壞掉就丟 RangeError。
  indexRows(rows);
  const selected = new Set(journals);
  let count = 0;
  let earliestYear = Infinity;
  let latestYear = -Infinity;
  for (const row of rows) {
    if (row.dim !== "total" || row.year <= currentYear || row.n === 0 || !selected.has(row.journal)) continue;
    count += row.n;
    earliestYear = Math.min(earliestYear, row.year);
    latestYear = Math.max(latestYear, row.year);
  }
  return count === 0 ? null : { count, earliestYear, latestYear };
}

/** 用「另有 N 篇」的條件查論文清單時帶的條件：選的期刊、最早到最晚的每一年（論文清單的期刊與年份都是「或」）。 */
export function laterPapersFilter(rows: readonly CubeRow[], journals: readonly string[], currentYear: number): LaterPapersFilter | null {
  const later = laterPapers(rows, journals, currentYear);
  if (later === null) return null;
  return { journal: selection(journals), year: range(later.earliestYear, later.latestYear) };
}
