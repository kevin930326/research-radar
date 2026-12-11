// 趨勢頁「主題趨勢」（Story 9.3、9.4；EXPERIENCE 畫面 5、State Patterns「5. 趨勢」）：畫面上看得到的東西。
// - 預設資料是 fixtures/trend-cube.json（api-mock.ts 從 /trend 發出的計數方塊請求回它）；預期的數字都用 web/src/stats/ 的函式
//   對同一份資料算（trend-helpers.ts 的 expectedModel），不寫死。只有「假資料和設計稿相同」那一條寫死設計稿上的數字（TASK 第 7 點）。
// - State Patterns 的情境（空年、未滿 6 個月、今年還沒有論文、沒有論文、對照算不出來、另有 N 篇…）用 tests/golden/stats/ 的情境檔
//   換成小份的計數方塊（goldenCube），選的期刊寫進網址。
// - 互動（鍵盤、篇數連結的落點、底線、網址、寬度、導覽、axe）在 trend-interaction.spec.ts。
import { fileURLToPath } from "node:url";

import type { Locator, Page } from "@playwright/test";

import { gate } from "./api-mock.ts";
import { expect, test } from "./fixtures.ts";
import {
  AIS_JOURNALS,
  ALL_JOURNALS,
  DASH,
  DESKTOP,
  FOCUS,
  PHONE,
  TREND_CUBE_FIXTURE,
  TREND_URL,
  colorOf,
  count,
  detailColumns,
  expectedJournals,
  expectedModel,
  expectedReadout,
  goldenCube,
  journalCells,
  journalName,
  journalQuery,
  moveReadoutTo,
  openTrend,
  percent,
  points,
  readoutText,
  sameRgb,
  share1,
  tableText,
  tokenColor,
  topicName,
  topicOf,
  tr,
  trendReady,
} from "./trend-helpers.ts";
import { formatBaselineCount } from "../src/stats/format.ts";

const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));

const MODEL = expectedModel(TREND_CUBE_FIXTURE);
const EQUAL = expectedModel(TREND_CUBE_FIXTURE, ALL_JOURNALS, "journal_equal");

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** 一張小圖第二列（年份、數字）。 */
function cardRow(card: Locator): Locator {
  return card.locator(":scope > div").first();
}

/** 一張圖左邊的刻度字（0、一半、最上面）。 */
async function axisLabels(svg: Locator): Promise<string[]> {
  return svg.locator("text[text-anchor='end']").allTextContents();
}

/** 說明圖示打開後的說明框（用鍵盤打開：滑過會自己打開，點一下可能又關掉）。 */
async function openTip(page: Page, name: string, within: Locator | Page = page): Promise<Locator> {
  const trigger = within.getByRole("button", { name, exact: true });
  await trigger.focus();
  await trigger.press("Enter");
  await expect(trigger).toHaveAttribute("data-popup-open", "");
  const id = await trigger.getAttribute("id");
  return page.locator(`[aria-labelledby='${id}']`);
}

async function tipParagraphs(popup: Locator): Promise<string[]> {
  await expect(popup).toBeVisible();
  return popup.locator(":scope > span").allTextContents();
}

// ── 篩選列與分頁列（9.3 第一條） ─────────────────────────────

test("tabs: topic trends and topic pairs in that order, topic trends picked (keyword bursts come in Epic 12); the page title and the data date with no snapshot number", async ({ page }) => {
  await openTrend(page);
  const tabs = page.getByRole("tab");
  await expect(tabs).toHaveCount(2);
  await expect(tabs).toHaveText([tr("page.topicTab"), tr("page.pairTab")]);
  await expect(tabs.first()).toHaveAttribute("aria-selected", "true");
  await expect(page.locator("main h1")).toHaveText(tr("page.title"));
  // FR-40：數字旁標資料截止日（只有截至日期，沒有快照編號）。
  const bar = page.locator("[data-page='trend'] > :first-child");
  await expect(bar).toHaveText(tr("dataDate.bar.asOf", { date: MODEL.years.asOfDate }, "common"));
});

test("filter bar: journal button with the count, share / raw counts, the two ways with the three-sentence tip, chart / table; raw counts folds the ways away without moving the others", async ({ page }) => {
  await openTrend(page);
  const bar = page.locator("[data-trend-filters]");
  const chip = bar.locator("[data-filter-chip]");
  await expect(chip).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
  const share = bar.getByRole("button", { name: tr("mode.share"), exact: true });
  const raw = bar.getByRole("button", { name: tr("mode.count"), exact: true });
  const pooled = bar.getByRole("button", { name: tr("weight.pooled"), exact: true });
  const equal = bar.getByRole("button", { name: tr("weight.equal"), exact: true });
  const views = bar.getByRole("group", { name: tr("view.label") });
  const chart = views.getByRole("button", { name: tr("view.chart"), exact: true });
  const table = views.getByRole("button", { name: tr("view.table"), exact: true });
  await expect(share).toHaveAttribute("aria-pressed", "true");
  await expect(raw).toHaveAttribute("aria-pressed", "false");
  await expect(pooled).toHaveAttribute("aria-pressed", "true");
  await expect(equal).toHaveAttribute("aria-pressed", "false");
  await expect(chart).toHaveAttribute("aria-pressed", "true");
  await expect(table).toHaveAttribute("aria-pressed", "false");
  // 「圖」「表格」各至少 44 寬。
  for (const button of [chart, table]) expect((await button.boundingBox())!.width).toBeGreaterThanOrEqual(43.5);

  const tip = await openTip(page, tr("weight.tipLabel"), bar);
  expect(await tipParagraphs(tip)).toEqual([tr("weight.tipPooled"), tr("weight.tipEqual"), tr("weight.tipDiffer")]);
  await page.keyboard.press("Escape");
  await expect(tip).toBeHidden();

  const where = async () => Promise.all([chip, share, raw, chart, table].map(async (item) => (await item.boundingBox())!));
  const before = await where();
  await raw.click();
  await expect(raw).toHaveAttribute("aria-pressed", "true");
  await expect(page).toHaveURL(/[?&]mode=count(&|$)/);
  await expect(pooled).toHaveCount(0);
  await expect(equal).toHaveCount(0);
  await expect(bar.getByRole("button", { name: tr("weight.tipLabel") })).toHaveCount(0);
  const after = await where();
  after.forEach((box, at) => {
    expect(Math.abs(box.x - before[at]!.x), `control ${at} x`).toBeLessThanOrEqual(0.5);
    expect(Math.abs(box.y - before[at]!.y), `control ${at} y`).toBeLessThanOrEqual(0.5);
  });

  await share.click();
  await equal.click();
  await expect(equal).toHaveAttribute("aria-pressed", "true");
  await expect(page).toHaveURL(/[?&]weight=equal(&|$)/);
});

test("journal menu: quick picks all N and AIS core N, one row per journal (abbreviation and name), the button says what is picked", async ({ page }) => {
  await openTrend(page);
  const chip = page.locator("[data-trend-filters] [data-filter-chip]");
  await chip.click();
  const menu = page.getByRole("dialog");
  await expect(menu).toBeVisible();
  const all = menu.getByRole("button", { name: tr("journal.quickAll", { count: ALL_JOURNALS.length }) });
  const ais = menu.getByRole("button", { name: tr("journal.ais", { count: AIS_JOURNALS.length }) });
  await expect(all).toHaveAttribute("aria-pressed", "true");
  await expect(ais).toHaveAttribute("aria-pressed", "false");
  const boxes = menu.getByRole("checkbox");
  await expect(boxes).toHaveCount(ALL_JOURNALS.length);
  for (const [at, key] of ALL_JOURNALS.entries()) {
    await expect(menu.locator("label").nth(at)).toContainText(journalName(key));
  }
  await ais.click();
  await expect(chip).toHaveText(tr("journal.ais", { count: AIS_JOURNALS.length }));
  await expect(page).toHaveURL(new RegExp(`[?&]journal=${AIS_JOURNALS.join("%2C")}(&|$)`));
  await trendReady(page);
  // 再拿掉一本：「選了 N 本期刊」。
  await menu.getByRole("checkbox", { name: new RegExp(journalName(AIS_JOURNALS[0]!)) }).click();
  await expect(chip).toHaveText(tr("journal.some", { count: AIS_JOURNALS.length - 1 }));
  await all.click();
  await expect(chip).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
  expect(new URL(page.url()).searchParams.has("journal")).toBe(false);
});

