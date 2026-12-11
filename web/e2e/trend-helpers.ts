// 趨勢頁（Story 9.3、9.4）e2e 共用的輔助：開頁、等圖畫好、讀表格、預期值（直接呼叫 web/src/stats/ 的函式算）、
// 量算出來的顏色、換成小份資料的計數方塊（tests/golden/stats/ 的情境檔）。
// 預期的數字一律由 stats 的函式對同一份計數方塊算出來（epic-9d TASK「新增的測試」第 2 點），不寫死；
// 畫面上的字從 i18n（expected.ts 的 TEXT）讀，測試裡不寫中文（ESLint 規則 2）。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import type { Locator, Page } from "@playwright/test";

import type { CubeResponse, CubeRow } from "../src/generated/model";
import { AIS_CORE_JOURNALS } from "../src/pages/search-filters.ts";
import { coverageByYear, coverageTable, type CoverageTable, type CoverageYear } from "../src/stats/coverage.ts";
import { formatPercent, formatPercent1, formatPoints } from "../src/stats/format.ts";
import { axisTotals, growthRanking, laterPapers, trendSeries, trendYears } from "../src/stats/trend.ts";
import type { AxisTotals, GrowthEntry, LaterPapers, TrendMode, TrendSeries, TrendYears } from "../src/stats/trend-types.ts";
import { PAPER_FIXTURES, TREND_CUBE_FIXTURE } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect } from "./fixtures.ts";
import { SITES } from "./pages.ts";

export const MEMBER = SITES[0]!;
export const DEMO = SITES[1]!;
export const TREND_URL = `${MEMBER.baseURL}/trend`;
export const DESKTOP = { width: 1280, height: 900 };
export const PHONE = { width: 390, height: 844 };
export const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
/** 算不出來的格子（EXPERIENCE 畫面 5：「–」）。 */
export const DASH = "–";

/** 六個重點主題（EXPERIENCE 畫面 5、設定的順序：成長一樣時照這個順序）。 */
export const FOCUS = ["erp", "supply_chain", "e_commerce", "it_project_management", "information_economics", "ai_data_analytics"] as const;

/** e2e 的顯示名稱（fixtures/papers.json）：期刊的順序就是頁面「全部期刊」的順序。 */
export const NAMES = PAPER_FIXTURES.displayNames;
export const ALL_JOURNALS: readonly string[] = NAMES.journals.map((journal) => journal.key);
export const AIS_JOURNALS: readonly string[] = ALL_JOURNALS.filter((key) => AIS_CORE_JOURNALS.includes(key));

export function topicName(key: string): string {
  const found = NAMES.topics.find((topic) => topic.key === key);
  if (found === undefined) throw new Error(`no topic ${key}`);
  return found.name;
}

export function journalName(key: string): string {
  const found = NAMES.journals.find((journal) => journal.key === key);
  if (found === undefined) throw new Error(`no journal ${key}`);
  return found.name;
}

const NUMBER = new Intl.NumberFormat("en-US");
/** 篇數的千分位（10,597）。 */
export function count(value: number): string {
  return NUMBER.format(value);
}

/** 一句 i18n 的字（trend namespace），佔位符換成值。 */
export function tr(key: string, values: Record<string, string | number> = {}, namespace = "trend"): string {
  const full = namespace === "trend" ? `trend:trend.${key}` : `${namespace}:${key}`;
  const template = TEXT[full];
  if (template === undefined) throw new Error(`no text ${full}`);
  return template.replace(/\{\{(\w+)\}\}/g, (_, name: string) => {
    const value = values[name];
    if (value === undefined) throw new Error(`no value for ${name} in ${full}`);
    return String(value);
  });
}

/** 一位小數的占比（formatPercent1）；算不出來是「–」。 */
export function share1(ratio: number | null): string {
  return formatPercent1(ratio) ?? DASH;
}

/** 百分點（formatPoints）；算不出來是「–」。 */
export function points(diff: number | null): string {
  return formatPoints(diff) ?? DASH;
}

/** 整數百分比（formatPercent）；算不出來是「–」。 */
export function percent(ratio: number | null): string {
  return formatPercent(ratio) ?? DASH;
}

// ── 預期值：stats 的函式 ─────────────────────────────────────

export interface ExpectedTopic {
  key: string;
  growth: GrowthEntry;
  pooled: TrendSeries;
  weighted: TrendSeries;
}

