// 找相似論文（Story 4.3 前端）：論文頁的「找相似論文」（EXPERIENCE.md 畫面 8 第 6 點；手填書目的論文沒有，State Patterns「8. 論文頁」），
// 找論文網址上的 similar_to 怎麼讀、怎麼送、和 q 與「清除篩選」的關係（畫面 12 第 5 點），以及相似標籤上的標題怎麼截短
// （設計稿 search.html「相似沒結果」）。整頁的狀態（有結果、沒有結果、404、移除標籤、打字送出）在 e2e/find-similar.spec.ts。
// 用 react-dom/server 靜態渲染（ADR-0036 第 7 點）；資料是 e2e 共用的假論文。
import "../i18n";

import { RouterContextProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import fixtures from "../../e2e/fixtures/papers.json";
import type { DisplayNames, PaperPageResponse } from "../generated/model";
import expected from "../i18n/expected/notice.zh-TW.json";
import { PaperPage } from "./PaperPage";
import {
  SIMILAR_TITLE_WIDTH,
  clearConditions,
  hasConditions,
  isStart,
  similarTagTitle,
  toApiParams,
  validateSearchParams,
} from "./search-filters";

const NAMES = fixtures.displayNames as DisplayNames;
const PAPERS = fixtures.papers as unknown as Record<string, { label: string; page: PaperPageResponse }>;
const FIND_SIMILAR = expected.strings["paper:paper.similar.open"];
const ID = "38000000-0000-4000-8000-000000000001";

function fixture(label: string): PaperPageResponse {
  const entry = Object.values(PAPERS).find((candidate) => candidate.label === label);
  if (entry === undefined) throw new Error(`no fixture ${label}`);
  return structuredClone(entry.page);
}

const rootRoute = createRootRoute();
const router = createRouter({
  routeTree: rootRoute.addChildren([createRoute({ getParentRoute: () => rootRoute, path: "/search" })]),
  history: createMemoryHistory({ initialEntries: ["/papers/rr-1"] }),
});

const library = { inLibrary: false, busy: false, focusToken: 0, onAdd: () => {}, onRemove: () => {} };

function render(page: PaperPageResponse, findSimilar: boolean): string {
  return renderToStaticMarkup(
    <RouterContextProvider router={router}>
      <PaperPage page={page} names={NAMES} library={library} findSimilar={findSimilar} />
    </RouterContextProvider>,
  );
}

describe("find similar papers on the paper page", () => {
  it("the member page has one 'find similar papers' button after the abstract, at the end of the main column", () => {
    const html = render(fixture("normal"), true);
    expect(html.split(FIND_SIMILAR).length - 1).toBe(1);
    const button = html.indexOf(FIND_SIMILAR);
    expect(html.indexOf('data-block="abstract"')).toBeGreaterThan(0);
    expect(button).toBeGreaterThan(html.indexOf('data-block="abstract"'));
    // 主要欄最後：在輔助欄（aside）之前。
    expect(button).toBeLessThan(html.indexOf("<aside"));
    expect(html).toMatch(/<div data-find-similar="[^"]*"[^>]*><button type="button"/);
  });

  it("without an abstract the button comes after the research model", () => {
    const html = render(fixture("no-abstract"), true);
    expect(html.indexOf(FIND_SIMILAR)).toBeGreaterThan(html.indexOf('data-block="research_model"'));
    expect(html.indexOf(FIND_SIMILAR)).toBeLessThan(html.indexOf("<aside"));
  });

  it("a manually entered paper has no 'find similar papers' (State Patterns 8)", () => {
    const page = fixture("not-applicable");
    expect(page.paper.origin).toBe("manual");
    const html = render(page, true);
    expect(html).not.toContain(FIND_SIMILAR);
    expect(html).not.toContain("data-find-similar");
  });

  it("every other origin has the button", () => {
    for (const origin of ["tracked", "expansion", "import"] as const) {
      const page = fixture("normal");
      page.paper.origin = origin;
      expect(render(page, true), origin).toContain(FIND_SIMILAR);
    }
  });

  it("is not shown unless the member page asks for it", () => {
    const html = render(fixture("normal"), false);
    expect(html).not.toContain(FIND_SIMILAR);
    expect(html).not.toContain("data-find-similar");
  });
});

describe("similar_to in the search address", () => {
  it("is kept, is a carried-in condition and is sent to the API without q", () => {
    const params = validateSearchParams({ similar_to: ` ${ID} `, topic: "erp" });
    expect(params.similar_to).toBe(ID);
    expect(params.q).toBeUndefined();
    expect(hasConditions({ similar_to: ID })).toBe(true);
    expect(isStart({ similar_to: ID })).toBe(false);
    expect(toApiParams(params)).toEqual({ similar_to: ID, topic: ["erp"] });
  });

  it("with q as well, only q is kept (the API rejects both)", () => {
    const params = validateSearchParams({ q: "trust", similar_to: ID });
    expect(params.q).toBe("trust");
    expect(params.similar_to).toBeUndefined();
    expect(toApiParams(params)).toEqual({ q: "trust" });
  });

  it("empty or non-text values are dropped; other text is kept for the page to call it not found", () => {
    expect(validateSearchParams({ similar_to: "  " }).similar_to).toBeUndefined();
    expect(validateSearchParams({ similar_to: 12 }).similar_to).toBeUndefined();
    expect(validateSearchParams({ similar_to: ["a"] }).similar_to).toBeUndefined();
    expect(validateSearchParams({ similar_to: "not-a-paper" }).similar_to).toBe("not-a-paper");
  });

  it("'clear filters' removes it with the other conditions and keeps the scope", () => {
    expect(clearConditions({ similar_to: ID, scope: "lab", topic: "erp" })).toEqual({ scope: "lab", q: undefined });
  });
});

describe("the title on the similar tag", () => {
  it("cuts the design's 69-character title after 'Discrepancy' like the design", () => {
    expect(similarTagTitle("Mixed Signals: The Effects of Online Rating Discrepancy on User Trust")).toBe(
      "Mixed Signals: The Effects of Online Rating Discrepancy…",
    );
  });

  it("keeps a title that fits", () => {
    const title = "x".repeat(SIMILAR_TITLE_WIDTH);
    expect(similarTagTitle(title)).toBe(title);
    expect(similarTagTitle("Short title")).toBe("Short title");
  });

  it("cuts at the last space past the middle, otherwise at the limit, and drops trailing punctuation", () => {
    expect(similarTagTitle("aaaa bbbb, cccc dddd", 12)).toBe("aaaa bbbb…");
    expect(similarTagTitle("aaaa bbbbbbbbbbbbbbbbbbbb", 12)).toBe("aaaa bbbbbbb…");
  });

  it("drops full-width trailing punctuation too", () => {
    // 中文標題截在全形標點後面時，標點不留在「…」前面（審查 O6）。不寫死中文：字用碼位拼。
    const pair = String.fromCodePoint(0x5e73, 0x53f0);
    // ，。：；、
    for (const mark of [0xff0c, 0x3002, 0xff1a, 0xff1b, 0x3001].map((code) => String.fromCodePoint(code))) {
      expect(similarTagTitle(`${pair}${pair}${mark}${pair}${pair}`, 10), mark).toBe(`${pair}${pair}…`);
    }
  });

  it("counts Chinese characters as two and cuts them without spaces", () => {
    // 兩個中文字（不寫死中文：程式裡的中文只放 i18n）。
    const pair = String.fromCodePoint(0x5e73, 0x53f0);
    expect(similarTagTitle(pair.repeat(20))).toBe(`${pair.repeat(14)}…`);
  });

  it("only cuts text: markup in a title stays as text", () => {
    expect(similarTagTitle("<b>Trust</b>")).toBe("<b>Trust</b>");
  });
});
