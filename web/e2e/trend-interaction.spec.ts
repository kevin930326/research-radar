// 趨勢頁「主題趨勢」（Story 9.3、9.4）的互動：只用鍵盤走一遍、主圖換年份（鍵盤、滑鼠、手機點與拖）、篇數連結的落點、
// 常駐底線、可點範圍、網址（返回、重新整理、亂寫的值）、各寬度沒有橫向捲軸與小圖的欄數、導覽列入口、各狀態的 axe、
// 示範站沒有這一頁（epic-9d TASK「新增的測試」第 3～5、7～10 點）。
// WebKit 預設 Tab 不走連結，用 Alt+Tab（同 a11y-floor.spec.ts、site-wide-1210.spec.ts）。
import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";

import { journalTrends } from "../src/pages/trend-model.ts";
import { canonicalTrendParams, journalParam } from "../src/pages/trend-params.ts";
import { CUBE_FIXTURE, gate } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { expect, test } from "./fixtures.ts";
import {
  AIS_JOURNALS,
  ALL_JOURNALS,
  AXE_TAGS,
  DEMO,
  DESKTOP,
  FOCUS,
  MEMBER,
  PHONE,
  TREND_CUBE_FIXTURE,
  TREND_URL,
  colorOf,
  detailColumns,
  expectedModel,
  expectedReadout,
  expectedJournals,
  fromTop,
  goldenCube,
  journalQuery,
  moveReadoutTo,
  openTrend,
  readoutText,
  sameRgb,
  searchOf,
  tabNext,
  tabTo,
  tokenColor,
  topicName,
  topicOf,
  tr,
  trendReady,
  yearCenter,
} from "./trend-helpers.ts";

const MODEL = expectedModel(TREND_CUBE_FIXTURE);
const TOPIC = "ai_data_analytics";

// ── 只用鍵盤走一遍（TASK 第 3 點；9.3「圖表的兩項」） ─────────────────────

// 審查 T5：原本一條長測試拆成三條（CI 的 WebKit 逾時風險）；相鄰的控制之間只按一次 Tab（tabNext），順便驗 Tab 的順序。
// 只有換到新的一段（例如從頁首走到篩選列、點了連結又按返回）時才從頁面最上面走（fromTop＋tabTo）。

test("keyboard only, filters and cards: the journal menu, every filter control in screen order (Tab and Shift+Tab), the weight tip, the growth tip, the six cards in growth order, Enter zooms", async ({ page, browserName }) => {
  await openTrend(page);
  const bar = page.locator("[data-trend-filters]");
  // 期刊選單：Enter 打開，Tab 到「AIS 核心」快選、Enter；Esc 關掉，焦點回到按鈕。
  const chip = bar.locator("[data-filter-chip]");
  await fromTop(page);
  await tabTo(page, browserName, chip, "journal button");
  await page.keyboard.press("Enter");
  const menu = page.getByRole("dialog");
  await expect(menu).toBeVisible();
  // 打開後焦點移進選單（Base UI 等選單畫好才移）。
  const focusInMenu = () => expect.poll(() => menu.evaluate((element) => element.contains(document.activeElement))).toBe(true);
  await focusInMenu();
  const ais = menu.getByRole("button", { name: tr("journal.ais", { count: AIS_JOURNALS.length }) });
  await tabTo(page, browserName, ais, "AIS quick pick");
  await page.keyboard.press("Enter");
  await expect(chip).toHaveText(tr("journal.ais", { count: AIS_JOURNALS.length }));
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await expect(chip).toBeFocused();
  // 回到全部期刊（同一份資料才比得了數字）。
  await page.keyboard.press("Enter");
  await expect(menu).toBeVisible();
  await focusInMenu();
  await tabTo(page, browserName, menu.getByRole("button", { name: tr("journal.quickAll", { count: ALL_JOURNALS.length }) }), "all quick pick");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Escape");
  await expect(chip).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
  await expect(chip).toBeFocused();

  // 篩選列照畫面的順序：期刊 → 占比 → 原始篇數 → 全部論文一起算 → 各期刊平均 → 說明圖示 → 圖 → 表格。
  const button = (name: string) => bar.getByRole("button", { name, exact: true });
  const share = button(tr("mode.share"));
  const raw = button(tr("mode.count"));
  const pooled = button(tr("weight.pooled"));
  const equal = button(tr("weight.equal"));
  const weightTip = bar.getByRole("button", { name: tr("weight.tipLabel") });
  const chart = button(tr("view.chart"));
  const table = button(tr("view.table"));
  const order: [Locator, string][] = [
    [share, "share"],
    [raw, "raw counts"],
    [pooled, "all papers together"],
    [equal, "journal average"],
    [weightTip, "weight tip"],
    [chart, "chart"],
    [table, "table"],
  ];
  for (const [target, what] of order) await tabNext(page, browserName, target, what);
  // 倒著走回來，一個一個按 Enter（每按一個，網址跟著換）。
  const press = async (target: Locator, param: string, value: string | null) => {
    await page.keyboard.press("Enter");
    await expect(target).toHaveAttribute("aria-pressed", "true");
    expect(searchOf(page).get(param)).toBe(value);
  };
  await press(table, "view", "table");
  await tabNext(page, browserName, chart, "chart (back)", true);
  await press(chart, "view", null);
  // 算法的說明圖示：Enter 打開、Esc 關掉、焦點回到圖示。
  await tabNext(page, browserName, weightTip, "weight tip (back)", true);
  await page.keyboard.press("Enter");
  await expect(page.getByText(tr("weight.tipDiffer"), { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByText(tr("weight.tipDiffer"), { exact: true })).toBeHidden();
  await expect(weightTip).toBeFocused();
  await tabNext(page, browserName, equal, "journal average (back)", true);
  await press(equal, "weight", "equal");
  await tabNext(page, browserName, pooled, "all papers together (back)", true);
  await press(pooled, "weight", null);
  await tabNext(page, browserName, raw, "raw counts (back)", true);
  await press(raw, "mode", "count");
  // 原始篇數時算法那一組收起來：往回一格是「占比」。
  await tabNext(page, browserName, share, "share (back)", true);
  await press(share, "mode", null);

  // 篩選列後面：成長怎麼算 → 六張小圖（照成長由多到少）；Enter 放大最後一張。
  await trendReady(page);
  for (const [target, what] of order.slice(1)) await tabNext(page, browserName, target, `${what} (again)`);
  await tabNext(page, browserName, page.getByRole("button", { name: tr("growth.tipLabel") }), "growth tip");
  for (const entry of MODEL.topics) await tabNext(page, browserName, page.locator(`[data-trend-card='${entry.key}'] button`), `card ${entry.key}`);
  await page.keyboard.press("Enter");
  const last = MODEL.topics.at(-1)!.key;
  await expect(page.locator(`[data-trend-focus='${last}']`)).toBeVisible();
  await trendReady(page);
});

test("keyboard only, zoomed: back link, the six topic names in order (Enter switches), the readout's two count links, the main chart's arrow keys, then the by-journal button; Shift+Tab back to the readout link and Enter opens search", async ({ page, browserName }) => {
  const last = MODEL.topics.at(-1)!.key;
  await openTrend(page, `topic=${last}`);
  await fromTop(page);
  await tabTo(page, browserName, page.locator("[data-trend-back]"), "back to six topics");
  // 換主題：六個名稱照總覽的順序，一個接一個；在 AI 上按 Enter。
  const names = page.getByRole("group", { name: tr("focus.switch") }).getByRole("button");
  for (const [at, entry] of MODEL.topics.entries()) {
    await tabNext(page, browserName, names.nth(at), `topic ${entry.key}`);
    if (entry.key === TOPIC) {
      await page.keyboard.press("Enter");
      await expect(page.locator(`[data-trend-focus='${TOPIC}']`)).toBeVisible();
      await trendReady(page);
      await expect(names.nth(at)).toBeFocused();
    }
  }
  // 讀數的兩個篇數連結（在主圖前面：讀數在標題那一行的右邊）。
  const readoutLinks = page.locator("[data-trend-readout] a");
  await tabNext(page, browserName, readoutLinks.first(), "readout topic count");
  await tabNext(page, browserName, readoutLinks.last(), "readout total");
  // 主圖：Tab 進圖、左右鍵換年份（讀數跟著換）、再 Tab 到「展開各期刊」。
  const chart = page.locator("[data-trend-main-chart]");
  await expect(chart).toHaveAccessibleName(tr("focus.chartName", { topic: topicName(TOPIC) }));
  await tabNext(page, browserName, chart, "main chart");
  expect(await readoutText(page)).toBe(expectedReadout(MODEL, TOPIC, MODEL.lastFull, "pooled"));
  await page.keyboard.press("ArrowLeft");
  expect(await readoutText(page)).toBe(expectedReadout(MODEL, TOPIC, MODEL.lastFull - 1, "pooled"));
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, MODEL.current, "pooled"));
  // 已經在最後一年：再按右鍵不動。
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, MODEL.current, "pooled"));
  await tabNext(page, browserName, page.getByRole("button", { name: tr("journals.expand") }), "expand journals");
  // Shift+Tab 回到讀數的篇數連結：Enter 到找論文。
  await tabNext(page, browserName, chart, "main chart (back)", true);
  await tabNext(page, browserName, readoutLinks.last(), "readout total (back)", true);
  await tabNext(page, browserName, readoutLinks.first(), "readout topic count (back)", true);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/search\?/);
  await page.goBack();
  await trendReady(page);
});

