// 趨勢頁「主題交集」（Story 9.5；EXPERIENCE 畫面 5「主題交集」、State Patterns「5. 趨勢」）：畫面、互動、各種狀態。
// - 預設資料是 fixtures/trend-cube.json（api-mock.ts 從 /trend 發出的計數方塊請求回它）；預期的數字一律在測試裡呼叫
//   web/src/stats/ 的函式（pairRanking、pairShareOfTopics、trendSeries、…）對同一份資料算，不寫死。
// - 15 個組合的順序在測試裡自己排（六個重點主題兩兩一組、照設定的順序），不用產品的 focusPairs：產品排錯時預期值不會跟著錯。
// - ADR-0011 情境 15、v5-pair-share.json、v5-pair-ranking.json 換成小份的計數方塊餵進畫面（pairCube：主題代號換成六個重點主題）。
// - 畫面上的字從 i18n（tr）套出來；ESLint 不准 e2e 字串裡有中文，所以測試標題寫英文。
// WebKit 預設 Tab 不走連結，用 Alt+Tab（tabKey，同 trend-interaction.spec.ts）。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";

import type { CubeResponse, CubeRow } from "../src/generated/model";
import { pairRanking, pairShareOfTopics, trendSeries } from "../src/stats/trend.ts";
import type { PairRanking, PairShareYear, TrendMode, TrendSeries } from "../src/stats/trend-types.ts";
import { gate } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { expect, test } from "./fixtures.ts";
import {
  ALL_JOURNALS,
  AXE_TAGS,
  DASH,
  DESKTOP,
  FOCUS,
  MEMBER,
  PHONE,
  TREND_CUBE_FIXTURE,
  TREND_URL,
  colorOf,
  count,
  detailColumns,
  expectedJournals,
  expectedModel,
  fromTop,
  goldenCube,
  journalCells,
  journalQuery,
  openTrend,
  percent,
  readoutText,
  sameRgb,
  searchOf,
  share1,
  tabKey,
  tabNext,
  tabTo,
  tokenColor,
  topicName,
  tr,
  trendReady,
  yearCenter,
  type Expected,
} from "./trend-helpers.ts";

const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));

// ── 預期值 ─────────────────────────────────────────────────

type Keys = [string, string];
type Mode = "count" | "pooled" | "equal";

/** 六個重點主題兩兩一組（15 組）：照設定的順序（EXPERIENCE：一樣多照設定檔的順序）。 */
const PAIRS: Keys[] = FOCUS.flatMap((first, at) => FOCUS.slice(at + 1).map((second): Keys => [first, second]));

interface PairView {
  model: Expected;
  ranking: PairRanking;
  keys: Keys;
  pooled: TrendSeries;
  weighted: TrendSeries;
  shares: PairShareYear[];
  journals: readonly string[];
}

/** 一份計數方塊、選的期刊、選的組合（省略是清單第一名）：stats 的函式算出主題交集該有的數字。 */
function pairView(body: CubeResponse, journals: readonly string[] = ALL_JOURNALS, weight: TrendMode = "pooled", keys?: Keys): PairView {
  const asOf = body.snapshot!.as_of;
  const ranking = pairRanking(body.rows, body.params, journals, asOf, PAIRS);
  const chosen = keys ?? (ranking.entries[0]!.keys as Keys);
  const subject = { dim: "topic_pair" as const, keys: chosen };
  return {
    model: expectedModel(body, journals, weight),
    ranking,
    keys: chosen,
    pooled: trendSeries(body.rows, body.params, journals, asOf, subject, "pooled"),
    weighted: trendSeries(body.rows, body.params, journals, asOf, subject, weight),
    shares: pairShareOfTopics(body.rows, body.params, journals, asOf, chosen),
    journals,
  };
}

const VIEW = pairView(TREND_CUBE_FIXTURE);
const pairKey = (keys: readonly string[]) => keys.join(",");
/** 整段期間一篇都沒有的組合（這份資料有；清單上 0 篇、右邊寫那一句）。 */
const ZERO = VIEW.ranking.entries.find((entry) => pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", entry.keys as Keys).pooled.points.every((point) => point.count === 0))!.keys as Keys;

/** 主題名稱放進中文句子時前後的空白（EXPERIENCE 的例句：「占 AI／資料分析論文的」「占電子商務論文的」）。 */
function spacedName(key: string): string {
  const name = topicName(key);
  return `${/^[A-Za-z0-9]/.test(name) ? " " : ""}${name}${/[A-Za-z0-9]$/.test(name) ? " " : ""}`;
}

/** 讀數第三行（pairShareOfTopics；算不出來的那一半寫「那一年沒有X的論文」）。 */
function thirdLine(view: PairView, index: number): string {
  const [first, second] = view.shares[index]!.sides.map((side) =>
    side.share === null ? tr("readout.pairSideEmpty", { topic: spacedName(side.key) }) : tr("readout.pairSide", { topic: spacedName(side.key), share: share1(side.share) }),
  );
  return tr("readout.pairLine", { first: first!, second: second! });
}

function yearText(model: Expected, index: number): string {
  const year = model.years.years[index]!;
  return index === model.current ? tr("readout.partialYear", { year, date: model.partial }) : String(year);
}

/** 讀數三行接起來的字（EXPERIENCE 畫面 5「主題交集」第 3 點）。 */
function pairReadout(view: PairView, index: number, mode: Mode): string {
  const pooled = view.pooled.points[index]!;
  const weighted = view.weighted.points[index]!;
  const head = yearText(view.model, index);
  if (pooled.share === null) return `${head}${tr("readout.emptyYear")}`;
  if (mode === "count") {
    return `${head}${count(pooled.count)}${tr("readout.unit")}${tr("readout.countLine", { total: count(pooled.total), share: share1(pooled.share) })}${thirdLine(view, index)}`;
  }
  const big = `${share1(weighted.share)}${mode === "equal" ? tr("readout.journals", { count: weighted.journalsAveraged! }) : ""}`;
  return `${head}${big}${tr("readout.pairShareLine", { count: count(pooled.count), total: count(pooled.total) })}${thirdLine(view, index)}`;
}

/** 組合的名稱（按鈕、報讀器）：「電子商務 與 AI／資料分析」。 */
function plainName(keys: readonly string[]): string {
  return tr("pairs.plain", { a: topicName(keys[0]!), b: topicName(keys[1]!) });
}

// ── 情境檔換成計數方塊 ─────────────────────────────────────

interface GoldenPairFile {
  params: CubeResponse["params"];
  journals: string[];
  rows: CubeRow[];
  cases: { name: string; as_of: string; journals?: string[]; keys?: string[]; params?: unknown; rows?: unknown; expected: unknown }[];
}

/** 情境檔的主題代號換成頁面上的六個重點主題（顯示名稱只有這幾個代號）。 */
const RENAME: Record<string, string> = { ai: "ai_data_analytics", scm: "supply_chain", sec: "e_commerce" };
const rename = (key: string) => RENAME[key] ?? key;

function readGolden(file: string): GoldenPairFile {
  const path = fileURLToPath(new URL(`../../tests/golden/stats/${file}`, import.meta.url));
  return JSON.parse(readFileSync(path, "utf-8")) as GoldenPairFile;
}

/**
 * 情境檔換成計數方塊：主題代號照 RENAME 換（組合列的兩個代號換完重新照字母順序放 key_a、key_b）、params 照抄、
 * 快照截至時間用第 `at` 個案例的 as_of；`topicRows` 時沒有主題列的格子補每個主題一列「篇數＝total」（v5-pair-ranking 只有組合列、
 * 情境 15 的 isr 沒有主題列；頁面的讀數第三行要主題列，否則 pairShareOfTopics 丟錯、整頁是「沒有載入成功」。
 * 同情境 15 檔 misq 的寫法：主題篇數等於全部篇數，不影響組合的篇數與排序）。
 */
function pairCube(file: string, at: number, topicRows = false): { body: CubeResponse; journals: string[]; golden: GoldenPairFile } {
  const golden = readGolden(file);
  const rows: CubeRow[] = golden.rows.map((row) => {
    if (row.dim === "topic_pair") {
      const [a, b] = [rename(row.key_a!), rename(row.key_b!)].sort();
      return { ...row, key_a: a!, key_b: b! };
    }
    return row.dim === "topic" ? { ...row, key_a: rename(row.key_a!) } : row;
  });
  if (topicRows) {
    const topics = [...new Set(rows.filter((row) => row.dim === "topic_pair").flatMap((row) => [row.key_a!, row.key_b!]))];
    const has = new Set(rows.filter((row) => row.dim === "topic").map((row) => `${row.journal} ${row.year} ${row.key_a}`));
    for (const total of rows.filter((row) => row.dim === "total")) {
      for (const key of topics) if (!has.has(`${total.journal} ${total.year} ${key}`)) rows.push({ ...total, dim: "topic", key_a: key, key_b: null });
    }
  }
  const chosen = golden.cases[at]!;
  return {
    body: { rows, params: golden.params, snapshot: { number: 1, as_of: chosen.as_of } } as CubeResponse,
    journals: chosen.journals ?? golden.journals,
    golden,
  };
}

/** 情境檔的兩個代號換成頁面上的組合（照設定的順序）。 */
function pagePair(keys: readonly string[]): Keys {
  const mapped = keys.map(rename);
  return FOCUS.filter((key) => mapped.includes(key)) as unknown as Keys;
}

// ── 開頁、等畫好 ───────────────────────────────────────────

/** 主題交集讀到資料、右邊畫好（主圖、表格，或整段 0 篇那一句）。 */
async function pairReady(page: Page): Promise<void> {
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "ready");
  await expect(page.locator("[data-trend-pairs]")).toBeVisible();
  await expect(page.locator("[data-trend-pair] :is([data-trend-main-chart] svg, [data-trend-table='detail'], [data-trend-pair-zero])").first()).toBeVisible();
}

async function openPairs(page: Page, query = "", size: { width: number; height: number } = DESKTOP): Promise<void> {
  await page.setViewportSize(size);
  await page.goto(`${TREND_URL}?tab=pair${query === "" ? "" : `&${query}`}`);
  await pairReady(page);
}

const listRows = (page: Page) => page.locator("[data-trend-pair-rows] [data-pair]");
const rowOf = (page: Page, keys: readonly string[]) => page.locator(`[data-trend-pair-rows] [data-pair='${pairKey(keys)}']`);
const readout = (page: Page) => page.locator("[data-trend-readout]");

/** 清單每一列：組合、篇數的字、是不是連結。 */
async function listText(page: Page): Promise<{ pair: string; count: string; link: boolean; pressed: string | null }[]> {
  return listRows(page).evaluateAll((rows) =>
    rows.map((row) => ({
      pair: row.getAttribute("data-pair") ?? "",
      count: (row.lastElementChild?.textContent ?? "").trim(),
      link: row.querySelector("a") !== null,
      pressed: row.querySelector("button")?.getAttribute("aria-pressed") ?? null,
    })),
  );
}

/** 主圖聚焦後按方向鍵，讓讀數從 `from` 走到 `index`。 */
async function moveTo(page: Page, from: number, index: number): Promise<void> {
  const chart = page.locator("[data-trend-main-chart]");
  await chart.focus();
  const key = index < from ? "ArrowLeft" : "ArrowRight";
  for (let step = 0; step < Math.abs(index - from); step += 1) await chart.press(key);
}

/** 讀數走過每一年（從第一年開始），回傳每一年的讀數字與連結數。 */
async function readoutsByYear(page: Page, model: Expected): Promise<{ text: string; links: number }[]> {
  await moveTo(page, model.lastFull, 0);
  const found: { text: string; links: number }[] = [];
  for (let index = 0; index < model.years.years.length; index += 1) {
    if (index > 0) await page.locator("[data-trend-main-chart]").press("ArrowRight");
    await expect(readout(page).locator("> div").first()).toContainText(String(model.years.years[index]));
    found.push({ text: await readoutText(page), links: await readout(page).locator("a").count() });
  }
  return found;
}

function modeQuery(mode: Mode): string {
  return mode === "count" ? "" : mode === "equal" ? "mode=share&weight=equal" : "mode=share";
}

const join = (...parts: string[]) => parts.filter((part) => part !== "").join("&");

// ── 打開主題交集（9.5 第一條） ────────────────────────────────

