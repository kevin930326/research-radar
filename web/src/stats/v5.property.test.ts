// 第五版畫面用的五樣統計函式的隨機測試（fast-check）：隨機產生計數方塊與數字，檢查永遠要成立的性質。
// 失敗時 fast-check 會印出 seed 與 path；要重現就把它們填進 fc.assert 的第二個參數（{ seed, path }）。
import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { coverageByYear, coverageTable } from "./coverage";
import { formatPercent1, formatPoints } from "./format";
import { pairRanking, pairShareOfTopics } from "./trend";
import type { CubeRow, TrendParams } from "./trend-types";

const PARAMS: TrendParams = {
  timezone: "Asia/Taipei",
  tracking_start_year: 2018,
  current_year_cutoff: "07-01",
  growth_window_years: 3,
  baseline_years: 3,
  low_coverage_threshold: 0.5,
};
const JOURNALS = ["misq", "isr", "jmis", "jais"];
const YEARS = [2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026, 2027];
const TOPICS = ["ai", "crm", "erp"] as const;
/** 計數方塊的組合列：key_a 是字母順序在前的。 */
const PAIRS: [string, string][] = [
  ["ai", "crm"],
  ["ai", "erp"],
  ["crm", "erp"],
];
const AS_OF = fc.constantFrom("2026-03-01T00:00:00Z", "2026-06-30T16:00:00Z", "2026-11-01T00:00:00Z", "2019-08-01T00:00:00Z");

/**
 * 每個（期刊, 年份）一格：總篇數 0～30（常常是 0，才會有空年）；有摘要、三個主題的篇數不超過總篇數；
 * 組合的篇數不超過它的兩個主題（主題常常是 0，才會有 topic_empty_year）。
 */
const COUNT = (max: number) => fc.oneof({ weight: 1, arbitrary: fc.constant(0) }, { weight: 3, arbitrary: fc.integer({ min: 0, max }) });
const CELL = fc
  .oneof({ weight: 1, arbitrary: fc.constant(0) }, { weight: 3, arbitrary: fc.integer({ min: 1, max: 30 }) })
  .chain((total) => fc.tuple(fc.constant(total), fc.integer({ min: 0, max: total }), COUNT(total), COUNT(total), COUNT(total)))
  .chain(([total, abstracts, ai, crm, erp]) =>
    fc.tuple(
      fc.constant({ total, abstracts, topics: [ai, crm, erp] }),
      fc.integer({ min: 0, max: Math.min(ai, crm) }),
      fc.integer({ min: 0, max: Math.min(ai, erp) }),
      fc.integer({ min: 0, max: Math.min(crm, erp) }),
    ),
  );

const CUBE = fc.array(CELL, { minLength: JOURNALS.length * YEARS.length, maxLength: JOURNALS.length * YEARS.length }).map((cells) => {
  const rows: CubeRow[] = [];
  cells.forEach(([{ total, abstracts, topics }, ...pairs], at) => {
    const journal = JOURNALS[Math.floor(at / YEARS.length)]!;
    const year = YEARS[at % YEARS.length]!;
    rows.push({ journal, year, dim: "total", key_a: null, key_b: null, n: total });
    rows.push({ journal, year, dim: "with_abstract", key_a: null, key_b: null, n: abstracts });
    TOPICS.forEach((key, i) => rows.push({ journal, year, dim: "topic", key_a: key, key_b: null, n: topics[i]! }));
    PAIRS.forEach(([keyA, keyB], i) => rows.push({ journal, year, dim: "topic_pair", key_a: keyA, key_b: keyB, n: pairs[i]! }));
  });
  return rows;
});
const SELECTION = fc.subarray(JOURNALS, { minLength: 1 });
/** 兩個不同的主題，順序隨機。 */
const KEYS = fc.constantFrom(...PAIRS).chain(([a, b]) => fc.constantFrom<[string, string]>([a, b], [b, a]));
/** 組合清單：不重複、順序隨機，每一組的兩個代號順序也隨機。 */
const PAIR_LIST = fc
  .shuffledSubarray(PAIRS)
  .chain((pairs) => fc.tuple(...pairs.map(([a, b]) => fc.constantFrom<[string, string]>([a, b], [b, a]))))
  .map((pairs) => [...pairs]);
