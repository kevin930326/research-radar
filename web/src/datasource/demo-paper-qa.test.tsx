// 示範站的論文頁沒有問答（Story 5.5）。為什麼另外寫一個檔：設計稿比對的 expect-missing/paper.txt 拿掉了「問答」（成員版的導覽列現在有了），
// demo-paper.test.tsx 拿那份清單當「示範站不得出現」的字，所以那條防線少了「問答」。既有的測試不動，這裡逐篇明確斷言
// （同 demo-paper-classification-fix.test.tsx）。頁首、手機選單與論文清單在 e2e/qa-entries.spec.ts 檢查。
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

const QA = expected.strings["nav:nav.links.qa"];

describe("demo paper page: no questions", () => {
  it("the text to look for is the member site's nav link", () => {
    // 和 i18n 的成員版字串是同一個（expected/notice.zh-TW.json 由 i18n 測試和 EXPERIENCE 對過）。
    expect(QA.length).toBeGreaterThan(0);
    expect(SHARD.length).toBeGreaterThan(5);
  });

  it.each(SHARD.map((paper) => paper.biblio.biblio.id))("%s: no words about questions, no link to them", async (id) => {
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
    expect(html).not.toContain(QA);
    expect(html).not.toMatch(/href="[^"]*\/qa["/?]/);
  });
});