test("pair tab: the tab bar opens it; the caption, raw counts by default, the 15-row list with its head (pairRanking years), the first one picked, the title with the joining word, the readout's three lines", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(TREND_URL);
  await trendReady(page);
  await page.getByRole("tab", { name: tr("page.pairTab") }).click();
  await pairReady(page);
  expect(searchOf(page).get("tab")).toBe("pair");
  await expect(page.getByRole("tab", { name: tr("page.pairTab") })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("tab", { name: tr("page.topicTab") })).toHaveAttribute("aria-selected", "false");
  const pairs = page.locator("[data-trend-pairs]");
  await expect(pairs.locator("> p").first()).toHaveText(tr("pairs.caption"));
  // 這個分頁預設原始篇數；網址不寫 mode。
  await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  expect(searchOf(page).has("mode")).toBe(false);
  // 清單：表頭「組合」「2024–2026 篇數」（pairRanking 的年份）、15 列，第一名選中。
  const head = page.locator("[data-trend-pair-rows] > div").first();
  const years = VIEW.ranking.years;
  await expect(head).toHaveText(`${tr("pairs.head")}${tr("pairs.years", { from: years[0]!, to: years.at(-1)! })}`);
  await expect(listRows(page)).toHaveCount(15);
  const first = VIEW.ranking.entries[0]!.keys;
  await expect(rowOf(page, first).locator("button")).toHaveAttribute("aria-pressed", "true");
  await expect(listRows(page).locator("button[aria-pressed='true']")).toHaveCount(1);
  await expect(page.locator(`[data-trend-pair='${pairKey(first)}']`)).toBeVisible();
  // 標題「電子商務與AI／資料分析」：報讀器與 axe 讀到「電子商務 與 AI／資料分析」。
  const title = page.locator("[data-trend-pair] h2");
  await expect(title).toHaveAccessibleName(plainName(first));
  expect(((await title.textContent()) ?? "").replace(/\s/g, "")).toBe(`${topicName(first[0])}${tr("pairs.and")}${topicName(first[1])}`.replace(/\s/g, ""));
  // 讀數三行：最近一個完整年度。
  await expect(readout(page).locator("> div")).toHaveCount(3);
  expect(await readoutText(page)).toBe(pairReadout(VIEW, VIEW.model.lastFull, "count"));
  // 右邊有主圖與「展開各期刊」。
  await expect(page.locator("[data-trend-pair] [data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "bars");
  await expect(page.getByRole("button", { name: tr("journals.expand") })).toBeVisible();
});

test("pair title and list look: the joining word is smaller and secondary in the title, dim in the list; the picked row is primary with a 2px gold rule on the left, the others are the reading colour", async ({ page }) => {
  await openPairs(page);
  const secondary = await tokenColor(page, "--color-text-secondary");
  const tertiary = await tokenColor(page, "--color-text-tertiary");
  const primary = await tokenColor(page, "--color-text-primary");
  const reading = await tokenColor(page, "--color-text-reading");
  const gold = await tokenColor(page, "--color-accent-gold");
  const title = page.locator("[data-trend-pair] h2");
  const and = title.locator("span").filter({ hasText: tr("pairs.and") }).first();
  expect(sameRgb(await colorOf(and, "color"), secondary)).toBe(true);
  const size = (locator: Locator) => locator.evaluate((element) => Number.parseFloat(getComputedStyle(element).fontSize));
  expect(await size(and)).toBeLessThan(await size(title));
  const [picked, other] = [VIEW.ranking.entries[0]!.keys, VIEW.ranking.entries[1]!.keys];
  const listAnd = rowOf(page, other).locator("button span").filter({ hasText: tr("pairs.and") }).first();
  expect(sameRgb(await colorOf(listAnd, "color"), tertiary)).toBe(true);
  expect(sameRgb(await colorOf(rowOf(page, picked).locator("button"), "color"), primary)).toBe(true);
  expect(sameRgb(await colorOf(rowOf(page, other).locator("button"), "color"), reading)).toBe(true);
  const rule = rowOf(page, picked).locator(":scope > span[aria-hidden='true']");
  await expect(rule).toHaveCount(1);
  expect(sameRgb(await colorOf(rule, "background-color"), gold)).toBe(true);
  expect((await rule.boundingBox())!.width).toBeCloseTo(2, 1);
  await expect(page.locator("[data-trend-pair-rows] [data-pair] > span[aria-hidden='true']")).toHaveCount(1);
});

test("pair list order is pairRanking (ties in the settings order, 0 last); counts are 'N papers' links, 0 is a dim 0 and not a link", async ({ page }) => {
  await openPairs(page);
  const rows = await listText(page);
  const entries = VIEW.ranking.entries;
  expect(rows.map((row) => row.pair)).toEqual(entries.map((entry) => pairKey(entry.keys)));
  // 這份資料有一樣多的組合（照設定順序）與 0 篇的組合：順序才驗得到。
  const counts = entries.map((entry) => entry.count);
  expect(counts.some((value, at) => value > 0 && value === counts[at + 1])).toBe(true);
  expect(counts.filter((value) => value === 0).length).toBeGreaterThan(1);
  const order = (keys: readonly string[]) => PAIRS.findIndex((pair) => pairKey(pair) === pairKey(keys));
  for (let at = 1; at < entries.length; at += 1) {
    const [before, after] = [entries[at - 1]!, entries[at]!];
    expect(before.count >= after.count, `${pairKey(after.keys)} sorted by count`).toBe(true);
    if (before.count === after.count) expect(order(before.keys), `${pairKey(after.keys)} tie in settings order`).toBeLessThan(order(after.keys));
  }
  const tertiary = await tokenColor(page, "--color-text-tertiary");
  for (const [at, entry] of entries.entries()) {
    const row = rows[at]!;
    if (entry.count === 0) {
      expect(row, pairKey(entry.keys)).toMatchObject({ count: "0", link: false });
      expect(sameRgb(await colorOf(rowOf(page, entry.keys).locator(":scope > :last-child"), "color"), tertiary)).toBe(true);
    } else {
      expect(row, pairKey(entry.keys)).toMatchObject({ count: tr("card.papers", { count: count(entry.count) }), link: true });
    }
    await expect(rowOf(page, entry.keys).locator("button")).toHaveAccessibleName(tr("pairs.pick", { a: topicName(entry.keys[0]), b: topicName(entry.keys[1]) }));
  }
});

test("picking a row: the title, readout and chart switch to that pair, the row is marked, the url writes pair", async ({ page }) => {
  await openPairs(page);
  const other = VIEW.ranking.entries[3]!.keys as Keys;
  await rowOf(page, other).locator("button").click();
  await expect(page.locator(`[data-trend-pair='${pairKey(other)}']`)).toBeVisible();
  await expect(rowOf(page, other).locator("button")).toHaveAttribute("aria-pressed", "true");
  await expect(rowOf(page, VIEW.ranking.entries[0]!.keys).locator("button")).toHaveAttribute("aria-pressed", "false");
  expect(searchOf(page).get("pair")).toBe(pairKey(other));
  const view = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", other);
  await expect(readout(page)).toHaveText(pairReadout(view, view.model.lastFull, "count"));
  await expect(page.locator("[data-trend-pair] h2")).toHaveAccessibleName(plainName(other));
});

// ── 讀數第三行、圖與表格逐格相同 ─────────────────────────────

for (const mode of ["count", "pooled", "equal"] as const) {
  test(`readout = table row at every year (${mode}); the third line is pairShareOfTopics; the table has no baseline column; the list count is the table's papers summed over the list years`, async ({ page }) => {
    const view = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, mode === "equal" ? "journal_equal" : "pooled");
    await openPairs(page, modeQuery(mode));
    const readouts = await readoutsByYear(page, view.model);
    readouts.forEach(({ text }, index) => expect(text, `${view.model.years.years[index]}`).toBe(pairReadout(view, index, mode)));
    // 第三行單獨也等於 pairShareOfTopics（最後停在當年度）。
    await expect(page.locator("[data-trend-pair-share]")).toHaveText(thirdLine(view, view.model.current));
    await page.locator("[data-trend-filters]").getByRole("button", { name: tr("view.table"), exact: true }).click();
    await expect(page.locator("[data-trend-table='detail']")).toBeVisible();
    expect(searchOf(page).get("view")).toBe("table");
    const { heads, rows } = await detailColumns(page);
    const shareHead = mode === "equal" ? tr("detail.equalShare") : tr("detail.share");
    const columns =
      mode === "count"
        ? [tr("detail.papers"), tr("detail.share"), tr("detail.allPapers"), tr("detail.withAbstract")]
        : [shareHead, tr("detail.papers"), tr("detail.allPapers"), tr("detail.withAbstract")];
    expect(heads).toEqual([tr("detail.year"), ...columns]);
    expect(heads).not.toContain(tr("detail.baseline"));
    rows.forEach((row, index) => {
      const pooled = view.pooled.points[index]!;
      const weighted = view.weighted.points[index]!;
      const year = view.model.years.years[index]!;
      expect(row[tr("detail.papers")], `${year} papers`).toBe(count(pooled.count));
      expect(row[tr("detail.allPapers")], `${year} total`).toBe(count(pooled.total));
      expect(row[shareHead], `${year} share`).toBe(share1(mode === "equal" ? weighted.share : pooled.share));
      expect(row[tr("detail.withAbstract")], `${year} abstracts`).toBe(percent(view.model.coverage[index]!.ratio));
      // 讀數換到這一年的字 = 表格這一列（逐字）。
      const text =
        row[shareHead] === DASH
          ? `${yearText(view.model, index)}${tr("readout.emptyYear")}`
          : mode === "count"
            ? `${yearText(view.model, index)}${row[tr("detail.papers")]}${tr("readout.unit")}${tr("readout.countLine", { total: row[tr("detail.allPapers")]!, share: row[tr("detail.share")]! })}${thirdLine(view, index)}`
            : `${yearText(view.model, index)}${row[shareHead]}${mode === "equal" ? tr("readout.journals", { count: weighted.journalsAveraged! }) : ""}${tr("readout.pairShareLine", { count: row[tr("detail.papers")]!, total: row[tr("detail.allPapers")]! })}${thirdLine(view, index)}`;
      expect(readouts[index]!.text, `${year}: readout = table row`).toBe(text);
    });
    // 清單上這個組合的篇數 = 表格那幾年的篇數加起來。
    const sum = view.ranking.years.reduce((total, year) => total + Number((rows[view.model.years.years.indexOf(year)]![tr("detail.papers")] ?? "").replace(/,/g, "")), 0);
    await expect(rowOf(page, view.keys).locator(":scope > :last-child")).toHaveText(tr("card.papers", { count: count(sum) }));
    // 表格下面沒有對照那一行。
    await expect(page.locator("[data-trend-reference]")).toHaveCount(0);
  });
}

test("topic_empty_year in the fixture: with MISQ only, the readout's third line says the year had no papers of that topic (never 0%)", async ({ page }) => {
  const view = pairView(TREND_CUBE_FIXTURE, ["misq"]);
  const empty = view.shares.flatMap((year, index) => year.sides.filter((side) => side.reason === "topic_empty_year").map(() => index));
  expect(empty.length).toBeGreaterThan(0);
  await openPairs(page, `journal=misq&pair=${pairKey(view.keys)}`);
  const readouts = await readoutsByYear(page, view.model);
  for (const index of empty) {
    expect(readouts[index]!.text).toBe(pairReadout(view, index, "count"));
    const side = view.shares[index]!.sides.find((entry) => entry.reason === "topic_empty_year")!;
    expect(readouts[index]!.text).toContain(tr("readout.pairSideEmpty", { topic: spacedName(side.key) }));
    expect(readouts[index]!.text).not.toContain(tr("readout.pairSide", { topic: spacedName(side.key), share: share1(0) }));
  }
});

for (const mode of ["count", "pooled"] as const) {
  test(`by journal on the pair tab (${mode}): one journal picked, every readout year = the journal row = the zoomed table; cells from trendSeries of that journal; 0 is not a link`, async ({ page, apiMock }) => {
    const journal = "misq";
    // trend-cube.json 的 misq 每一年都有論文：拿掉它 2017 年的列，「那一年沒有論文」那一格才驗得到（tests4 U2）。
    // 不拿 2019：那是這個組合唯一一個 topic_empty_year 的年，讀數第三行要留著驗。
    const body = { ...TREND_CUBE_FIXTURE, rows: TREND_CUBE_FIXTURE.rows.filter((row) => !(row.journal === journal && row.year === 2017)) } as CubeResponse;
    apiMock.cubeBody = body;
    const view = pairView(body, [journal]);
    // 第一名（misq 那一份）：有「有論文、這個組合 0 篇」的年。
    await openPairs(page, join(`journal=${journal}`, modeQuery(mode), "by_journal=true"));
    const cells = await journalCells(page, journal);
    expect(cells).toHaveLength(view.model.years.years.length);
    expect(cells.some((cell) => cell.number === "0" || cell.link === null)).toBe(true);
    const readouts = await readoutsByYear(page, view.model);
    await page.locator("[data-trend-filters]").getByRole("button", { name: tr("view.table"), exact: true }).click();
    const { rows } = await detailColumns(page);
    expect(await journalCells(page, journal)).toEqual(cells);
    const series = trendSeries(body.rows, body.params, [journal], body.snapshot!.as_of, { dim: "topic_pair", keys: view.keys }, "pooled");
    // 下面兩個分支都真的跑得到：這一本有「那一年沒有論文」與「有論文、這個組合 0 篇」的年（tests4 U2）。
    expect(series.points.some((point) => point.total === 0)).toBe(true);
    expect(series.points.some((point) => point.total > 0 && point.count === 0)).toBe(true);
    expect(view.shares.some((year) => year.sides.some((side) => side.reason === "topic_empty_year"))).toBe(true);
    cells.forEach((cell, index) => {
      const point = series.points[index]!;
      const year = view.model.years.years[index]!;
      const papers = rows[index]![tr("detail.papers")]!;
      if (point.total === 0) {
        expect(cell, `${year}: empty`).toEqual({ number: DASH, link: null, ring: false });
        return;
      }
      expect(papers, `${year}: table`).toBe(count(point.count));
      if (point.count === 0) {
        expect(cell.link, `${year}: 0 is not a link`).toBeNull();
        expect(cell.number, `${year}: 0`).toBe("0");
      } else {
        expect(cell.link, `${year}: link`).toBe(papers);
        if (mode === "pooled") expect(cell.number, `${year}: share number`).toBe(share1(point.share).replace(/%$/, ""));
      }
      expect(readouts[index]!.text, `${year}: readout`).toBe(pairReadout(view, index, mode));
    });
  });
}

test("raw counts on the pair tab draw no reference ticks and no legend line, chart and table; share and raw counts both have the by-journal button", async ({ page }) => {
  await openPairs(page);
  await expect(page.locator("[data-trend-main-chart] [data-chart-references]")).toHaveCount(0);
  await expect(page.locator("[data-trend-reference]")).toHaveCount(0);
  await expect(page.locator("[data-trend-main-chart] svg").getByText(tr("ref.chartLine1"), { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: tr("ref.why") })).toHaveCount(0);
  await openPairs(page, "view=table");
  await expect(page.locator("[data-trend-reference]")).toHaveCount(0);
  await openPairs(page, "mode=share");
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "line");
  await expect(page.getByRole("button", { name: tr("journals.expand") })).toBeVisible();
});

/** 主圖左邊的刻度字（0、一半、最上面；占比的線圖後面還有一個靠右對齊的「到 11/12」，不算）。 */
async function axisLabels(page: Page): Promise<string[]> {
  return (await page.locator("[data-trend-main-chart] svg text[text-anchor='end']").allTextContents()).slice(0, 3);
}

test("vertical axis floor: raw counts reach at least 10, share at least 2%, even when every year is smaller", async ({ page }) => {
  const max = Math.max(...VIEW.pooled.points.map((point) => point.count));
  const maxShare = Math.max(...VIEW.pooled.points.map((point) => point.share ?? 0));
  expect(max).toBeLessThan(10);
  expect(maxShare).toBeLessThan(0.02);
  // 篇數最多只有 2 篇的組合（第一名最多 8 篇，刻度本來就會到 10，驗不出下限）。
  const small = VIEW.ranking.entries.map((entry) => pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", entry.keys as Keys)).find((view) => {
    const most = Math.max(...view.pooled.points.map((point) => point.count));
    return most > 0 && most <= 2;
  })!;
  for (const query of ["", `pair=${pairKey(small.keys)}`]) {
    await openPairs(page, query);
    const counts = await axisLabels(page);
    expect(counts).toHaveLength(3);
    expect(Number(counts.at(-1)!.replace(/,/g, "")), query).toBeGreaterThanOrEqual(10);
  }
  await openPairs(page, "mode=share");
  const shares = await axisLabels(page);
  expect(shares).toHaveLength(3);
  expect(shares.at(-1)!.endsWith("%")).toBe(true);
  expect(Number.parseFloat(shares.at(-1)!)).toBeGreaterThanOrEqual(2);
});

test("main chart dots and bars are not links: a click only moves the readout year, the url stays", async ({ page }) => {
  for (const query of ["", "mode=share"]) {
    await openPairs(page, query);
    await expect(page.locator("[data-trend-main-chart] a")).toHaveCount(0);
    const before = page.url();
    const year = VIEW.model.years.years[2]!;
    const { x, y } = await yearCenter(page, year);
    await page.mouse.click(x, y);
    await expect(readout(page).locator("> div").first()).toContainText(String(year));
    await expect(page.locator("[data-trend-main-chart] svg line[data-chart-selected]")).toHaveCount(1);
    expect(page.url()).toBe(before);
  }
});

// ── 整段期間 0 篇（State Patterns「主題交集：整段期間沒有這個組合」） ─────────────

test("state: a pair with no papers in the whole period — no chart, no readout, no by-journal; the sentence names all N journals or the picked ones and the year span", async ({ page }) => {
  const zero = { keys: ZERO };
  const years = VIEW.model.years.years;
  await openPairs(page);
  await rowOf(page, zero.keys).locator("button").click();
  const focus = page.locator(`[data-trend-pair='${pairKey(zero.keys)}']`);
  await expect(focus.locator("[data-trend-pair-zero]")).toHaveText(tr("pairs.zeroAll", { count: ALL_JOURNALS.length, from: years[0]!, to: years.at(-1)! }));
  await expect(focus.locator("h2")).toHaveAccessibleName(plainName(zero.keys));
  await expect(focus.locator("[data-trend-main-chart], [data-trend-readout], [data-trend-table]")).toHaveCount(0);
  await expect(page.getByRole("button", { name: tr("journals.expand") })).toHaveCount(0);
  // 表格也一樣只寫那一句。
  await openPairs(page, `pair=${pairKey(zero.keys)}&view=table`);
  await expect(page.locator("[data-trend-pair-zero]")).toBeVisible();
  await expect(page.locator("[data-trend-table]")).toHaveCount(0);
  // 沒選滿：「選的這 2 本期刊…」。
  const some = ["misq", "isr"];
  await openPairs(page, `journal=${some.join(",")}&pair=${pairKey(zero.keys)}`);
  await expect(page.locator("[data-trend-pair-zero]")).toHaveText(tr("pairs.zeroSome", { count: some.length, from: years[0]!, to: years.at(-1)! }));
});