/** 0～1 的比例：任意的浮點數，加上篇數相除出來的（四捨五入的邊界常在這種數）。 */
const RATIO = fc.oneof(
  fc.double({ min: 0, max: 1, noNaN: true }),
  fc.integer({ min: 1, max: 2000 }).chain((total) => fc.tuple(fc.integer({ min: 0, max: total }), fc.constant(total))).map(([n, total]) => n / total),
);
/** −1～1 的差：任意的浮點數，加上兩個篇數相除的比例相減出來的。 */
const DIFF = fc.oneof(
  fc.double({ min: -1, max: 1, noNaN: true }),
  fc.tuple(RATIO, RATIO).map(([a, b]) => a - b),
);

describe("v5 stats properties", () => {
  it("pair shares are between 0 and 1, or null exactly when there is a reason", () => {
    fc.assert(
      fc.property(CUBE, SELECTION, AS_OF, KEYS, (rows, journals, asOf, keys) => {
        for (const year of pairShareOfTopics(rows, PARAMS, journals, asOf, keys)) {
          expect(year.sides.map((side) => side.key)).toEqual(keys);
          for (const side of year.sides) {
            if (side.share === null) {
              expect(side.reason).not.toBeNull();
            } else {
              expect(side.reason).toBeNull();
              expect(side.share).toBeGreaterThanOrEqual(0);
              expect(side.share).toBeLessThanOrEqual(1);
            }
          }
        }
      }),
    );
  });

  it("the pair ranking is a permutation of the pairs, by count descending, ties in the order given", () => {
    fc.assert(
      fc.property(CUBE, SELECTION, AS_OF, PAIR_LIST, (rows, journals, asOf, pairs) => {
        const { entries } = pairRanking(rows, PARAMS, journals, asOf, pairs);
        const label = (keys: readonly string[]) => keys.join("+");
        expect(entries.map((entry) => label(entry.keys)).sort()).toEqual(pairs.map(label).sort());
        const position = entries.map((entry) => pairs.findIndex((keys) => label(keys) === label(entry.keys)));
        for (let at = 1; at < entries.length; at += 1) {
          expect(entries[at]!.count).toBeLessThanOrEqual(entries[at - 1]!.count);
          if (entries[at]!.count === entries[at - 1]!.count) expect(position[at]!).toBeGreaterThan(position[at - 1]!);
        }
      }),
    );
  });

  it("coverage by year adds up the coverage table's column for the same journals", () => {
    fc.assert(
      fc.property(CUBE, SELECTION, AS_OF, (rows, journals, asOf) => {
        const table = coverageTable(rows, PARAMS, journals, asOf);
        const years = coverageByYear(rows, PARAMS, journals, asOf);
        expect(years.map((year) => year.year)).toEqual(table.years);
        years.forEach((year, at) => {
          let total = 0;
          let withAbstract = 0;
          for (const row of table.rows) {
            total += row.cells[at]!.total;
            withAbstract += row.cells[at]!.withAbstract;
          }
          expect(year.total).toBe(total);
          expect(year.withAbstract).toBe(withAbstract);
        });
      }),
    );
  });

  it("formatPercent1 is within 0.05 percentage points of the ratio", () => {
    fc.assert(
      fc.property(RATIO, (ratio) => {
        const text = formatPercent1(ratio)!;
        expect(text).toMatch(/^\d{1,3}\.\d%$/);
        // 容許 1e-9 的浮點誤差：剛好在 .05 的邊界上，兩數相減本身就有誤差。
        expect(Math.abs(Number(text.slice(0, -1)) - ratio * 100)).toBeLessThanOrEqual(0.05 + 1e-9);
      }),
    );
  });

  it("formatPoints of x and of −x differ only in the sign", () => {
    fc.assert(
      fc.property(DIFF, (diff) => {
        const plus = formatPoints(diff)!;
        const minus = formatPoints(-diff)!;
        if (plus === "0.0" || minus === "0.0") {
          expect([plus, minus]).toEqual(["0.0", "0.0"]);
        } else {
          const flip = (text: string) => (text.startsWith("+") ? `−${text.slice(1)}` : `+${text.slice(1)}`);
          expect(plus).toMatch(/^[+−]\d{1,3}\.\d$/);
          expect(minus).toBe(flip(plus));
        }
      }),
    );
  });
});
