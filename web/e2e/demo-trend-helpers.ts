// 示範站趨勢頁（Story 9.6 的示範站那一半，epic-9e PR 2）e2e 共用的輔助：讀範例匯出（fixtures/demo-preview）、
// 把 manifest.json／cube.json／taxonomy.json 換成測試要的那一份（page.route；export_id 與快照和 manifest 對得上）、
// 開頁、記下整段操作有沒有發出 /api/ 請求（示範站一個都不能有）。
// 換的檔只在瀏覽器裡換（page.route），fixtures/ 既有的檔一個字不改。
// 畫面上的字從 i18n（expected.ts 的 TEXT，經 trend-helpers.ts 的 tr）讀，測試裡不寫中文（ESLint 規則 2）。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import type { Page, Route } from "@playwright/test";

import type { CubeResponse, CubeRow, DisplayNames, TrendParams } from "../src/generated/model";
import { expect } from "./fixtures.ts";
import { DEMO, DESKTOP, trendReady } from "./trend-helpers.ts";

const FIXTURE = fileURLToPath(new URL("./fixtures/demo-preview/", import.meta.url));

function json<T>(path: string): T {
  return JSON.parse(readFileSync(`${FIXTURE}${path}`, "utf-8")) as T;
}

export interface DemoSnapshot {
  number: number;
  as_of: string;
}

interface ManifestFile {
  snapshot: DemoSnapshot;
  export_id: string;
  [field: string]: unknown;
}

interface CubeFile {
  snapshot: DemoSnapshot;
  export_id: string;
  params: TrendParams;
  rows: CubeRow[];
}

interface TaxonomyFile {
  snapshot: DemoSnapshot;
  export_id: string;
  names: DisplayNames;
}

export const DEMO_MANIFEST = json<ManifestFile>("manifest.json");
export const DEMO_EXPORT = DEMO_MANIFEST.export_id;
export const DEMO_CUBE = json<CubeFile>(`${DEMO_EXPORT}/cube.json`);
export const DEMO_TAXONOMY = json<TaxonomyFile>(`${DEMO_EXPORT}/taxonomy.json`);
/** 範例匯出的顯示名稱（taxonomy.json）：期刊的順序就是示範站「全部期刊」的順序。 */
export const DEMO_NAMES = DEMO_TAXONOMY.names;
export const DEMO_JOURNALS: readonly string[] = DEMO_NAMES.journals.map((journal) => journal.key);
/** 範例匯出原本的計數方塊（快照用 manifest 的，同 loadDemoCoverage）。 */
export const DEMO_BODY: CubeResponse = { rows: DEMO_CUBE.rows, params: DEMO_CUBE.params, snapshot: DEMO_MANIFEST.snapshot } as CubeResponse;

export const DEMO_TREND_URL = `${DEMO.baseURL}/trend`;

export function demoTopicName(key: string): string {
  const found = DEMO_NAMES.topics.find((topic) => topic.key === key);
  if (found === undefined) throw new Error(`no demo topic ${key}`);
  return found.name;
}

export function demoJournalName(key: string): string {
  const found = DEMO_NAMES.journals.find((journal) => journal.key === key);
  if (found === undefined) throw new Error(`no demo journal ${key}`);
  return found.name;
}

/** 網址上的期刊條件（照示範站全部期刊的順序；全部時不寫）。 */
export function demoJournalQuery(journals: readonly string[]): string {
  if (journals.length === DEMO_JOURNALS.length) return "";
  return `journal=${DEMO_JOURNALS.filter((key) => journals.includes(key)).join(",")}`;
}

export const join = (...parts: string[]) => parts.filter((part) => part !== "").join("&");

/**
 * 把示範站這一次匯出換成 `body` 的列、params 與截至時間（manifest、cube.json、taxonomy.json 三個檔的快照一起換，
 * 匯出編號照舊，所以 loadDemoManifest／loadDemoCoverage 的「同一批匯出」檢查照樣過）；`names` 給了就連 taxonomy.json
 * 的顯示名稱一起換。快照編號用範例的（2）。
 */
export async function serveDemoCube(page: Page, body: CubeResponse, names: DisplayNames = DEMO_NAMES): Promise<DemoSnapshot> {
  const snapshot = { number: DEMO_MANIFEST.snapshot.number, as_of: body.snapshot!.as_of };
  await page.route("**/preview/manifest.json", (route: Route) => route.fulfill({ json: { ...DEMO_MANIFEST, snapshot } }));
  await page.route(`**/preview/${DEMO_EXPORT}/cube.json`, (route: Route) =>
    route.fulfill({ json: { snapshot, export_id: DEMO_EXPORT, params: body.params, rows: body.rows } }),
  );
  await page.route(`**/preview/${DEMO_EXPORT}/taxonomy.json`, (route: Route) => route.fulfill({ json: { ...DEMO_TAXONOMY, snapshot, names } }));
  return snapshot;
}

/** 示範站（範例匯出或換過的）打開趨勢頁、等畫好。 */
export async function openDemoTrend(page: Page, query = "", size: { width: number; height: number } = DESKTOP): Promise<void> {
  await page.setViewportSize(size);
  await page.goto(`${DEMO_TREND_URL}${query === "" ? "" : `?${query}`}`);
  await trendReady(page);
}

/** 主題交集讀到資料、右邊畫好（主圖、表格，或整段 0 篇那一句；同 trend-pairs.spec.ts）。 */
export async function pairReady(page: Page): Promise<void> {
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "ready");
  await expect(page.locator("[data-trend-pairs]")).toBeVisible();
  await expect(page.locator("[data-trend-pair] :is([data-trend-main-chart] svg, [data-trend-table='detail'], [data-trend-pair-zero])").first()).toBeVisible();
}

/** 記下這一頁發出的每個 /api/ 請求（示範站整段操作一個都不能有；回傳的陣列在測試最後比對是空的）。 */
export function recordApiRequests(page: Page): string[] {
  const seen: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.includes("/api/")) seen.push(request.url());
  });
  return seen;
}

/** 這一頁對某個 preview/ 檔發出幾次請求（重新整理會重讀：次數要變多）。 */
export function countRequests(page: Page, file: string): () => number {
  let seen = 0;
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === `/preview/${file}`) seen += 1;
  });
  return () => seen;
}
