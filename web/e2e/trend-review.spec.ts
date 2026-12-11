// 趨勢頁「主題趨勢」（Story 9.3、9.4）：epic-9d PR 1 審查後補的測試（pr1-triage.md「要改（測試）」T2～T4、T7～T13）。
// T1 在 trend.spec.ts（展開各期刊的逐格相同），T5、T6 在 trend-interaction.spec.ts（鍵盤拆三條、44×44）。
// 預期的數字照 trend.spec.ts 的做法：用 web/src/stats/ 的函式對同一份計數方塊算（trend-helpers.ts），畫面的字從 i18n 套。
import type { Locator, Page } from "@playwright/test";

import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import {
  ALL_JOURNALS,
  DESKTOP,
  MEMBER,
  PHONE,
  TREND_CUBE_FIXTURE,
  TREND_URL,
  colorOf,
  detailColumns,
  expectedJournals,
  expectedModel,
  expectedReadout,
  fromTop,
  goldenCube,
  journalCells,
  journalName,
  journalQuery,
  moveReadoutTo,
  openTrend,
  points,
  readoutText,
  sameRgb,
  searchOf,
  tabTo,
  tokenColor,
  topicName,
  topicOf,
  tr,
  trendReady,
  yearCenter,
} from "./trend-helpers.ts";
import { journalAbbreviation } from "../src/pages/CoveragePage.tsx";
import type { CubeResponse } from "../src/generated/model";
import { formatBaselineCount } from "../src/stats/format.ts";
import { coverageTable } from "../src/stats/coverage.ts";

const MODEL = expectedModel(TREND_CUBE_FIXTURE);
const TOPIC = "ai_data_analytics";

/** 說明圖示打開後每一段的字（用鍵盤打開；同 trend.spec.ts 的 openTip）。 */
async function tipText(page: Page, name: string, within: Locator | Page = page): Promise<string[]> {
  const trigger = within.getByRole("button", { name, exact: true });
  await trigger.focus();
  await trigger.press("Enter");
  await expect(trigger).toHaveAttribute("data-popup-open", "");
  const popup = page.locator(`[aria-labelledby='${await trigger.getAttribute("id")}']`);
  await expect(popup).toBeVisible();
  const text = await popup.locator(":scope > span").allTextContents();
  await page.keyboard.press("Escape");
  await expect(popup).toBeHidden();
  return text;
}

/** 金色直線的位置：線圖是 x1，長條圖是那一段的中間。 */
async function ruleX(page: Page): Promise<number> {
  const rule = page.locator("[data-trend-main-chart] [data-chart-selected]");
  const [x1, x2] = await Promise.all([rule.getAttribute("x1"), rule.getAttribute("x2")]);
  return (Number(x1) + Number(x2)) / 2;
}

/** 主圖上某一年的年份字的 x（SVG 座標）。 */
async function labelX(page: Page, year: number): Promise<number> {
  return Number(await page.locator(`[data-trend-main-chart] text[data-year-label='${year}']`).getAttribute("x"));
}

async function expectRuleOn(page: Page, year: number, what: string): Promise<void> {
  const want = await labelX(page, year);
  await expect.poll(() => ruleX(page), { message: `${what}: the gold rule is on ${year}` }).toBeCloseTo(want, 3);
}

/** 手機的觸控（同 trend-interaction.spec.ts 的寫法：dispatchEvent 帶 pointerType touch）。 */
async function touch(page: Page, type: "pointerdown" | "pointermove" | "pointerup", at: { x: number; y: number }): Promise<void> {
  await page.locator("[data-trend-main-chart]").dispatchEvent(type, { pointerType: "touch", isPrimary: true, clientX: at.x, clientY: at.y, bubbles: true });
}

/** 一個篇數連結的網址條件（審查 T8：只看 href，不點）。 */
async function hrefOf(link: Locator): Promise<{ path: string; journal: string | null; from: string | null; to: string | null; topic: string | null }> {
  const url = new URL((await link.getAttribute("href"))!, MEMBER.baseURL);
  const get = (key: string) => url.searchParams.get(key);
  return { path: url.pathname, journal: get("journal"), from: get("from"), to: get("to"), topic: get("topic") };
}

/** 主圖左邊「0」那條格線的 y。 */
async function zeroLineY(svg: Locator): Promise<number> {
  return svg.locator(":scope > g").evaluateAll((groups) => {
    const zero = groups.find((group) => group.querySelector(":scope > text")?.textContent?.trim() === "0" && group.querySelector(":scope > line") !== null);
    return Number(zero!.querySelector("line")!.getAttribute("y1"));
  });
}

