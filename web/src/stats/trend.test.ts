// 趨勢的驗收情境（tests/golden/stats/trend-*.json，預期值手算寫死）與設定值、時區、計數壞掉的檢查。
import { afterEach, describe, expect, it } from "vitest";

import { coverageTable } from "./coverage";
import { dateIn, growthRanking, laterPapers, trendSeries, trendYears } from "./trend";
import { runCase, trendScenarios } from "./trend-golden";
import type { CubeRow, TrendParams, TrendSubject } from "./trend-types";

const scenarios = trendScenarios();

describe("trend scenarios (tests/golden/stats/trend-*.json)", () => {
  it("has exactly one file for each of the 23 scenarios in ADR-0011", () => {
    expect(scenarios.map((scenario) => scenario.file.slice(6, 8))).toEqual(
      Array.from({ length: 23 }, (_, at) => String(at + 1).padStart(2, "0")),
    );
  });

  for (const scenario of scenarios) {
    for (const item of scenario.cases) {
      it(`${scenario.file}: ${item.name}`, () => {
        expect(runCase(scenario, item, scenario.rows, scenario.params, item.as_of)).toEqual(item.expected);
      });
    }
  }
});

const PARAMS: TrendParams = {
  timezone: "Asia/Taipei",
  tracking_start_year: 2016,
  current_year_cutoff: "07-01",
  growth_window_years: 3,
  baseline_years: 3,
  low_coverage_threshold: 0.5,
};
const AI: TrendSubject = { dim: "topic", key: "ai" };

/** 一本期刊 2016～2026 每年 12 篇，其中 ai 是 1、2、…、11 篇；另外有摘要的篇數是 6。 */
function steadyCube(): CubeRow[] {
  const rows: CubeRow[] = [];
  for (let year = 2016; year <= 2026; year += 1) {
    rows.push({ journal: "misq", year, dim: "total", key_a: null, key_b: null, n: 12 });
    rows.push({ journal: "misq", year, dim: "with_abstract", key_a: null, key_b: null, n: 6 });
    rows.push({ journal: "misq", year, dim: "topic", key_a: "ai", key_b: null, n: year - 2015 });
  }
  return rows;
}

const SUMMER = "2026-08-01T00:00:00Z";

describe("every rule value comes from params", () => {
  const rows = steadyCube();

  it("timezone: the same instant is July 1 in Taipei but June 30 in UTC", () => {
    const instant = "2026-06-30T16:00:00Z";
    expect(trendYears(rows, PARAMS, ["misq"], instant).currentYearStatus).toBe("included");
    expect(trendYears(rows, { ...PARAMS, timezone: "UTC" }, ["misq"], instant).currentYearStatus).toBe("before_cutoff");
  });

  it("tracking_start_year: the year axis and the baseline years follow it", () => {
    expect(trendYears(rows, { ...PARAMS, tracking_start_year: 2020 }, ["misq"], SUMMER).years[0]).toBe(2020);
    expect(trendSeries(rows, { ...PARAMS, tracking_start_year: 2020 }, ["misq"], SUMMER, AI, "pooled").baselineYears).toEqual([2020, 2021, 2022]);
  });

  it("current_year_cutoff: moving the cutoff earlier includes the current year", () => {
    const june = "2026-06-10T00:00:00Z";
    expect(trendYears(rows, PARAMS, ["misq"], june).currentYearStatus).toBe("before_cutoff");
    expect(trendYears(rows, { ...PARAMS, current_year_cutoff: "06-01" }, ["misq"], june).currentYearStatus).toBe("included");
  });

  it("growth_window_years: the two groups get shorter", () => {
    const [entry] = growthRanking(rows, { ...PARAMS, growth_window_years: 2 }, ["misq"], SUMMER, [AI], "pooled");
    expect(entry?.later.years).toEqual([2025, 2026]);
    expect(entry?.earlier.years).toEqual([2023, 2024]);
  });

  it("baseline_years: the baseline uses fewer early years", () => {
    expect(trendSeries(rows, { ...PARAMS, baseline_years: 2 }, ["misq"], SUMMER, AI, "pooled").baselineYears).toEqual([2016, 2017]);
    expect(trendSeries(rows, PARAMS, ["misq"], SUMMER, AI, "pooled").baselineShare).not.toBe(
      trendSeries(rows, { ...PARAMS, baseline_years: 2 }, ["misq"], SUMMER, AI, "pooled").baselineShare,
    );
  });

  it("low_coverage_threshold: the low-coverage mark follows it", () => {
    const low = (threshold: number) => coverageTable(rows, { ...PARAMS, low_coverage_threshold: threshold }, ["misq"], SUMMER).rows[0]?.cells[0]?.low;
    expect(low(0.5)).toBe(false);
    expect(low(0.6)).toBe(true);
  });
});

