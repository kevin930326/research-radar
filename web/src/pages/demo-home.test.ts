// 示範站首頁：標題配不配得上星系（ADR-0085 決定 8）、「年均 N 次」的寫法。
import { describe, expect, it } from "vitest";

import type { DemoGalaxy, DemoTitles } from "../datasource/types";
import { formatPerYear, matchingTitles } from "./demo-home";

const galaxy: DemoGalaxy = { exportId: "2-1", year: [2020, 2021], hasAbstract: [true, false], citedByCount: [1, null], journal: [0, 1] };
const titles: DemoTitles = { exportId: "2-1", id: ["a", "b"], title: ["A", ""] };

describe("matchingTitles", () => {
  it("accepts titles from the same export with one row per star", () => {
    expect(matchingTitles(galaxy, titles)).toBe(titles);
  });

  it.each([
    ["another export with as many rows", { ...titles, exportId: "3-1" }],
    ["fewer ids", { ...titles, id: ["a"] }],
    ["fewer titles", { ...titles, title: ["A"] }],
    ["more rows", { ...titles, id: ["a", "b", "c"], title: ["A", "B", "C"] }],
  ])("rejects %s", (_name, other) => {
    expect(matchingTitles(galaxy, other)).toBeNull();
  });
});

describe("formatPerYear", () => {
  it.each([
    [0, "0"],
    [0.04, "0"],
    [0.25, "0.3"],
    [3, "3"],
    [9.94, "9.9"],
    [10, "10"],
    [142.7, "143"],
    [1519.9, "1,520"],
  ])("writes %s a year as %s", (rate, text) => {
    expect(formatPerYear(rate)).toBe(text);
  });
});
