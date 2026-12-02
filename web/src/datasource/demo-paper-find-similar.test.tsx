// 示範站的論文頁沒有「找相似論文」（Story 4.3：需要後端；EXPERIENCE.md 畫面 8「有完整內容」：沒有找相似論文；
// State Patterns「全站共用」的「示範站的後端功能」：不存在，不顯示入口）。
// 為什麼另外寫一個檔：設計稿比對的 expect-missing/paper.txt 拿掉了「找相似論文」（成員版現在有了），demo-paper.test.tsx 拿那份清單
// 當「示範站不得出現」的字，所以那條防線少了「找相似論文」。那個既有測試不動，這裡另外明確斷言（同 3.11、3.12 的
// demo-paper-classification-fix.test.tsx、demo-paper-summary-report.test.tsx）。元件的記號（data-find-similar）也一併斷言。
// 放在 datasource/ 底下：要直接呼叫 static 的讀檔函式（同 demo-paper.test.tsx，ADR-0010 第 1 點）。
import "../i18n";

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { RouterContextProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import expected from "../i18n/expected/notice.zh-TW.json";
import { DemoPaperPage } from "../pages/DemoPaperPage";
import { loadDemoManifest, loadDemoPaper, loadDemoPaperIndex } from "./static/preview";

const FIXTURE = fileURLToPath(new URL("../../e2e/fixtures/demo-preview/", import.meta.url));

function readFixture(path: string): unknown {
  return JSON.parse(readFileSync(`${FIXTURE}${path}`, "utf8")) as unknown;
}

const fixtureFetch = (async (input: RequestInfo | URL) => {
  const path = String(input).slice("/preview/".length);
  return new Response(JSON.stringify(readFixture(path)), { status: 200, headers: { "content-type": "application/json" } });
}) as typeof fetch;

const manifest = readFixture("manifest.json") as { export_id: string };
const SHARD = (readFixture(`${manifest.export_id}/papers/000.json`) as { papers: { biblio: { biblio: { id: string } } }[] }).papers;

const rootRoute = createRootRoute();
const router = createRouter({
  routeTree: rootRoute.addChildren([createRoute({ getParentRoute: () => rootRoute, path: "/papers" })]),
  history: createMemoryHistory({ initialEntries: ["/papers/rr-1"] }),
});

const FIND_SIMILAR = expected.strings["paper:paper.similar.open"];

describe("demo paper page: no find similar papers", () => {
  it("the text to look for is the member page's button", () => {
    // 和 i18n 的成員版字串是同一個（expected/notice.zh-TW.json 由 i18n 測試和 EXPERIENCE 對過）。
    expect(FIND_SIMILAR.length).toBeGreaterThan(0);
    expect(SHARD.length).toBeGreaterThan(5);
  });

  it.each(SHARD.map((paper) => paper.biblio.biblio.id))("%s: no 'find similar papers' button", async (id) => {
    const loadedManifest = await loadDemoManifest(fixtureFetch);
    const index = await loadDemoPaperIndex(loadedManifest, fixtureFetch);
    const paper = await loadDemoPaper(loadedManifest, index, id, fixtureFetch);
    expect(paper).not.toBeNull();
    const html = renderToStaticMarkup(
      <RouterContextProvider router={router}>
        <DemoPaperPage paper={paper!} names={index.names} />
      </RouterContextProvider>,
    );
    expect(html).toContain("data-demo-paper");
    expect(html).not.toContain(FIND_SIMILAR);
    expect(html).not.toContain("data-find-similar");
    expect(html).not.toContain("similar_to");
  });
});