// ── 篇數連結（9.5 第五條；Story 3.20 topic_match=all） ─────────────────────

interface PairLanding {
  journal: string | null;
  from: number;
  to: number;
  topic: string | null;
}

async function expectPairLanding(page: Page, link: Locator, want: PairLanding, what: string): Promise<void> {
  const href = await link.getAttribute("href");
  const url = new URL(href!, MEMBER.baseURL);
  expect(url.pathname, what).toBe("/search");
  expect(url.searchParams.get("journal"), `${what}: journal`).toBe(want.journal);
  expect(url.searchParams.get("from"), `${what}: from`).toBe(String(want.from));
  expect(url.searchParams.get("to"), `${what}: to`).toBe(String(want.to));
  expect(url.searchParams.get("topic"), `${what}: topic`).toBe(want.topic);
  expect(url.searchParams.get("topic_match"), `${what}: topic_match`).toBe(want.topic !== null && want.topic.includes(",") ? "all" : null);
  await link.click();
  await expect(page).toHaveURL(url.href);
  await expect(page.locator("main h1")).toHaveText(tr("search.page.title", {}, "search"));
  await page.goBack();
  await pairReady(page);
}

test("count links land on search with both topics and topic_match=all: the list (three years), the readout (count and share), the table (papers, all papers), by journal", async ({ page }) => {
  const keys = VIEW.keys;
  const both = pairKey(keys);
  const year = VIEW.model.years.years[VIEW.model.lastFull]!;
  const [from, to] = [VIEW.ranking.years[0]!, VIEW.ranking.years.at(-1)!];
  await openPairs(page);
  await expectPairLanding(page, rowOf(page, keys).locator("a"), { journal: null, from, to, topic: both }, "list");
  await expectPairLanding(page, readout(page).locator("a").first(), { journal: null, from: year, to: year, topic: both }, "readout count: big number");
  await expectPairLanding(page, readout(page).locator("a").last(), { journal: null, from: year, to: year, topic: null }, "readout count: total");
  await expect(page.locator("[data-trend-pair-share] a")).toHaveCount(0);
  await openPairs(page, "mode=share");
  await expectPairLanding(page, readout(page).locator("a").first(), { journal: null, from: year, to: year, topic: both }, "readout share: pair count");
  await expectPairLanding(page, readout(page).locator("a").last(), { journal: null, from: year, to: year, topic: null }, "readout share: total");
  const some = ["misq", "isr"];
  await openPairs(page, `journal=${some.join(",")}&pair=${both}&view=table`);
  const { heads } = await detailColumns(page);
  const view = pairView(TREND_CUBE_FIXTURE, some, "pooled", keys);
  const withPapers = view.pooled.points.findIndex((point) => point.count > 0);
  const cellsOf = (index: number) => page.locator("[data-trend-table='detail'] [role=row]").nth(index + 1).locator("[role=rowheader], [role=cell]");
  const listYears = view.ranking.years;
  await expectPairLanding(page, rowOf(page, keys).locator("a"), { journal: some.join(","), from: listYears[0]!, to: listYears.at(-1)!, topic: both }, "list, two journals");
  await expectPairLanding(page, cellsOf(withPapers).nth(heads.indexOf(tr("detail.papers"))).locator("a"), { journal: some.join(","), from: view.model.years.years[withPapers]!, to: view.model.years.years[withPapers]!, topic: both }, "table papers");
  await expectPairLanding(page, cellsOf(0).nth(heads.indexOf(tr("detail.allPapers"))).locator("a"), { journal: some.join(","), from: view.model.years.years[0]!, to: view.model.years.years[0]!, topic: null }, "table all papers");
  // 展開各期刊：只帶那一本。
  const isr = trendSeries(TREND_CUBE_FIXTURE.rows, TREND_CUBE_FIXTURE.params, ["isr"], TREND_CUBE_FIXTURE.snapshot!.as_of, { dim: "topic_pair", keys }, "pooled");
  const at = isr.points.findIndex((point) => point.count > 0);
  await openPairs(page, `pair=${both}&by_journal=true`);
  await expectPairLanding(page, page.locator("[data-trend-table='journals'] [data-journal='isr'] [role=cell]").nth(at).locator("a"), { journal: "isr", from: VIEW.model.years.years[at]!, to: VIEW.model.years.years[at]!, topic: both }, "journal cell");
});

/** 篇數連結：常駐底線（1px、主要文字色 38%、離字 6px）。 */
async function expectCountUnderline(page: Page, link: Locator, what: string): Promise<void> {
  await page.mouse.move(0, 0);
  const primary = await tokenColor(page, "--color-text-primary");
  const style = (property: string) => link.evaluate((element, prop) => getComputedStyle(element).getPropertyValue(prop), property);
  expect(await style("text-decoration-line"), `${what}: underline`).toBe("underline");
  expect(await style("text-decoration-thickness"), `${what}: 1px`).toBe("1px");
  expect(await style("text-underline-offset"), `${what}: 6px`).toBe("6px");
  const rest = await colorOf(link, "text-decoration-color");
  expect(sameRgb(rest, primary), `${what}: primary`).toBe(true);
  expect(Math.abs(rest[3] - 0.38), `${what}: alpha ${rest[3]}`).toBeLessThanOrEqual(0.01);
}

/** 不是連結的字：一路往上到 `stop` 都沒有底線，也不在連結裡。 */
async function expectNoUnderline(target: Locator, stop: string, what: string): Promise<void> {
  await expect(target.locator("a")).toHaveCount(0);
  const lines = await target.evaluate((element, until) => {
    const found: string[] = [];
    for (let node: Element | null = element; node !== null; node = node.parentElement) {
      found.push(`${node.tagName} ${getComputedStyle(node).textDecorationLine}`);
      if (node.matches(until)) break;
    }
    return found;
  }, stop);
  expect(lines.filter((line) => !line.endsWith(" none")), `${what}: ${lines.join(" / ")}`).toEqual([]);
  expect(await target.evaluate((element) => element.closest("a")), `${what}: not inside a link`).toBeNull();
}

test("count links have the resting underline (list, readout, table, by journal); the list's 0, the readout's percentages and the third line have none", async ({ page }) => {
  await openPairs(page, "by_journal=true");
  const keys = VIEW.keys;
  await expectCountUnderline(page, rowOf(page, keys).locator("a"), "list count");
  // 底線也畫在字那一層（同 PR 1 的 LinkText）。
  await expectCountUnderline(page, rowOf(page, keys).locator("a > span"), "list count text");
  await expectCountUnderline(page, readout(page).locator("a").first(), "readout big number");
  await expectCountUnderline(page, readout(page).locator("a").last(), "readout total");
  await expectCountUnderline(page, page.locator("[data-trend-table='journals'] a").first(), "journal cell");
  const zero = VIEW.ranking.entries.find((entry) => entry.count === 0)!;
  await expectNoUnderline(rowOf(page, zero.keys).locator(":scope > :last-child"), "[data-pair]", "list 0");
  await expectNoUnderline(page.locator("[data-trend-pair-share]"), "[data-trend-readout]", "third line");
  await openPairs(page, "mode=share&view=table");
  const detail = page.locator("[data-trend-table='detail']");
  await expectCountUnderline(page, detail.locator("a").first(), "table count");
  const { heads } = await detailColumns(page);
  const row = detail.locator("[role=row]").nth(1).locator("[role=rowheader], [role=cell]");
  await expectNoUnderline(row.nth(heads.indexOf(tr("detail.share"))).locator(".font-mono"), "[role=cell]", "table share");
});

// ── 分頁切換與網址（決定 13） ───────────────────────────────────

test("switching tabs keeps the journals and the weight; mode, view, zoom and by journal go back to each tab's default (pair: raw counts, topic: share)", async ({ page }) => {
  const topic = "ai_data_analytics";
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?journal=misq,isr&weight=equal&mode=count&topic=${topic}&topic_view=table&by_journal=true`);
  await trendReady(page);
  await page.getByRole("tab", { name: tr("page.pairTab") }).click();
  await pairReady(page);
  expect(Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal: "misq,isr", weight: "equal" });
  await expect(page.locator("[data-filter-chip]").first()).toHaveText(tr("journal.some", { count: 2 }));
  await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-trend-table]")).toHaveCount(0);
  // 主題交集換成占比：寫 mode=share；各期刊平均還在。
  await page.getByRole("button", { name: tr("mode.share"), exact: true }).click();
  await expect.poll(() => searchOf(page).get("mode")).toBe("share");
  await expect(page.getByRole("button", { name: tr("weight.equal"), exact: true })).toHaveAttribute("aria-pressed", "true");
  const view = pairView(TREND_CUBE_FIXTURE, ["misq", "isr"], "journal_equal");
  await expect(readout(page)).toHaveText(pairReadout(view, view.model.lastFull, "equal"));
  // 回到主題趨勢：占比（預設）、總覽，期刊與算法留著。
  await page.getByRole("tab", { name: tr("page.topicTab") }).click();
  await trendReady(page);
  expect(Object.fromEntries(searchOf(page))).toEqual({ journal: "misq,isr", weight: "equal" });
  await expect(page.locator("[data-trend-overview]")).toBeVisible();
  await expect(page.getByRole("button", { name: tr("mode.share"), exact: true })).toHaveAttribute("aria-pressed", "true");
});

test("tabs with the keyboard: only the picked tab is in the Tab order; arrow keys, Home and End switch tabs and move focus", async ({ page, browserName }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(TREND_URL);
  await trendReady(page);
  const topicTab = page.getByRole("tab", { name: tr("page.topicTab") });
  const pairTab = page.getByRole("tab", { name: tr("page.pairTab") });
  await expect(topicTab).toHaveAttribute("tabindex", "0");
  await expect(pairTab).toHaveAttribute("tabindex", "-1");
  await fromTop(page);
  await tabTo(page, browserName, topicTab, "topic tab");
  await page.keyboard.press("ArrowRight");
  await pairReady(page);
  await expect(pairTab).toBeFocused();
  await expect(pairTab).toHaveAttribute("aria-selected", "true");
  await expect(pairTab).toHaveAttribute("tabindex", "0");
  expect(searchOf(page).get("tab")).toBe("pair");
  // 分頁面板跟著選中的分頁。
  const panel = await pairTab.getAttribute("aria-controls");
  await expect(page.locator(`[id='${panel}']`)).toHaveAttribute("aria-labelledby", (await pairTab.getAttribute("id"))!);
  await page.keyboard.press("ArrowLeft");
  await trendReady(page);
  await expect(topicTab).toBeFocused();
  await page.keyboard.press("End");
  await pairReady(page);
  await expect(pairTab).toBeFocused();
  await page.keyboard.press("Home");
  await trendReady(page);
  await expect(topicTab).toBeFocused();
  expect(searchOf(page).has("tab")).toBe(false);
  // 下一個 Tab 不經過沒選中的分頁。
  await page.keyboard.press(tabKey(browserName));
  await expect(pairTab).not.toBeFocused();
});

test("url: switch to the pair tab, pick a pair, share, click the readout count, go back — the same view; none of it adds history entries", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${MEMBER.baseURL}/notice`);
  await page.goto(TREND_URL);
  await trendReady(page);
  await page.getByRole("tab", { name: tr("page.pairTab") }).click();
  await pairReady(page);
  const keys = VIEW.ranking.entries[2]!.keys as Keys;
  await rowOf(page, keys).locator("button").click();
  await expect(page.locator(`[data-trend-pair='${pairKey(keys)}']`)).toBeVisible();
  await page.getByRole("button", { name: tr("mode.share"), exact: true }).click();
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "line");
  const before = page.url();
  expect(Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", pair: pairKey(keys), mode: "share" });
  await readout(page).locator("a").first().click();
  await expect(page).toHaveURL(/\/search\?/);
  await page.goBack();
  await expect(page).toHaveURL(before);
  await pairReady(page);
  const view = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", keys);
  await expect(page.locator(`[data-trend-pair='${pairKey(keys)}']`)).toBeVisible();
  await expect(rowOf(page, keys).locator("button")).toHaveAttribute("aria-pressed", "true");
  await expect(readout(page)).toHaveText(pairReadout(view, view.model.lastFull, "pooled"));
  // 重新整理也一樣。
  await page.reload();
  await pairReady(page);
  await expect(readout(page)).toHaveText(pairReadout(view, view.model.lastFull, "pooled"));
  // 換分頁、選組合、換占比都是換掉這一筆：再按返回回到使用須知。
  await page.goBack();
  await expect(page).toHaveURL(`${MEMBER.baseURL}/notice`);
});

test("url: unknown tab and pair values — tab=pairs is the topic tab; a pair that is not two different focus topics picks the first one and leaves the url; a reversed pair is put in the settings order", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize(DESKTOP);
  for (const query of ["tab=pairs", "tab=PAIR", "tab=pair,pair"]) {
    await page.goto(`${TREND_URL}?${query}`);
    await trendReady(page);
    await expect(page.getByRole("tab", { name: tr("page.topicTab") })).toHaveAttribute("aria-selected", "true");
    await expect(page.locator("[data-trend-pairs]")).toHaveCount(0);
    await expect.poll(() => searchOf(page).has("tab"), query).toBe(false);
  }
  const first = pairKey(VIEW.ranking.entries[0]!.keys);
  for (const pair of ["erp,erp", "erp,nope", "platforms,erp", "erp", "erp,supply_chain,e_commerce", "%3Cscript%3E"]) {
    await openPairs(page, `pair=${pair}`);
    await expect(page.locator(`[data-trend-pair='${first}']`), pair).toBeVisible();
    await expect.poll(() => searchOf(page).has("pair"), pair).toBe(false);
  }
  // 反過來寫：認得，照設定順序寫回去。
  const keys = VIEW.ranking.entries[1]!.keys;
  await openPairs(page, `pair=${keys[1]},${keys[0]}`);
  await expect(page.locator(`[data-trend-pair='${pairKey(keys)}']`)).toBeVisible();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(keys));
  // 主題交集不用的參數（topic、topic_view）、這個分頁不認得的 mode=count 拿掉。
  await openPairs(page, "topic=erp&topic_view=table&mode=count");
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair" });
  await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  expect(errors).toEqual([]);
});

// ── 只用鍵盤走一遍（9.5「清單的每一列用 Tab 走得到」） ──────────────────────

test("keyboard only: every list row and its count link in order, Enter picks a row, then the readout links, the chart's arrow keys and the by-journal button", async ({ page, browserName }) => {
  await openPairs(page);
  await fromTop(page);
  const entries = VIEW.ranking.entries;
  await tabTo(page, browserName, rowOf(page, entries[0]!.keys).locator("button"), "first row");
  const pick = entries[2]!.keys;
  for (const [at, entry] of entries.entries()) {
    const row = rowOf(page, entry.keys);
    if (at > 0) await tabNext(page, browserName, row.locator("button"), `row ${pairKey(entry.keys)}`);
    if (pairKey(entry.keys) === pairKey(pick)) {
      await page.keyboard.press("Enter");
      await expect(page.locator(`[data-trend-pair='${pairKey(pick)}']`)).toBeVisible();
      await expect(row.locator("button")).toBeFocused();
      await expect(row.locator("button")).toHaveAttribute("aria-pressed", "true");
    }
    if (entry.count > 0) await tabNext(page, browserName, row.locator("a"), `row ${pairKey(entry.keys)} count`);
  }
  const view = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", pick as Keys);
  const links = readout(page).locator("a");
  await tabNext(page, browserName, links.first(), "readout big number");
  await tabNext(page, browserName, links.last(), "readout total");
  const chart = page.locator("[data-trend-main-chart]");
  await expect(chart).toHaveAccessibleName(tr("focus.chartName", { topic: plainName(pick) }));
  await tabNext(page, browserName, chart, "main chart");
  await page.keyboard.press("ArrowLeft");
  await expect(readout(page)).toHaveText(pairReadout(view, view.model.lastFull - 1, "count"));
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await expect(readout(page)).toHaveText(pairReadout(view, view.model.current, "count"));
  await tabNext(page, browserName, page.getByRole("button", { name: tr("journals.expand") }), "expand journals");
  await page.keyboard.press("Enter");
  await expect(page.locator("[data-trend-table='journals']")).toBeVisible();
  // 1280 寬放得下展開各期刊（epic-9d 決定 8 D）：框不停，直接到第一個篇數連結。
  await tabNext(page, browserName, page.locator("[data-trend-table='journals'] a").first(), "first journal cell link");
});

