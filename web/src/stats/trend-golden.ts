// 只給測試用：讀 tests/golden/stats/trend-*.json，照案例的 `call` 叫對應的函式（格式見 tests/golden/stats/README.md）。
// trend.test.ts（直接給列）與 trend-datasource.test.ts（經成員版與示範站的資料來源層）共用。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { coverageTable } from "./coverage";
import { growthRanking, laterPapers, laterPapersFilter, trendSeries, trendYears } from "./trend";
import type { CubeRow, TrendMode, TrendParams, TrendSubject } from "./trend-types";

const GOLDEN = fileURLToPath(new URL("../../../tests/golden/stats/", import.meta.url));

export interface TrendCase {
  name: string;
  as_of: string;
  call: "years" | "series" | "growth" | "later" | "later_filter" | "coverage";
  journals?: string[];
  subject?: TrendSubject;
  subjects?: TrendSubject[];
  mode?: TrendMode;
  expected: unknown;
}

export interface TrendScenario {
  file: string;
  description: string;
  params: TrendParams;
  journals: string[];
  rows: CubeRow[];
  cases: TrendCase[];
}

export function trendScenarios(): TrendScenario[] {
  return readdirSync(GOLDEN)
    .filter((name) => /^trend-\d\d-.+\.json$/.test(name))
    .sort()
    .map((file) => ({ file, ...(JSON.parse(readFileSync(`${GOLDEN}${file}`, "utf-8")) as Omit<TrendScenario, "file">) }));
}

function need<T>(value: T | undefined, what: string): T {
  if (value === undefined) throw new Error(`golden case is missing ${what}`);
  return value;
}

/** 照案例叫函式；`rows`、`params`、`asOf` 由呼叫的人給（直接取檔案的，或經資料來源層讀回來的）。 */
export function runCase(scenario: TrendScenario, item: TrendCase, rows: readonly CubeRow[], params: TrendParams, asOf: string): unknown {
  const journals = item.journals ?? scenario.journals;
  switch (item.call) {
    case "years":
      return trendYears(rows, params, journals, asOf);
    case "series":
      return trendSeries(rows, params, journals, asOf, need(item.subject, "subject"), need(item.mode, "mode"));
    case "growth":
      return growthRanking(rows, params, journals, asOf, need(item.subjects, "subjects"), need(item.mode, "mode"));
    case "later":
      return laterPapers(rows, journals, trendYears(rows, params, journals, asOf).currentYear);
    case "later_filter":
      return laterPapersFilter(rows, journals, trendYears(rows, params, journals, asOf).currentYear);
    case "coverage":
      return coverageTable(rows, params, journals, asOf);
  }
}