/** 整份計數方塊拿掉某一年的所有列：那一年所有期刊都沒有論文（空年）。 */
function withoutYear(year: number): CubeResponse {
  return { ...TREND_CUBE_FIXTURE, rows: TREND_CUBE_FIXTURE.rows.filter((row) => row.year !== year) };
}

// ── T2：占比主圖的資料點不是連結 ───────────────────────────────────

test("T2: the share line's dots are not links (desktop and phone) — no <a> in the main chart, clicking a dot only picks that year and the page stays", async ({ page }) => {
  for (const size of [DESKTOP, PHONE]) {
    await openTrend(page, `topic=${TOPIC}`, size);
    const chart = page.locator("[data-trend-main-chart]");
    await expect(chart.locator("svg")).toHaveAttribute("data-trend-chart", "line");
    await expect(chart.locator("circle")).toHaveCount(MODEL.years.years.length);
    await expect(chart.locator("a")).toHaveCount(0);
    const url = page.url();
    await chart.locator("circle").nth(3).click();
    await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 3, "pooled"));
    await page.mouse.move(1, 1);
    await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 3, "pooled"));
    expect(page.url(), `${size.width}px`).toBe(url);
  }
});

// ── T3：手機的篩選列 ─────────────────────────────────────────

test("T3: phone filter bar — two rows (share, raw counts … chart, table on the right; then the journal button and the weight button), the weight button opens two choices and the three sentences, raw counts folds it away", async ({ page }) => {
  await openTrend(page, "", PHONE);
  const bar = page.locator("[data-trend-filters]");
  const seg = (name: string) => bar.getByRole("button", { name, exact: true });
  const share = seg(tr("mode.share"));
  const raw = seg(tr("mode.count"));
  const chart = seg(tr("view.chart"));
  const table = seg(tr("view.table"));
  const chips = bar.locator("[data-filter-chip]");
  await expect(chips).toHaveCount(2);
  const journal = chips.first();
  const weight = chips.last();
  await expect(journal).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
  await expect(weight).toHaveText(tr("weight.pooled"));
  // 看得到的字（按鈕裡那一層）：第一排四個同一高度、第二排兩個同一高度，第二排在下面；圖、表格靠右。
  const label = async (button: Locator) => (await button.locator(":scope > span").first().boundingBox())!;
  const first = await Promise.all([share, raw, chart, table].map(label));
  const second = await Promise.all([journal, weight].map(label));
  const middle = (box: { y: number; height: number }) => box.y + box.height / 2;
  for (const box of first) expect(Math.abs(middle(box) - middle(first[0]!))).toBeLessThanOrEqual(1);
  for (const box of second) expect(Math.abs(middle(box) - middle(second[0]!))).toBeLessThanOrEqual(1);
  expect(middle(second[0]!)).toBeGreaterThan(first[0]!.y + first[0]!.height);
  const barBox = (await bar.boundingBox())!;
  expect(Math.abs(first[3]!.x + first[3]!.width - (barBox.x + barBox.width))).toBeLessThanOrEqual(1);
  expect(first[2]!.x).toBeGreaterThan(first[1]!.x + first[1]!.width);
  expect(second[0]!.x).toBeLessThan(second[1]!.x);

  // 算法按鈕：兩個選項（選中的是「全部論文一起算」）與三句說明；選「各期刊平均」後按鈕字與網址跟著換。
  await weight.click();
  const menu = page.getByRole("dialog");
  await expect(menu).toBeVisible();
  const radios = menu.getByRole("radio");
  await expect(radios).toHaveCount(2);
  await expect(menu.getByRole("radio", { name: tr("weight.pooled") })).toBeChecked();
  await expect(menu.getByRole("radio", { name: tr("weight.equal") })).not.toBeChecked();
  for (const key of ["weight.tipPooled", "weight.tipEqual", "weight.tipDiffer"]) await expect(menu.getByText(tr(key), { exact: true })).toBeVisible();
  await menu.getByRole("radio", { name: tr("weight.equal") }).click();
  await expect(menu).toBeHidden();
  await expect(weight).toHaveText(tr("weight.equal"));
  await expect(page).toHaveURL(/[?&]weight=equal(&|$)/);
  await trendReady(page);
  await expect(page.locator("[data-trend-overview] > p").first()).toHaveText(tr("overview.captionEqual"));

  // 原始篇數：算法按鈕收起來（期刊按鈕留著）；網址的 weight 留著，切回占比時還是「各期刊平均」。
  await raw.click();
  await expect(page).toHaveURL(/[?&]mode=count(&|$)/);
  await expect(chips).toHaveCount(1);
  await expect(chips.first()).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
  expect(searchOf(page).get("weight")).toBe("equal");
  await share.click();
  await expect(chips).toHaveCount(2);
  await expect(chips.last()).toHaveText(tr("weight.equal"));
});