test("keyboard only, table: after the list the table's count links come next; Enter on one opens search with topic_match=all", async ({ page, browserName }) => {
  await openPairs(page, "view=table");
  await fromTop(page);
  const last = VIEW.ranking.entries.at(-1)!;
  await tabTo(page, browserName, rowOf(page, last.keys).locator("button"), "last row");
  // 第一個連結是第一年的「全部論文」（那一年這個組合 0 篇，不是連結）；再往下走到第一個組合篇數的連結。
  const links = page.locator("[data-trend-table='detail'] a");
  await tabNext(page, browserName, links.first(), "first table link");
  const first = VIEW.pooled.points.findIndex((point) => point.count > 0);
  const { heads } = await detailColumns(page);
  const papers = page.locator("[data-trend-table='detail'] [role=row]").nth(first + 1).locator("[role=rowheader], [role=cell]").nth(heads.indexOf(tr("detail.papers"))).locator("a");
  for (let index = 1; index < first; index += 1) await tabNext(page, browserName, page.locator("[data-trend-table='detail'] [role=row]").nth(index + 1).locator("a").last(), `year ${index} total`);
  await tabNext(page, browserName, papers, "first pair count in the table");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/search\?/);
  expect(searchOf(page).get("topic_match")).toBe("all");
  await page.goBack();
  await pairReady(page);
});

// ── 版面與手機 ───────────────────────────────────────────────

test("left column: 280 at 1231px and below, 320 from 1232px", async ({ page }) => {
  for (const [width, column] of [
    [900, 280],
    [1231, 280],
    [1232, 320],
    [1440, 320],
  ] as const) {
    await openPairs(page, "", { width, height: 900 });
    const box = (await page.locator("[data-trend-pair-list]").boundingBox())!;
    expect(box.width, `${width}px`).toBeCloseTo(column, 0);
    // 右邊的主圖區在清單右邊（兩欄）。
    const right = (await page.locator("[data-trend-pair]").boundingBox())!;
    expect(right.x, `${width}px`).toBeGreaterThan(box.x + box.width);
  }
});

for (const width of [320, 390, 500, 768, 900, 1231, 1232, 1440]) {
  test(`pair tab: no horizontal page scroll at ${width}px (chart, table, share by journal, raw counts by journal)`, async ({ page }) => {
    for (const query of ["", "view=table", "mode=share&by_journal=true", "by_journal=true&view=table"]) {
      await openPairs(page, query, { width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${width}px ${query}`).toBe(width);
    }
  });
}

test("phone: a full-width button under the caption (two names and a caret, no count) opens the list in place; its counts are not links; picking one closes it and focus returns to the button", async ({ page }) => {
  await openPairs(page, "", PHONE);
  await expect(page.locator("[data-trend-pair-list]")).toHaveCount(0);
  const toggle = page.locator("[data-trend-pair-toggle]");
  const first = VIEW.ranking.entries[0]!.keys;
  await expect(toggle).toHaveText(plainName(first));
  await expect(toggle).not.toContainText(tr("readout.unit"));
  await expect(toggle.locator("svg")).toHaveCount(1);
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  const pairs = (await page.locator("[data-trend-pairs]").boundingBox())!;
  const button = (await toggle.boundingBox())!;
  expect(button.width).toBeCloseTo(pairs.width, 0);
  const caption = (await page.locator("[data-trend-pairs] > p").first().boundingBox())!;
  expect(button.y).toBeGreaterThan(caption.y + caption.height);
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  const list = page.locator(`[id='${await toggle.getAttribute("aria-controls")}']`);
  await expect(list).toBeVisible();
  // 原地展開：在按鈕下面、標題上面。
  const listBox = (await list.boundingBox())!;
  const titleBox = (await page.locator("[data-trend-pair] h2").boundingBox())!;
  expect(listBox.y).toBeGreaterThanOrEqual(button.y + button.height);
  expect(listBox.y + listBox.height).toBeLessThanOrEqual(titleBox.y);
  await expect(list.locator("[data-pair]")).toHaveCount(15);
  await expect(list.locator("a")).toHaveCount(0);
  const rows = await listText(page);
  VIEW.ranking.entries.forEach((entry, at) => {
    expect(rows[at]!.pair).toBe(pairKey(entry.keys));
    expect(rows[at]!.count).toBe(entry.count === 0 ? "0" : tr("card.papers", { count: count(entry.count) }));
    expect(rows[at]!.link).toBe(false);
  });
  const pick = VIEW.ranking.entries[4]!.keys;
  await list.locator(`[data-pair='${pairKey(pick)}'] button`).click();
  await expect(list).toHaveCount(0);
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(toggle).toBeFocused();
  await expect(toggle).toHaveText(plainName(pick));
  await expect(page.locator(`[data-trend-pair='${pairKey(pick)}']`)).toBeVisible();
  expect(searchOf(page).get("pair")).toBe(pairKey(pick));
  // 手機的讀數：標題下面三行，篇數是連結。
  const view = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", pick as Keys);
  await expect(readout(page)).toHaveText(pairReadout(view, view.model.lastFull, "count"));
  await expect(readout(page).locator("a")).toHaveCount(2);
  const closedTitle = (await page.locator("[data-trend-pair] h2").boundingBox())!;
  expect((await readout(page).boundingBox())!.y).toBeGreaterThanOrEqual(closedTitle.y + closedTitle.height);
});

test("desktop readout sits under the title, left-aligned (the title can be long)", async ({ page }) => {
  await openPairs(page);
  const title = (await page.locator("[data-trend-pair] h2").boundingBox())!;
  const box = (await readout(page).boundingBox())!;
  expect(box.y).toBeGreaterThanOrEqual(title.y + title.height);
  expect(Math.abs(box.x - title.x)).toBeLessThan(1);
});

// ── 可點範圍與 axe ───────────────────────────────────────────

const INTERACTIVE = "a[href], button, [role=button], [role=tab], summary, input, select, textarea";

/** 看得到的可點元素，可點範圍（連結加上看不見的 ::after）小於 44×44 的（同 trend-interaction.spec.ts）。 */
async function smallTargets(page: Page): Promise<string[]> {
  return page.evaluate((selector) => {
    const px = (value: string) => (value.endsWith("px") ? parseFloat(value) : 0);
    return [...document.querySelectorAll<HTMLElement>(selector)]
      .filter((element) => !element.hasAttribute("data-base-ui-focus-guard") && getComputedStyle(element).visibility !== "hidden")
      .map((element) => {
        const rect = element.getBoundingClientRect();
        const after = getComputedStyle(element, "::after");
        const absolute = after.content !== "none" && after.position === "absolute";
        const width = Math.max(rect.width, absolute ? rect.width - px(after.left) - px(after.right) : 0);
        const height = Math.max(rect.height, absolute ? rect.height - px(after.top) - px(after.bottom) : 0);
        return { element, rect, width, height };
      })
      .filter(({ rect }) => rect.width > 0 && rect.height > 0)
      .filter(({ width, height }) => width < 43.5 || height < 43.5)
      .map(({ element, width, height }) => `${element.outerHTML.slice(0, 90)} ${width.toFixed(1)}×${height.toFixed(1)}`);
  }, INTERACTIVE);
}

/** 兩個可點範圍互相蓋住的（同 trend-interaction.spec.ts 的 P4）。 */
async function overlappingTargets(page: Page): Promise<string[]> {
  return page.evaluate((selector) => {
    const sticky = (element: Element) => {
      for (let node: Element | null = element; node !== null; node = node.parentElement) if (getComputedStyle(node).position === "sticky") return node;
      return null;
    };
    const boxes = [...document.querySelectorAll<HTMLElement>(selector)]
      .filter((element) => !element.hasAttribute("data-base-ui-focus-guard") && getComputedStyle(element).visibility !== "hidden")
      .map((element) => ({ element, rect: element.getBoundingClientRect(), sticky: sticky(element) }))
      .filter(({ rect }) => rect.width > 0 && rect.height > 0);
    const name = (element: HTMLElement) => `${element.tagName.toLowerCase()} "${(element.getAttribute("aria-label") ?? element.textContent ?? "").trim().slice(0, 24)}"`;
    const found: string[] = [];
    for (let i = 0; i < boxes.length; i += 1) {
      for (let j = i + 1; j < boxes.length; j += 1) {
        const a = boxes[i]!;
        const b = boxes[j]!;
        if (a.element.contains(b.element) || b.element.contains(a.element) || a.sticky !== b.sticky) continue;
        const width = Math.min(a.rect.right, b.rect.right) - Math.max(a.rect.left, b.rect.left);
        const height = Math.min(a.rect.bottom, b.rect.bottom) - Math.max(a.rect.top, b.rect.top);
        const detail = a.element.closest("[data-trend-table='detail']") !== null && b.element.closest("[data-trend-table='detail']") !== null;
        if (width > 0.5 && height > (detail ? 2.01 : 0.5)) found.push(`${name(a.element)} × ${name(b.element)} ${width.toFixed(1)}×${height.toFixed(1)}`);
      }
    }
    return found;
  }, INTERACTIVE);
}

async function openPhoneList(page: Page): Promise<void> {
  await page.locator("[data-trend-pair-toggle]").click();
  await expect(page.locator("[data-trend-pairs] [data-pair]")).toHaveCount(15);
}

for (const [name, query, size, list] of [
  ["pair tab", "", DESKTOP, false],
  ["pair tab, table, by journal", "view=table&by_journal=true", DESKTOP, false],
  ["pair tab, share, by journal", "mode=share&by_journal=true", { width: 1000, height: 900 }, false],
  ["phone pair tab, list open", "", PHONE, true],
  ["phone pair tab, by journal", "by_journal=true", PHONE, false],
] as const) {
  test(`pair tab: every clickable thing is at least 44×44 and no two cover each other (${name})`, async ({ page }) => {
    await openPairs(page, query, size);
    if (list) await openPhoneList(page);
    expect(await smallTargets(page)).toEqual([]);
    expect(await overlappingTargets(page)).toEqual([]);
  });
}

/**
 * 表格裡字跑進隔壁格、超出表格右緣的（同 trend-interaction.spec.ts 的 P13）。展開各期刊在左右滑的框裡時只量框裡看得到的格子：
 * 一打開捲到最右（epic-9d 決定 8 D），捲出去的格子在固定的期刊欄下面、或在框的右緣外面，是預期的（Kevin 2026-12-12 准改）。
 */
async function crowdedCells(page: Page, table: string): Promise<string[]> {
  return page.locator(`[data-trend-table='${table}']`).evaluate((element) => {
    const found: string[] = [];
    const edge = element.getBoundingClientRect().right;
    const scroller = element.closest("[data-trend-scroll]")?.getBoundingClientRect() ?? null;
    const textBoxes = (cell: Element) => {
      const boxes: DOMRect[] = [];
      const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
        if ((node.textContent ?? "").trim() === "") continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        boxes.push(...range.getClientRects());
      }
      for (const ring of cell.querySelectorAll("[role=img]")) boxes.push(ring.getBoundingClientRect());
      return boxes;
    };
    for (const row of element.querySelectorAll("[role=row]")) {
      const stuck = row.firstElementChild?.getBoundingClientRect().right ?? -Infinity;
      const cells = [...row.children].map((cell, at) => {
        const boxes = textBoxes(cell);
        if (boxes.length === 0) return null;
        const own = cell.getBoundingClientRect();
        // 框裡看得到：整格在固定的期刊欄右邊、框的右緣左邊（期刊欄本身一定看得到）。
        if (scroller !== null && at > 0 && (own.left < stuck - 0.5 || own.right > scroller.right + 0.5)) return null;
        const right = Math.max(...boxes.map((box) => box.right));
        return {
          text: (cell.textContent ?? "").trim().slice(0, 16),
          left: Math.min(...boxes.map((box) => box.left)),
          right: cell.getAttribute("role") === "rowheader" ? Math.min(own.right, right) : right,
          cell: own.left,
        };
      });
      cells.forEach((a, at) => {
        if (a === null) return;
        if (a.left < a.cell - 0.5) found.push(`left of its cell: ${a.text}`);
        if (a.right > edge + 0.5) found.push(`past the table's right edge: ${a.text}`);
        const next = cells.slice(at + 1).find((cell) => cell !== null);
        if (next !== undefined && next !== null && next.left < a.right - 0.5) found.push(`${a.text} runs into ${next.text}`);
      });
    }
    return found;
  });
}

for (const width of [1000, 1231, 1232, 1440]) {
  test(`pair tab: at ${width}px no table cell runs into its neighbour (table; by journal share and raw counts)`, async ({ page }) => {
    for (const [query, table] of [
      ["view=table", "detail"],
      ["mode=share&view=table", "detail"],
      ["mode=share&by_journal=true", "journals"],
      ["by_journal=true", "journals"],
    ] as const) {
      await openPairs(page, query, { width, height: 900 });
      expect(await crowdedCells(page, table), query).toEqual([]);
    }
  });
}

async function axe(page: Page): Promise<string[]> {
  await page.waitForFunction(() => document.getAnimations().every((animation) => animation.playState !== "running"));
  const results = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(AXE_TAGS).exclude("[data-base-ui-focus-guard]").analyze();
  return results.violations.map((violation) => `${violation.id}: ${violation.help} ${violation.nodes.map((node) => node.html.slice(0, 120)).join(" | ")}`);
}

for (const [name, query, size, list] of [
  ["pair tab default", "", DESKTOP, false],
  ["pair tab share", "mode=share", DESKTOP, false],
  ["pair tab table", "view=table", DESKTOP, false],
  ["pair tab by journal", "by_journal=true", DESKTOP, false],
  ["pair tab share table by journal, equal", "mode=share&weight=equal&view=table&by_journal=true", DESKTOP, false],
  ["pair tab zero pair", `pair=${pairKey(ZERO)}`, DESKTOP, false],
  ["phone pair tab", "", PHONE, false],
  ["phone pair list open", "", PHONE, true],
] as const) {
  test(`axe: ${name}`, async ({ page }) => {
    await openPairs(page, query, size);
    if (list) await openPhoneList(page);
    expect(await axe(page)).toEqual([]);
  });
}

// ── State Patterns「5. 趨勢」在主題交集分頁 ──────────────────────────