test("keyboard only, tables: the by-journal button then its first count link, the zoomed table's links right after the topic names, and the back link to the overview", async ({ page, browserName }) => {
  await openTrend(page, `topic=${TOPIC}`);
  const bar = page.locator("[data-trend-filters]");
  // 展開各期刊：Enter 展開；下一個 Tab 就是格子裡的第一個篇數連結。
  const expand = page.getByRole("button", { name: tr("journals.expand") });
  await fromTop(page);
  await tabTo(page, browserName, expand, "expand journals");
  await page.keyboard.press("Enter");
  await expect(expand).toHaveAttribute("aria-expanded", "true");
  await tabNext(page, browserName, page.locator("[data-trend-table='journals'] a").first(), "journal cell link");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/search\?/);
  await page.goBack();
  await trendReady(page);

  // 放大後的表格：「表格」→「← 六個主題」→ 六個主題名稱 → 表格的第一個篇數連結。
  const table = bar.getByRole("button", { name: tr("view.table"), exact: true });
  await fromTop(page);
  await tabTo(page, browserName, table, "table view");
  await page.keyboard.press("Enter");
  await expect(page.locator("[data-trend-table='detail']")).toBeVisible();
  await tabNext(page, browserName, page.locator("[data-trend-back]"), "back to six topics");
  const names = page.getByRole("group", { name: tr("focus.switch") }).getByRole("button");
  for (const [at, entry] of MODEL.topics.entries()) await tabNext(page, browserName, names.nth(at), `topic ${entry.key}`);
  await tabNext(page, browserName, page.locator("[data-trend-table='detail'] a").first(), "zoomed table link");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/search\?/);

  // 「← 六個主題」也走得到。
  await page.goBack();
  await trendReady(page);
  await fromTop(page);
  await tabTo(page, browserName, page.locator("[data-trend-back]"), "back to six topics");
  await page.keyboard.press("Enter");
  await expect(page.locator("[data-trend-overview]")).toBeVisible();
});

test("keyboard only, raw counts: the card counts and the overview table counts are reachable; the bar chart takes the arrow keys too", async ({ page, browserName }) => {
  await openTrend(page, "mode=count");
  await fromTop(page);
  await tabTo(page, browserName, page.locator(`[data-trend-card='${TOPIC}'] a`), "card count link");
  await openTrend(page, "mode=count&view=table");
  await fromTop(page);
  await tabTo(page, browserName, page.locator("[data-trend-table='overview'] [role=row]").last().locator("a").last(), "all-papers row link");
  await openTrend(page, `mode=count&topic=${TOPIC}`);
  const chart = page.locator("[data-trend-main-chart]");
  await fromTop(page);
  await tabTo(page, browserName, chart, "bar chart");
  await page.keyboard.press("ArrowLeft");
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, MODEL.lastFull - 1, "count"));
  // 長條不是連結；目前年份是長條底下一段金色橫線。
  await expect(chart.locator("a")).toHaveCount(0);
  const gold = await tokenColor(page, "--color-accent-gold");
  expect(sameRgb(await colorOf(chart.locator("[data-chart-selected]"), "stroke"), gold)).toBe(true);
});

// ── 主圖換年份：滑鼠、手機點與拖 ─────────────────────────────────

test("desktop: hovering a year moves the readout and the gold rule there; leaving the chart goes back to the last full year", async ({ page }) => {
  await openTrend(page, `topic=${TOPIC}`);
  const target = MODEL.years.years[2]!;
  const point = await yearCenter(page, target);
  await page.mouse.move(point.x, point.y);
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 2, "pooled"));
  const gold = await tokenColor(page, "--color-accent-gold");
  expect(sameRgb(await colorOf(page.locator(`[data-trend-main-chart] text[data-year-label='${target}']`), "fill"), gold)).toBe(true);
  await page.mouse.move(2, 2);
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, MODEL.lastFull, "pooled"));
});

test("phone main chart: 11 years written '16…'26, a tap or a drag picks the nearest year and stays, arrow keys work, the chart never scrolls sideways", async ({ page }) => {
  await openTrend(page, `topic=${TOPIC}`, PHONE);
  const svg = page.locator("[data-trend-main-chart] svg");
  expect(await svg.locator("text[data-year-label]").allTextContents()).toEqual(MODEL.years.years.map((year) => `'${String(year).slice(2)}`));
  await expect(page.getByText(tr("focus.tapHint"), { exact: true })).toBeVisible();
  const chart = page.locator("[data-trend-main-chart]");
  const at = async (index: number) => yearCenter(page, MODEL.years.years[index]!);
  // 點一下（觸控）：選最近的那一年；手指離開後不會回去。
  const tap = await at(3);
  await chart.dispatchEvent("pointerdown", { pointerType: "touch", isPrimary: true, clientX: tap.x, clientY: tap.y, bubbles: true });
  await chart.dispatchEvent("pointerup", { pointerType: "touch", isPrimary: true, clientX: tap.x, clientY: tap.y, bubbles: true });
  await chart.dispatchEvent("pointerleave", { pointerType: "touch", isPrimary: true, clientX: tap.x, clientY: tap.y });
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 3, "pooled"));
  // 拖：按住移動，讀數跟著到手指下的那一年。
  const start = await at(1);
  const end = await at(6);
  await chart.dispatchEvent("pointerdown", { pointerType: "touch", isPrimary: true, clientX: start.x, clientY: start.y, bubbles: true });
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 1, "pooled"));
  await chart.dispatchEvent("pointermove", { pointerType: "touch", isPrimary: true, clientX: end.x, clientY: end.y, bubbles: true });
  await chart.dispatchEvent("pointerup", { pointerType: "touch", isPrimary: true, clientX: end.x, clientY: end.y, bubbles: true });
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 6, "pooled"));
  // 沒按住時手指移過去不換。
  const loose = await at(8);
  await chart.dispatchEvent("pointermove", { pointerType: "touch", isPrimary: true, clientX: loose.x, clientY: loose.y, bubbles: true });
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 6, "pooled"));
  // 鍵盤（桌機、手機一致）。
  await chart.focus();
  await chart.press("ArrowLeft");
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 5, "pooled"));
  // 圖縮在螢幕寬度裡、不能左右滑；整頁也沒有橫向捲軸。
  expect(await chart.evaluate((element) => ({ scroll: element.scrollWidth <= element.clientWidth, touch: getComputedStyle(element).touchAction }))).toEqual({
    scroll: true,
    touch: "pan-y",
  });
  expect((await svg.boundingBox())!.width).toBeLessThanOrEqual(PHONE.width);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(PHONE.width);
  // 讀數裡的篇數是連結（手機也是）。
  await expect(page.locator("[data-trend-readout] a")).toHaveCount(2);
});

