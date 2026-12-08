// 趨勢的隨機測試（fast-check）：隨機產生計數方塊，檢查永遠要成立的性質（Story 9.1 驗收條件）。
// 失敗時 fast-check 會印出 seed 與 path；要重現就把它們填進 fc.assert 的第二個參數（{ seed, path }）。
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { growthRanking, laterPapers, trendSeries } from "./trend";
import type { CubeRow, TrendMode, TrendParams, TrendSubject } from "./trend-types";

const PARAMS: TrendParams = {
  timezone: "Asia/Taipei",
  tracking_start_year: 2018,
  current_year_cutoff: "07-01",
  growth_window_years: 3,
  baseline_years: 3,
  low_coverage_threshold: 0.5,
};
const JOURNALS = ["misq", "isr", "jmis", "jais"];
const YEARS = [2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026, 2027];
const TOPICS = ["ai", "erp"];
const AS_OF = fc.constantFrom("2026-03-01T00:00:00Z", "2026-06-30T16:00:00Z", "2026-11-01T00:00:00Z");
const MODE = fc.constantFrom<TrendMode>("pooled", "journal_equal");
const SUBJECT = fc.constantFrom<TrendSubject>({ dim: "topic", key: "ai" }, { dim: "topic", key: "erp" }, { dim: "topic_pair", keys: ["erp", "ai"] });

/** 每個（期刊, 年份）一格：總篇數 0～30（常常是 0，才會有空年），主題與組合的篇數不超過總篇數。 */
const CELL = fc
  .oneof({ weight: 1, arbitrary: fc.constant(0) }, { weight: 3, arbitrary: fc.integer({ min: 1, max: 30 }) })
  .chain((total) => fc.tuple(fc.constant(total), fc.integer({ min: 0, max: total }), fc.integer({ min: 0, max: total }), fc.integer({ min: 0, max: total })));

const CUBE = fc.array(CELL, { minLength: JOURNALS.length * YEARS.length, maxLength: JOURNALS.length * YEARS.length }).map((cells) => {
  const rows: CubeRow[] = [];
  cells.forEach(([total, ai, erp, pair], at) => {
    const journal = JOURNALS[Math.floor(at / YEARS.length)]!;
    const year = YEARS[at % YEARS.length]!;
    rows.push({ journal, year, dim: "total", key_a: null, key_b: null, n: total });
    rows.push({ journal, year, dim: "topic", key_a: TOPICS[0]!, key_b: null, n: ai });
    rows.push({ journal, year, dim: "topic", key_a: TOPICS[1]!, key_b: null, n: erp });
    rows.push({ journal, year, dim: "topic_pair", key_a: "ai", key_b: "erp", n: pair });
  });
  return rows;
});
const SELECTION = fc.subarray(JOURNALS, { minLength: 1 });

describe("trend properties", () => {
  it("every share is between 0 and 1, or null with empty_year", () => {
    fc.assert(
      fc.property(CUBE, SELECTION, AS_OF, SUBJECT, MODE, (rows, journals, asOf, subject, mode) => {
        for (const point of trendSeries(rows, PARAMS, journals, asOf, subject, mode).points) {
          if (point.share === null) {
            expect(point.reason).toBe("empty_year");
            expect(point.total).toBe(0);
          } else {
            expect(point.share).toBeGreaterThanOrEqual(0);
            expect(point.share).toBeLessThanOrEqual(1);
          }
        }
      }),
    );
  });

  it("journal-equal with one journal equals all papers together", () => {
    fc.assert(
      fc.property(CUBE, fc.constantFrom(...JOURNALS), AS_OF, SUBJECT, (rows, journal, asOf, subject) => {
        const equal = trendSeries(rows, PARAMS, [journal], asOf, subject, "journal_equal");
        const pooled = trendSeries(rows, PARAMS, [journal], asOf, subject, "pooled");
        expect(equal.points.map((point) => point.share)).toEqual(pooled.points.map((point) => point.share));
        expect(growthRanking(rows, PARAMS, [journal], asOf, [subject], "journal_equal").map((entry) => entry.growth)).toEqual(
          growthRanking(rows, PARAMS, [journal], asOf, [subject], "pooled").map((entry) => entry.growth),
        );
      }),
    );
  });

  it("the number of journals averaged never exceeds the journals selected, and is null when pooled", () => {
    fc.assert(
      fc.property(CUBE, SELECTION, AS_OF, SUBJECT, (rows, journals, asOf, subject) => {
        for (const point of trendSeries(rows, PARAMS, journals, asOf, subject, "journal_equal").points) {
          expect(point.journalsAveraged).not.toBeNull();
          expect(point.journalsAveraged!).toBeLessThanOrEqual(journals.length);
          expect(point.journalsAveraged === 0).toBe(point.share === null);
        }
        for (const point of trendSeries(rows, PARAMS, journals, asOf, subject, "pooled").points) expect(point.journalsAveraged).toBeNull();
      }),
    );
  });

  it("a year whose total is set to 0 has no share (null, not 0)", () => {
    fc.assert(
      fc.property(CUBE, SELECTION, AS_OF, SUBJECT, MODE, fc.constantFrom(...YEARS.slice(0, 9)), (rows, journals, asOf, subject, mode, year) => {
        // 那一年選的期刊的總篇數改成 0（主題的篇數跟著是 0，計數才不會壞掉）。
        const emptied = rows.map((row) => (row.year === year && journals.includes(row.journal) ? { ...row, n: 0 } : row));
        const point = trendSeries(emptied, PARAMS, journals, asOf, subject, mode).points.find((item) => item.year === year);
        expect(point?.share).toBeNull();
        expect(point?.reason).toBe("empty_year");
      }),
    );
  });

  it("the later-papers count does not depend on topic rows", () => {
    fc.assert(
      fc.property(CUBE, SELECTION, (rows, journals) => {
        const totalsOnly = rows.filter((row) => row.dim === "total");
        expect(laterPapers(rows, journals, 2026)).toEqual(laterPapers(totalsOnly, journals, 2026));
      }),
    );
  });
});