// ── 總覽：說明句、排序行、成長怎麼算（9.3 第二條） ─────────────────

test("overview: the caption three ways and the sort line two ways; the growth tip follows the current-year state (included, before cutoff, current year empty)", async ({ page, apiMock }) => {
  const growth = MODEL.topics[0]!.growth;
  const years = {
    laterFrom: growth.later.years[0]!,
    laterTo: growth.later.years.at(-1)!,
    earlierFrom: growth.earlier.years[0]!,
    earlierTo: growth.earlier.years.at(-1)!,
  };
  const overview = page.locator("[data-trend-overview]");
  await openTrend(page);
  await expect(overview.locator("> p").first()).toHaveText(tr("overview.captionPooled"));
  await expect(overview.locator("> p").nth(1)).toHaveText(tr("overview.sortShare", years));
  const [, month, day] = MODEL.years.asOfDate.split("-");
  const values = { window: growth.later.years.length, ...years, year: MODEL.years.currentYear, month: Number(month), day: Number(day) };
  expect(MODEL.years.currentYearStatus).toBe("included");
  expect(await tipParagraphs(await openTip(page, tr("growth.tipLabel")))).toEqual([tr("growth.tipIncluded", values)]);

  await openTrend(page, "weight=equal");
  await expect(overview.locator("> p").first()).toHaveText(tr("overview.captionEqual"));
  await expect(overview.locator("> p").nth(1)).toHaveText(tr("overview.sortShare", years));
  await openTrend(page, "mode=count");
  await expect(overview.locator("> p").first()).toHaveText(tr("overview.captionCount"));
  await expect(overview.locator("> p").nth(1)).toHaveText(tr("overview.sortCount", years));

  // 還沒滿 6 個月（情境 8：台北 2026-06-30）與滿 6 個月但選的期刊今年還沒有論文（情境 9）。
  for (const [file, at, key] of [
    ["trend-08-cutoff-taipei-date.json", 0, "growth.tipBeforeCutoff"],
    ["trend-09-current-year-empty.json", 0, "growth.tipCurrentEmpty"],
  ] as const) {
    const { body, journals } = goldenCube(file, at);
    apiMock.cubeBody = body;
    const model = expectedModel(body, journals);
    const entry = model.topics[0]!.growth;
    const [, m, d] = model.years.asOfDate.split("-");
    await openTrend(page, journalQuery(journals));
    expect(await tipParagraphs(await openTip(page, tr("growth.tipLabel")))).toEqual([
      tr(key, {
        window: entry.later.years.length,
        laterFrom: entry.later.years[0]!,
        laterTo: entry.later.years.at(-1)!,
        earlierFrom: entry.earlier.years[0]!,
        earlierTo: entry.earlier.years.at(-1)!,
        year: model.years.currentYear,
        month: Number(m),
        day: Number(d),
      }),
    ]);
  }
});

// ── 六張小圖（9.3 第三條；TASK 第 2 點） ─────────────────────────

for (const mode of ["pooled", "equal", "count"] as const) {
  test(`small multiples (${mode}): ordered by growth, name›, growth in points, last full year with its number, shared axis, chart name`, async ({ page }) => {
    const model = mode === "equal" ? EQUAL : MODEL;
    await openTrend(page, mode === "pooled" ? "" : mode === "equal" ? "weight=equal" : "mode=count");
    const cards = page.locator("[data-trend-card]");
    await expect(cards).toHaveCount(6);
    // 照成長由多到少（growthRanking 的順序；由左到右、由上到下＝文件順序）。
    expect(await cards.evaluateAll((list) => list.map((card) => card.getAttribute("data-trend-card")))).toEqual(model.topics.map((entry) => entry.key));
    const primary = await tokenColor(page, "--color-text-primary");
    const secondary = await tokenColor(page, "--color-text-secondary");
    const year = model.years.years[model.lastFull]!;
    const labels: string[][] = [];
    for (const entry of model.topics) {
      const card = page.locator(`[data-trend-card='${entry.key}']`);
      const name = topicName(entry.key);
      const growth = points(entry.growth.growth);
      const button = card.getByRole("button");
      await expect(button).toHaveText(`${name}›${growth}${tr("growth.unit")}${tr("card.zoomHint")}`);
      // 名稱是看得到的字（「›」對報讀器隱藏）後面接「，放大看」。
      await expect(button).toHaveAccessibleName(new RegExp(`^${[name, growth, tr("growth.unit"), tr("card.zoomHint")].map(escapeRegExp).join("\\s*")}$`));
      // 正的成長用主要文字色，0 與負的用次要文字色。
      const growthColour = await colorOf(button.getByText(growth, { exact: true }), "color");
      expect(sameRgb(growthColour, growth.startsWith("+") ? primary : secondary), `${entry.key} growth colour`).toBe(true);
      const row = cardRow(card);
      await expect(row.locator(":scope > *").first()).toHaveText(String(year));
      const point = (mode === "count" ? entry.pooled : entry.weighted).points[model.lastFull]!;
      const value = row.locator(":scope > *").nth(1);
      if (mode === "count") {
        await expect(value).toHaveText(tr("card.papers", { count: count(point.count) }));
        expect(await value.evaluate((element) => element.tagName)).toBe(point.count === 0 ? "SPAN" : "A");
      } else {
        await expect(value).toHaveText(share1(point.share));
        await expect(row.locator("a")).toHaveCount(0);
      }
      const svg = card.locator("svg[data-trend-chart]");
      await expect(svg).toHaveAttribute("data-trend-chart", mode === "count" ? "bars" : "line");
      await expect(svg).toHaveAccessibleName(mode === "count" ? tr("card.chartCount", { topic: name }) : tr("card.chartShare", { topic: name }));
      labels.push(await axisLabels(svg));
      // 橫軸標 2016、2021、2026 與「到 11/12」。
      const years = model.years.years;
      expect(await svg.locator("text[data-year-label]").allTextContents()).toEqual([years[0], years[(years.length - 1) >> 1], years.at(-1)].map(String));
      await expect(svg.getByText(tr("axis.partial", { date: model.partial }), { exact: true })).toHaveCount(1);
    }
    // 共用縱軸：六張的刻度字一樣。
    for (const list of labels) expect(list).toEqual(labels[0]);
  });
}

// ── 放大（9.3 第四、五條） ─────────────────────────────────────

test("zoom: a small card, its chart, or a table topic name opens one topic; the top row has the back link and the six names in overview order; switching and going back", async ({ page }) => {
  await openTrend(page);
  const first = MODEL.topics[0]!.key;
  const second = MODEL.topics[1]!.key;
  await page.locator(`[data-trend-card='${first}'] button`).click();
  await expect(page.locator(`[data-trend-focus='${first}']`)).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`[?&]topic=${first}(&|$)`));
  const back = page.locator("[data-trend-back]");
  await expect(back).toHaveText(tr("focus.back"));
  expect(await back.evaluate((element) => element.tagName)).toBe("A");
  const names = page.getByRole("group", { name: tr("focus.switch") }).getByRole("button");
  await expect(names).toHaveText(MODEL.topics.map((entry) => topicName(entry.key)));
  await expect(names.first()).toHaveAttribute("aria-pressed", "true");
  for (const name of await names.all()) expect((await name.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  await expect(page.locator("main h2")).toHaveText(topicName(first));
  await names.nth(1).click();
  await expect(page.locator(`[data-trend-focus='${second}']`)).toBeVisible();
  await expect(page.locator("main h2")).toHaveText(topicName(second));
  await back.click();
  await expect(page.locator("[data-trend-overview]")).toBeVisible();
  expect(new URL(page.url()).searchParams.has("topic")).toBe(false);

  // 點小圖的圖本身也放大。
  await trendReady(page);
  await page.locator(`[data-trend-card='${second}'] svg`).click();
  await expect(page.locator(`[data-trend-focus='${second}']`)).toBeVisible();

  // 總覽表的主題名稱（「›」在按鈕裡）放大；回到總覽時總覽還是表格。
  await openTrend(page, "view=table");
  await page.getByRole("button", { name: tr("card.zoom", { topic: topicName(second) }) }).click();
  await expect(page.locator(`[data-trend-focus='${second}']`)).toBeVisible();
  await page.locator("[data-trend-back]").click();
  await expect(page.locator("[data-trend-table='overview']")).toBeVisible();
  expect(new URL(page.url()).searchParams.get("view")).toBe("table");
});