export interface Expected {
  years: TrendYears;
  /** 照 growthRanking 的順序。 */
  topics: ExpectedTopic[];
  coverage: CoverageYear[];
  axis: AxisTotals;
  later: LaterPapers | null;
  /** 年份軸上最近一個完整年度與當年度的位置（從 0 數）。 */
  lastFull: number;
  current: number;
  /** 「到 11/12」的 11/12。 */
  partial: string;
  journals: readonly string[];
}

/** 對一份計數方塊與選的期刊，用 stats 的函式算出畫面該有的數字。 */
export function expectedModel(body: CubeResponse, journals: readonly string[] = ALL_JOURNALS, weight: TrendMode = "pooled"): Expected {
  const rows = body.rows;
  const params = body.params;
  const asOf = body.snapshot!.as_of;
  const years = trendYears(rows, params, journals, asOf);
  const ranking = growthRanking(
    rows,
    params,
    journals,
    asOf,
    FOCUS.map((key) => ({ dim: "topic" as const, key })),
    weight,
  );
  const topics = ranking.map((growth) => {
    const key = growth.subject.dim === "topic" ? growth.subject.key : "";
    return {
      key,
      growth,
      pooled: trendSeries(rows, params, journals, asOf, { dim: "topic", key }, "pooled"),
      weighted: trendSeries(rows, params, journals, asOf, { dim: "topic", key }, weight),
    };
  });
  const current = years.years.length - 1;
  const [, month, day] = years.asOfDate.split("-");
  return {
    years,
    topics,
    coverage: coverageByYear(rows, params, journals, asOf),
    axis: axisTotals(rows, params, journals, asOf),
    later: laterPapers(rows, journals, years.currentYear),
    lastFull: Math.max(0, current - 1),
    current,
    partial: `${Number(month)}/${Number(day)}`,
    journals,
  };
}

/** 展開各期刊：每本期刊自己的線與有摘要偏低的格子。 */
export function expectedJournals(body: CubeResponse, journals: readonly string[], topic: string): { journal: string; series: TrendSeries; table: CoverageTable }[] {
  const asOf = body.snapshot!.as_of;
  const table = coverageTable(body.rows, body.params, journals, asOf);
  return journals.map((journal) => ({
    journal,
    series: trendSeries(body.rows, body.params, [journal], asOf, { dim: "topic", key: topic }, "pooled"),
    table,
  }));
}

export function topicOf(model: Expected, key: string): ExpectedTopic {
  const found = model.topics.find((entry) => entry.key === key);
  if (found === undefined) throw new Error(`no topic ${key} in the model`);
  return found;
}

// ── 換成小份資料：tests/golden/stats/ 的情境檔 ───────────────────

interface GoldenFile {
  params: CubeResponse["params"];
  journals: string[];
  rows: CubeRow[];
  cases: { as_of: string }[];
}

/** 情境檔的主題代號換成頁面上的六個重點主題（情境檔用「ai」，顯示名稱沒有這個代號）。 */
const RENAME: Record<string, string> = { ai: "ai_data_analytics" };

/**
 * 讀一個情境檔，換成計數方塊：列照抄（主題代號照 RENAME 換）、params 照抄、快照的截至時間用第 `at` 個案例的 as_of。
 * 回傳選的期刊（情境檔的 `journals`），測試把它寫進網址。
 */
export function goldenCube(file: string, at = 0): { body: CubeResponse; journals: string[] } {
  const path = fileURLToPath(new URL(`../../tests/golden/stats/${file}`, import.meta.url));
  const golden = JSON.parse(readFileSync(path, "utf-8")) as GoldenFile;
  const rename = (key: string | null | undefined) => (key === null || key === undefined ? null : (RENAME[key] ?? key));
  const rows = golden.rows.map((row) => ({ ...row, key_a: rename(row.key_a), key_b: rename(row.key_b) }));
  const asOf = golden.cases[at]!.as_of;
  return { body: { rows, params: golden.params, snapshot: { number: 1, as_of: asOf } } as CubeResponse, journals: golden.journals };
}

/** 網址上的期刊條件（照全部期刊的順序；全部時不寫）。 */
export function journalQuery(journals: readonly string[]): string {
  if (journals.length === ALL_JOURNALS.length) return "";
  return `journal=${ALL_JOURNALS.filter((key) => journals.includes(key)).join(",")}`;
}

export { TREND_CUBE_FIXTURE };

// ── 開頁、等畫好 ───────────────────────────────────────────