test("state (pair tab): no journal picked — the message and its button bring all back, staying on the pair tab", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?tab=pair&journal=none`);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "ready");
  await expect(page.locator("[data-filter-chip]").first()).toHaveText(tr("journal.some", { count: 0 }));
  const message = page.getByRole("status").filter({ hasText: tr("state.noJournals") });
  await expect(message).toBeVisible();
  await expect(page.locator("[data-trend-pairs]")).toHaveCount(0);
  await expect(page.getByRole("tab", { name: tr("page.pairTab") })).toHaveAttribute("aria-selected", "true");
  await message.getByRole("button", { name: tr("state.selectAll", { count: ALL_JOURNALS.length }) }).click();
  await pairReady(page);
  expect(Object.fromEntries(searchOf(page))).toEqual({ tab: "pair" });
});

test("state (pair tab): no papers for the picked journal — every row is 0, axes drawn with no bars, the no-papers message wins over the zero-pair sentence", async ({ page }) => {
  const view = pairView(TREND_CUBE_FIXTURE, ["jes"]);
  expect(view.pooled.reason).toBe("no_papers");
  for (const query of ["journal=jes", "journal=jes&mode=share"]) {
    await openPairs(page, query);
    const rows = await listText(page);
    expect(rows.every((row) => row.count === "0" && !row.link)).toBe(true);
    const chart = page.locator("[data-trend-main-chart] svg");
    await expect(chart.locator("line")).not.toHaveCount(0);
    await expect(chart.locator("path, circle, rect")).toHaveCount(0);
    await expect(page.getByRole("status").filter({ hasText: tr("state.noPapers") })).toBeVisible();
    await expect(page.locator("[data-trend-pair-zero], [data-trend-readout]")).toHaveCount(0);
  }
});

test("state (pair tab): loading — the filter bar with raw counts picked, the chart area is axes and grid only, the footer only has the caution line", async ({ page, apiMock }) => {
  const [cubeGate, release] = gate();
  apiMock.cubeGate = cubeGate;
  try {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${TREND_URL}?tab=pair`);
    const skeleton = page.getByRole("status", { name: tr("state.loading") });
    await expect(skeleton).toBeVisible();
    await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "loading");
    await expect(page.getByRole("tab", { name: tr("page.pairTab") })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(skeleton.locator("svg line")).toHaveCount(3);
    await expect(skeleton.locator("svg path, svg circle, svg rect")).toHaveCount(0);
    await expect(page.locator("[data-trend-pairs]")).toHaveCount(0);
    await expect(page.locator("[data-trend-notes] p")).toHaveText([tr("notes.caution")]);
  } finally {
    release();
  }
  await pairReady(page);
});