// ── 篇數連結的落點（TASK 第 4 點） ───────────────────────────────

interface Landing {
  journal: string | null;
  year: number;
  topic: string | null;
}

/** 一個篇數連結：網址帶對的條件，點了落在找論文。 */
async function expectLanding(page: Page, link: Locator, want: Landing, what: string): Promise<void> {
  const href = await link.getAttribute("href");
  const url = new URL(href!, MEMBER.baseURL);
  expect(url.pathname, what).toBe("/search");
  expect(url.searchParams.get("journal"), `${what}: journal`).toBe(want.journal);
  expect(url.searchParams.get("from"), `${what}: from`).toBe(String(want.year));
  expect(url.searchParams.get("to"), `${what}: to`).toBe(String(want.year));
  expect(url.searchParams.get("topic"), `${what}: topic`).toBe(want.topic);
  await link.click();
  await expect(page).toHaveURL(url.href);
  await expect(page.locator("main h1")).toHaveText(tr("search.page.title", {}, "search"));
  await page.goBack();
  await trendReady(page);
}

test("count links land on search with the right journal, year and topic: card, readout (share and count), overview table, zoomed table, by journal", async ({ page }) => {
  const year = MODEL.years.years[MODEL.lastFull]!;
  // 小圖第二列（原始篇數）。
  await openTrend(page, "mode=count");
  await expectLanding(page, page.locator(`[data-trend-card='${TOPIC}'] a`), { journal: null, year, topic: TOPIC }, "card");
  // 總覽表：全部論文那一列、原始篇數時主題的格子。
  await openTrend(page, "mode=count&view=table");
  const overview = page.locator("[data-trend-table='overview']");
  const firstYear = MODEL.years.years[0]!;
  await expectLanding(page, overview.locator("[role=row]").last().locator("[role=cell]").first().locator("a"), { journal: null, year: firstYear, topic: null }, "overview total");
  await expectLanding(page, overview.locator(`[role=row][data-topic='${TOPIC}'] [role=cell]`).first().locator("a"), { journal: null, year: firstYear, topic: TOPIC }, "overview topic cell");
  // 讀數：占比時兩個篇數；原始篇數時大數字與全部。
  await openTrend(page, `topic=${TOPIC}`);
  const readout = page.locator("[data-trend-readout] a");
  await expectLanding(page, readout.first(), { journal: null, year, topic: TOPIC }, "readout share: topic count");
  await expectLanding(page, readout.last(), { journal: null, year, topic: null }, "readout share: total");
  await openTrend(page, `topic=${TOPIC}&mode=count`);
  await expectLanding(page, readout.first(), { journal: null, year, topic: TOPIC }, "readout count: big number");
  await expectLanding(page, readout.last(), { journal: null, year, topic: null }, "readout count: total");
  // 放大後的表格：「篇數」「全部論文」兩欄（選了幾本期刊時帶期刊）。
  const some = ["misq", "isr"];
  await openTrend(page, `topic=${TOPIC}&topic_view=table&journal=${some.join(",")}`);
  const { heads } = await detailColumns(page);
  const firstRow = page.locator("[data-trend-table='detail'] [role=row]").nth(1).locator("[role=rowheader], [role=cell]");
  await expectLanding(page, firstRow.nth(heads.indexOf(tr("detail.papers"))).locator("a"), { journal: some.join(","), year: firstYear, topic: TOPIC }, "table papers");
  await expectLanding(page, firstRow.nth(heads.indexOf(tr("detail.allPapers"))).locator("a"), { journal: some.join(","), year: firstYear, topic: null }, "table all papers");
  // 展開各期刊的格子：只帶那一本期刊（占比時是下面那一行的篇數）。第一個有篇數的年份由 stats 算。
  const isr = expectedJournals(TREND_CUBE_FIXTURE, ALL_JOURNALS, TOPIC).find((row) => row.journal === "isr")!;
  const withPapers = isr.series.points.findIndex((point) => point.count > 0);
  await openTrend(page, `topic=${TOPIC}&by_journal=true`);
  await expectLanding(
    page,
    page.locator("[data-trend-table='journals'] [data-journal='isr'] [role=cell]").nth(withPapers).locator("a"),
    { journal: "isr", year: MODEL.years.years[withPapers]!, topic: TOPIC },
    "journal cell",
  );
});

test("0 is never a link: the card says 0 papers, the readout's big 0, the tables' 0 (a topic with no papers, golden scenario 3 data)", async ({ page, apiMock }) => {
  const { body, journals } = goldenCube("trend-03-empty-year-in-group.json");
  apiMock.cubeBody = body;
  const model = expectedModel(body, journals);
  const none = "erp";
  expect(topicOf(model, none).pooled.points.every((point) => point.count === 0)).toBe(true);
  const query = journalQuery(journals);
  await openTrend(page, `${query}&mode=count`);
  const value = page.locator(`[data-trend-card='${none}'] > div`).first().locator(":scope > *").nth(1);
  await expect(value).toHaveText(tr("card.papers", { count: "0" }));
  await expect(page.locator(`[data-trend-card='${none}'] a`)).toHaveCount(0);
  await openTrend(page, `${query}&mode=count&view=table`);
  await expect(page.locator(`[data-trend-table='overview'] [data-topic='${none}'] a`)).toHaveCount(0);
  await openTrend(page, `${query}&mode=count&topic=${none}`);
  // 大數字 0 不是連結；全部篇數照樣是連結。
  await expect(page.locator("[data-trend-readout] a")).toHaveCount(1);
  await expect(page.locator("[data-trend-readout] > div").first()).toContainText("0");
  await openTrend(page, `${query}&topic=${none}&topic_view=table&by_journal=true`);
  const { heads, rows } = await detailColumns(page);
  const papers = heads.indexOf(tr("detail.papers"));
  expect(rows.every((row) => row[tr("detail.papers")] === "0")).toBe(true);
  await expect(page.locator(`[data-trend-table='detail'] [role=row] > :nth-child(${papers + 1}) a`)).toHaveCount(0);
  await expect(page.locator("[data-trend-table='journals'] [data-journal='misq'] a")).toHaveCount(0);
});

// ── 常駐底線（TASK 第 5 點）與可點範圍 ──────────────────────────────

/**
 * 篇數連結：平常 1px、主要文字色的 38%、離字 6px；滑過變成主要文字色（EXPERIENCE Interaction Primitives「數字是連結」），
 * 0.2 秒漸變，位置不動。
 */