/**
 * 頁面讀到資料、圖或表格畫好了（useWidth 量到寬度之後才畫 SVG）。看網址決定等哪一種畫面（點了放大之後，
 * 舊的總覽可能還沒拆掉，不能看畫面上現在有什麼）。
 */
export async function trendReady(page: Page): Promise<void> {
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "ready");
  const search = new URL(page.url()).searchParams;
  const topic = search.get("topic");
  if (topic !== null && (FOCUS as readonly string[]).includes(topic)) {
    const focus = page.locator(`[data-trend-focus='${topic}']`);
    await expect(focus).toBeVisible();
    if (search.get("topic_view") === "table") await expect(focus.locator("[data-trend-table='detail']")).toBeVisible();
    else await expect(focus.locator("[data-trend-main-chart] svg")).toHaveCount(1);
  } else {
    const overview = page.locator("[data-trend-overview]");
    await expect(overview).toBeVisible();
    if (search.get("view") === "table") await expect(overview.locator("[data-trend-table='overview']")).toBeVisible();
    else await expect(overview.locator("[data-trend-card] svg")).toHaveCount(6);
  }
}

export async function openTrend(page: Page, query = "", size: { width: number; height: number } = DESKTOP): Promise<void> {
  await page.setViewportSize(size);
  await page.goto(`${TREND_URL}${query === "" ? "" : `?${query}`}`);
  await trendReady(page);
}

/** 網址上的趨勢參數（只看 search 的部分）。 */
export function searchOf(page: Page): URLSearchParams {
  return new URL(page.url()).searchParams;
}

// ── 讀畫面 ───────────────────────────────────────────────

/** 表格每一列的格子（欄頭、列頭、格子）的字。 */
export async function tableText(table: Locator): Promise<string[][]> {
  return table.evaluate((element) =>
    [...element.querySelectorAll("[role=row]")].map((row) =>
      [...row.querySelectorAll("[role=columnheader],[role=rowheader],[role=cell]")].map((cell) => (cell.textContent ?? "").trim()),
    ),
  );
}

/** 放大後的表格：欄頭 → 每一年那一格的字（第一欄是年份）。 */
export async function detailColumns(page: Page): Promise<{ heads: string[]; rows: Record<string, string>[] }> {
  const [heads, ...rows] = await tableText(page.locator("[data-trend-table='detail']"));
  return { heads: heads!, rows: rows.map((row) => Object.fromEntries(heads!.map((head, at) => [head, row[at] ?? ""]))) };
}

/** 展開各期刊的一格：上面那個數字、連結的字、有沒有小圈。 */
export interface JournalCellText {
  number: string | null;
  link: string | null;
  ring: boolean;
}

export async function journalCells(page: Page, journal: string): Promise<JournalCellText[]> {
  return page.locator(`[data-trend-table='journals'] [data-journal='${journal}']`).evaluate((row) =>
    [...row.querySelectorAll("[role=cell]")].map((cell) => ({
      number: cell.querySelector(":scope > span.font-mono")?.textContent ?? null,
      link: cell.querySelector("a")?.textContent ?? null,
      ring: cell.querySelector("[role=img]") !== null,
    })),
  );
}

/** 讀數整段的字（兩行接起來）。 */
export async function readoutText(page: Page): Promise<string> {
  return ((await page.locator("[data-trend-readout]").textContent()) ?? "").trim();
}

/** 讀數的預期字（兩行接起來），照畫面 5 的三種寫法；`yearText` 是「2025」或「2026（到 11/12）」。 */
export function expectedReadout(model: Expected, topic: string, index: number, mode: "pooled" | "equal" | "count"): string {
  const entry = topicOf(model, topic);
  const pooled = entry.pooled.points[index]!;
  const weighted = entry.weighted.points[index]!;
  const yearText = index === model.current ? tr("readout.partialYear", { year: pooled.year, date: model.partial }) : String(pooled.year);
  if (pooled.share === null) return `${yearText}${tr("readout.emptyYear")}`;
  if (mode === "count") {
    return `${yearText}${count(pooled.count)}${tr("readout.unit")}${tr("readout.countLine", { total: count(pooled.total), share: share1(pooled.share) })}`;
  }
  const head = mode === "equal" ? `${share1(weighted.share)}${tr("readout.journals", { count: weighted.journalsAveraged! })}` : share1(weighted.share);
  return `${yearText}${head}${tr("readout.shareLine", { count: count(pooled.count), total: count(pooled.total) })}`;
}