test("state (pair tab): error — the load-failed message and retry, the filter bar stays on raw counts; retry shows the pair tab; signed out goes to login and back to the same url", async ({ page, apiMock }) => {
  apiMock.cube = "failed";
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?tab=pair`);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "error");
  await expect(page.getByRole("alert").filter({ hasText: tr("states.loadFailed.message", {}, "common") })).toBeVisible();
  await expect(page.locator("[data-trend-filters]")).toBeVisible();
  await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-trend-pairs], [data-trend-notes]")).toHaveCount(0);
  apiMock.cube = "ok";
  await page.getByRole("button", { name: tr("states.loadFailed.action", {}, "common") }).click();
  await pairReady(page);
  apiMock.cube = "expired";
  const keys = pairKey(VIEW.ranking.entries[1]!.keys);
  await page.goto(`${TREND_URL}?tab=pair&pair=${keys}&mode=share`);
  await expect(page).toHaveURL(/\/login\?/);
  const next = new URL(new URL(page.url()).searchParams.get("next")!, MEMBER.baseURL);
  expect(next.pathname).toBe("/trend");
  expect(Object.fromEntries(next.searchParams)).toEqual({ tab: "pair", pair: keys, mode: "share" });
});

test("state (pair tab): the current year — dashed last segment and a hollow dot, outline-only last bar, the cut-off date under the year, the footer line", async ({ page }) => {
  const model = VIEW.model;
  await openPairs(page, "mode=share");
  const svg = page.locator("[data-trend-main-chart] svg");
  await expect(svg.locator("path[stroke-dasharray]")).toHaveCount(1);
  const background = await tokenColor(page, "--color-background");
  const white = await tokenColor(page, "--color-data-white");
  const dots = svg.locator("circle");
  expect(sameRgb(await colorOf(dots.last(), "fill"), background)).toBe(true);
  expect(sameRgb(await colorOf(dots.first(), "fill"), white)).toBe(true);
  await expect(svg.getByText(tr("axis.partial", { date: model.partial }), { exact: true })).toHaveCount(1);
  await openPairs(page);
  const bars = page.locator("[data-trend-main-chart] svg rect");
  const drawn = VIEW.pooled.points.filter((point) => point.share !== null).length;
  await expect(bars).toHaveCount(drawn);
  expect(await bars.last().getAttribute("fill")).toBe("none");
  expect(await bars.last().getAttribute("stroke-dasharray")).toBe("3 3");
  const [, month, day] = model.years.asOfDate.split("-");
  await expect(page.locator("[data-trend-notes] p").first()).toHaveText(tr("notes.partialIncluded", { year: model.years.currentYear, month: Number(month), day: Number(day) }));
});

test("state (pair tab): an empty year (golden scenario 15, the pair version of 3) — the line breaks, no dot or bar there, the readout says no papers that year with no third line, the table writes – and 0", async ({ page, apiMock }) => {
  const { body, journals } = pairCube("trend-15-topic-pair.json", 0);
  apiMock.cubeBody = body;
  const keys = pagePair(["ai", "erp"]);
  const view = pairView(body, journals, "pooled", keys);
  expect(view.ranking.entries[0]!.keys).toEqual(keys);
  const empty = view.pooled.points.findIndex((point, index) => index < view.model.current && point.share === null);
  expect(view.model.years.years[empty]).toBe(2022);
  const query = journalQuery(journals);
  await openPairs(page, join(query, "mode=share"));
  const svg = page.locator("[data-trend-main-chart] svg");
  const drawn = view.pooled.points.filter((point) => point.share !== null).length;
  await expect(svg.locator("circle")).toHaveCount(drawn);
  // 線在空年斷開：完整年度的實線分成兩段（空年前、空年後）。
  await expect(svg.locator("path:not([stroke-dasharray])")).toHaveCount(2);
  const readouts = await readoutsByYear(page, view.model);
  expect(readouts[empty]).toEqual({ text: `${view.model.years.years[empty]}${tr("readout.emptyYear")}`, links: 0 });
  readouts.forEach(({ text }, index) => expect(text, `${view.model.years.years[index]}`).toBe(pairReadout(view, index, "pooled")));
  await moveTo(page, view.model.current, empty);
  await expect(readout(page)).toHaveText(`${view.model.years.years[empty]}${tr("readout.emptyYear")}`);
  await expect(page.locator("[data-trend-pair-share]")).toHaveCount(0);
  await openPairs(page, query);
  await expect(page.locator("[data-trend-main-chart] svg rect")).toHaveCount(drawn);
  await openPairs(page, join(query, "view=table"));
  const { rows } = await detailColumns(page);
  expect(rows[empty]).toMatchObject({ [tr("detail.papers")]: "0", [tr("detail.share")]: DASH, [tr("detail.withAbstract")]: DASH });
  await expect(page.locator("[data-trend-table='detail'] [role=row]").nth(empty + 1).locator("a")).toHaveCount(0);
});

test("state (pair tab): current year past the cutoff but the picked journal has no paper yet (golden scenario 15, the pair version of 9) — the footer line, no dashed segment, the list years end last year", async ({ page, apiMock }) => {
  // 情境 15 只有 misq 有主題列（isr 的組合列沒有對應的主題列，讀數第三行會丟錯）：補「主題篇數＝全部」的列。
  const { body, journals } = pairCube("trend-15-topic-pair.json", 3, true);
  apiMock.cubeBody = body;
  const view = pairView(body, journals);
  expect(view.model.years.currentYearStatus).toBe("current_year_empty");
  expect(view.keys).toEqual(pagePair(["ai", "erp"]));
  await openPairs(page, join(journalQuery(journals), "mode=share"));
  const [, month, day] = view.model.years.asOfDate.split("-");
  await expect(page.locator("[data-trend-notes] p").first()).toHaveText(tr("notes.partialCurrentEmpty", { year: view.model.years.currentYear, month: Number(month), day: Number(day) }));
  await expect(page.locator("[data-trend-main-chart] svg path[stroke-dasharray]")).toHaveCount(0);
  await expect(page.locator("[data-trend-pair-rows] > div").first()).toHaveText(
    `${tr("pairs.head")}${tr("pairs.years", { from: view.ranking.years[0]!, to: view.ranking.years.at(-1)! })}`,
  );
  expect(view.ranking.years.at(-1)).toBe(view.model.years.currentYear - 1);
  expect(await readoutText(page)).toBe(pairReadout(view, view.model.lastFull, "pooled"));
});

test("state (pair tab): papers with a later publication year (golden scenario 18) — the later-papers line under the pair tab too", async ({ page, apiMock }) => {
  const { body } = goldenCube("trend-18-later-papers.json");
  apiMock.cubeBody = body;
  const journals = ["misq"];
  const model = expectedModel(body, journals);
  expect(model.later).not.toBeNull();
  await openPairs(page, journalQuery(journals));
  await expect(page.locator("[data-trend-later]")).toHaveText(tr("notes.laterOne", { count: count(model.later!.count), year: model.later!.earliestYear }));
});

// ── 情境檔餵進畫面（9.5「ADR-0011 情境 15 與 v5-pair-share、v5-pair-ranking 在畫面上各有一個測試」） ─────────

test("golden v5-pair-share: every case that can be put on screen (0–5 and 9; 6–8 are error cases), journals from the file — the readout's third line at every year equals the file's expected shares (sides in the page's order), raw counts and share; topic_empty_year and the empty year written out; case 4 has no pair paper, the zero sentence", async ({ page, apiMock }) => {
  const golden = readGolden("v5-pair-share.json");
  type Side = { key: string; share: number | null; reason: string | null };
  type Year = { year: number; total: number; pairCount: number; sides: Side[] };
  // 丟錯的案例（keys 一樣、篇數對不起來）畫面上做不出來：stats 丟錯，不是這個畫面要顯示的東西。
  const cases = golden.cases.flatMap((entry, at) => ("error" in entry ? [] : [at]));
  expect(cases).toEqual([0, 1, 2, 3, 4, 5, 9]);
  for (const at of cases) {
    const { body: fileBody, journals: listed } = pairCube("v5-pair-share.json", at);
    const own = golden.cases[at]!.rows as CubeRow[] | undefined;
    // 案例自己帶列（案例 9）：用它的列（主題代號照 RENAME 換、組合的兩個代號重新照字母順序放，同 pairCube）。
    const renameRow = (row: CubeRow): CubeRow => {
      if (row.dim === "topic") return { ...row, key_a: rename(row.key_a!) };
      if (row.dim !== "topic_pair") return row;
      const [a, b] = [rename(row.key_a!), rename(row.key_b!)].sort();
      return { ...row, key_a: a!, key_b: b! };
    };
    const body = own === undefined ? fileBody : ({ ...fileBody, rows: own.map(renameRow) } as CubeResponse);
    apiMock.cubeBody = body;
    const chosen = [...new Set(listed)];
    const want = golden.cases[at]!.expected as Year[];
    const keys = pagePair(golden.cases[at]!.keys!);
    const view = pairView(body, chosen, "pooled", keys);
    // 清單第一名不寫進網址（Q2）；其他用網址選。
    const first = pairKey(view.ranking.entries[0]!.keys) === pairKey(keys);
    const query = join(journalQuery(chosen), first ? "" : `pair=${pairKey(keys)}`);
    expect(view.model.years.years, `case ${at}: years`).toEqual(want.map((year) => year.year));
    if (want.every((year) => year.pairCount === 0)) {
      // 整段期間沒有這個組合：右邊只寫那一句（沒有讀數）。
      await openPairs(page, query);
      await expect(page.locator(`[data-trend-pair='${pairKey(keys)}'] [data-trend-pair-zero]`), `case ${at}`).toHaveText(
        tr("pairs.zeroSome", { count: chosen.length, from: want[0]!.year, to: want.at(-1)!.year }),
      );
      await expect(page.locator("[data-trend-readout]")).toHaveCount(0);
      continue;
    }
    for (const mode of ["count", "pooled"] as const) {
      await openPairs(page, join(query, modeQuery(mode)));
      const readouts = await readoutsByYear(page, view.model);
      want.forEach((year, index) => {
        expect(view.model.years.years[index]).toBe(year.year);
        const sides = keys.map((key) => year.sides.find((side) => rename(side.key) === key)!);
        if (sides.every((side) => side.reason === "empty_year")) {
          expect(readouts[index]!.text, `case ${at} ${mode} ${year.year}: empty year`).toBe(`${yearText(view.model, index)}${tr("readout.emptyYear")}`);
          return;
        }
        const [left, right] = sides.map((side) =>
          side.share === null
            ? tr("readout.pairSideEmpty", { topic: spacedName(rename(side.key)) })
            : tr("readout.pairSide", { topic: spacedName(rename(side.key)), share: share1(side.share) }),
        );
        expect(readouts[index]!.text.endsWith(tr("readout.pairLine", { first: left!, second: right! })), `case ${at} ${mode} ${year.year}: ${readouts[index]!.text}`).toBe(true);
        expect(readouts[index]!.text, `case ${at} ${mode} ${year.year}`).toBe(pairReadout(view, index, mode));
      });
    }
  }
  // 畫在畫面上的案例裡有 topic_empty_year 的年（那一年有論文、第三行寫那一句；案例 0～3、5 都有），上面占比與原始篇數都走過。
  const drawn = cases.filter((at) => (golden.cases[at]!.expected as Year[]).some((year) => year.pairCount > 0));
  expect(drawn.filter((at) => (golden.cases[at]!.expected as Year[]).some((year) => year.total > 0 && year.sides.some((side) => side.reason === "topic_empty_year")))).toEqual([0, 1, 2, 3, 5]);
});

test("golden v5-pair-ranking: for cases A–E the list on screen is pairRanking over the 15 pairs; its non-zero rows, counts and head years are the file's expected entries", async ({ page, apiMock }) => {
  for (const at of [0, 1, 2, 3, 4]) {
    const { body, journals, golden } = pairCube("v5-pair-ranking.json", at, true);
    apiMock.cubeBody = body;
    const want = golden.cases[at]!.expected as { years: number[]; entries: { keys: string[]; count: number }[] };
    const view = pairView(body, journals);
    await openPairs(page, journalQuery(journals));
    const rows = await listText(page);
    expect(rows.map((row) => row.pair), golden.cases[at]!.name).toEqual(view.ranking.entries.map((entry) => pairKey(entry.keys)));
    const nonZero = want.entries.filter((entry) => entry.count > 0);
    expect(rows.slice(0, nonZero.length).map((row) => [row.pair, row.count]), golden.cases[at]!.name).toEqual(
      nonZero.map((entry) => [pairKey(pagePair(entry.keys)), tr("card.papers", { count: count(entry.count) })]),
    );
    expect(rows.slice(nonZero.length).every((row) => row.count === "0" && !row.link), golden.cases[at]!.name).toBe(true);
    await expect(page.locator("[data-trend-pair-rows] > div").first()).toHaveText(`${tr("pairs.head")}${tr("pairs.years", { from: want.years[0]!, to: want.years.at(-1)! })}`);
    // 第一名選中。
    await expect(rowOf(page, view.ranking.entries[0]!.keys).locator("button")).toHaveAttribute("aria-pressed", "true");
  }
});

test("golden scenario 15 (the pair version of 3): the list count is the pair's papers over the growth years, the table equals trendSeries of the pair", async ({ page, apiMock }) => {
  const { body, journals, golden } = pairCube("trend-15-topic-pair.json", 1);
  apiMock.cubeBody = body;
  const keys = pagePair(["ai", "erp"]);
  const view = pairView(body, journals, "pooled", keys);
  const series = golden.cases[1]!.expected as { points: { year: number; count: number; total: number; share: number | null }[] };
  await openPairs(page, join(journalQuery(journals), "view=table"));
  const { rows } = await detailColumns(page);
  series.points.forEach((point, index) => {
    expect(rows[index]![tr("detail.year")]!.startsWith(String(point.year))).toBe(true);
    expect(rows[index]![tr("detail.papers")]).toBe(count(point.count));
    expect(rows[index]![tr("detail.allPapers")]).toBe(count(point.total));
    expect(rows[index]![tr("detail.share")]).toBe(share1(point.share));
  });
  const growthYears = (golden.cases[0]!.expected as { later: { years: number[] } }[])[0]!.later.years;
  expect(view.ranking.years).toEqual(growthYears);
  const sum = series.points.filter((point) => growthYears.includes(point.year)).reduce((total, point) => total + point.count, 0);
  await expect(rowOf(page, keys).locator(":scope > :last-child")).toHaveText(tr("card.papers", { count: count(sum) }));
});

// ── 截圖（9.5「截圖寬度沿用既有的」：1440、1000、500） ─────────────────────

for (const [name, query] of [
  ["pairs", ""],
  ["pairs-table", "view=table"],
] as const) {
  for (const width of [1440, 1000, 500]) {
    test(`trend screenshot: ${name} at ${width}px`, async ({ page, browserName }) => {
      await openPairs(page, query, { width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await page.evaluate(() => document.fonts.ready);
      if (browserName === "chromium") await page.screenshot({ path: `${SCREENSHOT_DIR}trend-${name}-${width}.png`, fullPage: true });
    });
  }
}

// ── 審查後的修正（fix6：pr2-triage 的 Q1～Q9，每一條一個會抓到它的測試） ─────────────────────

test("Q1 phone list: tapping the count side of a row picks it too (the whole row is the button's hit area), a 0 row as well; on desktop the count side stays the link", async ({ page }) => {
  await openPairs(page, "", PHONE);
  const toggle = page.locator("[data-trend-pair-toggle]");
  for (const entry of [VIEW.ranking.entries[4]!, VIEW.ranking.entries.find((item) => item.count === 0)!]) {
    await openPhoneList(page);
    const row = rowOf(page, entry.keys);
    await row.scrollIntoViewIfNeeded();
    const side = (await row.locator(":scope > :last-child").boundingBox())!;
    const [x, y] = [side.x + side.width / 2, side.y + side.height / 2];
    // 篇數那一側的最上面是這一列的按鈕（看不見的 ::after），不是只有字。
    expect(await page.evaluate(([px, py]) => document.elementFromPoint(px!, py!)?.closest("button")?.closest("[data-pair]")?.getAttribute("data-pair") ?? null, [x, y]), pairKey(entry.keys)).toBe(pairKey(entry.keys));
    await page.mouse.click(x, y);
    await expect(page.locator("[data-trend-pairs] [data-pair]"), pairKey(entry.keys)).toHaveCount(0);
    await expect(page.locator(`[data-trend-pair='${pairKey(entry.keys)}']`)).toBeVisible();
    await expect(toggle).toHaveText(plainName(entry.keys));
    await expect(toggle).toBeFocused();
  }
  // 按鈕的名稱照舊（看得到的名稱＋「看這個組合」；axe label-content-name-mismatch 在 axe: phone pair list open）。
  await openPhoneList(page);
  const entry = VIEW.ranking.entries[1]!;
  await expect(rowOf(page, entry.keys).locator("button")).toHaveAccessibleName(tr("pairs.pick", { a: topicName(entry.keys[0]), b: topicName(entry.keys[1]) }));
  // 桌機：篇數那一側最上面是連結（沒有被按鈕蓋住）。
  await openPairs(page);
  const link = (await rowOf(page, VIEW.keys).locator("a").boundingBox())!;
  expect(await page.evaluate(([px, py]) => document.elementFromPoint(px!, py!)?.closest("a") !== null, [link.x + link.width / 2, link.y + link.height / 2])).toBe(true);
});

test("Q2 url: a picked pair is always written, the list's first one too (epic-9d decision 9 B); a url naming the first one keeps it; with no pair the first one of the current journal filter is shown and nothing is written", async ({ page }) => {
  await openPairs(page);
  const [first, second] = [VIEW.ranking.entries[0]!.keys, VIEW.ranking.entries[1]!.keys];
  // 一進來網址沒寫：選第一名、網址不寫。
  await expect(rowOf(page, first).locator("button")).toHaveAttribute("aria-pressed", "true");
  expect(searchOf(page).has("pair")).toBe(false);
  await rowOf(page, second).locator("button").click();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(second));
  // 點第一名：寫進網址。
  await rowOf(page, first).locator("button").click();
  await expect(page.locator(`[data-trend-pair='${pairKey(first)}']`)).toBeVisible();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(first));
  // 已經選中的第一名再點一次：照樣寫著。
  await rowOf(page, first).locator("button").click();
  await expect(rowOf(page, first).locator("button")).toHaveAttribute("aria-pressed", "true");
  expect(searchOf(page).get("pair")).toBe(pairKey(first));
  // 直接打開寫著第一名的網址：留著（畫面一樣是第一名）。
  await openPairs(page, `pair=${pairKey(first)}`);
  await expect(page.locator(`[data-trend-pair='${pairKey(first)}']`)).toBeVisible();
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", pair: pairKey(first) });
  // 篩選期刊之後的第一名不一樣：網址寫的哪一個都留著；沒寫時選那一份的第一名、網址不寫。
  const journal = ALL_JOURNALS.find((key) => {
    const ranking = pairView(TREND_CUBE_FIXTURE, [key]).ranking;
    return ranking.entries[0]!.count > 0 && pairKey(ranking.entries[0]!.keys) !== pairKey(first);
  })!;
  expect(journal).toBeDefined();
  const own = pairView(TREND_CUBE_FIXTURE, [journal]).ranking.entries[0]!.keys;
  await openPairs(page, `journal=${journal}&pair=${pairKey(own)}`);
  await expect(page.locator(`[data-trend-pair='${pairKey(own)}']`)).toBeVisible();
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal, pair: pairKey(own) });
  await openPairs(page, `journal=${journal}&pair=${pairKey(first)}`);
  await expect(page.locator(`[data-trend-pair='${pairKey(first)}']`)).toBeVisible();
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal, pair: pairKey(first) });
  await openPairs(page, `journal=${journal}`);
  await expect(page.locator(`[data-trend-pair='${pairKey(own)}']`)).toBeVisible();
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal });
  await rowOf(page, own).locator("button").click();
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal, pair: pairKey(own) });
});

/** 展開各期刊左右滑的框：放不下（要滑）嗎、捲軸樣式、能不能聚焦。 */
async function scrollBox(page: Page): Promise<{ overflow: boolean; scrollbar: string; page: string; tabindex: string | null; role: string | null }> {
  return page.locator("[data-trend-scroll]").evaluate((element) => ({
    overflow: element.scrollWidth > element.clientWidth,
    scrollbar: getComputedStyle(element).getPropertyValue("scrollbar-width"),
    // 頁面本身的捲軸樣式：playwright 的 firefox 整頁都是 none（測試環境藏捲軸），所以比「和頁面一樣、沒有另外藏起來」。
    page: getComputedStyle(document.documentElement).getPropertyValue("scrollbar-width"),
    tabindex: element.getAttribute("tabindex"),
    role: element.getAttribute("role"),
  }));
}

test("Q3 by journal on the desktop pair tab: the swipe hint, a scrollbar and a focusable scroll region only when the table does not fit; it opens scrolled to the right end; the keyboard scrolls it; when it fits none of them; the phone keeps PR 1's box", async ({ page, browserName }) => {
  const hint = () => page.locator("[data-trend-journals]").getByText(tr("table.swipe"), { exact: true });
  // 1231 寬右欄 815、1280 寬右欄 704，都放得下 702 寬的表（桌機年份欄 53，epic-9d 決定 8 D）。
  for (const size of [{ width: 1231, height: 900 }, DESKTOP]) {
    await openPairs(page, "by_journal=true", size);
    expect(await scrollBox(page), `${size.width}px`).toMatchObject({ overflow: false, tabindex: null, role: null });
    await expect(hint(), `${size.width}px`).toHaveCount(0);
  }
  // 1000 寬右欄 584，放不下：打開捲到最右（看得到當年度）。可以捲的距離超過兩個年份欄，鍵盤每一步都有實際移動（審查 T8）。
  await openPairs(page, "by_journal=true", { width: 1000, height: 900 });
  const box = page.locator("[data-trend-scroll]");
  const rest = () => box.evaluate((element) => element.scrollWidth - element.clientWidth - element.scrollLeft);
  const left = () => box.evaluate((element) => element.scrollLeft);
  const found = await scrollBox(page);
  expect(found).toMatchObject({ overflow: true, tabindex: "0", role: "region" });
  expect(found.scrollbar).toBe(found.page);
  await expect(hint()).toBeVisible();
  await expect(box).toHaveAccessibleName(new RegExp(tr("journals.expand")));
  expect(await box.getAttribute("aria-labelledby")).toBe(await page.locator("[data-trend-table='journals']").getAttribute("aria-labelledby"));
  // 鍵盤：「展開各期刊」之後 Tab 停在框上（還在最右），左鍵往左捲（還沒到最左）、Home 回到最左、右鍵往右捲（還沒到最右）、
  // End 再到最右。
  await page.getByRole("button", { name: tr("journals.expand") }).focus();
  await tabNext(page, browserName, box, "scroll box");
  expect(await rest()).toBeLessThanOrEqual(1);
  const end = await left();
  await page.keyboard.press("ArrowLeft");
  await expect.poll(rest).toBeGreaterThan(1);
  expect(await left()).toBeGreaterThan(0);
  await page.keyboard.press("Home");
  await expect.poll(left).toBe(0);
  await page.keyboard.press("ArrowRight");
  await expect.poll(left).toBeGreaterThan(0);
  expect(await left()).toBeLessThan(end - 1);
  await page.keyboard.press("End");
  await expect.poll(rest).toBeLessThanOrEqual(1);
  await expect(box).toBeFocused();
  // 手機照 PR 1：一定有那一行字、捲軸藏起來、框不另外聚焦。
  await openPairs(page, "by_journal=true", PHONE);
  const phone = await scrollBox(page);
  expect(phone).toMatchObject({ overflow: true, tabindex: null, role: null });
  await expect(hint()).toBeVisible();
});

for (const [name, size] of [
  ["desktop 1000px", { width: 1000, height: 900 }],
  ["phone", PHONE],
] as const) {
  test(`Q4 keyboard into a first-year cell of the scrolled by-journal table (${name}): the focused count link lands right of the sticky journal column`, async ({ page, browserName }) => {
    // 這個組合在 trend-cube.json 有一列的第一個連結在第一年（2016）那一欄。
    await openPairs(page, "by_journal=true&pair=supply_chain,information_economics", size);
    const links = page.locator("[data-trend-table='journals'] a");
    // 一列的第一個連結（前一個連結在上一列：Tab 從上一列跳到這一列的左邊），挑最靠左的那一個。
    const at = await links.evaluateAll((all) => {
      let best = -1;
      let left = Infinity;
      all.forEach((link, index) => {
        const row = link.closest("[role=row]")!;
        const column = [...row.querySelectorAll("[role=cell]")].indexOf(link.closest("[role=cell]")!);
        if (index > 0 && all[index - 1]!.closest("[role=row]") !== row && column < left) [best, left] = [index, column];
      });
      return best;
    });
    expect(at).toBeGreaterThan(0);
    // 讀者往右滑了一點，焦點在上一個連結；要走到的連結還在框裡、但左邊一截被固定的期刊欄蓋住（框左緣右邊 20px，
    // 瀏覽器自己看會當成「看得到」不捲）。
    await links.nth(at - 1).focus();
    await links.nth(at).evaluate((link) => {
      const scroller = link.closest<HTMLElement>("[data-trend-scroll]")!;
      scroller.scrollLeft += link.getBoundingClientRect().left - scroller.getBoundingClientRect().left - 20;
    });
    const covered = await links.nth(at).evaluate((link) => {
      const row = link.closest("[role=row]")!;
      const left = link.getBoundingClientRect().left;
      const scroller = link.closest("[data-trend-scroll]")!.getBoundingClientRect();
      return left > scroller.left && left < row.querySelector("[role=rowheader]")!.getBoundingClientRect().right;
    });
    expect(covered).toBe(true);
    await tabNext(page, browserName, links.nth(at), "first link of the row");
    const link = (await links.nth(at).boundingBox())!;
    const sticky = (await links.nth(at).locator("xpath=ancestor::*[@role='row'][1]").locator("[role=rowheader]").boundingBox())!;
    expect(link.x, `link ${link.x} vs journal column right ${sticky.x + sticky.width}`).toBeGreaterThanOrEqual(sticky.x + sticky.width - 0.5);
  });
}

test("Q5 desktop list: each count link's name is the visible count first, then the pair (two pairs with the same count are told apart)", async ({ page }) => {
  await openPairs(page);
  const names: string[] = [];
  for (const entry of VIEW.ranking.entries.filter((item) => item.count > 0)) {
    const name = `${tr("card.papers", { count: count(entry.count) })} ${plainName(entry.keys)}`;
    await expect(rowOf(page, entry.keys).locator("a"), pairKey(entry.keys)).toHaveAccessibleName(name);
    names.push(name);
  }
  expect(new Set(names).size).toBe(names.length);
});

test("Q6 tabs: arrow keys, Home and End with Alt, Cmd, Ctrl or Shift are left to the browser (the tab does not switch)", async ({ page, browserName }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(TREND_URL);
  await trendReady(page);
  const topicTab = page.getByRole("tab", { name: tr("page.topicTab") });
  await fromTop(page);
  await tabTo(page, browserName, topicTab, "topic tab");
  for (const key of ["Alt+ArrowRight", "Meta+ArrowRight", "Control+ArrowRight", "Shift+ArrowRight", "Alt+End", "Meta+End"]) {
    await page.keyboard.press(key);
    await expect(topicTab, key).toHaveAttribute("aria-selected", "true");
    expect(searchOf(page).has("tab"), key).toBe(false);
    await expect(topicTab, key).toBeFocused();
  }
  // 沒有修飾鍵照常換分頁。
  await page.keyboard.press("ArrowRight");
  await pairReady(page);
  await expect(page.getByRole("tab", { name: tr("page.pairTab") })).toBeFocused();
});

test("Q7 phone list: aria-controls only while open (pointing at the list); Esc closes it from the button or from inside the list and puts focus back on the button", async ({ page, browserName }) => {
  await openPairs(page, "", PHONE);
  const toggle = page.locator("[data-trend-pair-toggle]");
  await expect(toggle).not.toHaveAttribute("aria-controls");
  await toggle.click();
  const id = await toggle.getAttribute("aria-controls");
  expect(id).not.toBeNull();
  await expect(page.locator(`[id='${id}'] [data-pair]`)).toHaveCount(15);
  await toggle.focus();
  await page.keyboard.press("Escape");
  await expect(page.locator("[data-trend-pairs] [data-pair]")).toHaveCount(0);
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(toggle).not.toHaveAttribute("aria-controls");
  await expect(toggle).toBeFocused();
  // 焦點在清單裡（第二列）時按 Esc：收起來、焦點回到按鈕、組合不變。
  await page.keyboard.press("Enter");
  const first = VIEW.ranking.entries[0]!.keys;
  await tabNext(page, browserName, rowOf(page, first).locator("button"), "first row");
  await tabNext(page, browserName, rowOf(page, VIEW.ranking.entries[1]!.keys).locator("button"), "second row");
  await page.keyboard.press("Escape");
  await expect(page.locator("[data-trend-pairs] [data-pair]")).toHaveCount(0);
  await expect(toggle).toBeFocused();
  await expect(toggle).toHaveText(plainName(first));
  expect(searchOf(page).has("pair")).toBe(false);
});

test("Q8 count links start no earlier than the tracking start year, while the list head keeps pairRanking's years (pairRanking's first year can be earlier)", async ({ page, apiMock }) => {
  const start = 2025;
  const body = {
    ...TREND_CUBE_FIXTURE,
    params: { ...TREND_CUBE_FIXTURE.params, tracking_start_year: start },
    rows: TREND_CUBE_FIXTURE.rows.filter((row) => row.year >= start),
  } as CubeResponse;
  apiMock.cubeBody = body;
  const view = pairView(body);
  // 前提：pairRanking 的三年從追蹤起始年之前開始。
  expect(view.ranking.years[0]).toBeLessThan(start);
  const to = view.ranking.years.at(-1)!;
  await openPairs(page);
  await expect(page.locator("[data-trend-pair-rows] > div").first()).toHaveText(`${tr("pairs.head")}${tr("pairs.years", { from: view.ranking.years[0]!, to })}`);
  const entry = view.ranking.entries[0]!;
  expect(entry.count).toBeGreaterThan(0);
  await expectPairLanding(page, rowOf(page, entry.keys).locator("a"), { journal: null, from: start, to, topic: pairKey(entry.keys) }, "list from the tracking start");
});

test("Q9 readout third line follows the reason code: topic_empty_year writes the no-papers sentence, otherwise the share (MISQ only, every year of the pairs that have such a year)", async ({ page }) => {
  const sideText = (side: PairShareYear["sides"][number]) =>
    side.reason === "topic_empty_year" ? tr("readout.pairSideEmpty", { topic: spacedName(side.key) }) : tr("readout.pairSide", { topic: spacedName(side.key), share: share1(side.share) });
  const pairs = PAIRS.map((keys) => pairView(TREND_CUBE_FIXTURE, ["misq"], "pooled", keys)).filter(
    (view) => view.pooled.points.some((point) => point.count > 0) && view.shares.some((year) => year.sides.some((side) => side.reason === "topic_empty_year")),
  );
  expect(pairs.length).toBeGreaterThan(1);
  for (const view of pairs.slice(0, 2)) {
    await openPairs(page, `journal=misq&pair=${pairKey(view.keys)}`);
    await moveTo(page, view.model.lastFull, 0);
    for (let index = 0; index < view.model.years.years.length; index += 1) {
      if (index > 0) await page.locator("[data-trend-main-chart]").press("ArrowRight");
      await expect(readout(page).locator("> div").first()).toContainText(String(view.model.years.years[index]));
      const year = view.shares[index]!;
      if (view.pooled.points[index]!.share === null) {
        await expect(page.locator("[data-trend-pair-share]")).toHaveCount(0);
        continue;
      }
      const [first, second] = year.sides.map(sideText);
      await expect(page.locator("[data-trend-pair-share]"), `${pairKey(view.keys)} ${year.year}`).toHaveText(tr("readout.pairLine", { first: first!, second: second! }));
    }
  }
});

// ── 審查後的測試補強（tests4：pr2-triage 的 U1～U12；U13 是上面 fix6 的 Q1～Q9） ─────────────────────

/** 主圖的 SVG：三條格線（y 與刻度字）、每一年年份字的 x、畫出來的點與長條（x 中心、頂端的 y、是不是空心或外框）、金色那一條的中心 x。 */
async function chartMarks(page: Page): Promise<{
  grid: { y: number; label: string }[];
  years: Record<string, number>;
  marks: { x: number; y: number; outline: boolean }[];
  selected: number | null;
}> {
  return page.locator("[data-trend-main-chart] svg").evaluate((svg) => {
    const num = (element: Element, name: string) => Number(element.getAttribute(name));
    const grid = [...svg.querySelectorAll(":scope > g")]
      .filter((group) => group.querySelector(":scope > line") !== null && group.querySelector(":scope > text[text-anchor='end']") !== null)
      .map((group) => ({ y: num(group.querySelector(":scope > line")!, "y1"), label: group.querySelector(":scope > text")!.textContent ?? "" }));
    const years = Object.fromEntries([...svg.querySelectorAll("text[data-year-label]")].map((text) => [text.getAttribute("data-year-label") ?? "", num(text, "x")]));
    const marks = [
      ...[...svg.querySelectorAll(":scope > circle")].map((dot) => ({ x: num(dot, "cx"), y: num(dot, "cy"), outline: (dot.getAttribute("class") ?? "").includes("fill-background") })),
      ...[...svg.querySelectorAll(":scope > rect")].map((bar) => {
        const outline = bar.hasAttribute("stroke-dasharray");
        // 當年度只畫外框：框往裡縮 0.5（線寬的一半），頂端的值在 y − 0.5。
        return { x: num(bar, "x") + num(bar, "width") / 2, y: num(bar, "y") - (outline ? 0.5 : 0), outline };
      }),
    ];
    const line = svg.querySelector("line[data-chart-selected]");
    return { grid, years, marks, selected: line === null ? null : (num(line, "x1") + num(line, "x2")) / 2 };
  });
}

/**
 * 主圖畫的點或長條就是這幾個值（null 是空年，不畫）：個數相同、每一個落在那一年的年份字正上方、頂端的高度照格線的比例
 * （0 那一條到最上面那一條，最上面的值從刻度字換回來）。值由測試用 stats 算，不讀產品的刻度函式。
 */
async function expectChartValues(page: Page, years: readonly number[], values: readonly (number | null)[], count: boolean, what: string): Promise<void> {
  const found = await chartMarks(page);
  expect(found.grid.map((line) => line.label)[0], `${what}: the bottom line is 0`).toBe("0");
  const [zero, , top] = found.grid;
  const topValue = count ? Number(top!.label.replace(/,/g, "")) : Number.parseFloat(top!.label) / 100;
  const yOf = (value: number) => zero!.y - (value / topValue) * (zero!.y - top!.y);
  const drawn = values.flatMap((value, index) => (value === null ? [] : [{ year: years[index]!, value }]));
  expect(found.marks, what).toHaveLength(drawn.length);
  for (const { year, value } of drawn) {
    const x = found.years[String(year)]!;
    const mark = found.marks.find((item) => Math.abs(item.x - x) < 0.5);
    expect(mark, `${what} ${year}: a mark over the year`).toBeDefined();
    expect(Math.abs(mark!.y - yOf(value)), `${what} ${year}: top ${mark!.y} vs ${yOf(value)}`).toBeLessThan(0.5);
  }
}

/** 一個序列畫在主圖上的值（同 EXPERIENCE：空年不畫；原始篇數畫篇數，占比畫比例）。 */
function plotted(series: TrendSeries, count: boolean): (number | null)[] {
  return series.points.map((point) => (point.share === null ? null : count ? point.count : point.share));
}

test("U1 topic trends zoomed, by journal on the desktop: never the swipe box (no scroll box, no swipe hint, journal column 160 / 300); the pair tab at the same width swipes", async ({ page }) => {
  const topic = "ai_data_analytics";
  for (const [width, column] of [
    [1000, 160],
    [1280, 300],
    [1440, 300],
  ] as const) {
    await openTrend(page, `topic=${topic}&by_journal=true`, { width, height: 900 });
    const block = page.locator("[data-trend-journals]");
    await expect(block.locator("[data-trend-table='journals']"), `${width}px`).toBeVisible();
    await expect(block.locator("[data-trend-scroll]"), `${width}px`).toHaveCount(0);
    await expect(block.getByText(tr("table.swipe"), { exact: true }), `${width}px`).toHaveCount(0);
    const head = (await block.locator("[role=rowheader]").first().boundingBox())!;
    expect(head.width, `${width}px journal column`).toBeCloseTo(column, 0);
    // 表格不超出右欄（不是 w-max 的左右滑寬度）。
    const table = (await block.locator("[data-trend-table='journals']").boundingBox())!;
    expect(table.width, `${width}px table width`).toBeCloseTo((await block.boundingBox())!.width, 0);
  }
  // 同一個寬度切到主題交集：右欄放不下，是左右滑的框。
  await page.getByRole("tab", { name: tr("page.pairTab") }).click();
  await pairReady(page);
  await page.getByRole("button", { name: tr("journals.expand") }).click();
  await expect(page.locator("[data-trend-journals] [data-trend-scroll]")).toHaveCount(1);
});

test("U2 low coverage on the pair tab: by journal, a ring on exactly the low cells with papers, in the secondary colour, and the legend line; no low cell, no legend line; the table's with-abstract cells under the threshold are secondary; the footer's abstracts line", async ({ page }) => {
  const journals = ["dss", "misq"];
  const view = pairView(TREND_CUBE_FIXTURE, journals);
  const threshold = TREND_CUBE_FIXTURE.params.low_coverage_threshold;
  const rows = expectedJournals(TREND_CUBE_FIXTURE, journals, view.keys[0]);
  // 這兩本：dss 每一年都偏低、misq 都不低，表格的「全部論文有摘要」有低於門檻也有不低的年。
  expect(rows[0]!.table.rows.some((row) => row.cells.some((cell) => cell.low))).toBe(true);
  expect(rows[0]!.table.rows.some((row) => row.cells.some((cell) => !cell.low && cell.total > 0))).toBe(true);
  const low = view.model.coverage.map((year) => year.ratio !== null && year.ratio < threshold);
  expect(low.includes(true) && low.includes(false)).toBe(true);
  for (const mode of ["count", "pooled"] as const) {
    await openPairs(page, join(journalQuery(journals), modeQuery(mode), "by_journal=true"));
    const secondary = await tokenColor(page, "--color-text-secondary");
    const gold = await tokenColor(page, "--color-accent-gold");
    const coverage = rows[0]!.table;
    for (const journal of journals) {
      const series = trendSeries(TREND_CUBE_FIXTURE.rows, TREND_CUBE_FIXTURE.params, [journal], TREND_CUBE_FIXTURE.snapshot!.as_of, { dim: "topic_pair", keys: view.keys }, "pooled");
      const line = coverage.rows.find((row) => row.journal === journal)!;
      const cells = await journalCells(page, journal);
      series.points.forEach((point, index) => {
        expect(cells[index]!.ring, `${mode} ${journal} ${point.year} ring`).toBe(point.total > 0 && line.cells[index]!.low);
      });
    }
    const ring = page.locator("[data-trend-table='journals'] [role=img]").first();
    await expect(ring).toHaveAccessibleName(tr("journals.low"));
    const colour = await colorOf(ring, "border-top-color");
    expect(sameRgb(colour, secondary), `${mode}: ring is secondary`).toBe(true);
    expect(sameRgb(colour, gold), `${mode}: ring is not gold`).toBe(false);
    const legend = page.locator("[data-trend-journals] > div").first().locator(":scope > span");
    await expect(legend).toHaveText([...(mode === "count" ? [] : [tr("journals.legendShare")]), tr("journals.legendEmpty"), tr("journals.legendLow")]);
    expect(sameRgb(await colorOf(legend.last().locator("span[aria-hidden='true']"), "border-top-color"), secondary), `${mode}: legend ring`).toBe(true);
  }
  // 沒有偏低的格子：圖例沒有那一行、沒有小圈。
  await openPairs(page, "journal=misq&by_journal=true");
  await expect(page.locator("[data-trend-journals] > div").first().locator(":scope > span")).toHaveText([tr("journals.legendEmpty")]);
  await expect(page.locator("[data-trend-table='journals'] [role=img]")).toHaveCount(0);
  // 放大表格：未滿門檻的「全部論文有摘要」是次要文字色，其他是閱讀文字色。
  await openPairs(page, join(journalQuery(journals), "view=table"));
  const secondary = await tokenColor(page, "--color-text-secondary");
  const reading = await tokenColor(page, "--color-text-reading");
  const { heads, rows: detail } = await detailColumns(page);
  const column = heads.indexOf(tr("detail.withAbstract"));
  for (const [index, isLow] of low.entries()) {
    expect(detail[index]![tr("detail.withAbstract")]).toBe(percent(view.model.coverage[index]!.ratio));
    const cell = page.locator("[data-trend-table='detail'] [role=row]").nth(index + 1).locator("[role=rowheader], [role=cell]").nth(column).locator(".font-mono");
    expect(sameRgb(await colorOf(cell, "color"), isLow ? secondary : reading), `${view.model.years.years[index]} abstracts colour`).toBe(true);
  }
  // 頁尾第 5 行：有摘要的比例（第一年與最近一個完整年度）。
  const model = view.model;
  await expect(page.locator("[data-trend-notes] p").last()).toHaveText(
    tr("notes.abstracts", { firstYear: model.years.years[0]!, firstRatio: percent(model.coverage[0]!.ratio), lastYear: model.years.years[model.lastFull]!, lastRatio: percent(model.coverage[model.lastFull]!.ratio) }),
  );
});

test("U3 filter bar on the pair tab: raw counts (its default) folds the two ways and their divider away, desktop and phone; share shows them", async ({ page }) => {
  for (const size of [DESKTOP, PHONE]) {
    const what = `${size.width}px`;
    await openPairs(page, "", size);
    const bar = page.locator("[data-trend-filters]");
    await expect(page.getByRole("button", { name: tr("mode.count"), exact: true }), what).toHaveAttribute("aria-pressed", "true");
    await expect(bar.getByText(tr("weight.pooled"), { exact: true }), what).toHaveCount(0);
    await expect(bar.getByText(tr("weight.equal"), { exact: true }), what).toHaveCount(0);
    await expect(bar.getByRole("button", { name: tr("weight.tipLabel") }), what).toHaveCount(0);
    if (size === DESKTOP) await expect(bar.locator(":scope > span[aria-hidden='true']"), what).toHaveCount(1);
    await page.getByRole("button", { name: tr("mode.share"), exact: true }).click();
    await expect(bar.getByText(tr("weight.pooled"), { exact: true }).first(), what).toBeVisible();
    if (size === DESKTOP) {
      await expect(bar.getByText(tr("weight.equal"), { exact: true }), what).toBeVisible();
      await expect(bar.getByRole("button", { name: tr("weight.tipLabel") }), what).toBeVisible();
      await expect(bar.locator(":scope > span[aria-hidden='true']"), what).toHaveCount(2);
    }
  }
});

test("U3 switching back to topic trends from a pair tab with everything changed (another pair, share, equal, table, by journal) keeps only journals and the weight; from the pair tab's raw counts the topic tab is back on share", async ({ page }) => {
  const journals = ["misq", "isr"];
  const view = pairView(TREND_CUBE_FIXTURE, journals);
  const other = pairKey(view.ranking.entries[1]!.keys);
  await openPairs(page, `journal=${journals.join(",")}&weight=equal&mode=share&pair=${other}&view=table&by_journal=true`);
  await expect(page.locator(`[data-trend-pair='${other}'] [data-trend-table='detail']`)).toBeVisible();
  await expect(page.locator("[data-trend-table='journals']")).toBeVisible();
  expect(Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal: "misq,isr", weight: "equal", mode: "share", pair: other, view: "table", by_journal: "true" });
  await page.getByRole("tab", { name: tr("page.topicTab") }).click();
  await trendReady(page);
  expect(Object.fromEntries(searchOf(page))).toEqual({ journal: "misq,isr", weight: "equal" });
  await expect(page.locator("[data-trend-overview] [data-trend-card] svg")).toHaveCount(6);
  await expect(page.locator("[data-trend-table]")).toHaveCount(0);
  await expect(page.getByRole("button", { name: tr("mode.share"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: tr("weight.equal"), exact: true })).toHaveAttribute("aria-pressed", "true");
  // 主題交集原始篇數（預設，網址不寫 mode）直接切回去：主題趨勢是占比（它的預設），網址也不寫 mode。
  await openPairs(page, "journal=misq");
  await page.getByRole("tab", { name: tr("page.topicTab") }).click();
  await trendReady(page);
  expect(Object.fromEntries(searchOf(page))).toEqual({ journal: "misq" });
  await expect(page.getByRole("button", { name: tr("mode.share"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-trend-overview] [data-trend-card] svg")).toHaveCount(6);
});

test("U4 phone: the open list has its head (pairs, the pairRanking years); tapping the button again closes it; the main chart has short years and the tap hint, a tap on a year moves the readout there and leaves the url", async ({ page }) => {
  await openPairs(page, "", PHONE);
  const toggle = page.locator("[data-trend-pair-toggle]");
  await toggle.click();
  const years = VIEW.ranking.years;
  await expect(page.locator("[data-trend-pair-rows] > div").first()).toHaveText(`${tr("pairs.head")}${tr("pairs.years", { from: years[0]!, to: years.at(-1)! })}`);
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("[data-trend-pairs] [data-pair]")).toHaveCount(0);
  // 主圖：年份寫「'16」、下面一行提示。
  const labels = page.locator("[data-trend-main-chart] svg text[data-year-label]");
  await expect(labels).toHaveText(VIEW.model.years.years.map((year) => `'${String(year).slice(2)}`));
  await expect(page.locator("[data-trend-pair]").getByText(tr("focus.tapHint"), { exact: true })).toBeVisible();
  const before = page.url();
  for (const index of [2, 0]) {
    const { x, y } = await yearCenter(page, VIEW.model.years.years[index]!);
    await page.mouse.click(x, y);
    await expect(readout(page)).toHaveText(pairReadout(VIEW, index, "count"));
  }
  expect(page.url()).toBe(before);
});