// ── T4：手機的展開各期刊 ───────────────────────────────────────

test("T4: phone by journal — the swipe hint above the table, it opens scrolled to the far right, the journal column stays put while the years scroll, no page scroll", async ({ page }) => {
  await openTrend(page, `topic=${TOPIC}`, PHONE);
  await page.getByRole("button", { name: tr("journals.expand") }).click();
  const block = page.locator("[data-trend-journals]");
  const table = block.locator("[data-trend-table='journals']");
  await expect(table).toBeVisible();
  const hint = block.getByText(tr("table.swipe"), { exact: true });
  await expect(hint).toBeVisible();
  expect((await hint.boundingBox())!.y).toBeLessThan((await table.boundingBox())!.y);
  const scroller = block.locator("[data-trend-scroll]");
  const metrics = await scroller.evaluate((element) => ({ left: element.scrollLeft, max: element.scrollWidth - element.clientWidth }));
  expect(metrics.max).toBeGreaterThan(0);
  expect(Math.abs(metrics.left - metrics.max), "opens at the far right").toBeLessThanOrEqual(1);
  // 當年度那一欄看得到（在捲動區裡）。
  const scrollBox = (await scroller.boundingBox())!;
  const lastHead = (await table.locator("[role=columnheader]").last().boundingBox())!;
  expect(lastHead.x + lastHead.width).toBeLessThanOrEqual(scrollBox.x + scrollBox.width + 1);
  // 期刊欄（縮寫與全名）固定在左邊：捲回最左邊，位置不動。
  const heads = table.locator("[role=rowheader]");
  await expect(heads).toHaveCount(ALL_JOURNALS.length);
  const head = heads.first();
  expect(await head.evaluate((element) => getComputedStyle(element).position)).toBe("sticky");
  const before = (await head.boundingBox())!.x;
  const cell = table.locator("[role=row]").nth(1).locator("[role=cell]").last();
  const cellBefore = (await cell.boundingBox())!.x;
  await scroller.evaluate((element) => {
    element.scrollLeft = 0;
  });
  await expect.poll(async () => (await cell.boundingBox())!.x).toBeGreaterThan(cellBefore + 1);
  expect((await head.boundingBox())!.x).toBeCloseTo(before, 0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(PHONE.width);
});

// ── T7：金色直線跟著讀數的年份 ──────────────────────────────────

test("T7: the gold rule moves with the readout — mouse hover and leaving (line and bars), phone tap and drag", async ({ page }) => {
  const lastFull = MODEL.years.years[MODEL.lastFull]!;
  for (const [query, mode] of [
    [`topic=${TOPIC}`, "pooled"],
    [`topic=${TOPIC}&mode=count`, "count"],
  ] as const) {
    await openTrend(page, query);
    await expectRuleOn(page, lastFull, `${mode}: at first`);
    const target = MODEL.years.years[2]!;
    const point = await yearCenter(page, target);
    await page.mouse.move(point.x, point.y);
    await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 2, mode));
    await expectRuleOn(page, target, `${mode}: hover`);
    await page.mouse.move(2, 2);
    await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, MODEL.lastFull, mode));
    await expectRuleOn(page, lastFull, `${mode}: after leaving`);
  }
  await openTrend(page, `topic=${TOPIC}`, PHONE);
  const at = (index: number) => yearCenter(page, MODEL.years.years[index]!);
  const tap = await at(3);
  await touch(page, "pointerdown", tap);
  await touch(page, "pointerup", tap);
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 3, "pooled"));
  await expectRuleOn(page, MODEL.years.years[3]!, "phone tap");
  await touch(page, "pointerdown", await at(1));
  await expectRuleOn(page, MODEL.years.years[1]!, "phone drag start");
  const end = await at(6);
  await touch(page, "pointermove", end);
  await touch(page, "pointerup", end);
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 6, "pooled"));
  await expectRuleOn(page, MODEL.years.years[6]!, "phone drag end");
});

// ── T8：篩選了期刊時，篇數連結帶對期刊 ──────────────────────────────