/** 主圖聚焦後按方向鍵，讓讀數對著第 `index` 年（從最近一個完整年度出發）。 */
export async function moveReadoutTo(page: Page, from: number, index: number): Promise<void> {
  const chart = page.locator("[data-trend-main-chart]");
  await chart.focus();
  const key = index < from ? "ArrowLeft" : "ArrowRight";
  for (let step = 0; step < Math.abs(index - from); step += 1) await chart.press(key);
}

// ── 鍵盤與主圖的座標（trend-interaction.spec.ts、trend-review.spec.ts 共用） ─────────

/** WebKit 預設 Tab 不走連結與按鈕，用 Alt+Tab（同 a11y-floor.spec.ts、site-wide-1210.spec.ts）。 */
export function tabKey(browserName: string, back = false): string {
  const tab = back ? "Shift+Tab" : "Tab";
  return browserName === "webkit" ? `Alt+${tab}` : tab;
}

/** 焦點移回頁面最上面（下一個 Tab 從頭走）。 */
export async function fromTop(page: Page): Promise<void> {
  await page.locator("body").evaluate((body) => {
    (document.activeElement as HTMLElement | null)?.blur();
    body.focus();
  });
}

/** 一直按 Tab（WebKit 是 Alt+Tab）直到 `target` 拿到焦點；走不到就失敗。 */
export async function tabTo(page: Page, browserName: string, target: Locator, what: string): Promise<void> {
  // 已經在它上面（例如選單打開時焦點先落在第一個快選）就不用再按。
  for (let step = 0; step <= 250; step += 1) {
    if (step > 0) await page.keyboard.press(tabKey(browserName));
    if (await target.evaluate((element) => element === document.activeElement)) {
      expect(await target.evaluate((element) => element.matches(":focus-visible")), `${what}: focus is visible`).toBe(true);
      return;
    }
  }
  throw new Error(`${what}: not reachable with the keyboard`);
}

/** 只按一次 Tab（`back` 是 Shift+Tab）：焦點一定落在 `target`（驗 Tab 的順序，審查 T5）。 */
export async function tabNext(page: Page, browserName: string, target: Locator, what: string, back = false): Promise<void> {
  await page.keyboard.press(tabKey(browserName, back));
  await expect(target, `${what}: next in the tab order`).toBeFocused();
  expect(await target.evaluate((element) => element.matches(":focus-visible")), `${what}: focus is visible`).toBe(true);
}

/** 主圖上某一年的年份字的中心（螢幕座標；y 是圖的正中間）。 */
export async function yearCenter(page: Page, year: number): Promise<{ x: number; y: number }> {
  const box = (await page.locator(`[data-trend-main-chart] text[data-year-label='${year}']`).boundingBox())!;
  const chart = (await page.locator("[data-trend-main-chart] svg").boundingBox())!;
  return { x: box.x + box.width / 2, y: chart.y + chart.height / 2 };
}

// ── 量算出來的顏色（同 site-wide-1210.spec.ts 的做法：canvas 換成 RGBA） ─────────

export type Rgba = [number, number, number, number];

export async function colorOf(locator: Locator, property: string): Promise<Rgba> {
  return locator.evaluate((element, prop) => {
    const canvas = document.createElement("canvas");
    canvas.width = 1;
    canvas.height = 1;
    const context = canvas.getContext("2d", { willReadFrequently: true })!;
    context.clearRect(0, 0, 1, 1);
    context.fillStyle = "rgba(0, 0, 0, 0)";
    context.fillStyle = getComputedStyle(element).getPropertyValue(prop);
    context.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
    return [r!, g!, b!, a! / 255] as [number, number, number, number];
  }, property);
}

/** 設計代幣（styles.css 的 --color-…）的 RGBA。 */
export async function tokenColor(page: Page, token: string): Promise<Rgba> {
  await page.evaluate((name) => {
    const probe = document.createElement("span");
    probe.dataset.tokenProbe = "";
    probe.style.color = `var(${name})`;
    document.body.append(probe);
  }, token);
  const probe = page.locator("[data-token-probe]");
  const colour = await colorOf(probe, "color");
  await probe.evaluate((element) => element.remove());
  return colour;
}

/** 兩個顏色的 RGB 一樣（每個色版差 3 以內）。 */
export function sameRgb(actual: Rgba, expected: Rgba): boolean {
  return [0, 1, 2].every((index) => Math.abs(actual[index]! - expected[index]!) <= 3);
}

export { AIS_CORE_JOURNALS };