async function expectCountUnderline(page: Page, link: Locator, what: string): Promise<void> {
  await page.mouse.move(0, 0);
  const primary = await tokenColor(page, "--color-text-primary");
  const style = (property: string) => link.evaluate((element, prop) => getComputedStyle(element).getPropertyValue(prop), property);
  expect(await style("text-decoration-line"), `${what}: underline`).toBe("underline");
  expect(await style("text-decoration-thickness"), `${what}: 1px`).toBe("1px");
  expect(await style("text-underline-offset"), `${what}: 6px from the text`).toBe("6px");
  const rest = await colorOf(link, "text-decoration-color");
  expect(sameRgb(rest, primary), `${what}: primary text colour`).toBe(true);
  expect(Math.abs(rest[3] - 0.38), `${what}: alpha ${rest[3]}`).toBeLessThanOrEqual(0.01);
  expect(await style("transition-duration"), `${what}: 0.2s`).toBe("0.2s");
  // 相對於外層的位置（滑過前 Playwright 可能先捲動，所以不用視窗座標；同 site-wide-1210.spec.ts）。
  const box = () =>
    link.evaluate((element) => {
      const rect = element.getBoundingClientRect();
      const outer = element.parentElement!.getBoundingClientRect();
      return [rect.x - outer.x, rect.y - outer.y, rect.width, rect.height].map((value) => Math.round(value * 10) / 10);
    });
  const before = await box();
  await link.hover();
  await expect.poll(async () => (await colorOf(link, "text-decoration-color"))[3], { message: `${what}: opaque on hover` }).toBeGreaterThan(0.99);
  expect(sameRgb(await colorOf(link, "text-decoration-color"), primary), `${what}: hover underline is the primary text colour`).toBe(true);
  expect(await box(), `${what}: no movement on hover`).toEqual(before);
  await page.mouse.move(0, 0);
}

/** 不是連結的數字：從它一路往上到 `stop` 都沒有底線，裡面也沒有連結。 */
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

test("count links have the resting underline (card, readout, overview table, zoomed table, by journal); percentages, points, baseline counts and 0 have none", async ({ page }) => {
  await openTrend(page, "mode=count");
  await expectCountUnderline(page, page.locator(`[data-trend-card='${TOPIC}'] a`), "card count");
  await expectNoUnderline(page.locator(`[data-trend-card='${TOPIC}'] button .font-mono`), "[data-trend-card]", "card growth (points)");
  await openTrend(page, "view=table");
  const overview = page.locator("[data-trend-table='overview']");
  await expectCountUnderline(page, overview.locator("[role=row]").last().locator("a").first(), "overview total");
  await expectNoUnderline(overview.locator(`[data-topic='${TOPIC}'] [role=cell]`).first().locator(".font-mono").first(), "[role=cell]", "overview share cell");
  await expectNoUnderline(overview.locator(`[data-topic='${TOPIC}'] [role=cell]`).last().locator(".font-mono"), "[role=cell]", "overview growth cell");
  await openTrend(page, `topic=${TOPIC}`);
  const readout = page.locator("[data-trend-readout]");
  await expectCountUnderline(page, readout.locator("a").first(), "readout topic count");
  await expectCountUnderline(page, readout.locator("a").last(), "readout total");
  await expectNoUnderline(readout.locator("> div").first().getByText(/%$/), "[data-trend-readout]", "readout share");
  await openTrend(page, `topic=${TOPIC}&mode=count&topic_view=table&by_journal=true`);
  const detail = page.locator("[data-trend-table='detail']");
  await expectCountUnderline(page, detail.locator("a").first(), "zoomed table count");
  const { heads } = await detailColumns(page);
  const row = detail.locator("[role=row]").nth(1).locator("[role=rowheader], [role=cell]");
  await expectNoUnderline(row.nth(heads.indexOf(tr("detail.baseline"))).locator(".font-mono"), "[role=cell]", "baseline count");
  await expectNoUnderline(row.nth(heads.indexOf(tr("detail.share"))).locator(".font-mono"), "[role=cell]", "zoomed share");
  await expectNoUnderline(row.nth(heads.indexOf(tr("detail.withAbstract"))).locator(".font-mono"), "[role=cell]", "abstract ratio");
  await expectCountUnderline(page, page.locator("[data-trend-table='journals'] a").first(), "journal cell count");
  // 那本期刊有論文、這個主題 0 篇：「0」不是連結、沒有底線（misq 有這種年）。
  const zero = page.locator("[data-trend-table='journals'] [data-journal='misq'] [role=cell]").filter({ hasText: /^0$/ }).first();
  await expectNoUnderline(zero.locator(".font-mono"), "[role=cell]", "journal 0");
  await openTrend(page, `topic=${TOPIC}&by_journal=true`);
  await expectNoUnderline(page.locator("[data-trend-table='journals'] [data-journal='isr'] [role=cell]").first().locator(":scope > .font-mono"), "[role=cell]", "journal share");
});

/** 可點的元素（同 a11y-floor.spec.ts；審查 T6 加分頁 `[role=tab]`：分頁不一定是 button）。 */
const INTERACTIVE = "a[href], button, [role=button], [role=tab], summary, input, select, textarea";

/** 看得到的可點元素，可點範圍（連結加上看不見的 ::after）小於 44×44 的。 */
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

for (const [name, query, size] of [
  ["overview, raw counts", "mode=count", DESKTOP],
  ["overview table, raw counts", "mode=count&view=table", DESKTOP],
  ["zoomed, share, by journal", `topic=${TOPIC}&by_journal=true`, DESKTOP],
  ["zoomed table, raw counts, by journal", `topic=${TOPIC}&mode=count&topic_view=table&by_journal=true`, DESKTOP],
  ["phone zoomed, raw counts", `topic=${TOPIC}&mode=count&by_journal=true`, PHONE],
  // 審查 T6：手機總覽（兩排的篩選列、手機的算法按鈕、成長怎麼算、手機總覽表）。
  ["phone overview", "", PHONE],
  ["phone overview, raw counts", "mode=count", PHONE],
  ["phone overview table, raw counts", "mode=count&view=table", PHONE],
] as const) {
  test(`every clickable thing is at least 44×44, counting the invisible area around count links (${name})`, async ({ page }) => {
    await openTrend(page, query, size);
    expect(await smallTargets(page)).toEqual([]);
  });
}

// ── 網址（TASK 第 7 點；決定 13） ────────────────────────────────