test("phone zoom: only the back link above; the title is a drop-down listing the six topics (current one gold), choosing one switches", async ({ page }) => {
  await openTrend(page, `topic=${MODEL.topics[0]!.key}`, PHONE);
  await expect(page.getByRole("group", { name: tr("focus.switch") })).toHaveCount(0);
  await expect(page.locator("[data-trend-back]")).toBeVisible();
  const title = page.locator("main h2").getByRole("button");
  await expect(title).toHaveText(topicName(MODEL.topics[0]!.key));
  await title.click();
  const menu = page.getByRole("dialog");
  const items = menu.getByRole("button");
  await expect(items).toHaveText(MODEL.topics.map((entry) => topicName(entry.key)));
  const gold = await tokenColor(page, "--color-accent-gold");
  expect(sameRgb(await colorOf(items.first(), "color"), gold)).toBe(true);
  expect(sameRgb(await colorOf(items.nth(1), "color"), gold)).toBe(false);
  for (const item of await items.all()) expect((await item.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  await items.nth(2).click();
  await expect(menu).toBeHidden();
  await expect(page.locator(`[data-trend-focus='${MODEL.topics[2]!.key}']`)).toBeVisible();
  await expect(title).toHaveText(topicName(MODEL.topics[2]!.key));
});

test("zoomed main chart: one line only, its own vertical axis, the gold rule on the readout year, and the readout written three ways", async ({ page }) => {
  // 占比最小的主題：放大後的縱軸照它自己的範圍，比六張共用的小。
  const smallest = [...MODEL.topics].sort((a, b) => a.weighted.points[MODEL.lastFull]!.share! - b.weighted.points[MODEL.lastFull]!.share!)[0]!.key;
  await openTrend(page);
  const shared = await axisLabels(page.locator("[data-trend-card] svg").first());
  await openTrend(page, `topic=${smallest}`);
  const svg = page.locator("[data-trend-main-chart] svg");
  const own = await axisLabels(svg);
  expect(parseFloat(own[2]!)).toBeLessThan(parseFloat(shared[2]!));
  const entry = topicOf(MODEL, smallest);
  const max = Math.max(...entry.weighted.points.map((point) => point.share ?? 0));
  expect(parseFloat(own[2]!) / 100, "the top grid line is not below the highest value").toBeGreaterThanOrEqual(max);
  // 只有這一條線：完整年度一段實線＋最後一段虛線，每一年一個點，沒有其他主題的背景線與線尾名稱。
  await expect(svg.locator("path")).toHaveCount(2);
  await expect(svg.locator("circle")).toHaveCount(MODEL.years.years.length);
  for (const other of FOCUS.filter((key) => key !== smallest)) await expect(svg.getByText(topicName(other))).toHaveCount(0);
  // 金色直線對著讀數的年份（預設最近一個完整年度），那一年的年份字是金色。
  const gold = await tokenColor(page, "--color-accent-gold");
  const year = MODEL.years.years[MODEL.lastFull]!;
  const rule = svg.locator("[data-chart-selected]");
  const label = svg.locator(`text[data-year-label='${year}']`);
  expect(Number(await rule.getAttribute("x1"))).toBeCloseTo(Number(await label.getAttribute("x")), 3);
  expect(sameRgb(await colorOf(rule, "stroke"), gold)).toBe(true);
  expect(sameRgb(await colorOf(label, "fill"), gold)).toBe(true);
  expect(sameRgb(await colorOf(svg.locator(`text[data-year-label='${year - 1}']`), "fill"), gold)).toBe(false);
  expect(await readoutText(page)).toBe(expectedReadout(MODEL, smallest, MODEL.lastFull, "pooled"));
  // 讀數不寫有摘要的比例（第 119 項）。
  expect(await readoutText(page)).not.toContain(percent(MODEL.coverage[MODEL.lastFull]!.ratio));

  await openTrend(page, `topic=${smallest}&weight=equal`);
  expect(await readoutText(page)).toBe(expectedReadout(EQUAL, smallest, EQUAL.lastFull, "equal"));
  await openTrend(page, `topic=${smallest}&mode=count`);
  expect(await readoutText(page)).toBe(expectedReadout(MODEL, smallest, MODEL.lastFull, "count"));
});

// ── 未滿一年與頁尾（9.3 第七條；State Patterns「未滿一年」） ─────────────

test("current year: dashed last segment and a hollow dot, the cut-off date under the year; bars of the current year are outlines only", async ({ page }) => {
  const topic = MODEL.topics[0]!.key;
  await openTrend(page, `topic=${topic}`);
  const svg = page.locator("[data-trend-main-chart] svg");
  const dashed = svg.locator("path[stroke-dasharray]");
  await expect(dashed).toHaveCount(1);
  await expect(svg.locator("path:not([stroke-dasharray])")).toHaveCount(1);
  const background = await tokenColor(page, "--color-background");
  const white = await tokenColor(page, "--color-data-white");
  const dots = svg.locator("circle");
  expect(sameRgb(await colorOf(dots.last(), "fill"), background), "current-year dot is hollow").toBe(true);
  expect(sameRgb(await colorOf(dots.first(), "fill"), white), "full-year dot is solid").toBe(true);
  const current = MODEL.years.years[MODEL.current]!;
  await expect(svg.locator(`text[data-year-label='${current}']`)).toHaveText(String(current));
  await expect(svg.getByText(tr("axis.partial", { date: MODEL.partial }), { exact: true })).toHaveCount(1);

  await openTrend(page, `topic=${topic}&mode=count`);
  const bars = page.locator("[data-trend-main-chart] svg rect");
  await expect(bars).toHaveCount(MODEL.years.years.length);
  expect(await bars.last().getAttribute("fill")).toBe("none");
  expect(await bars.last().getAttribute("stroke-dasharray")).toBe("3 3");
  expect(sameRgb(await colorOf(bars.first(), "fill"), white)).toBe(true);
  expect(await bars.first().getAttribute("stroke-dasharray")).toBeNull();
});

test("footer notes: the partial-year line, the caution, 6 of N topics with the unclassified count (axisTotals) and the abstract ratios (coverageByYear)", async ({ page }) => {
  await openTrend(page);
  const notes = page.locator("[data-trend-notes] p");
  const [, month, day] = MODEL.years.asOfDate.split("-");
  const axis = MODEL.axis;
  await expect(notes).toHaveText([
    tr("notes.partialIncluded", { year: MODEL.years.currentYear, month: Number(month), day: Number(day) }),
    tr("notes.caution"),
    tr("notes.scope", { all: 8, shown: 6, from: axis.fromYear, to: axis.toYear, total: count(axis.total), unclassified: count(axis.unclassified) }),
    tr("notes.abstracts", {
      firstYear: MODEL.years.years[0]!,
      firstRatio: percent(MODEL.coverage[0]!.ratio),
      lastYear: MODEL.years.years[MODEL.lastFull]!,
      lastRatio: percent(MODEL.coverage[MODEL.lastFull]!.ratio),
    }),
  ]);
  // 沒有出版年比當年度晚的論文：不顯示「另有 N 篇」。
  expect(MODEL.later).toBeNull();
  await expect(page.locator("[data-trend-later]")).toHaveCount(0);
});

test("the trend fixture shows the design's numbers: 10,597 papers, 469 in no topic, AI 2025 198 of 1,083 (18.3%)", async ({ page }) => {
  // TASK PR 1 第 7 點的核對（設計稿上的數字，寫死）。
  await openTrend(page, "topic=ai_data_analytics");
  const scope = page.locator("[data-trend-notes] p").nth(2);
  await expect(scope).toContainText("10,597");
  await expect(scope).toContainText("469");
  const readout = page.locator("[data-trend-readout]");
  await expect(readout).toContainText("2025");
  await expect(readout).toContainText("18.3%");
  await expect(readout.getByRole("link")).toHaveText([`198 ${tr("readout.unit")}`, `1,083 ${tr("readout.unit")}`]);
});

// ── 總覽表（9.3「圖表的兩項」；TASK 第 2 點） ──────────────────────

for (const mode of ["pooled", "equal", "count"] as const) {
  test(`overview table (${mode}): topics × years in growth order, the growth column and the all-papers row, every cell from stats`, async ({ page }) => {
    const model = mode === "equal" ? EQUAL : MODEL;
    await openTrend(page, `view=table${mode === "pooled" ? "" : mode === "equal" ? "&weight=equal" : "&mode=count"}`);
    const table = page.locator("[data-trend-table='overview']");
    await expect(table).toHaveAccessibleName(mode === "count" ? tr("table.nameCount") : tr("table.nameShare"));
    const [head, ...rows] = await tableText(table);
    const years = model.years.years;
    expect(head).toEqual([
      tr("table.topic"),
      ...years.map((year, at) => (at === model.current ? `${year}${tr("axis.partial", { date: model.partial })}` : String(year))),
      `${mode === "count" ? tr("table.shareGrowth") : tr("table.growth")}${tr("growth.unit")}`,
    ]);
    expect(rows).toHaveLength(model.topics.length + 1);
    model.topics.forEach((entry, at) => {
      const series = mode === "count" ? entry.pooled : entry.weighted;
      expect(rows[at], entry.key).toEqual([
        `${topicName(entry.key)}›`,
        ...series.points.map((point) => (point.share === null ? DASH : mode === "count" ? count(point.count) : share1(point.share))),
        points(entry.growth.growth),
      ]);
    });
    const totals = model.topics[0]!.pooled.points;
    expect(rows.at(-1)).toEqual([`${tr("table.allPapers")}${tr("table.papersUnit")}`, ...totals.map((point) => count(point.total)), ""]);
    // 全部論文那一列是連結（0 篇不是）；原始篇數時主題的格子也是連結。
    const lastRow = table.locator("[role=row]").last();
    await expect(lastRow.getByRole("link")).toHaveCount(totals.filter((point) => point.total > 0).length);
    const topicLinks = table.locator("[role=row][data-topic] a");
    const linked = mode === "count" ? model.topics.flatMap((entry) => entry.pooled.points.filter((point) => point.share !== null && point.count > 0)).length : 0;
    await expect(topicLinks).toHaveCount(linked);
    // 當年度那一欄左邊一條直的虛線。
    const dashes = table.locator("span.border-dashed");
    await expect(dashes).toHaveCount(model.topics.length + 2);
  });
}

test("phone overview table: topic names stay put, the years scroll sideways and open scrolled to the far right; the swipe hint", async ({ page }) => {
  await openTrend(page, "view=table", PHONE);
  await expect(page.getByText(tr("table.swipe"), { exact: true })).toBeVisible();
  const scroller = page.locator("[data-trend-scroll]");
  const metrics = await scroller.evaluate((element) => ({ left: element.scrollLeft, max: element.scrollWidth - element.clientWidth }));
  expect(metrics.max).toBeGreaterThan(0);
  expect(Math.abs(metrics.left - metrics.max)).toBeLessThanOrEqual(1);
  const header = page.locator("[data-trend-table='overview'] [role=rowheader]").first();
  expect(await header.evaluate((element) => getComputedStyle(element).position)).toBe("sticky");
  const before = (await header.boundingBox())!.x;
  await scroller.evaluate((element) => {
    element.scrollLeft = 0;
  });
  expect((await header.boundingBox())!.x).toBeCloseTo(before, 0);
  // 頁面本身不橫向捲動。
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(PHONE.width);
});

// ── 表格與圖逐格相同（TASK 第 1 點） ─────────────────────────────

for (const mode of ["pooled", "equal", "count"] as const) {
  test(`chart and table agree cell by cell (${mode}): small cards = overview table; every readout year = the zoomed table row`, async ({ page }) => {
    const model = mode === "equal" ? EQUAL : MODEL;
    const query = mode === "pooled" ? "" : mode === "equal" ? "weight=equal" : "mode=count";
    await openTrend(page, query);
    const cards: Record<string, { value: string; growth: string }> = {};
    for (const entry of model.topics) {
      const card = page.locator(`[data-trend-card='${entry.key}']`);
      const value = ((await cardRow(card).locator(":scope > *").nth(1).textContent()) ?? "").trim();
      const growth = (await card.getByRole("button").locator(".font-mono").textContent())!.trim();
      cards[entry.key] = { value, growth };
    }
    await page.locator("[data-trend-filters]").getByRole("button", { name: tr("view.table"), exact: true }).click();
    const [head, ...rows] = await tableText(page.locator("[data-trend-table='overview']"));
    const lastFullColumn = model.lastFull + 1;
    for (const [at, entry] of model.topics.entries()) {
      const row = rows[at]!;
      const cell = row[lastFullColumn]!;
      expect(cards[entry.key]!.value, `${entry.key}: card vs table (${head![lastFullColumn]})`).toBe(mode === "count" ? tr("card.papers", { count: cell }) : cell);
      expect(cards[entry.key]!.growth, `${entry.key}: growth`).toBe(row.at(-1));
    }

    // 放大：讀數換到每一年，和放大後表格的同一列相同。
    const topic = model.topics[0]!.key;
    await openTrend(page, `${query}${query === "" ? "" : "&"}topic=${topic}`);
    const readouts: string[] = [];
    await moveReadoutTo(page, model.lastFull, 0);
    for (let index = 0; index < model.years.years.length; index += 1) {
      if (index > 0) await page.locator("[data-trend-main-chart]").press("ArrowRight");
      await expect(page.locator("[data-trend-readout] > div").first()).toContainText(String(model.years.years[index]));
      readouts.push(await readoutText(page));
    }
    await page.locator("[data-trend-filters]").getByRole("button", { name: tr("view.table"), exact: true }).click();
    const { heads, rows: detail } = await detailColumns(page);
    const shareHead = mode === "equal" ? tr("detail.equalShare") : tr("detail.share");
    detail.forEach((row, index) => {
      const year = model.years.years[index]!;
      const yearText = index === model.current ? tr("readout.partialYear", { year, date: model.partial }) : String(year);
      const text =
        row[shareHead] === DASH
          ? `${yearText}${tr("readout.emptyYear")}`
          : mode === "count"
            ? `${yearText}${row[tr("detail.papers")]}${tr("readout.unit")}${tr("readout.countLine", { total: row[tr("detail.allPapers")]!, share: row[tr("detail.share")]! })}`
            : `${yearText}${row[shareHead]}${mode === "equal" ? tr("readout.journals", { count: topicOf(model, topic).weighted.points[index]!.journalsAveraged! }) : ""}${tr("readout.shareLine", { count: row[tr("detail.papers")]!, total: row[tr("detail.allPapers")]! })}`;
      expect(readouts[index], `${year}: readout vs table (${heads.join(" / ")})`).toBe(text);
    });
  });
}

// 審查 T1：三種看法都比（原本少了各期刊平均）；讀數、展開各期刊的格子都逐字等於放大後表格的同一列（原本用 toContain，
// 「18 篇」會被「8 篇」當成相同）；0 篇的格子與讀數的 0 不是連結。
for (const mode of ["pooled", "equal", "count"] as const) {
  test(`chart and table agree for the by-journal table (${mode}): with one journal picked, every readout year = that journal's row = the zoomed table, word for word; 0 is never a link`, async ({ page }) => {
    const journal = "misq";
    const topic = "ai_data_analytics";
    const model = expectedModel(TREND_CUBE_FIXTURE, [journal], mode === "equal" ? "journal_equal" : "pooled");
    const query = mode === "pooled" ? "" : mode === "equal" ? "&weight=equal" : "&mode=count";
    await openTrend(page, `journal=${journal}&topic=${topic}&by_journal=true${query}`);
    const cells = await journalCells(page, journal);
    expect(cells).toHaveLength(model.years.years.length);
    // 這份資料 misq 有「有論文、這個主題 0 篇」的年：0 的那一格才驗得到。
    expect(cells.some((cell) => cell.number === "0")).toBe(true);
    await moveReadoutTo(page, model.lastFull, 0);
    const readouts: string[] = [];
    const readoutLinks: number[] = [];
    for (let index = 0; index < model.years.years.length; index += 1) {
      if (index > 0) await page.locator("[data-trend-main-chart]").press("ArrowRight");
      await expect(page.locator("[data-trend-readout] > div").first()).toContainText(String(model.years.years[index]));
      readouts.push(await readoutText(page));
      readoutLinks.push(await page.locator("[data-trend-readout] a").count());
    }
    await page.locator("[data-trend-filters]").getByRole("button", { name: tr("view.table"), exact: true }).click();
    const { rows } = await detailColumns(page);
    // 換成表格後，展開各期刊那一張不變。
    expect(await journalCells(page, journal)).toEqual(cells);
    const shareHead = mode === "equal" ? tr("detail.equalShare") : tr("detail.share");
    const entry = topicOf(model, topic);
    cells.forEach((cell, index) => {
      const row = rows[index]!;
      const year = model.years.years[index]!;
      const yearText = index === model.current ? tr("readout.partialYear", { year, date: model.partial }) : String(year);
      const papers = row[tr("detail.papers")]!;
      const total = row[tr("detail.allPapers")]!;
      if (row[shareHead] === DASH) {
        expect(cell, `${year}: empty year`).toEqual({ number: DASH, link: null, ring: false });
        expect(readouts[index], `${year}: readout`).toBe(`${yearText}${tr("readout.emptyYear")}`);
        expect(readoutLinks[index], `${year}: no links`).toBe(0);
        return;
      }
      const readout =
        mode === "count"
          ? `${yearText}${papers}${tr("readout.unit")}${tr("readout.countLine", { total, share: row[tr("detail.share")]! })}`
          : `${yearText}${row[shareHead]}${mode === "equal" ? tr("readout.journals", { count: entry.weighted.points[index]!.journalsAveraged! }) : ""}${tr("readout.shareLine", { count: papers, total })}`;
      expect(readouts[index], `${year}: readout = table row`).toBe(readout);
      // 讀數的連結：這個主題的篇數（0 篇不是連結）與全部。
      expect(readoutLinks[index], `${year}: readout links`).toBe((papers === "0" ? 0 : 1) + (total === "0" ? 0 : 1));
      if (papers === "0") {
        expect(cell, `${year}: 0 is dim text, not a link`).toEqual({ number: "0", link: null, ring: cell.ring });
      } else if (mode === "count") {
        expect(cell, `${year}: count`).toEqual({ number: null, link: papers, ring: cell.ring });
      } else {
        expect(`${cell.number}%`, `${year}: share`).toBe(row[shareHead]);
        expect(cell.link, `${year}: count`).toBe(papers);
      }
    });
  });
}

// ── 放大後的表格與展開各期刊（9.4；TASK 第 2 點、補充的對照篇數欄） ─────────

for (const mode of ["pooled", "equal", "count"] as const) {
  test(`zoomed table (${mode}, desktop): the columns, every cell from stats, the baseline column is formatBaselineCount and never a link`, async ({ page }) => {
    const model = mode === "equal" ? EQUAL : MODEL;
    const topic = "ai_data_analytics";
    await openTrend(page, `topic=${topic}&topic_view=table${mode === "pooled" ? "" : mode === "equal" ? "&weight=equal" : "&mode=count"}`);
    const table = page.locator("[data-trend-table='detail']");
    await expect(table).toHaveAccessibleName(topicName(topic));
    // 表格時不顯示讀數。
    await expect(page.locator("[data-trend-readout]")).toHaveCount(0);
    const { heads, rows } = await detailColumns(page);
    const share = mode === "equal" ? tr("detail.equalShare") : tr("detail.share");
    expect(heads).toEqual(
      mode === "count"
        ? [tr("detail.year"), tr("detail.papers"), tr("detail.baseline"), tr("detail.share"), tr("detail.allPapers"), tr("detail.withAbstract")]
        : [tr("detail.year"), share, tr("detail.papers"), tr("detail.allPapers"), tr("detail.withAbstract")],
    );
    const entry = topicOf(model, topic);
    rows.forEach((row, index) => {
      const pooled = entry.pooled.points[index]!;
      const weighted = entry.weighted.points[index]!;
      const year = model.years.years[index]!;
      const expected: Record<string, string> = {
        [tr("detail.year")]: index === model.current ? `${year}${tr("axis.partial", { date: model.partial })}` : String(year),
        [tr("detail.papers")]: count(pooled.count),
        [tr("detail.allPapers")]: count(pooled.total),
        [tr("detail.withAbstract")]: percent(model.coverage[index]!.ratio),
      };
      if (mode === "count") {
        expected[tr("detail.share")] = share1(pooled.share);
        expected[tr("detail.baseline")] = formatBaselineCount(pooled.baseline) ?? DASH;
      } else {
        expected[share] = share1(weighted.share);
      }
      expect(row, String(year)).toEqual(expected);
    });
    // 「篇數」「全部論文」是連結；其他欄不是。
    const links = table.getByRole("link");
    const expectedLinks = rows.length * 2 - entry.pooled.points.filter((point) => point.count === 0).length - entry.pooled.points.filter((point) => point.total === 0).length;
    await expect(links).toHaveCount(expectedLinks);
    if (mode === "count") {
      const column = heads.indexOf(tr("detail.baseline"));
      const baselineCells = table.locator(`[role=row] > [role=cell]:nth-child(${column + 1})`);
      await expect(baselineCells.locator("a")).toHaveCount(0);
      const decorations = await baselineCells.evaluateAll((cells) => cells.map((cell) => getComputedStyle(cell.firstElementChild!).textDecorationLine));
      expect(new Set(decorations)).toEqual(new Set(["none"]));
      // 表格下一行「對照篇數：…」＋「為什麼要對照」。
      const note = page.locator("[data-trend-reference]");
      await expect(note).toContainText(tr("ref.tableLegend", { from: 2016, to: 2018 }));
      await expect(note).toContainText(tr("ref.why"));
    }
    // 再按「圖」換回來。
    await page.locator("[data-trend-filters]").getByRole("button", { name: tr("view.chart"), exact: true }).click();
    await expect(page.locator("[data-trend-main-chart] svg")).toHaveCount(1);
    await expect(table).toHaveCount(0);
  });
}

test("zoomed table on a phone: four columns (year, share, papers, all; raw counts: year, papers, baseline, all), no sideways scroll", async ({ page }) => {
  const topic = "ai_data_analytics";
  const entry = topicOf(MODEL, topic);
  for (const [query, heads] of [
    ["", [tr("detail.year"), tr("detail.share"), tr("detail.papers"), tr("detail.allShort")]],
    ["&weight=equal", [tr("detail.year"), tr("detail.equalShareShort"), tr("detail.papers"), tr("detail.allShort")]],
    ["&mode=count", [tr("detail.year"), tr("detail.papers"), tr("detail.baselineShort"), tr("detail.allShort")]],
  ] as const) {
    await openTrend(page, `topic=${topic}&topic_view=table${query}`, PHONE);
    const { heads: shown, rows } = await detailColumns(page);
    expect(shown).toEqual(heads);
    if (query === "&mode=count") {
      expect(rows.map((row) => row[tr("detail.baselineShort")])).toEqual(entry.pooled.points.map((point) => formatBaselineCount(point.baseline) ?? DASH));
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(PHONE.width);
  }
});

for (const mode of ["share", "count"] as const) {
  test(`by journal (${mode}): one row per journal (abbreviation and name), cells from stats, 0 is dim and not a link, empty years are –, the legend`, async ({ page }) => {
    const topic = "ai_data_analytics";
    await openTrend(page, `topic=${topic}${mode === "count" ? "&mode=count" : ""}`);
    const toggle = page.getByRole("button", { name: tr("journals.expand") });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(page).toHaveURL(/[?&]by_journal=true(&|$)/);
    const table = page.locator("[data-trend-table='journals']");
    await expect(table).toBeVisible();
    const legend = page.locator("[data-trend-journals] > div").first();
    const expectedLegend = mode === "share" ? [tr("journals.legendShare"), tr("journals.legendEmpty")] : [tr("journals.legendEmpty")];
    const journals = expectedJournals(TREND_CUBE_FIXTURE, ALL_JOURNALS, topic);
    const anyLow = journals.some((row) => row.table.rows.some((line) => line.cells.some((cell) => cell.low)));
    await expect(legend.locator(":scope > span")).toHaveText(anyLow ? [...expectedLegend, tr("journals.legendLow")] : expectedLegend);
    const rowHeads = table.locator("[role=rowheader]");
    await expect(rowHeads).toHaveCount(ALL_JOURNALS.length);
    const tertiary = await tokenColor(page, "--color-text-tertiary");
    for (const [at, { journal, series, table: coverage }] of journals.entries()) {
      await expect(rowHeads.nth(at)).toContainText(journalName(journal));
      await expect(rowHeads.nth(at).locator("[title]")).toHaveAttribute("title", journalName(journal));
      const cells = await journalCells(page, journal);
      const expected = series.points.map((point, index) => {
        const ring = point.total > 0 && coverage.rows[at]!.cells[index]!.low;
        if (point.total === 0) return { number: DASH, link: null, ring: false };
        if (point.count === 0) return { number: "0", link: null, ring };
        if (mode === "count") return { number: null, link: count(point.count), ring };
        return { number: share1(point.share).replace("%", ""), link: count(point.count), ring };
      });
      expect(cells, journal).toEqual(expected);
      const zero = series.points.findIndex((point) => point.total > 0 && point.count === 0);
      if (zero >= 0) {
        const cell = page.locator(`[data-trend-table='journals'] [data-journal='${journal}'] [role=cell]`).nth(zero);
        expect(sameRgb(await colorOf(cell.locator(".font-mono").last(), "color"), tertiary), `${journal} 0 is dim`).toBe(true);
      }
    }
    await toggle.click();
    await expect(table).toHaveCount(0);
    expect(new URL(page.url()).searchParams.has("by_journal")).toBe(false);
  });
}

// ── 原始篇數的對照（9.4 第一條） ─────────────────────────────────

test("raw counts: bars with a grey reference tick on each, the legend line and the three-paragraph why tip (overview, zoomed, table, fewer journals)", async ({ page }) => {
  const topic = "ai_data_analytics";
  const entry = topicOf(MODEL, topic);
  const withBaseline = entry.pooled.points.filter((point) => point.baseline !== null).length;
  const secondary = await (async () => {
    await openTrend(page, "mode=count");
    return tokenColor(page, "--color-text-secondary");
  })();
  const span = { from: 2016, to: 2018 };
  const first = entry.pooled.points[0]!;
  const recent = entry.pooled.points[MODEL.lastFull]!;
  const totals = { count: ALL_JOURNALS.length, firstYear: first.year, firstTotal: count(first.total), lastYear: recent.year, lastTotal: count(recent.total) };
  // 總覽：每張小圖都有對照短橫線（每根長條一條，底下墊一圈背景色）；圖例行與說明。
  const card = page.locator(`[data-trend-card='${topic}'] svg`);
  await expect(card.locator("[data-chart-references] line")).toHaveCount(withBaseline * 2);
  expect(sameRgb(await colorOf(card.locator("[data-chart-references] line").nth(1), "stroke"), secondary)).toBe(true);
  const note = page.locator("[data-trend-overview] [data-trend-reference]");
  await expect(note).toContainText(tr("ref.legend", span));
  await expect(note.locator("svg")).toHaveCount(2);
  expect(await tipParagraphs(await openTip(page, tr("ref.why"), note))).toEqual([tr("ref.totalsAll", totals), tr("ref.lineEach", span), tr("ref.higher")]);
  await page.keyboard.press("Escape");

  // 放大：線尾兩行字（桌機）、說明的第二段換成「這個主題」。
  await openTrend(page, `mode=count&topic=${topic}`);
  const main = page.locator("[data-trend-main-chart] svg");
  await expect(main.locator("[data-chart-references] line")).toHaveCount(withBaseline * 2);
  await expect(main.getByText(tr("ref.chartLine1"), { exact: true })).toHaveCount(1);
  await expect(main.getByText(tr("ref.chartLine2", span), { exact: true })).toHaveCount(1);
  const focusNote = page.locator("[data-trend-reference]");
  expect(await tipParagraphs(await openTip(page, tr("ref.why"), focusNote))).toEqual([tr("ref.totalsAll", totals), tr("ref.lineThis", span), tr("ref.higher")]);
  await page.keyboard.press("Escape");
  // 長條不是連結。
  await expect(page.locator("[data-trend-main-chart] a")).toHaveCount(0);

  // 表格：說明換成「對照篇數」的寫法。
  await openTrend(page, `mode=count&topic=${topic}&topic_view=table`);
  expect(await tipParagraphs(await openTip(page, tr("ref.why"), page.locator("[data-trend-reference]")))).toEqual([
    tr("ref.totalsAll", totals),
    tr("ref.lineTable", span),
    tr("ref.higherTable"),
  ]);
  await page.keyboard.press("Escape");

  // 手機主圖不寫線尾的字。
  await openTrend(page, `mode=count&topic=${topic}`, PHONE);
  await expect(page.locator("[data-trend-main-chart] svg").getByText(tr("ref.chartLine1"), { exact: true })).toHaveCount(0);

  // 沒有選滿：開頭換成「選的這 N 本期刊」，數字是選的期刊的總篇數。
  const some = ["misq", "isr", "jmis"];
  const picked = expectedModel(TREND_CUBE_FIXTURE, some);
  const pickedEntry = topicOf(picked, topic);
  await openTrend(page, `mode=count&topic=${topic}&journal=${some.join(",")}`);
  const pickedFirst = pickedEntry.pooled.points[0]!;
  const pickedRecent = pickedEntry.pooled.points[picked.lastFull]!;
  expect((await tipParagraphs(await openTip(page, tr("ref.why"), page.locator("[data-trend-reference]"))))[0]).toBe(
    tr("ref.totalsSome", { count: 3, firstYear: pickedFirst.year, firstTotal: count(pickedFirst.total), lastYear: pickedRecent.year, lastTotal: count(pickedRecent.total) }),
  );
});

// ── State Patterns「5. 趨勢」 ───────────────────────────────────

test("state: no journal picked — the button says 0, the message asks for one and its button brings all back", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?journal=none`);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "ready");
  await expect(page.locator("[data-filter-chip]")).toHaveText(tr("journal.some", { count: 0 }));
  const message = page.getByRole("status").filter({ hasText: tr("state.noJournals") });
  await expect(message).toBeVisible();
  await expect(page.locator("[data-trend-overview], [data-trend-focus], svg[data-trend-chart]")).toHaveCount(0);
  // 「圖」「表格」不顯示；頁尾說明也不顯示。
  await expect(page.getByRole("group", { name: tr("view.label") })).toHaveCount(0);
  await message.getByRole("button", { name: tr("state.selectAll", { count: ALL_JOURNALS.length }) }).click();
  await trendReady(page);
  await expect(page.locator("[data-filter-chip]")).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
  expect(new URL(page.url()).searchParams.has("journal")).toBe(false);

  // 從選單把一本一本拿掉也會到這個狀態。
  await openTrend(page, "journal=misq");
  await page.locator("[data-filter-chip]").click();
  await page.getByRole("dialog").getByRole("checkbox", { name: new RegExp(journalName("misq")) }).click();
  await expect(page.locator("[data-filter-chip]")).toHaveText(tr("journal.some", { count: 0 }));
  await expect(page).toHaveURL(/[?&]journal=none(&|$)/);
});

test("state: no papers for the picked journal — axes drawn, no line, no dots, no bars, and the no-papers message (overview and zoomed)", async ({ page }) => {
  // e2e 的顯示名稱多一本 jes，trend-cube.json 沒有它的列：整段都沒有論文。
  const model = expectedModel(TREND_CUBE_FIXTURE, ["jes"]);
  expect(model.topics.every((entry) => entry.pooled.reason === "no_papers")).toBe(true);
  for (const query of ["journal=jes", "journal=jes&mode=count", "journal=jes&topic=erp", "journal=jes&topic=erp&mode=count"]) {
    await openTrend(page, query);
    const charts = page.locator("svg[data-trend-chart]");
    expect(await charts.count()).toBeGreaterThan(0);
    for (const chart of await charts.all()) {
      await expect(chart.locator("line")).not.toHaveCount(0);
      await expect(chart.locator("text[data-year-label]")).not.toHaveCount(0);
      await expect(chart.locator("path, circle, rect")).toHaveCount(0);
    }
    await expect(page.getByRole("status").filter({ hasText: tr("state.noPapers") })).toBeVisible();
  }
});

test("state: loading — the filter bar is there, the chart area is axes and grid only (named loading), the footer only has the caution line", async ({ page, apiMock }) => {
  const [cubeGate, release] = gate();
  apiMock.cubeGate = cubeGate;
  try {
    await page.setViewportSize(DESKTOP);
    await page.goto(TREND_URL);
    const skeleton = page.getByRole("status", { name: tr("state.loading") });
    await expect(skeleton).toBeVisible();
    await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "loading");
    await expect(page.locator("[data-trend-filters] [data-filter-chip]")).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
    await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toBeVisible();
    await expect(page.getByRole("group", { name: tr("view.label") })).toHaveCount(0);
    const svg = skeleton.locator("svg");
    await expect(svg).toHaveCount(1);
    await expect(svg.locator("line")).toHaveCount(3);
    await expect(svg.locator("path, circle, rect")).toHaveCount(0);
    await expect(page.locator("[data-trend-notes] p")).toHaveText([tr("notes.caution")]);
  } finally {
    release();
  }
  await trendReady(page);
  await expect(page.getByRole("status", { name: tr("state.loading") })).toHaveCount(0);
});

test("state: error — the load-failed message and its retry button, the filter bar stays; retry loads the page", async ({ page, apiMock }) => {
  apiMock.cube = "failed";
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?mode=count`);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "error");
  const alert = page.getByRole("alert").filter({ hasText: tr("states.loadFailed.message", {}, "common") });
  await expect(alert).toContainText(tr("states.loadFailed.message", {}, "common"));
  await expect(page.locator("[data-trend-filters]")).toBeVisible();
  await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("svg[data-trend-chart], [data-trend-notes]")).toHaveCount(0);
  apiMock.cube = "ok";
  await page.getByRole("button", { name: tr("states.loadFailed.action", {}, "common") }).click();
  await trendReady(page);
  await expect(page.locator("[data-trend-card]")).toHaveCount(6);
});

