// 第五版畫面用的五樣統計函式的驗收情境（tests/golden/stats/v5-*.json，預期值由沒看過實作的人手算寫死；格式見該資料夾的 README.md）。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { coverageByYear } from "./coverage";
import { formatPercent1, formatPoints } from "./format";
import { axisTotals, pairRanking, pairShareOfTopics } from "./trend";
import type { CubeRow, TrendParams } from "./trend-types";

const GOLDEN = fileURLToPath(new URL("../../../tests/golden/stats/", import.meta.url));
const FILES = ["v5-axis-totals.json", "v5-coverage-by-year.json", "v5-format.json", "v5-pair-ranking.json", "v5-pair-share.json"];
const ERRORS: Record<string, new (...args: never[]) => Error> = { RangeError };

interface V5Case {
  name: string;
  call: string;
  as_of?: string;
  journals?: string[];
  rows?: CubeRow[];
  params?: TrendParams;
  keys?: [string, string];
  pairs?: [string, string][];
  input?: number | null;
  expected?: unknown;
  error?: string;
}

interface V5File {
  description: string;
  params?: TrendParams;
  journals?: string[];
  rows?: CubeRow[];
  cases: V5Case[];
}

function need<T>(value: T | undefined, what: string): T {
  if (value === undefined) throw new Error(`golden case is missing ${what}`);
  return value;
}

/** 照案例的 `call` 叫對應的函式；案例的 `journals`、`rows`、`params` 蓋掉檔案那一層的。 */
function run(file: V5File, item: V5Case): unknown {
  const rows = item.rows ?? file.rows;
  const journals = item.journals ?? file.journals;
  const params = item.params ?? file.params;
  switch (item.call) {
    case "pair_share":
      return pairShareOfTopics(need(rows, "rows"), need(params, "params"), need(journals, "journals"), need(item.as_of, "as_of"), need(item.keys, "keys"));
    case "pair_ranking":
      return pairRanking(need(rows, "rows"), need(params, "params"), need(journals, "journals"), need(item.as_of, "as_of"), need(item.pairs, "pairs"));
    case "coverage_by_year":
      return coverageByYear(need(rows, "rows"), need(params, "params"), need(journals, "journals"), need(item.as_of, "as_of"));
    case "axis_totals":
      return axisTotals(need(rows, "rows"), need(params, "params"), need(journals, "journals"), need(item.as_of, "as_of"));
    case "percent1":
      return formatPercent1(need(item.input, "input"));
    case "points":
      return formatPoints(need(item.input, "input"));
    default:
      throw new Error(`unknown call: ${item.call}`);
  }
}

const found = readdirSync(GOLDEN)
  .filter((name) => /^v5-/.test(name))
  .sort();

describe("v5 stats scenarios (tests/golden/stats/v5-*.json)", () => {
  it("has exactly the five v5 files", () => {
    expect(found).toEqual(FILES);
  });

  for (const name of found) {
    const file = JSON.parse(readFileSync(`${GOLDEN}${name}`, "utf-8")) as V5File;
    for (const item of file.cases) {
      it(`${name}: ${item.name}`, () => {
        // 預期值與丟錯只會有一個。
        expect(("expected" in item) !== ("error" in item)).toBe(true);
        if (item.error !== undefined) {
          const ErrorClass = ERRORS[item.error];
          if (ErrorClass === undefined) throw new Error(`unknown error class: ${item.error}`);
          expect(() => run(file, item)).toThrow(ErrorClass);
        } else {
          // 深度比對；數字是 Object.is 語意，所以浮點數要逐位元相等（不容許誤差）。
          expect(run(file, item)).toStrictEqual(item.expected);
        }
      });
    }
  }
});

// NaN、±Infinity 寫不進 JSON，直接呼叫。
describe("v5 format functions reject non-finite numbers", () => {
  for (const [label, value] of [
    ["NaN", Number.NaN],
    ["Infinity", Number.POSITIVE_INFINITY],
    ["-Infinity", Number.NEGATIVE_INFINITY],
  ] as const) {
    it(`formatPercent1(${label}) throws RangeError`, () => {
      expect(() => formatPercent1(value)).toThrow(RangeError);
    });
    it(`formatPoints(${label}) throws RangeError`, () => {
      expect(() => formatPoints(value)).toThrow(RangeError);
    });
  }
});