test("url: zoom a topic, switch to raw counts, click the readout count, go back — the same view; switching does not add history entries", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${MEMBER.baseURL}/notice`);
  await page.goto(TREND_URL);
  await trendReady(page);
  await page.locator(`[data-trend-card='${TOPIC}'] button`).click();
  await trendReady(page);
  await page.locator("[data-trend-filters]").getByRole("button", { name: tr("mode.count"), exact: true }).click();
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "bars");
  const before = page.url();
  expect(searchOf(page).get("topic")).toBe(TOPIC);
  expect(searchOf(page).get("mode")).toBe("count");
  await page.locator("[data-trend-readout] a").first().click();
  await expect(page).toHaveURL(/\/search\?/);
  await page.goBack();
  await expect(page).toHaveURL(before);
  await trendReady(page);
  await expect(page.locator(`[data-trend-focus='${TOPIC}']`)).toBeVisible();
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "bars");
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, MODEL.lastFull, "count"));
  // 放大、換原始篇數都是換掉這一筆紀錄：再按返回回到使用須知。
  await page.goBack();
  await expect(page).toHaveURL(`${MEMBER.baseURL}/notice`);
});

test("url: a reload keeps the view (journals, mode, weight, zoom, table, by journal); the default view writes nothing", async ({ page }) => {
  await openTrend(page);
  expect(new URL(page.url()).search).toBe("");
  const query = `journal=misq,isr&weight=equal&view=table&topic=${TOPIC}&topic_view=table&by_journal=true`;
  await openTrend(page, query);
  const snapshot = async () => ({
    chip: await page.locator("[data-filter-chip]").textContent(),
    table: await detailColumns(page),
    journals: await page.locator("[data-trend-table='journals'] [data-journal]").evaluateAll((rows) => rows.map((row) => row.getAttribute("data-journal"))),
    equal: await page.getByRole("button", { name: tr("weight.equal"), exact: true }).getAttribute("aria-pressed"),
  });
  const before = await snapshot();
  expect(before.journals).toEqual(["misq", "isr"]);
  expect(before.equal).toBe("true");
  const url = page.url();
  await page.reload();
  await trendReady(page);
  expect(page.url()).toBe(url);
  expect(await snapshot()).toEqual(before);
  // 回到總覽：總覽記得自己用表格看。
  await page.locator("[data-trend-back]").click();
  await expect(page.locator("[data-trend-table='overview']")).toBeVisible();
});

test("url: nonsense values do not break the page — unknown values are ignored, an unknown topic shows the overview", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  for (const query of [
    "mode=bogus&weight=1&view=grid&topic=nope&topic_view=table&by_journal=maybe&journal=zz,,%3Cscript%3E",
    "topic=%3Cimg%20src%3Dx%3E&journal=&mode=&weight=equal%22",
    `topic=${TOPIC}&topic_view=chart&by_journal=1&journal=${"x".repeat(80)}`,
  ]) {
    await openTrend(page, query);
    await expect(page.locator("[data-filter-chip]")).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
    await expect(page.getByRole("button", { name: tr("mode.share"), exact: true })).toHaveAttribute("aria-pressed", "true");
  }
  // 認得的期刊留下、不認得的丟掉；主題寫了兩個不是一個主題，回總覽。
  await openTrend(page, "journal=none,misq&topic=erp,supply_chain");
  await expect(page.locator("[data-filter-chip]")).toHaveText(tr("journal.some", { count: 1 }));
  await expect(page.locator("[data-trend-overview]")).toBeVisible();
  // 第三個網址的主題是對的：放大，其他亂寫的值當成沒寫（圖、沒有展開）。
  await openTrend(page, `topic=${TOPIC}&topic_view=chart&by_journal=1`);
  await expect(page.locator(`[data-trend-focus='${TOPIC}'] [data-trend-main-chart]`)).toBeVisible();
  await expect(page.locator("[data-trend-table='journals']")).toHaveCount(0);
  await openTrend(page, "topic=nope");
  await expect(page.locator("[data-trend-overview]")).toBeVisible();
  expect(errors).toEqual([]);
});

// ── 寬度（TASK 第 8 點） ────────────────────────────────────────

test("small multiples: 3 columns at 1200 and wider, 2 columns from 900 to 1199, 1 column on a phone", async ({ page }) => {
  for (const [width, columns] of [
    [1440, 3],
    [1200, 3],
    [1199, 2],
    [1000, 2],
    [900, 2],
    [899, 1],
    [390, 1],
  ] as const) {
    await openTrend(page, "", { width, height: 900 });
    const grid = page.locator("[data-trend-grid]");
    const tracks = await grid.evaluate((element) => getComputedStyle(element).gridTemplateColumns.split(" ").length);
    expect(tracks, `${width}px`).toBe(columns);
    // 第一排的卡片數（照成長排，由左到右）。
    const tops = await page.locator("[data-trend-card]").evaluateAll((cards) => cards.map((card) => card.getBoundingClientRect().top));
    expect(tops.filter((top) => Math.abs(top - tops[0]!) < 1)).toHaveLength(columns);
  }
});

for (const width of [320, 390, 500, 768, 900, 1000, 1199, 1200, 1280, 1440]) {
  test(`no horizontal page scroll at ${width}px (overview chart and table, zoomed bars with by journal, zoomed table)`, async ({ page }) => {
    for (const query of ["", "view=table", `topic=${TOPIC}&mode=count&by_journal=true`, `topic=${TOPIC}&topic_view=table&weight=equal`]) {
      await openTrend(page, query, { width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${width}px ${query}`).toBe(width);
    }
  });
}

// ── 導覽（TASK 第 9 點） ────────────────────────────────────────

