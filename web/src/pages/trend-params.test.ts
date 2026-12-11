// 趨勢頁網址整理（trend-params.ts）的主題交集組合：讀者點過的組合（含清單的第一名）留在網址（epic-9d 決定 9 B，
// Kevin 2026-12-12）。e2e 換期刊後網址要等頁面整理完才讀得到（審查 T12），這裡直接鎖住整理函式本身。
import { describe, expect, it } from "vitest";

import { FOCUS_TOPICS } from "./focus-topics";
import { canonicalTrendParams, focusPairs, pairKeys, pairParam, validateTrendParams } from "./trend-params";

const KNOWN = ["misq", "isr", "jmis"];
const TOPICS = [...FOCUS_TOPICS];

describe("pairParam", () => {
  it("writes every pair, the list's first one too", () => {
    for (const keys of focusPairs(TOPICS)) expect(pairParam(keys)).toBe(keys.join(","));
  });
});

describe("canonicalTrendParams on the pair tab", () => {
  it("keeps every known pair as it is, whichever is first in the list, with or without a journal filter", () => {
    for (const keys of focusPairs(TOPICS)) {
      const pair = keys.join(",");
      for (const journal of [undefined, "isr", "misq,jmis"]) {
        const params = validateTrendParams({ tab: "pair", pair, journal });
        expect(canonicalTrendParams(params, KNOWN, TOPICS).pair).toBe(pair);
      }
    }
  });

  it("keeps the pair while the journal filter is cleaned (unknown journals dropped, all journals written as nothing)", () => {
    const params = validateTrendParams({ tab: "pair", pair: "erp,supply_chain", journal: "nope,isr" });
    expect(canonicalTrendParams(params, KNOWN, TOPICS)).toMatchObject({ journal: "isr", pair: "erp,supply_chain" });
    const all = validateTrendParams({ tab: "pair", pair: "erp,supply_chain", journal: "misq,isr,jmis" });
    expect(canonicalTrendParams(all, KNOWN, TOPICS)).toMatchObject({ journal: undefined, pair: "erp,supply_chain" });
  });

  it("writes nothing when the url has no pair", () => {
    expect(canonicalTrendParams(validateTrendParams({ tab: "pair" }), KNOWN, TOPICS).pair).toBeUndefined();
  });

  it("cleans away a pair it does not know: the same topic twice, not a focus topic, one or three topics, bad characters, empty", () => {
    for (const pair of ["erp,erp", "erp,nope", "platforms,erp", "erp", "erp,supply_chain,e_commerce", "<script>", ""]) {
      const params = validateTrendParams({ tab: "pair", pair, mode: "share" });
      expect(canonicalTrendParams(params, KNOWN, TOPICS), pair).toMatchObject({ pair: undefined, mode: "share" });
    }
  });

  it("puts a reversed pair back in the settings order instead of cleaning it away", () => {
    const params = validateTrendParams({ tab: "pair", pair: "supply_chain,erp" });
    expect(pairKeys(params, TOPICS)).toEqual(["erp", "supply_chain"]);
    expect(canonicalTrendParams(params, KNOWN, TOPICS).pair).toBe("erp,supply_chain");
  });

  it("leaves the url alone while the journal names are not loaded yet", () => {
    const params = validateTrendParams({ tab: "pair", pair: "erp,erp" });
    expect(canonicalTrendParams(params, [], TOPICS)).toBe(params);
  });
});
