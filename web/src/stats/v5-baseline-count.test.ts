// 對照篇數的整數格式（formatBaselineCount）的驗收情境：tests/golden/stats/v5-baseline-count.json，
// 預期值由沒看過實作的人手算寫死（D2 合約）。形狀同 v5-format.json：每個案例有 name、call（一律 "baselineCount"）、input，
// 以及 expected（畫面上的字或 null）或 error（只會有一個）。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { formatBaselineCount } from "./format";

const FILE = fileURLToPath(new URL("../../../tests/golden/stats/v5-baseline-count.json", import.meta.url));
const ERRORS: Record<string, new (...args: never[]) => Error> = { RangeError };

interface BaselineCase {
  name: string;
  call: string;
  input: number | null;
  expected?: string | null;
  error?: string;
}

interface BaselineFile {
  description: string;
  cases: BaselineCase[];
}

function run(item: BaselineCase): string | null {
  if (item.call !== "baselineCount") throw new Error(`unknown call: ${item.call}`);
  return formatBaselineCount(item.input);
}

const golden = JSON.parse(readFileSync(FILE, "utf-8")) as BaselineFile;

describe("formatBaselineCount scenarios (tests/golden/stats/v5-baseline-count.json)", () => {
  it("has cases", () => {
    expect(golden.cases.length).toBeGreaterThan(0);
  });

  for (const item of golden.cases) {
    it(item.name, () => {
      // 預期值與丟錯只會有一個。
      expect(("expected" in item) !== ("error" in item)).toBe(true);
      if (item.error !== undefined) {
        const ErrorClass = ERRORS[item.error];
        if (ErrorClass === undefined) throw new Error(`unknown error class: ${item.error}`);
        expect(() => run(item)).toThrow(ErrorClass);
      } else {
        expect(run(item)).toStrictEqual(item.expected);
      }
    });
  }
});

// NaN、±Infinity 寫不進 JSON，直接呼叫。
describe("formatBaselineCount rejects non-finite numbers", () => {
  for (const [label, value] of [
    ["NaN", Number.NaN],
    ["Infinity", Number.POSITIVE_INFINITY],
    ["-Infinity", Number.NEGATIVE_INFINITY],
  ] as const) {
    it(`formatBaselineCount(${label}) throws RangeError`, () => {
      expect(() => formatBaselineCount(value)).toThrow(RangeError);
    });
  }
});