test("nav: the desktop bar has the trend link after the library link; it goes to /trend and is marked as the current page there", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${MEMBER.baseURL}/notice`);
  const header = page.locator("header");
  const trend = header.getByRole("link", { name: tr("nav.links.trend", {}, "nav"), exact: true });
  await expect(trend).toHaveAttribute("href", "/trend");
  await expect(trend).not.toHaveAttribute("aria-current", "page");
  const links = await header.getByRole("link").evaluateAll((list) => list.map((link) => link.getAttribute("href")));
  expect(links.indexOf("/trend")).toBe(links.indexOf("/library") + 1);
  await trend.click();
  await expect(page).toHaveURL(TREND_URL);
  await trendReady(page);
  await expect(trend).toHaveAttribute("aria-current", "page");
  await expect(header.getByRole("link", { name: tr("nav.links.search", {}, "nav"), exact: true })).not.toHaveAttribute("aria-current", "page");
});

test("nav: the phone menu has the trend link; it goes to /trend and is marked as the current page", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto(`${MEMBER.baseURL}/notice`);
  const open = page.getByRole("button", { name: tr("nav.menu.open", {}, "nav") });
  await open.click();
  const dialog = page.getByRole("dialog", { name: tr("nav.menu.open", {}, "nav") });
  const trend = dialog.getByRole("link", { name: tr("nav.links.trend", {}, "nav"), exact: true });
  await expect(trend).toHaveAttribute("href", "/trend");
  await trend.click();
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(TREND_URL);
  await trendReady(page);
  await open.click();
  await expect(dialog.getByRole("link", { name: tr("nav.links.trend", {}, "nav"), exact: true })).toHaveAttribute("aria-current", "page");
});

test("demo site: /trend is the not-found page (Story 9.6 adds it later)", async ({ page }) => {
  await page.goto(`${DEMO.baseURL}/trend`);
  await expect(page.getByText(tr("states.notFound.message", {}, "common"), { exact: true }).first()).toBeVisible();
  await expect(page.locator("[data-page='trend']")).toHaveCount(0);
});

// ── axe（TASK 第 10 點） ─────────────────────────────────────────

async function axe(page: Page): Promise<string[]> {
  // 等過場（淡入、顏色漸變）都結束：axe 量對比時不能量到半透明的樣子。
  await page.waitForFunction(() => document.getAnimations().every((animation) => animation.playState !== "running"));
  // 不檢查 Base UI 的焦點守衛（同 a11y.spec.ts 的選單狀態）。
  const results = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(AXE_TAGS).exclude("[data-base-ui-focus-guard]").analyze();
  return results.violations.map((violation) => `${violation.id}: ${violation.help} ${violation.nodes.map((node) => node.html.slice(0, 120)).join(" | ")}`);
}

/** 打開一個說明框或選單，等淡入結束。 */
async function openPopup(page: Page, trigger: Locator): Promise<void> {
  await trigger.focus();
  await trigger.press("Enter");
  const popup = page.locator("[data-open][role=dialog]").last();
  await expect(popup).toBeVisible();
  await expect(popup).not.toHaveAttribute("data-starting-style");
}

for (const [name, query, size, open] of [
  ["overview chart", "", DESKTOP, null],
  ["overview table", "view=table", DESKTOP, null],
  ["overview raw counts with the legend", "mode=count", DESKTOP, null],
  ["overview journal-equal", "weight=equal", DESKTOP, null],
  ["zoomed chart", `topic=${TOPIC}`, DESKTOP, null],
  ["zoomed table", `topic=${TOPIC}&topic_view=table`, DESKTOP, null],
  ["zoomed bars, by journal", `topic=${TOPIC}&mode=count&by_journal=true`, DESKTOP, null],
  ["zoomed table raw counts, by journal", `topic=${TOPIC}&mode=count&topic_view=table&by_journal=true`, DESKTOP, null],
  ["journal menu open", "", DESKTOP, "journal"],
  ["weight tip open", "", DESKTOP, "weightTip"],
  ["growth tip open", "", DESKTOP, "growthTip"],
  ["why tip open", `topic=${TOPIC}&mode=count`, DESKTOP, "whyTip"],
  ["phone overview", "", PHONE, null],
  ["phone overview table", "view=table", PHONE, null],
  ["phone zoomed with by journal", `topic=${TOPIC}&by_journal=true`, PHONE, null],
  ["phone topic drop-down open", `topic=${TOPIC}`, PHONE, "title"],
  ["phone weight menu open", "", PHONE, "weightMenu"],
  ["no journal picked", "journal=none", DESKTOP, null],
  ["no papers", "journal=jes", DESKTOP, null],
] as const) {
  test(`axe: ${name}`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.goto(`${TREND_URL}${query === "" ? "" : `?${query}`}`);
    await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "ready");
    if (query !== "journal=none") await trendReady(page);
    if (open === "journal") await openPopup(page, page.locator("[data-trend-filters] [data-filter-chip]").first());
    if (open === "weightTip") await openPopup(page, page.getByRole("button", { name: tr("weight.tipLabel") }));
    if (open === "growthTip") await openPopup(page, page.getByRole("button", { name: tr("growth.tipLabel") }));
    if (open === "whyTip") await openPopup(page, page.getByRole("button", { name: tr("ref.why") }));
    if (open === "title") await openPopup(page, page.locator("main h2 button"));
    if (open === "weightMenu") await openPopup(page, page.locator("[data-trend-filters] [data-filter-chip]").last());
    expect(await axe(page)).toEqual([]);
  });
}

test("axe: loading and error", async ({ page, apiMock }) => {
  const [cubeGate, release] = gate();
  apiMock.cubeGate = cubeGate;
  try {
    await page.setViewportSize(DESKTOP);
    await page.goto(TREND_URL);
    await expect(page.getByRole("status", { name: tr("state.loading") })).toBeVisible();
    expect(await axe(page)).toEqual([]);
  } finally {
    release();
  }
  apiMock.cube = "failed";
  await page.goto(TREND_URL);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "error");
  expect(await axe(page)).toEqual([]);
});

// ── 審查修正（epic-9d PR 1 fix3：pr1-triage.md 的 P1～P16） ─────────────────────

test("P1: counts that break the stats show the error, and the retry button reads the cube again", async ({ page, apiMock }) => {
  // 第一列的篇數改成負的：stats 丟 RangeError，頁面當成「沒有載入成功」。
  apiMock.cubeBody = { ...TREND_CUBE_FIXTURE, rows: TREND_CUBE_FIXTURE.rows.map((row, at) => (at === 0 ? { ...row, n: -1 } : row)) };
  await page.setViewportSize(DESKTOP);
  await page.goto(TREND_URL);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "error");
  const before = apiMock.requests.filter((request) => request.path === "/api/v1/cube").length;
  apiMock.cubeBody = CUBE_FIXTURE;
  await page.getByRole("button", { name: tr("states.loadFailed.action", {}, "common") }).click();
  await trendReady(page);
  expect(apiMock.requests.filter((request) => request.path === "/api/v1/cube").length).toBeGreaterThan(before);
});

/** 主圖左邊的三個刻度：格線的 y 與刻度字（0、一半、最上面）。 */
async function gridTicks(page: Page): Promise<{ y: number; label: string }[]> {
  return page.locator("[data-trend-main-chart] svg > g").evaluateAll((groups) =>
    groups
      .filter((group) => group.querySelector(":scope > line") !== null && group.querySelector(":scope > text") !== null)
      .map((group) => ({ y: Number(group.querySelector("line")!.getAttribute("y1")), label: (group.querySelector("text")!.textContent ?? "").trim() })),
  );
}

/** 刻度字的數值（測試這邊讀字用；「0.4%」→ 0.4、「2,000」→ 2000）。 */
function tickValue(label: string): number {
  return Number(label.replace(/[%,]/g, ""));
}

test("P2: the half tick label is exactly half the top one (tiny shares), and raw counts above 1000 stay under the top grid line", async ({ page, apiMock }) => {
  // 一個主題只剩一本期刊每年 1 篇：占比遠小於 0.5%。
  const tiny = {
    ...TREND_CUBE_FIXTURE,
    rows: TREND_CUBE_FIXTURE.rows.map((row) => (row.dim === "topic" && row.key_a === TOPIC ? { ...row, n: row.journal === "misq" && row.n > 0 ? 1 : 0 } : row)),
  };
  apiMock.cubeBody = tiny;
  await openTrend(page, `topic=${TOPIC}`);
  const share = await gridTicks(page);
  expect(share.map((tick) => tick.label)[0]).toBe("0");
  const [, half, top] = share;
  expect(tickValue(half!.label) * 2).toBeCloseTo(tickValue(top!.label), 9);
  expect(half!.y).toBeCloseTo((share[0]!.y + top!.y) / 2, 6);
  // 每一格乘 10：最多的一年超過 1000 篇，最上面的刻度要不小於它。
  const big = { ...TREND_CUBE_FIXTURE, rows: TREND_CUBE_FIXTURE.rows.map((row) => ({ ...row, n: row.n * 10 })) };
  apiMock.cubeBody = big;
  const model = expectedModel(big);
  const most = Math.max(...topicOf(model, TOPIC).pooled.points.map((point) => point.count));
  expect(most).toBeGreaterThan(1000);
  await openTrend(page, `topic=${TOPIC}&mode=count`);
  const counts = await gridTicks(page);
  expect(tickValue(counts[2]!.label)).toBeGreaterThanOrEqual(most);
  expect(tickValue(counts[1]!.label) * 2).toBe(tickValue(counts[2]!.label));
});

test("P3: one tracked year (tracking starts this year) — no NaN in any chart, and the phone tables keep their columns", async ({ page, apiMock }) => {
  const year = MODEL.years.currentYear;
  apiMock.cubeBody = {
    ...TREND_CUBE_FIXTURE,
    params: { ...TREND_CUBE_FIXTURE.params, tracking_start_year: year },
    rows: TREND_CUBE_FIXTURE.rows.filter((row) => row.year === year),
  };
  const nan = (page: Page) =>
    page.evaluate(() =>
      [...document.querySelectorAll("[data-trend-overview] svg *, [data-trend-main-chart] svg *")].flatMap((element) =>
        [...element.attributes].filter((attribute) => attribute.value.includes("NaN")).map((attribute) => `${element.tagName} ${attribute.name}`),
      ),
    );
  for (const query of ["", `topic=${TOPIC}`, `topic=${TOPIC}&mode=count`]) {
    await openTrend(page, query);
    expect(await nan(page), query).toEqual([]);
  }
  // 欄寬寫壞（repeat(0, …)）時整條宣告被丟掉，格子擠成一欄（瀏覽器自己補的欄）：每一列的欄數要等於格子數。
  const broken = (table: string) =>
    page
      .locator(`[data-trend-table='${table}'] [role=row]`)
      .evaluateAll((rows) => rows.filter((row) => getComputedStyle(row).gridTemplateColumns.split(" ").length !== row.children.length).length);
  await openTrend(page, "view=table", PHONE);
  await expect(page.locator("[data-trend-table='overview'] [role=row]").first()).toBeVisible();
  expect(await broken("overview")).toBe(0);
  await openTrend(page, `topic=${TOPIC}&by_journal=true`, PHONE);
  expect(await nan(page)).toEqual([]);
  expect(await broken("journals")).toBe(0);
});

/**
 * 可點範圍（含 44×44 撐出來的內距）互相蓋住的配對。黏在左邊的欄（手機表格）蓋在捲動的格子上面是正常的，不算；
 * 放大表格上下兩列的篇數連結列距 42px、各撐到 44 高，互相蓋 2px 是 fix3-decisions 決定 D1（超過 2px 才算）。
 */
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

for (const size of [DESKTOP, { width: 1000, height: 900 }, PHONE]) {
  test(`P4: no two clickable areas cover each other at ${size.width}px (filters, cards, tables, zoomed, by journal, tips)`, async ({ page }) => {
    for (const query of [
      "",
      "mode=count",
      "weight=equal",
      "view=table",
      "mode=count&view=table",
      `topic=${TOPIC}&by_journal=true`,
      `topic=${TOPIC}&mode=count&by_journal=true`,
      `topic=${TOPIC}&mode=count&topic_view=table`,
    ]) {
      await openTrend(page, query, size);
      expect(await overlappingTargets(page), query).toEqual([]);
    }
  });
}

test("P5: unknown journal codes never push out known ones, 'none' mixed with other values is ignored, and unknown values leave the url", async ({ page }) => {
  // 60 個不認得的代號後面才是 misq：只選 misq，網址只留 misq。
  const unknown = Array.from({ length: 60 }, (_, at) => `zz${at}`).join(",");
  await openTrend(page, `journal=${unknown},misq`);
  await expect(page.locator("[data-filter-chip]").first()).toHaveText(tr("journal.some", { count: 1 }));
  await expect.poll(() => searchOf(page).get("journal")).toBe("misq");
  // none 和別的值寫在一起：當成沒寫（全部期刊），網址拿掉。
  await openTrend(page, "journal=none,INVALID!");
  await expect(page.locator("[data-filter-chip]").first()).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
  await expect.poll(() => searchOf(page).has("journal")).toBe(false);
  // 不認得的主題連同放大的參數一起拿掉；不認得的期刊也拿掉。
  await openTrend(page, "topic=nope&topic_view=table&by_journal=true&journal=zz,isr");
  await expect.poll(() => [...searchOf(page).entries()]).toEqual([["journal", "isr"]]);
  // 顯示名稱還沒讀到（不知道有哪些期刊）時，選期刊不會寫成「一本都沒有」。
  expect(journalParam([], [])).toBeUndefined();
  expect(canonicalTrendParams({ journal: "zz", topic: "nope" }, [], [...FOCUS])).toEqual({ journal: "zz", topic: "nope" });
});

/** 表格（手機）左右捲的那一層。 */
function scroller(page: Page, table: string): Locator {
  return page.locator(`[data-trend-scroll]:has([data-trend-table='${table}']), [data-trend-table='${table}'] [data-trend-scroll]`).first();
}

test("P6: phone tables scroll to the right end only when they open; a redraw keeps where the reader scrolled to", async ({ page }) => {
  await openTrend(page, "view=table", PHONE);
  const overview = scroller(page, "overview");
  expect(await overview.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
  await overview.evaluate((element) => {
    element.scrollLeft = 0;
  });
  await page.getByRole("button", { name: tr("mode.count"), exact: true }).click();
  await expect(page.locator("[data-trend-table='overview'] a").first()).toBeVisible();
  expect(await overview.evaluate((element) => element.scrollLeft)).toBe(0);
  await openTrend(page, `topic=${TOPIC}&by_journal=true`, PHONE);
  const journals = scroller(page, "journals");
  expect(await journals.evaluate((element) => element.scrollLeft)).toBeGreaterThan(0);
  await journals.evaluate((element) => {
    element.scrollLeft = 0;
  });
  // 點主圖換年份：整塊重畫。
  const chart = page.locator("[data-trend-main-chart]");
  const tap = await yearCenter(page, MODEL.years.years[3]!);
  await chart.dispatchEvent("pointerdown", { pointerType: "touch", isPrimary: true, clientX: tap.x, clientY: tap.y, bubbles: true });
  await chart.dispatchEvent("pointerup", { pointerType: "touch", isPrimary: true, clientX: tap.x, clientY: tap.y, bubbles: true });
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 3, "pooled"));
  expect(await journals.evaluate((element) => element.scrollLeft)).toBe(0);
});

test("P7: after zoom, back to six topics, and select all, the focus lands on the new view (title, the same card or row, the page heading)", async ({ page }) => {
  for (const [size, table] of [
    [DESKTOP, false],
    [DESKTOP, true],
    [PHONE, false],
  ] as const) {
    await openTrend(page, table ? "view=table" : "", size);
    const zoom = table ? page.locator(`[data-trend-table='overview'] [data-topic='${TOPIC}'] button`) : page.locator(`[data-trend-card='${TOPIC}'] button[data-zoom]`);
    await zoom.focus();
    await page.keyboard.press("Enter");
    await expect(page.locator(`[data-trend-focus='${TOPIC}'] [data-trend-title]`)).toBeFocused();
    await page.getByRole("link", { name: tr("focus.back") }).focus();
    await page.keyboard.press("Enter");
    await expect(zoom).toBeFocused();
  }
  await page.setViewportSize(DESKTOP);
  await page.goto(`${TREND_URL}?journal=none`);
  await page.getByRole("button", { name: tr("state.selectAll", { count: ALL_JOURNALS.length }) }).focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("main h1")).toBeFocused();
  await trendReady(page);
});

test("P8: raw counts sort and show growth the same way whatever the hidden weight is; the url keeps weight for when share comes back", async ({ page }) => {
  const pooled = expectedModel(TREND_CUBE_FIXTURE);
  const equal = expectedModel(TREND_CUBE_FIXTURE, ALL_JOURNALS, "journal_equal");
  // 兩種算法的成長在這份資料不一樣（測試才看得出來）。
  expect(equal.topics.map((entry) => entry.growth.growth)).not.toEqual(pooled.topics.map((entry) => entry.growth.growth));
  const cards = (page: Page) => page.locator("[data-trend-card]").evaluateAll((all) => all.map((card) => `${card.getAttribute("data-trend-card")} ${card.textContent}`));
  await openTrend(page, "mode=count");
  const plain = await cards(page);
  expect(plain.map((text) => text.split(" ")[0])).toEqual(pooled.topics.map((entry) => entry.key));
  await openTrend(page, "mode=count&weight=equal");
  expect(await cards(page)).toEqual(plain);
  expect(searchOf(page).get("weight")).toBe("equal");
  await page.getByRole("button", { name: tr("mode.share"), exact: true }).click();
  await trendReady(page);
  await expect(page.getByRole("button", { name: tr("weight.equal"), exact: true })).toHaveAttribute("aria-pressed", "true");
  expect((await cards(page)).map((text) => text.split(" ")[0])).toEqual(equal.topics.map((entry) => entry.key));
});

test("P9: desktop — a click pins the year, so the mouse can reach the readout's count link; leaving goes back to the pinned year", async ({ page }) => {
  await openTrend(page, `topic=${TOPIC}`);
  const pinned = MODEL.years.years[3]!;
  const point = await yearCenter(page, pinned);
  await page.mouse.click(point.x, point.y);
  // 滑過別的年份：讀數跟著；離開圖回到點的那一年。
  const other = await yearCenter(page, MODEL.years.years[6]!);
  await page.mouse.move(other.x, other.y);
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 6, "pooled"));
  const link = page.locator("[data-trend-readout] a").first();
  await link.hover();
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 3, "pooled"));
  const url = new URL((await link.getAttribute("href"))!, MEMBER.baseURL);
  expect([url.searchParams.get("from"), url.searchParams.get("to")]).toEqual([String(pinned), String(pinned)]);
  await link.click();
  await expect(page).toHaveURL(url.href);
});

test("P10: the readout is read as a whole, only when the year changes by keyboard; the phone topic drop-down has a name", async ({ page }) => {
  await openTrend(page, `topic=${TOPIC}`);
  const readout = page.locator("[data-trend-readout]");
  await expect(readout).toHaveAttribute("aria-atomic", "true");
  const point = await yearCenter(page, MODEL.years.years[2]!);
  await page.mouse.move(point.x, point.y);
  await expect(readout).toHaveText(expectedReadout(MODEL, TOPIC, 2, "pooled"));
  await expect(readout).toHaveAttribute("aria-live", "off");
  await page.mouse.move(2, 2);
  await moveReadoutTo(page, MODEL.lastFull, MODEL.lastFull - 1);
  await expect(readout).toHaveText(expectedReadout(MODEL, TOPIC, MODEL.lastFull - 1, "pooled"));
  await expect(readout).toHaveAttribute("aria-live", "polite");
  await openTrend(page, `topic=${TOPIC}`, PHONE);
  await page.locator("main h2 button").click();
  await expect(page.getByRole("dialog", { name: tr("focus.switch") })).toBeVisible();
});

test("P11: when the picked journals have no papers at all, the zoomed view shows only the message — no readout, no gold rule", async ({ page }) => {
  for (const size of [DESKTOP, PHONE]) {
    await openTrend(page, `journal=jes&topic=${TOPIC}`, size);
    await expect(page.getByText(tr("state.noPapers"), { exact: true })).toBeVisible();
    await expect(page.locator("[data-trend-readout]")).toHaveCount(0);
    await expect(page.locator("[data-trend-main-chart] [data-chart-selected]")).toHaveCount(0);
  }
});

test("P12: keyboard focus underlines the card name and the overview table's topic name, like hovering does", async ({ page, browserName }) => {
  const underlined = (locator: Locator) => locator.evaluate((element) => getComputedStyle(element).textDecorationLine);
  await openTrend(page);
  await fromTop(page);
  const card = page.locator(`[data-trend-card='${TOPIC}'] button[data-zoom]`);
  await tabTo(page, browserName, card, "card");
  expect(await underlined(card.getByText(topicName(TOPIC), { exact: true }))).toBe("underline");
  await openTrend(page, "view=table");
  await fromTop(page);
  const row = page.locator(`[data-trend-table='overview'] [data-topic='${TOPIC}'] button`);
  await tabTo(page, browserName, row, "table row");
  expect(await underlined(row.getByText(topicName(TOPIC), { exact: true }))).toBe("underline");
});

/** 表格每一列：相鄰格子的字（含小圈）有沒有疊在一起、字有沒有跑出自己那一格的左邊或表格的右緣、「到 11/12」有沒有跨過虛線。 */
async function crowdedCells(page: Page, table: string): Promise<string[]> {
  return page.locator(`[data-trend-table='${table}']`).evaluate((element) => {
    const found: string[] = [];
    const edge = element.getBoundingClientRect().right;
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
      const cells = [...row.children].map((cell) => {
        const boxes = textBoxes(cell);
        if (boxes.length === 0) return null;
        const own = cell.getBoundingClientRect();
        // 列頭（期刊名稱、主題名稱）太長時本來就截掉，右緣算到格子為止。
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
    const dash = element.querySelector("[role=columnheader] span.border-dashed");
    if (dash !== null) {
      const range = document.createRange();
      range.selectNodeContents(dash.parentElement!);
      const left = Math.min(...[...range.getClientRects()].filter((box) => box.width > 2).map((box) => box.left));
      if (left < dash.getBoundingClientRect().left) found.push("the current-year head crosses the dashed line");
    }
    return found;
  });
}

for (const width of [900, 1000, 1100]) {
  test(`P13: at ${width}px no table cell runs into its neighbour (overview table, by journal; share, raw counts, journal-equal)`, async ({ page }) => {
    const size = { width, height: 900 };
    for (const [query, table] of [
      ["view=table", "overview"],
      ["view=table&mode=count", "overview"],
      ["view=table&weight=equal", "overview"],
      [`topic=${TOPIC}&by_journal=true`, "journals"],
      [`topic=${TOPIC}&by_journal=true&mode=count`, "journals"],
    ] as const) {
      await openTrend(page, query, size);
      expect(await crowdedCells(page, table), query).toEqual([]);
    }
  });
}

test("P14: switching to another topic puts the readout back on the last full year", async ({ page }) => {
  await openTrend(page, `topic=${TOPIC}`);
  await moveReadoutTo(page, MODEL.lastFull, 3);
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, TOPIC, 3, "pooled"));
  await page.getByRole("group", { name: tr("focus.switch") }).getByRole("button", { name: topicName("erp"), exact: true }).click();
  await expect(page.locator("[data-trend-focus='erp']")).toBeVisible();
  await expect(page.locator("[data-trend-readout]")).toHaveText(expectedReadout(MODEL, "erp", MODEL.lastFull, "pooled"));
});

test("P15: table and tab semantics — named corner header, headers sit right in the row, the two tables have different names, the tab controls its panel", async ({ page, apiMock }) => {
  await openTrend(page, `topic=${TOPIC}&topic_view=table&by_journal=true`);
  await expect(page.locator("[data-trend-table='journals'] [role=columnheader]").first()).toHaveAccessibleName(tr("journals.head"));
  expect(
    await page.locator("[data-trend-table='detail'] [role=columnheader]").evaluateAll((heads) => heads.filter((head) => head.parentElement?.getAttribute("role") !== "row").length),
  ).toBe(0);
  const detail = page.getByRole("table", { name: topicName(TOPIC), exact: true });
  await expect(detail).toHaveCount(1);
  await expect(page.locator("[data-trend-table='journals']")).toHaveAccessibleName(`${topicName(TOPIC)} ${tr("journals.expand")}`);
  await expect(page.getByRole("tablist")).toHaveAccessibleName(tr("page.title"));
  const panel = await page.getByRole("tab", { name: tr("page.topicTab") }).getAttribute("aria-controls");
  await expect(page.locator(`[id='${panel}']`)).toHaveAttribute("role", "tabpanel");
  // 載入中：骨架只有「載入中」這個名稱，座標軸的字不唸。
  const [cubeGate, release] = gate();
  apiMock.cubeGate = cubeGate;
  try {
    await page.goto(TREND_URL);
    const skeleton = page.getByRole("status", { name: tr("state.loading") });
    await expect(skeleton.locator("svg")).toHaveCount(1);
    await expect(skeleton).toMatchAriaSnapshot(`- status "${tr("state.loading")}"`);
  } finally {
    release();
  }
});

test("P16: by-journal rows pair each journal with its own coverage row (matched by code, duplicates once)", () => {
  const body = TREND_CUBE_FIXTURE;
  const rows = journalTrends({ rows: body.rows, params: body.params, asOf: body.snapshot!.as_of, journals: ["isr", "misq", "isr"] }, TOPIC);
  expect(rows?.map((row) => [row.journal, row.coverage.journal])).toEqual([
    ["isr", "isr"],
    ["misq", "misq"],
  ]);
});