describe("the machine time zone does not matter", () => {
  const original = process.env.TZ;
  afterEach(() => {
    // 原本沒設時，指定成 undefined 會變成字串 "undefined"，所以要刪掉。
    if (original === undefined) delete process.env.TZ;
    else process.env.TZ = original;
  });

  it("gives the same years, status and series under different machine time zones", () => {
    const rows = steadyCube();
    const instant = "2026-06-30T16:00:00Z";
    const results = ["UTC", "Pacific/Kiritimati", "America/Los_Angeles"].map((zone) => {
      process.env.TZ = zone;
      return {
        hour: new Date(instant).getHours(),
        years: trendYears(rows, PARAMS, ["misq"], instant),
        growth: growthRanking(rows, PARAMS, ["misq"], instant, [AI], "pooled"),
      };
    });
    // 機器的時區真的換了（同一刻的本地小時不同），結果卻相同。
    expect(new Set(results.map((result) => result.hour)).size).toBe(3);
    for (const result of results) {
      expect(result.years).toEqual(results[0]!.years);
      expect(result.growth).toEqual(results[0]!.growth);
    }
    expect(results[0]!.years.asOfDate).toBe("2026-07-01");
  });

  it("reads the date in the zone given, not the machine's", () => {
    expect(dateIn("2026-06-30T16:00:00Z", "Asia/Taipei")).toBe("2026-07-01");
    expect(dateIn("2026-06-30T16:00:00Z", "UTC")).toBe("2026-06-30");
    expect(() => dateIn("not a date", "UTC")).toThrow(RangeError);
    // 沒寫時區的時間會照機器的時區讀，所以不收。
    expect(() => dateIn("2026-06-30T16:00:00", "UTC")).toThrow(RangeError);
    expect(dateIn("2026-07-01T00:30:00+08:00", "UTC")).toBe("2026-06-30");
  });
});