for (const mode of ["count", "pooled", "equal"] as const) {
  test(`U5 the main chart draws the picked algorithm (${mode}): every dot or bar top sits at the value from stats (equal: journal_equal, which differs from pooled here)`, async ({ page }) => {
    const view = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, mode === "equal" ? "journal_equal" : "pooled");
    await openPairs(page, modeQuery(mode));
    const count = mode === "count";
    const series = count ? view.pooled : view.weighted;
    if (mode === "equal") {
      // 前提：這份資料兩種算法差到畫出來看得出來（至少一年差 2px 以上）。
      const { grid } = await chartMarks(page);
      const [zero, , top] = grid;
      const pixels = (zero!.y - top!.y) / (Number.parseFloat(top!.label) / 100);
      const most = Math.max(...view.pooled.points.map((point, index) => Math.abs((point.share ?? 0) - (view.weighted.points[index]!.share ?? 0)) * pixels));
      expect(most).toBeGreaterThan(2);
    }
    await expectChartValues(page, view.model.years.years, plotted(series, count), count, mode);
    // 報讀器：圖的名稱是這個組合。
    await expect(page.locator("[data-trend-main-chart] svg")).toHaveAccessibleName(tr(count ? "card.chartCount" : "card.chartShare", { topic: plainName(view.keys) }));
  });
}