test("T8: with journals picked, every count link carries them (card, overview table, readout share and count); a by-journal cell carries only its own journal", async ({ page }) => {
  const some = ["misq", "isr"];
  const journal = some.join(",");
  const query = `journal=${journal}`;
  const model = expectedModel(TREND_CUBE_FIXTURE, some);
  const entry = topicOf(model, TOPIC);
  const year = String(model.years.years[model.lastFull]!);
  expect(entry.pooled.points[model.lastFull]!.count).toBeGreaterThan(0);
  // 小圖第二列（原始篇數）。
  await openTrend(page, `${query}&mode=count`);
  expect(await hrefOf(page.locator(`[data-trend-card='${TOPIC}'] a`))).toEqual({ path: "/search", journal, from: year, to: year, topic: TOPIC });
  // 總覽表：主題的格子、全部論文那一列（第一個有篇數的年份）。
  await openTrend(page, `${query}&mode=count&view=table`);
  const overview = page.locator("[data-trend-table='overview']");
  const firstWith = entry.pooled.points.findIndex((point) => point.count > 0);
  const firstYear = String(model.years.years[firstWith]!);
  expect(await hrefOf(overview.locator(`[role=row][data-topic='${TOPIC}'] [role=cell]`).nth(firstWith).locator("a"))).toEqual({
    path: "/search",
    journal,
    from: firstYear,
    to: firstYear,
    topic: TOPIC,
  });
  const firstTotal = String(model.years.years[0]!);
  expect(await hrefOf(overview.locator("[role=row]").last().locator("[role=cell]").first().locator("a"))).toEqual({
    path: "/search",
    journal,
    from: firstTotal,
    to: firstTotal,
    topic: null,
  });
  // 讀數：占比時兩個篇數；原始篇數時大數字與全部。
  for (const mode of ["", "&mode=count"]) {
    await openTrend(page, `${query}&topic=${TOPIC}${mode}`);
    const links = page.locator("[data-trend-readout] a");
    await expect(links).toHaveCount(2);
    expect(await hrefOf(links.first()), `readout${mode}: topic`).toEqual({ path: "/search", journal, from: year, to: year, topic: TOPIC });
    expect(await hrefOf(links.last()), `readout${mode}: total`).toEqual({ path: "/search", journal, from: year, to: year, topic: null });
  }
  // 展開各期刊：每一列只有自己那兩本，格子只帶那一本期刊；點了落在找論文。
  await openTrend(page, `${query}&topic=${TOPIC}&by_journal=true`);
  expect(await page.locator("[data-trend-table='journals'] [data-journal]").evaluateAll((rows) => rows.map((row) => row.getAttribute("data-journal")))).toEqual(some);
  for (const key of some) {
    const series = expectedJournals(TREND_CUBE_FIXTURE, some, TOPIC).find((row) => row.journal === key)!.series;
    const index = series.points.findIndex((point) => point.count > 0);
    const cellYear = String(model.years.years[index]!);
    const link = page.locator(`[data-trend-table='journals'] [data-journal='${key}'] [role=cell]`).nth(index).locator("a");
    expect(await hrefOf(link), `by journal ${key}`).toEqual({ path: "/search", journal: key, from: cellYear, to: cellYear, topic: TOPIC });
  }
  const isr = page.locator("[data-trend-table='journals'] [data-journal='isr'] a").first();
  const href = (await isr.getAttribute("href"))!;
  await isr.click();
  await expect(page).toHaveURL(new URL(href, MEMBER.baseURL).href);
  await expect(page.locator("main h1")).toHaveText(tr("search.page.title", {}, "search"));
});

// ── T9：空年與對照算不出來 ─────────────────────────────────────

test("T9: an empty year only in the reference years is listed in the why tip only; one only in the growth years in the growth tip only", async ({ page, apiMock }) => {
  const span = [TREND_CUBE_FIXTURE.params.tracking_start_year, TREND_CUBE_FIXTURE.params.tracking_start_year + TREND_CUBE_FIXTURE.params.baseline_years - 1];
  for (const year of [span[0]! + 1, 2022]) {
    const body = withoutYear(year);
    apiMock.cubeBody = body;
    const model = expectedModel(body);
    const growth = model.topics[0]!.growth;
    const inGrowth = [...growth.earlier.years, ...growth.later.years].includes(year);
    const inReference = year >= span[0]! && year <= span[1]!;
    // 兩組年份沒有重疊：才分得出來是哪一段說明寫錯。
    expect(inGrowth !== inReference, `${year}`).toBe(true);
    await openTrend(page, "mode=count");
    const line = tr("growth.notAveraged", { years: year });
    const growthTip = await tipText(page, tr("growth.tipLabel"));
    expect(growthTip.includes(line), `${year}: growth tip ${growthTip.join(" / ")}`).toBe(inGrowth);
    const whyTip = await tipText(page, tr("ref.why"), page.locator("[data-trend-overview] [data-trend-reference]"));
    expect(whyTip.includes(line), `${year}: why tip ${whyTip.join(" / ")}`).toBe(inReference);
  }
});