describe("trend details", () => {
  it("never rounds what it returns", () => {
    const rows: CubeRow[] = [
      { journal: "misq", year: 2026, dim: "total", key_a: null, key_b: null, n: 3 },
      { journal: "misq", year: 2026, dim: "topic", key_a: "ai", key_b: null, n: 1 },
    ];
    const series = trendSeries(rows, { ...PARAMS, tracking_start_year: 2026 }, ["misq"], SUMMER, AI, "pooled");
    expect(series.points[0]?.share).toBe(1 / 3);
  });

  it("finds a topic pair whichever order the two topics are given in", () => {
    const rows: CubeRow[] = [
      { journal: "misq", year: 2026, dim: "total", key_a: null, key_b: null, n: 4 },
      { journal: "misq", year: 2026, dim: "topic_pair", key_a: "ai", key_b: "erp", n: 1 },
    ];
    const params = { ...PARAMS, tracking_start_year: 2026 };
    const forward = trendSeries(rows, params, ["misq"], SUMMER, { dim: "topic_pair", keys: ["ai", "erp"] }, "pooled");
    const backward = trendSeries(rows, params, ["misq"], SUMMER, { dim: "topic_pair", keys: ["erp", "ai"] }, "pooled");
    expect(forward.points[0]?.share).toBe(0.25);
    expect(backward).toEqual(forward);
  });

  it("counts a journal selected twice only once", () => {
    const rows = steadyCube();
    expect(trendSeries(rows, PARAMS, ["misq", "misq"], SUMMER, AI, "journal_equal")).toEqual(trendSeries(rows, PARAMS, ["misq"], SUMMER, AI, "journal_equal"));
  });

  it("ranks mathematically equal growth by the given topic order, whatever the floating-point tails", () => {
    // 後一組三年：ai 是 0.1、0.1、0.4，erp 是 0.1、0.4、0.1（平均一樣是 0.2，浮點數卻是 0.20000000000000004 與 0.19999999999999998）；
    // 前一組三年兩個都是 0.1。erp 排在 subjects 的前面，所以一樣大時 erp 在前。
    const rows: CubeRow[] = [];
    const ai = [1, 1, 1, 1, 1, 4];
    const erp = [1, 1, 1, 1, 4, 1];
    for (let at = 0; at < 6; at += 1) {
      const year = 2020 + at;
      rows.push({ journal: "misq", year, dim: "total", key_a: null, key_b: null, n: 10 });
      rows.push({ journal: "misq", year, dim: "topic", key_a: "ai", key_b: null, n: ai[at]! });
      rows.push({ journal: "misq", year, dim: "topic", key_a: "erp", key_b: null, n: erp[at]! });
    }
    const params = { ...PARAMS, tracking_start_year: 2020 };
    const ranking = growthRanking(rows, params, ["misq"], "2026-03-01T00:00:00Z", [{ dim: "topic", key: "erp" }, AI], "pooled");
    const [first, second] = ranking.map((entry) => entry.growth!);
    expect(first).not.toBe(second);
    expect(ranking.map((entry) => entry.subject)).toEqual([{ dim: "topic", key: "erp" }, AI]);
  });

  it("handles no journals selected, a current year before the tracking start, and journals selected twice", () => {
    const rows = steadyCube();
    const none = trendSeries(rows, PARAMS, [], SUMMER, AI, "journal_equal");
    expect(none.reason).toBe("no_papers");
    expect(none.points.every((point) => point.share === null && point.journalsAveraged === 0)).toBe(true);
    expect(laterPapers(rows, [], 2020)).toBeNull();
    const early = { ...PARAMS, tracking_start_year: 2030 };
    expect(trendYears(rows, early, ["misq"], SUMMER).years).toEqual([]);
    expect(trendSeries(rows, early, ["misq"], SUMMER, AI, "pooled")).toEqual({
      reason: "no_papers",
      points: [],
      baselineShare: null,
      baselineReason: "baseline_all_empty",
      baselineYears: [],
    });
    expect(growthRanking(rows, early, ["misq"], SUMMER, [AI], "pooled")[0]?.growth).toBeNull();
    const twice = ["misq", "misq"];
    expect(trendSeries(rows, PARAMS, twice, SUMMER, AI, "pooled")).toEqual(trendSeries(rows, PARAMS, ["misq"], SUMMER, AI, "pooled"));
    expect(growthRanking(rows, PARAMS, twice, SUMMER, [AI], "journal_equal")).toEqual(growthRanking(rows, PARAMS, ["misq"], SUMMER, [AI], "journal_equal"));
    expect(laterPapers(rows, twice, 2020)).toEqual(laterPapers(rows, ["misq"], 2020));
  });

  it("refuses broken counts instead of a share above 1", () => {
    const over: CubeRow[] = [
      { journal: "isr", year: 2026, dim: "total", key_a: null, key_b: null, n: 1 },
      { journal: "isr", year: 2026, dim: "topic", key_a: "ai", key_b: null, n: 2 },
    ];
    // 不在選的期刊裡也檢查。
    expect(() => trendSeries(over, PARAMS, ["misq"], SUMMER, AI, "pooled")).toThrow(RangeError);
    const negative: CubeRow[] = [{ journal: "misq", year: 2026, dim: "total", key_a: null, key_b: null, n: -1 }];
    expect(() => trendYears(negative, PARAMS, ["misq"], SUMMER)).toThrow(RangeError);
    expect(() => laterPapers(negative, ["misq"], 2026)).toThrow(RangeError);
    // 組合的代號反過來（key_a 不是字母順序在前），查不到會被當成 0 篇，所以當成壞掉。
    const reversed: CubeRow[] = [
      { journal: "misq", year: 2026, dim: "total", key_a: null, key_b: null, n: 4 },
      { journal: "misq", year: 2026, dim: "topic_pair", key_a: "erp", key_b: "ai", n: 1 },
    ];
    expect(() => trendSeries(reversed, PARAMS, ["misq"], SUMMER, { dim: "topic_pair", keys: ["ai", "erp"] }, "pooled")).toThrow(RangeError);
  });
});