test("U6 the current year under 6 months (as of 3/4) on the pair tab: the footer says so, the list years end last year, the current year still drawn partial (dashed, hollow dot, outline bar), the table and by-journal heads carry the cut-off date on a second line", async ({ page, apiMock }) => {
  const body = { ...TREND_CUBE_FIXTURE, snapshot: { number: 12, as_of: "2026-03-04T04:00:00Z" } } as CubeResponse;
  apiMock.cubeBody = body;
  const view = pairView(body);
  expect(view.model.years.currentYearStatus).toBe("before_cutoff");
  const year = view.model.years.currentYear;
  const date = view.model.partial;
  expect(date).toBe("3/4");
  await openPairs(page, "mode=share");
  await expect(page.locator("[data-trend-notes] p").first()).toHaveText(tr("notes.partialBeforeCutoff", { year, month: 3, day: 4 }));
  expect(view.ranking.years.at(-1)).toBe(year - 1);
  await expect(page.locator("[data-trend-pair-rows] > div").first()).toHaveText(`${tr("pairs.head")}${tr("pairs.years", { from: view.ranking.years[0]!, to: view.ranking.years.at(-1)! })}`);
  const svg = page.locator("[data-trend-main-chart] svg");
  await expect(svg.locator("path[stroke-dasharray]")).toHaveCount(1);
  await expect(svg.getByText(tr("axis.partial", { date }), { exact: true })).toHaveCount(1);
  const marks = await chartMarks(page);
  const last = marks.marks.find((mark) => Math.abs(mark.x - marks.years[String(year)]!) < 0.5)!;
  expect(last.outline, "hollow dot on the current year").toBe(true);
  await expectChartValues(page, view.model.years.years, plotted(view.pooled, false), false, "share");
  expect(await readoutText(page)).toBe(pairReadout(view, view.model.lastFull, "pooled"));
  await openPairs(page);
  const bars = await chartMarks(page);
  expect(bars.marks.find((mark) => Math.abs(mark.x - bars.years[String(year)]!) < 0.5)!.outline, "outline bar on the current year").toBe(true);
  // 表格：當年度那一格「2026」後面接「到 3/4」；展開各期刊的欄頭兩行。
  await openPairs(page, "view=table&by_journal=true");
  const { rows } = await detailColumns(page);
  expect(rows.at(-1)![tr("detail.year")]).toBe(`${year}${tr("axis.partial", { date })}`);
  const head = page.locator("[data-trend-table='journals'] [role=columnheader]").last();
  await expect(head).toHaveText(`${year}${tr("axis.partial", { date })}`);
  const [top, bottom] = [(await head.locator(":scope > span").first().boundingBox())!, (await head.locator(":scope > div").boundingBox())!];
  expect(bottom.y, "the cut-off date is on a second line").toBeGreaterThanOrEqual(top.y + top.height - 0.5);
});

for (const mode of ["count", "pooled"] as const) {
  test(`U7 the zoomed table has one row per year and its year column (the current year with the cut-off date) (${mode})`, async ({ page }) => {
    await openPairs(page, join(modeQuery(mode), "view=table"));
    const { rows } = await detailColumns(page);
    const model = VIEW.model;
    expect(rows).toHaveLength(model.years.years.length);
    rows.forEach((row, index) => {
      const year = model.years.years[index]!;
      expect(row[tr("detail.year")], `${year}`).toBe(index === model.current ? `${year}${tr("axis.partial", { date: model.partial })}` : String(year));
    });
  });
}

test("U7 picking another pair redraws the main chart for it (name and bars); a click on the chart moves the gold mark and the gold year to that year (bars and line)", async ({ page }) => {
  await openPairs(page);
  const other = VIEW.ranking.entries[3]!.keys as Keys;
  const view = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", other);
  // 前提：兩組的篇數不一樣（換了才看得出來）。
  expect(plotted(view.pooled, true)).not.toEqual(plotted(VIEW.pooled, true));
  await expectChartValues(page, VIEW.model.years.years, plotted(VIEW.pooled, true), true, "first pair");
  await rowOf(page, other).locator("button").click();
  await expect(page.locator("[data-trend-main-chart]")).toHaveAccessibleName(tr("focus.chartName", { topic: plainName(other) }));
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAccessibleName(tr("card.chartCount", { topic: plainName(other) }));
  await expectChartValues(page, view.model.years.years, plotted(view.pooled, true), true, "other pair");
  const gold = await tokenColor(page, "--color-accent-gold");
  for (const query of [`pair=${pairKey(other)}`, `pair=${pairKey(other)}&mode=share`]) {
    await openPairs(page, query);
    const years = view.model.years.years;
    const start = await chartMarks(page);
    expect(Math.abs(start.selected! - start.years[String(years[view.model.lastFull])]!), `${query}: starts on the last full year`).toBeLessThan(0.5);
    const index = 2;
    const { x, y } = await yearCenter(page, years[index]!);
    await page.mouse.click(x, y);
    await expect(readout(page).locator("> div").first()).toContainText(String(years[index]));
    const moved = await chartMarks(page);
    expect(Math.abs(moved.selected! - moved.years[String(years[index])]!), `${query}: the gold mark is on ${years[index]}`).toBeLessThan(0.5);
    const label = page.locator(`[data-trend-main-chart] text[data-year-label='${years[index]}']`);
    expect(sameRgb(await colorOf(label, "fill"), gold), `${query}: the year is gold`).toBe(true);
    expect(sameRgb(await colorOf(page.locator(`[data-trend-main-chart] text[data-year-label='${years[view.model.lastFull]}']`), "fill"), gold), `${query}: the old year is not gold`).toBe(false);
  }
});

test("U8 vertical axis floor exactly: a pair at most 2 papers a year reads 0, 5, 10; its share and the first pair's share (both under 1%) read 0, 1%, 2%", async ({ page }) => {
  const small = VIEW.ranking.entries.map((entry) => pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled", entry.keys as Keys)).find((view) => {
    const most = Math.max(...view.pooled.points.map((point) => point.count));
    return most > 0 && most <= 2;
  })!;
  expect(Math.max(...small.pooled.points.map((point) => point.share ?? 0))).toBeLessThan(0.01);
  expect(Math.max(...VIEW.pooled.points.map((point) => point.share ?? 0))).toBeLessThan(0.01);
  await openPairs(page, `pair=${pairKey(small.keys)}`);
  expect(await axisLabels(page)).toEqual([count(0), count(5), count(10)]);
  for (const query of [`pair=${pairKey(small.keys)}&mode=share`, "mode=share"]) {
    await openPairs(page, query);
    expect(await axisLabels(page), query).toEqual(["0", percent(0.01), percent(0.02)]);
  }
});

test("U9 no underline and no link: the readout's percentage (raw counts' second line, share's big number); a year with papers but none of the pair in the zoomed table and in by journal", async ({ page }) => {
  const index = VIEW.model.lastFull;
  await openPairs(page);
  const second = readout(page).locator("> div").nth(1);
  await expectNoUnderline(second.getByText(share1(VIEW.pooled.points[index]!.share), { exact: true }), "[data-trend-readout]", "raw counts: the share in the second line");
  const share = pairView(TREND_CUBE_FIXTURE, ALL_JOURNALS, "pooled");
  await openPairs(page, "mode=share");
  await expectNoUnderline(readout(page).locator("> div").first().getByText(share1(share.weighted.points[index]!.share), { exact: true }), "[data-trend-readout]", "share: the big number");
  // 那一年有論文、這個組合 0 篇：表格的篇數格與展開各期刊那一格不是連結、沒有底線。
  const zero = VIEW.pooled.points.findIndex((point) => point.total > 0 && point.count === 0);
  expect(zero).toBeGreaterThanOrEqual(0);
  await openPairs(page, "view=table");
  const { heads } = await detailColumns(page);
  const cell = page.locator("[data-trend-table='detail'] [role=row]").nth(zero + 1).locator("[role=rowheader], [role=cell]").nth(heads.indexOf(tr("detail.papers")));
  await expect(cell).toHaveText("0");
  await expectNoUnderline(cell.locator(".font-mono"), "[role=cell]", "table: 0 papers");
  await expect(cell.locator("a")).toHaveCount(0);
  const journal = "misq";
  const series = trendSeries(TREND_CUBE_FIXTURE.rows, TREND_CUBE_FIXTURE.params, [journal], TREND_CUBE_FIXTURE.snapshot!.as_of, { dim: "topic_pair", keys: VIEW.keys }, "pooled");
  const at = series.points.findIndex((point) => point.total > 0 && point.count === 0);
  expect(at).toBeGreaterThanOrEqual(0);
  for (const query of ["by_journal=true", "mode=share&by_journal=true"]) {
    await openPairs(page, query);
    const journalCell = page.locator(`[data-trend-table='journals'] [data-journal='${journal}'] [role=cell]`).nth(at);
    await expect(journalCell.locator("a"), query).toHaveCount(0);
    await expectNoUnderline(journalCell.locator(".font-mono").last(), "[role=cell]", `${query}: by journal 0`);
  }
});

test("U10 a whole-period zero pair on share is the sentence too (no chart, readout, table or by journal)", async ({ page }) => {
  const years = VIEW.model.years.years;
  for (const query of [`mode=share&pair=${pairKey(ZERO)}`, `mode=share&pair=${pairKey(ZERO)}&view=table&by_journal=true`]) {
    await openPairs(page, query);
    await expect(page.locator("[data-trend-pair-zero]"), query).toHaveText(tr("pairs.zeroAll", { count: ALL_JOURNALS.length, from: years[0]!, to: years.at(-1)! }));
    await expect(page.locator("[data-trend-pair] :is([data-trend-main-chart], [data-trend-readout], [data-trend-table])"), query).toHaveCount(0);
    await expect(page.getByRole("button", { name: tr("journals.expand") }), query).toHaveCount(0);
  }
});

test("U10 golden scenario 15's empty year: the missing bar and dot are that year (every other year drawn at its value); the table row writes 0 for all papers, not a link", async ({ page, apiMock }) => {
  const { body, journals } = pairCube("trend-15-topic-pair.json", 0);
  apiMock.cubeBody = body;
  const keys = pagePair(["ai", "erp"]);
  const view = pairView(body, journals, "pooled", keys);
  const years = view.model.years.years;
  const empty = view.pooled.points.findIndex((point, index) => index < view.model.current && point.share === null);
  expect(years[empty]).toBe(2022);
  const query = journalQuery(journals);
  await openPairs(page, query);
  await expectChartValues(page, years, plotted(view.pooled, true), true, "bars");
  await openPairs(page, join(query, "mode=share"));
  await expectChartValues(page, years, plotted(view.pooled, false), false, "dots");
  await openPairs(page, join(query, "view=table"));
  const { rows } = await detailColumns(page);
  expect(rows[empty]![tr("detail.allPapers")]).toBe("0");
  expect(rows[empty]![tr("detail.year")]).toBe(String(years[empty]));
  await expect(page.locator("[data-trend-table='detail'] [role=row]").nth(empty + 1).locator("a")).toHaveCount(0);
});

test("U10 golden scenario 15, case 3 (the picked journal has no paper this year) on raw counts: no bar and no outline for the current year, the other years at their counts", async ({ page, apiMock }) => {
  const { body, journals } = pairCube("trend-15-topic-pair.json", 3, true);
  apiMock.cubeBody = body;
  const view = pairView(body, journals);
  expect(view.model.years.currentYearStatus).toBe("current_year_empty");
  expect(view.pooled.points.at(-1)!.share).toBeNull();
  await openPairs(page, journalQuery(journals));
  const svg = page.locator("[data-trend-main-chart] svg");
  await expect(svg).toHaveAttribute("data-trend-chart", "bars");
  await expect(svg.locator("rect[stroke-dasharray]")).toHaveCount(0);
  await expectChartValues(page, view.model.years.years, plotted(view.pooled, true), true, "bars");
});

for (const query of ["view=table", "by_journal=true", "view=table&by_journal=true"]) {
  test(`U12 left column 280 at 1231px and below, 320 from 1232px, with the table and by journal open (${query})`, async ({ page }) => {
    for (const [width, column] of [
      [900, 280],
      [1231, 280],
      [1232, 320],
      [1440, 320],
    ] as const) {
      await openPairs(page, query, { width, height: 900 });
      const box = (await page.locator("[data-trend-pair-list]").boundingBox())!;
      expect(box.width, `${width}px`).toBeCloseTo(column, 0);
      const right = (await page.locator("[data-trend-pair]").boundingBox())!;
      expect(right.x, `${width}px`).toBeGreaterThan(box.x + box.width);
      expect(right.x + right.width, `${width}px right column inside the page`).toBeLessThanOrEqual(width);
      // 表格（放大表格、展開各期刊的框）不超出右欄。
      for (const table of await page.locator("[data-trend-pair] :is([data-trend-table='detail'], [data-trend-scroll])").all()) {
        const edge = (await table.boundingBox())!;
        expect(edge.x + edge.width, `${width}px table inside the right column`).toBeLessThanOrEqual(right.x + right.width + 0.5);
      }
    }
  });
}

test("U12 pair tab: at 900px no table cell runs into its neighbour (table; by journal share and raw counts)", async ({ page }) => {
  for (const [query, table] of [
    ["view=table", "detail"],
    ["mode=share&view=table", "detail"],
    ["mode=share&by_journal=true", "journals"],
    ["by_journal=true", "journals"],
  ] as const) {
    await openPairs(page, query, { width: 900, height: 900 });
    expect(await crowdedCells(page, table), query).toEqual([]);
  }
});