test("T9: the earliest three years have no papers (golden scenario 5) in the overview — no reference ticks on the six cards, the legend says so, no why tip", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-05-baseline-all-empty.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals);
  expect(model.topics.some((entry) => entry.pooled.baselineReason === "baseline_all_empty")).toBe(true);
  await openTrend(page, `${journalQuery(journals)}&mode=count`);
  await expect(page.locator("[data-trend-card] svg")).toHaveCount(6);
  await expect(page.locator("[data-trend-card] [data-chart-references] line")).toHaveCount(0);
  const note = page.locator("[data-trend-overview] [data-trend-reference]");
  await expect(note).toHaveText(tr("ref.none"));
  await expect(page.getByRole("button", { name: tr("ref.why") })).toHaveCount(0);
});

test("T9: an empty year in the zoomed chart (golden scenario 3) — the line breaks there, no dot and no reference tick at that year", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-03-empty-year-in-group.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals);
  const entry = topicOf(model, TOPIC);
  const empty = entry.pooled.points.findIndex((point, index) => index < model.current && point.share === null);
  expect(empty).toBeGreaterThan(0);
  const emptyYear = model.years.years[empty]!;
  const shown = entry.pooled.points.filter((point) => point.share !== null).length;
  // 線圖：沒有一段線跨過空年、空年沒有點。
  await openTrend(page, `${journalQuery(journals)}&topic=${TOPIC}`);
  const svg = page.locator("[data-trend-main-chart] svg");
  const x = await labelX(page, emptyYear);
  const across = await svg.locator("path").evaluateAll(
    (paths, at) =>
      paths
        .map((path) => (path as SVGPathElement).getBBox())
        .filter((box) => box.x < at - 0.5 && box.x + box.width > at + 0.5)
        .map((box) => `${box.x}–${box.x + box.width}`),
    x,
  );
  expect(across, "no line crosses the empty year").toEqual([]);
  await expect(svg.locator("path")).not.toHaveCount(0);
  await expect(svg.locator("circle")).toHaveCount(shown);
  const dots = await svg.locator("circle").evaluateAll((circles) => circles.map((circle) => Number(circle.getAttribute("cx"))));
  expect(dots.filter((cx) => Math.abs(cx - x) < 0.5)).toEqual([]);
  // 長條圖：空年沒有長條也沒有對照短橫線。
  await openTrend(page, `${journalQuery(journals)}&topic=${TOPIC}&mode=count`);
  const bars = page.locator("[data-trend-main-chart] svg");
  const barX = await labelX(page, emptyYear);
  await expect(bars.locator("rect")).toHaveCount(shown);
  const ticks = await bars.locator("[data-chart-references] line").evaluateAll((lines) => lines.map((line) => [Number(line.getAttribute("x1")), Number(line.getAttribute("x2"))]));
  expect(ticks.length).toBeGreaterThan(0);
  expect(ticks.filter(([x1, x2]) => x1! < barX && x2! > barX), "no reference tick on the empty year").toEqual([]);
});

// ── T10：規格細節 ───────────────────────────────────────────

test("T10: the sort line follows the current-year state — before the cutoff and current year empty use the same growth years as the tip", async ({ page, apiMock }) => {
  for (const [file, status] of [
    ["trend-08-cutoff-taipei-date.json", "before_cutoff"],
    ["trend-09-current-year-empty.json", "current_year_empty"],
  ] as const) {
    const { body, journals } = goldenCube(file);
    apiMock.cubeBody = body;
    const model = expectedModel(body, journals);
    expect(model.years.currentYearStatus).toBe(status);
    const growth = model.topics[0]!.growth;
    // 當年度不算：最近一組的最後一年是去年。
    expect(growth.later.years.at(-1)).toBe(model.years.currentYear - 1);
    const years = { laterFrom: growth.later.years[0]!, laterTo: growth.later.years.at(-1)!, earlierFrom: growth.earlier.years[0]!, earlierTo: growth.earlier.years.at(-1)! };
    await openTrend(page, journalQuery(journals));
    await expect(page.locator("[data-trend-overview] > p").nth(1)).toHaveText(tr("overview.sortShare", years));
    await openTrend(page, `${journalQuery(journals)}&mode=count`);
    await expect(page.locator("[data-trend-overview] > p").nth(1)).toHaveText(tr("overview.sortCount", years));
  }
});