test("state: signed out while reading the counts — goes to the login page and comes back to the same view", async ({ page, apiMock }) => {
  apiMock.cube = "expired";
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?mode=count`);
  await expect(page).toHaveURL(/\/login\?/);
  const next = new URL(page.url()).searchParams.get("next");
  expect(next).toBe("/trend?mode=count");
});

test("state: an empty year (golden scenario 3) — the line breaks there, the readout says there were no papers that year, the table writes – for share and abstracts and 0 papers, the growth tip and the why tip say it is not averaged", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-03-empty-year-in-group.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals);
  const topic = "ai_data_analytics";
  const entry = topicOf(model, topic);
  const empty = entry.pooled.points.findIndex((point, index) => index < model.current && point.share === null);
  const emptyYear = model.years.years[empty]!;
  expect(emptyYear).toBe(2022);
  const query = journalQuery(journals);

  // 總覽的小圖：線在空年斷開（兩段實線）、空年沒有點；成長怎麼算多一句。
  await openTrend(page, query);
  const card = page.locator(`[data-trend-card='${topic}'] svg`);
  await expect(card.locator("path")).toHaveCount(2);
  await expect(card.locator("circle")).toHaveCount(entry.pooled.points.filter((point) => point.share !== null).length);
  expect(await tipParagraphs(await openTip(page, tr("growth.tipLabel")))).toContain(tr("growth.notAveraged", { years: emptyYear }));
  await page.keyboard.press("Escape");

  // 放大：讀數對著空年寫「這一年沒有論文」。
  await openTrend(page, `${query}&topic=${topic}`);
  await moveReadoutTo(page, model.lastFull, empty);
  await expect(page.locator("[data-trend-readout]")).toHaveText(`${emptyYear}${tr("readout.emptyYear")}`);
  await expect(page.locator("[data-trend-readout] a")).toHaveCount(0);

  // 長條圖：空年沒有長條；為什麼要對照多一句。
  await openTrend(page, `${query}&topic=${topic}&mode=count`);
  await expect(page.locator("[data-trend-main-chart] svg rect")).toHaveCount(entry.pooled.points.filter((point) => point.share !== null).length);
  expect(await tipParagraphs(await openTip(page, tr("ref.why"), page.locator("[data-trend-reference]")))).toContain(tr("growth.notAveraged", { years: emptyYear }));
  await page.keyboard.press("Escape");
  await moveReadoutTo(page, model.lastFull, empty);
  await expect(page.locator("[data-trend-readout]")).toHaveText(`${emptyYear}${tr("readout.emptyYear")}`);

  // 表格（占比、原始篇數）：那一列占比與有摘要「–」，篇數照實寫 0，對照篇數「–」。
  for (const mode of ["", "&mode=count"]) {
    await openTrend(page, `${query}&topic=${topic}&topic_view=table${mode}`);
    const { rows } = await detailColumns(page);
    const row = rows[empty]!;
    expect(row[tr("detail.share")]).toBe(DASH);
    expect(row[tr("detail.withAbstract")]).toBe(DASH);
    expect(row[tr("detail.papers")]).toBe("0");
    expect(row[tr("detail.allPapers")]).toBe("0");
    if (mode !== "") expect(row[tr("detail.baseline")]).toBe(DASH);
  }

  // 未滿 6 個月（as_of 台北 2026-03-01）：頁尾那一行只寫到「不列入成長排名」（爆紅關鍵字被拿掉的版本）。
  const [, month, day] = model.years.asOfDate.split("-");
  await expect(page.locator("[data-trend-notes] p").first()).toHaveText(tr("notes.partialBeforeCutoff", { year: model.years.currentYear, month: Number(month), day: Number(day) }));
});

test("state: a growth group with no papers at all (golden scenario 4) — growth is –, not 0", async ({ page, apiMock }) => {
  const { body } = goldenCube("trend-04-group-all-empty.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, ["isr"]);
  expect(model.topics.every((entry) => entry.growth.growth === null)).toBe(true);
  await openTrend(page, "journal=isr");
  for (const entry of model.topics) {
    await expect(page.locator(`[data-trend-card='${entry.key}'] button .font-mono`)).toHaveText(DASH);
  }
  await openTrend(page, "journal=isr&view=table");
  const [, ...rows] = await tableText(page.locator("[data-trend-table='overview']"));
  for (const row of rows.slice(0, -1)) expect(row.at(-1)).toBe(DASH);
});

test("state: the earliest three years have no papers (golden scenario 5, baseline_all_empty) — no reference ticks, the legend says so, no why tip, the baseline column is –", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-05-baseline-all-empty.json");
  apiMock.cubeBody = body;
  const topic = "ai_data_analytics";
  expect(topicOf(expectedModel(body, journals), topic).pooled.baselineReason).toBe("baseline_all_empty");
  const query = `${journalQuery(journals)}&topic=${topic}&mode=count`;
  await openTrend(page, query);
  await expect(page.locator("[data-trend-main-chart] [data-chart-references] line")).toHaveCount(0);
  await expect(page.locator("[data-trend-main-chart] svg").getByText(tr("ref.chartLine1"), { exact: true })).toHaveCount(0);
  await expect(page.locator("[data-trend-reference]")).toHaveText(tr("ref.none"));
  await expect(page.getByRole("button", { name: tr("ref.why") })).toHaveCount(0);
  await openTrend(page, `${query}&topic_view=table`);
  const { rows } = await detailColumns(page);
  expect(new Set(rows.map((row) => row[tr("detail.baseline")]))).toEqual(new Set([DASH]));
  await expect(page.locator("[data-trend-reference]")).toHaveText(tr("ref.none"));
});

test("baseline column rounds half up with formatBaselineCount (golden scenario 14: 12.5 → 13), empty years are –", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-14-baseline-times-total.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals);
  const entry = topicOf(model, "ai_data_analytics");
  await openTrend(page, `${journalQuery(journals)}&topic=ai_data_analytics&mode=count&topic_view=table`);
  const { rows } = await detailColumns(page);
  expect(rows.map((row) => row[tr("detail.baseline")])).toEqual(entry.pooled.points.map((point) => formatBaselineCount(point.baseline) ?? DASH));
  expect(entry.pooled.points.some((point) => point.baseline !== null && !Number.isInteger(point.baseline))).toBe(true);
});

test("state: current year is past the cutoff but the picked journal has no paper yet (golden scenario 9) — the footer line and no dashed segment", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-09-current-year-empty.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals);
  expect(model.years.currentYearStatus).toBe("current_year_empty");
  await openTrend(page, journalQuery(journals));
  const [, month, day] = model.years.asOfDate.split("-");
  await expect(page.locator("[data-trend-notes] p").first()).toHaveText(tr("notes.partialCurrentEmpty", { year: model.years.currentYear, month: Number(month), day: Number(day) }));
  await expect(page.locator("[data-trend-card='ai_data_analytics'] svg path[stroke-dasharray]")).toHaveCount(0);
});

for (const [file, journals, key] of [
  ["trend-18-later-papers.json", ["misq"], "notes.laterOne"],
  ["trend-21-later-papers-two-years.json", ["misq", "isr"], "notes.laterMore"],
  ["trend-19-later-papers-unselected.json", ["misq"], null],
] as const) {
  test(`state: papers with a later publication year (${file}) — ${key === null ? "none for the picked journal, no line" : "the later-papers line"}`, async ({ page, apiMock }) => {
    const { body } = goldenCube(file);
    apiMock.cubeBody = body;
    const model = expectedModel(body, journals);
    await openTrend(page, journalQuery(journals));
    const later = page.locator("[data-trend-later]");
    if (key === null) {
      expect(model.later).toBeNull();
      await expect(later).toHaveCount(0);
    } else {
      await expect(later).toHaveText(tr(key, { count: count(model.later!.count), year: model.later!.earliestYear }));
    }
  });
}

test("state: per-journal empty year (golden scenario 17) — – with no ring; low-coverage rings and the all-papers-with-abstract cell are the secondary colour, never gold (bars and table)", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-17-per-journal-empty-cell.json");
  apiMock.cubeBody = body;
  const topic = "ai_data_analytics";
  const rows = expectedJournals(body, journals, topic);
  const model = expectedModel(body, journals);
  const secondary = await (async () => {
    await openTrend(page, `${journalQuery(journals)}&topic=${topic}&mode=count&by_journal=true`);
    return tokenColor(page, "--color-text-secondary");
  })();
  const gold = await tokenColor(page, "--color-accent-gold");
  for (const query of ["&mode=count&by_journal=true", "&mode=count&by_journal=true&topic_view=table", "&by_journal=true&topic_view=table"]) {
    await openTrend(page, `${journalQuery(journals)}&topic=${topic}${query}`);
    for (const { journal, series, table } of rows) {
      const cells = await journalCells(page, journal);
      const at = journals.indexOf(journal);
      series.points.forEach((point, index) => {
        if (point.total === 0) expect(cells[index], `${journal} ${point.year} empty`).toEqual({ number: DASH, link: null, ring: false });
        else expect(cells[index]!.ring, `${journal} ${point.year} ring`).toBe(table.rows[at]!.cells[index]!.low);
      });
    }
    const ring = page.locator("[data-trend-table='journals'] [role=img]").first();
    await expect(ring).toHaveAccessibleName(tr("journals.low"));
    const ringColour = await colorOf(ring, "border-top-color");
    expect(sameRgb(ringColour, secondary), "ring is the secondary text colour").toBe(true);
    expect(sameRgb(ringColour, gold), "ring is not gold").toBe(false);
    if (query.includes("topic_view=table")) {
      // 放大後表格「全部論文有摘要」未滿一半的格子：次要文字色（Kevin 2026-12-11）。
      const { heads } = await detailColumns(page);
      const column = heads.indexOf(tr("detail.withAbstract"));
      const low = model.coverage.findIndex((year) => year.ratio !== null && year.ratio < body.params.low_coverage_threshold);
      expect(low).toBeGreaterThanOrEqual(0);
      const cell = page.locator("[data-trend-table='detail'] [role=row]").nth(low + 1).locator("[role=rowheader], [role=cell]").nth(column).locator(".font-mono");
      const colour = await colorOf(cell, "color");
      expect(sameRgb(colour, secondary), "low abstracts cell is the secondary colour").toBe(true);
      expect(sameRgb(colour, gold)).toBe(false);
    }
  }
});

test("state: full abstract coverage cells keep the reading colour (only the under-half ones turn secondary)", async ({ page }) => {
  await openTrend(page, "topic=ai_data_analytics&topic_view=table");
  const { heads } = await detailColumns(page);
  const column = heads.indexOf(tr("detail.withAbstract"));
  const ok = MODEL.coverage.findIndex((year) => year.ratio !== null && year.ratio >= TREND_CUBE_FIXTURE.params.low_coverage_threshold);
  const cell = page.locator("[data-trend-table='detail'] [role=row]").nth(ok + 1).locator("[role=rowheader], [role=cell]").nth(column).locator(".font-mono");
  const reading = await tokenColor(page, "--color-text-reading");
  expect(sameRgb(await colorOf(cell, "color"), reading)).toBe(true);
});

test("state: equal weights with a journal missing in one year (golden scenario 11) — the readout says how many journals were averaged that year", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-11-journal-equal-missing-journal.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals, "journal_equal");
  const topic = "ai_data_analytics";
  const entry = topicOf(model, topic);
  const short = entry.weighted.points.findIndex((point) => point.journalsAveraged !== null && point.journalsAveraged < journals.length && point.journalsAveraged > 0);
  expect(short).toBeGreaterThanOrEqual(0);
  await openTrend(page, `${journalQuery(journals)}&topic=${topic}&weight=equal`);
  await moveReadoutTo(page, model.lastFull, short);
  expect(await readoutText(page)).toBe(expectedReadout(model, topic, short, "equal"));
  await openTrend(page, `${journalQuery(journals)}&topic=${topic}&weight=equal&topic_view=table`);
  const { rows } = await detailColumns(page);
  expect(rows[short]![tr("detail.equalShare")]).toBe(share1(entry.weighted.points[short]!.share));
});

// ── 截圖（Story 9.3、9.4「截圖寬度沿用既有的」：1440、1000、500；同 coverage.spec.ts、layout.spec.ts） ──
// 等資料讀完（trendReady：小圖或主圖、表格都畫好）與字型載完才截。截圖只在 chromium 存檔（存進 repo 的是 chromium 的樣子）；
// 其他引擎照樣打開同一個狀態、查沒有橫向捲動，不跳過。
for (const [name, query] of [
  ["overview", ""],
  ["focus", "topic=ai_data_analytics"],
  ["focus-count", "topic=ai_data_analytics&mode=count"],
  ["overview-table", "view=table"],
] as const) {
  for (const width of [1440, 1000, 500]) {
    test(`trend screenshot: ${name} at ${width}px`, async ({ page, browserName }) => {
      await openTrend(page, query, { width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await page.evaluate(() => document.fonts.ready);
      if (browserName === "chromium") await page.screenshot({ path: `${SCREENSHOT_DIR}trend-${name}-${width}.png`, fullPage: true });
    });
  }
}