test("T10: a topic with papers in the journal but 0 in this topic (golden scenario 3, ERP) — growth 0.0 with no sign in the secondary colour, the line is drawn at 0%, not the no-papers message", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-03-empty-year-in-group.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals);
  const erp = topicOf(model, "erp");
  expect(erp.pooled.reason).not.toBe("no_papers");
  expect(points(erp.growth.growth)).toBe("0.0");
  const query = journalQuery(journals);
  await openTrend(page, query);
  const secondary = await tokenColor(page, "--color-text-secondary");
  const growth = page.locator("[data-trend-card='erp'] button .font-mono");
  await expect(growth).toHaveText("0.0");
  expect(sameRgb(await colorOf(growth, "color"), secondary), "card growth colour").toBe(true);
  await openTrend(page, `${query}&view=table`);
  const cell = page.locator("[data-trend-table='overview'] [data-topic='erp'] [role=cell]").last().locator(".font-mono");
  await expect(cell).toHaveText("0.0");
  expect(sameRgb(await colorOf(cell, "color"), secondary), "table growth colour").toBe(true);
  // 放大：每個有論文的年份都有一個點，落在 0 那條格線上；不是「沒有符合的論文」。
  await openTrend(page, `${query}&topic=erp`);
  const svg = page.locator("[data-trend-main-chart] svg");
  const shown = erp.pooled.points.filter((point) => point.share !== null).length;
  await expect(svg.locator("circle")).toHaveCount(shown);
  const zero = await zeroLineY(svg);
  const ys = await svg.locator("circle").evaluateAll((circles) => circles.map((circle) => Number(circle.getAttribute("cy"))));
  for (const y of ys) expect(y).toBeCloseTo(zero, 3);
  await expect(page.getByText(tr("state.noPapers"), { exact: true })).toHaveCount(0);
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(model, "erp", model.lastFull, "pooled"));
});

test("T10: journal abbreviations — the journal menu and the by-journal rows show the abbreviation next to the name", async ({ page }) => {
  await openTrend(page);
  await page.locator("[data-trend-filters] [data-filter-chip]").click();
  const menu = page.getByRole("dialog");
  const labels = menu.locator("label");
  await expect(labels).toHaveCount(ALL_JOURNALS.length);
  for (const [at, key] of ALL_JOURNALS.entries()) {
    await expect(labels.nth(at).locator(".font-mono")).toHaveText(journalAbbreviation(key));
    await expect(labels.nth(at)).toHaveText(`${journalAbbreviation(key)}${journalName(key)}`);
  }
  await page.keyboard.press("Escape");
  await openTrend(page, `topic=${TOPIC}&by_journal=true`);
  const heads = page.locator("[data-trend-table='journals'] [role=rowheader]");
  for (const [at, key] of ALL_JOURNALS.entries()) {
    await expect(heads.nth(at).locator(".font-mono")).toHaveText(journalAbbreviation(key));
    await expect(heads.nth(at)).toHaveText(`${journalAbbreviation(key)}${journalName(key)}`);
  }
});

// ── T11：鍵盤聚焦的底線、減少動態、網址、最早一年 ─────────────────────

test("T11: keyboard focus brightens the count link underline like hovering (readout sentence link, card count with its inner text)", async ({ page, browserName }) => {
  const primary = async () => tokenColor(page, "--color-text-primary");
  const bright = async (target: Locator, what: string) => {
    await expect.poll(async () => (await colorOf(target, "text-decoration-color"))[3], { message: `${what}: opaque on focus` }).toBeGreaterThan(0.99);
    expect(sameRgb(await colorOf(target, "text-decoration-color"), await primary()), `${what}: primary text colour`).toBe(true);
  };
  await openTrend(page, `topic=${TOPIC}`);
  await page.mouse.move(0, 0);
  const readout = page.locator("[data-trend-readout] a").first();
  expect((await colorOf(readout, "text-decoration-color"))[3]).toBeLessThan(0.5);
  await fromTop(page);
  await tabTo(page, browserName, readout, "readout count");
  await bright(readout, "readout count");
  await openTrend(page, "mode=count");
  await page.mouse.move(0, 0);
  const card = page.locator(`[data-trend-card='${TOPIC}'] a`);
  const text = card.locator(":scope > span");
  expect((await colorOf(text, "text-decoration-color"))[3]).toBeLessThan(0.5);
  await fromTop(page);
  await tabTo(page, browserName, card, "card count");
  await bright(card, "card count link");
  await bright(text, "card count text");
});

test("T11: reduced motion — the count links, their inner text and the filter buttons have no transition", async ({ page }) => {
  const duration = (target: Locator) => target.evaluate((element) => getComputedStyle(element).transitionDuration);
  const targets = (p: Page) => [
    p.locator(`[data-trend-card='${TOPIC}'] a`),
    p.locator(`[data-trend-card='${TOPIC}'] a > span`),
    p.locator("[data-trend-filters]").getByRole("button", { name: tr("mode.share"), exact: true }),
  ];
  await openTrend(page, "mode=count");
  for (const target of targets(page)) expect(Number.parseFloat(await duration(target))).toBeGreaterThan(0);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openTrend(page, "mode=count");
  for (const target of targets(page)) expect(await duration(target)).toBe("0s");
});

test("T11: url — journal=misq,misq counts once (one row by journal, the url keeps one); an unknown tab value is ignored and the topic tab still shows", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await openTrend(page, `journal=misq,misq&topic=${TOPIC}&by_journal=true`);
  await expect(page.locator("[data-filter-chip]").first()).toHaveText(tr("journal.some", { count: 1 }));
  expect(await page.locator("[data-trend-table='journals'] [data-journal]").evaluateAll((rows) => rows.map((row) => row.getAttribute("data-journal")))).toEqual(["misq"]);
  await expect.poll(() => searchOf(page).get("journal")).toBe("misq");
  const model = expectedModel(TREND_CUBE_FIXTURE, ["misq"]);
  expect(await readoutText(page)).toBe(expectedReadout(model, TOPIC, model.lastFull, "pooled"));
  for (const query of ["tab=pairs", "tab=%3Cscript%3E&weight=bogus&view=grid"]) {
    await openTrend(page, query);
    const tabs = page.getByRole("tab");
    await expect(tabs).toHaveCount(2);
    await expect(tabs).toHaveText([tr("page.topicTab"), tr("page.pairTab")]);
    await expect(page.getByRole("tab", { name: tr("page.topicTab") })).toHaveAttribute("aria-selected", "true");
    await expect(page.locator("[data-trend-card]")).toHaveCount(6);
    await expect(page.getByRole("button", { name: tr("weight.pooled"), exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("button", { name: tr("view.chart"), exact: true })).toHaveAttribute("aria-pressed", "true");
  }
  expect(errors).toEqual([]);
});

test("T11: on the earliest year the left arrow key stays there (no error, the gold rule on the first year)", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  for (const mode of ["pooled", "count"] as const) {
    await openTrend(page, `topic=${TOPIC}${mode === "count" ? "&mode=count" : ""}`);
    await moveReadoutTo(page, MODEL.lastFull, 0);
    await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 0, mode));
    await page.locator("[data-trend-main-chart]").press("ArrowLeft");
    await page.locator("[data-trend-main-chart]").press("ArrowLeft");
    await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 0, mode));
    await expectRuleOn(page, MODEL.years.years[0]!, `${mode}: earliest year`);
    await page.locator("[data-trend-main-chart]").press("ArrowRight");
    await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 1, mode));
  }
  expect(errors).toEqual([]);
});

// ── T12：params 改了，畫面跟著變 ─────────────────────────────────

test("T12: a different low_coverage_threshold moves the rings, the legend and the abstracts colour with it", async ({ page, apiMock }) => {
  const threshold = 0.8;
  const body: CubeResponse = { ...TREND_CUBE_FIXTURE, params: { ...TREND_CUBE_FIXTURE.params, low_coverage_threshold: threshold } };
  apiMock.cubeBody = body;
  const asOf = body.snapshot!.as_of;
  const lows = (params: CubeResponse["params"]) => coverageTable(body.rows, params, ALL_JOURNALS, asOf).rows.map((row) => row.cells.map((cell) => cell.low));
  const before = lows(TREND_CUBE_FIXTURE.params);
  const after = lows(body.params);
  expect(after, "the new threshold changes some cells").not.toEqual(before);
  const model = expectedModel(body);
  await openTrend(page, `topic=${TOPIC}&by_journal=true&topic_view=table`);
  for (const [at, journal] of ALL_JOURNALS.entries()) {
    const series = expectedJournals(body, ALL_JOURNALS, TOPIC)[at]!.series;
    const rings = (await journalCells(page, journal)).map((cell) => cell.ring);
    expect(rings, journal).toEqual(series.points.map((point, index) => point.total > 0 && after[at]![index]!));
  }
  await expect(page.locator("[data-trend-journals] > div").first().locator(":scope > span").last()).toHaveText(tr("journals.legendLow"));
  // 放大後表格「全部論文有摘要」：在 0.5 與 0.8 之間的年份照新的門檻變成次要文字色。
  const index = model.coverage.findIndex((year) => year.ratio !== null && year.ratio >= TREND_CUBE_FIXTURE.params.low_coverage_threshold && year.ratio < threshold);
  expect(index).toBeGreaterThanOrEqual(0);
  const { heads } = await detailColumns(page);
  const column = heads.indexOf(tr("detail.withAbstract"));
  const cell = page.locator("[data-trend-table='detail'] [role=row]").nth(index + 1).locator("[role=rowheader], [role=cell]").nth(column).locator(".font-mono");
  expect(sameRgb(await colorOf(cell, "color"), await tokenColor(page, "--color-text-secondary")), "abstracts cell under the new threshold").toBe(true);
});

test("T12: the reference years come from params (tracking_start_year 2017, baseline_years 2 → 2017–2018), not a fixed 2016–2018", async ({ page, apiMock }) => {
  const params = { ...TREND_CUBE_FIXTURE.params, tracking_start_year: 2017, baseline_years: 2 };
  const body: CubeResponse = { ...TREND_CUBE_FIXTURE, params, rows: TREND_CUBE_FIXTURE.rows.filter((row) => row.year >= params.tracking_start_year) };
  apiMock.cubeBody = body;
  const span = { from: params.tracking_start_year, to: params.tracking_start_year + params.baseline_years - 1 };
  const model = expectedModel(body);
  await openTrend(page, "mode=count");
  const note = page.locator("[data-trend-overview] [data-trend-reference]");
  await expect(note).toContainText(tr("ref.legend", span));
  expect((await tipText(page, tr("ref.why"), note))[1]).toBe(tr("ref.lineEach", span));
  await openTrend(page, `topic=${TOPIC}&mode=count`);
  await expect(page.locator("[data-trend-main-chart] svg").getByText(tr("ref.chartLine2", span), { exact: true })).toHaveCount(1);
  await openTrend(page, `topic=${TOPIC}&mode=count&topic_view=table`);
  await expect(page.locator("[data-trend-reference]")).toContainText(tr("ref.tableLegend", span));
  const { rows } = await detailColumns(page);
  expect(rows.map((row) => row[tr("detail.baseline")])).toEqual(topicOf(model, TOPIC).pooled.points.map((point) => formatBaselineCount(point.baseline) ?? "–"));
});

// ── T13：登入過期後登入，回到原本的樣子 ─────────────────────────────

test("T13: signed out while reading the counts — after signing in again, the same view comes back (journals, raw counts, zoom, by journal)", async ({ page, apiMock }) => {
  const some = ["misq", "isr"];
  const query = `journal=${some.join(",")}&mode=count&topic=${TOPIC}&by_journal=true`;
  apiMock.cube = "expired";
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?${query}`);
  await expect(page).toHaveURL(/\/login\?/);
  expect(new URL(page.url()).searchParams.get("expired")).toBe("true");
  apiMock.cube = "ok";
  apiMock.cubeBody = TREND_CUBE_FIXTURE;
  await page.getByRole("button", { name: TEXT["login:login.button.idle"]! }).click();
  await expect(page).toHaveURL(/\/trend\?/);
  await trendReady(page);
  expect(Object.fromEntries(searchOf(page))).toEqual({ journal: some.join(","), mode: "count", topic: TOPIC, by_journal: "true" });
  await expect(page.locator("[data-filter-chip]").first()).toHaveText(tr("journal.some", { count: some.length }));
  await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("main h2")).toHaveText(topicName(TOPIC));
  expect(await page.locator("[data-trend-table='journals'] [data-journal]").evaluateAll((rows) => rows.map((row) => row.getAttribute("data-journal")))).toEqual(some);
  const model = expectedModel(TREND_CUBE_FIXTURE, some);
  expect(await readoutText(page)).toBe(expectedReadout(model, TOPIC, model.lastFull, "count"));
});
