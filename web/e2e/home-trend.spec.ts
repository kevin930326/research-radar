// 系統首頁第二步「看它這幾年的變化」（Story 9.6 的首頁那一半，epic-9f；EXPERIENCE.md 畫面 11、State Patterns「11. 系統首頁」；
// 設計稿 home-member-three-step.html；Kevin 2026-12-12 的決定，第 161～166 項）。
// 這一頁預設的計數方塊（fixtures/cube.json）沒有主題的格子；要畫出有內容的圖時，測試自己把 cubeBody 換成 trend-cube.json
// （和設計稿同一組數字，趨勢頁也讀到同一份），不改預設。
// 預期的數字用兩種來源：趨勢頁同一份方塊放大後的畫面（「同一個數字」那六條），與 web/src/stats/ 的函式（trend-helpers.ts 的 expectedModel）。
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";

import type { CubeResponse } from "../src/generated/model";
import { CUBE_FIXTURE, MEMBERS, TREND_CUBE_FIXTURE, filterListRows, gate, libraryOf, type ApiMockState } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import {
  AXE_TAGS,
  DASH,
  DESKTOP,
  FOCUS,
  MEMBER,
  PHONE,
  count,
  expectedModel,
  fromTop,
  openTrend,
  share1,
  tabNext,
  tabTo,
  topicName,
  topicOf,
  tr,
} from "./trend-helpers.ts";

const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const AI = "ai_data_analytics";

const home = (key: string, values: Record<string, string | number> = {}) => tr(`home.${key}`, values, "home");
const step = (page: Page, number: 1 | 2 | 3) => page.locator(`[data-home-block='start'] [data-step='${number}']`);
const chip = (page: Page, key: string) => page.locator(`button[data-topic='${key}']`);
const trend = (page: Page) => step(page, 2).locator("[data-home-trend]");
const chart = (page: Page) => trend(page).locator("svg[data-trend-chart]");
const reading = (page: Page) => trend(page).locator("[data-home-trend-reading]");
const papers = (page: Page) => trend(page).locator("[data-home-trend-papers]");
const partial = (page: Page) => trend(page).locator("[data-home-trend-partial]");
const seeAll = (page: Page) => trend(page).getByRole("link", { name: home("trend.seeAll"), exact: true });
const rows = (page: Page) => step(page, 3).locator("[data-paper-row]");
const dataBlock = (page: Page) => page.locator("[data-home-block='data']");
const library = (page: Page) => page.locator("[data-home-block='library']");
const skeleton = (scope: Locator) => scope.locator("[data-state='loading']");
const errorBar = (scope: Locator) => scope.getByRole("alert").filter({ hasText: TEXT["common:states.loadFailed.message"]! });
const reload = (scope: Locator) => scope.getByRole("button", { name: TEXT["common:states.loadFailed.action"]!, exact: true });
const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

async function openHome(page: Page, size = DESKTOP): Promise<void> {
  await page.setViewportSize(size);
  await page.goto(`${MEMBER.baseURL}/`);
  await expect(chip(page, AI)).toBeVisible();
  // 文獻庫讀到有論文時會排到「還沒有題目？」上面、整塊往下移：等它就位，之後量位置、按鍵才不會落在移動中。
  await expect(library(page).locator("[data-library-row]").first()).toBeVisible();
}

/** 選一個領域，等第二步的圖畫好（量到寬度之後才有 SVG）。 */
async function pick(page: Page, topic: string): Promise<void> {
  await chip(page, topic).click();
  await expect(step(page, 2).locator(`[data-home-trend='${topic}']`)).toBeVisible();
  await expect(chart(page)).toHaveCount(1);
}

/** 這個領域有摘要的論文數（第三步最多 5 篇；用替身同一套篩選算）。 */
function paperRows(state: ApiMockState, topic: string): number {
  return Math.min(5, filterListRows(state.listRows, new URLSearchParams(`topic=${topic}&has_abstract=true`))!.length);
}

/** 這一刻之後收到的 API 請求的路徑（不含查詢字串）。 */
const pathsSince = (state: ApiMockState, from: number) => state.requests.slice(from).map((request) => request.path.split("?")[0]!);
const cubeReads = (state: ApiMockState) => pathsSince(state, 0).filter((path) => path === "/api/v1/cube").length;

/** 同一份方塊換快照的截至時間（UTC）；`drop` 拿掉某一年的每一列。 */
function cubeAt(asOf: string, drop?: number): CubeResponse {
  return { ...TREND_CUBE_FIXTURE, rows: TREND_CUBE_FIXTURE.rows.filter((row) => row.year !== drop), snapshot: { ...TREND_CUBE_FIXTURE.snapshot!, as_of: asOf } };
}

/** 圖的縱軸標籤（由上往下：0、一半、最上面）與年份。 */
const axisLabels = (svg: Locator) => svg.locator("g:not(:has([data-year-label])) > text").allTextContents();

test.describe("home step 2: how the topic changed", () => {
  test.beforeEach(({ apiMock }) => {
    apiMock.cubeBody = TREND_CUBE_FIXTURE;
  });

  test("three steps in order; steps 2 and 3 are only dimmed titles until a topic is picked; picking, switching and cancelling", async ({ page, apiMock }) => {
    await openHome(page);
    const start = page.locator("[data-home-block='start']");
    await expect(start.locator("[data-step]")).toHaveCount(3);
    const titles = [home("start.pick"), home("start.trend"), home("start.read")];
    for (const number of [1, 2, 3] as const) {
      await expect(start.locator("[data-step]").nth(number - 1)).toHaveAttribute("data-step", String(number));
      await expect(step(page, number).locator("> div").first()).toHaveText(`${number}${titles[number - 1]!}`);
    }
    const onlyTitles = async () => {
      await expect(step(page, 1)).not.toHaveAttribute("data-dim", "true");
      for (const number of [2, 3] as const) {
        await expect(step(page, number)).toHaveAttribute("data-dim", "true");
        await expect(step(page, number)).toHaveText(`${number}${titles[number - 1]!}`);
        await expect(step(page, number).locator("> *")).toHaveCount(1);
      }
    };
    await onlyTitles();

    await pick(page, AI);
    for (const number of [2, 3] as const) await expect(step(page, number)).not.toHaveAttribute("data-dim", "true");
    await expect(chart(page)).toHaveAttribute("aria-label", tr("card.chartShare", { topic: topicName(AI) }));
    await expect(reading(page)).toBeVisible();
    await expect(partial(page)).toBeVisible();
    await expect(seeAll(page)).toBeVisible();
    await expect(rows(page)).toHaveCount(paperRows(apiMock, AI));

    // 換領域：內容跟著換（圖的名稱、讀數、連結）。
    const before = await reading(page).textContent();
    await trend(page).locator("xpath=..").evaluate((element) => element.setAttribute("data-before", "true"));
    await pick(page, "erp");
    await expect(trend(page)).toHaveCount(1);
    await expect(chart(page)).toHaveAttribute("aria-label", tr("card.chartShare", { topic: topicName("erp") }));
    expect(await reading(page).textContent()).not.toBe(before);
    await expect(seeAll(page)).toHaveAttribute("href", "/trend?topic=erp");

    // 換領域時內容淡入 0.25 秒（和設計稿一樣；沿用既有的 match-fade）。
    await expect(trend(page).locator("xpath=..")).toHaveCSS("animation-name", "match-fade");
    await expect(trend(page).locator("xpath=..")).toHaveCSS("animation-duration", "0.25s");
    // 換領域就是換一個新的元素，淡入才會再跑一次。
    await expect(step(page, 2).locator("[data-before]")).toHaveCount(0);

    // 再點一次取消：內容收起來、暗一階。
    await chip(page, "erp").click();
    await onlyTitles();
    // 換來換去都只有一開始那一次計數方塊（和資料現況同一份，不多發請求）。
    expect(cubeReads(apiMock)).toBe(1);
  });

  for (const topic of FOCUS) {
    test(`${topic}: the reading, the papers link and the axis are the same as that topic zoomed in on the trend page`, async ({ page }) => {
      await openHome(page);
      await pick(page, topic);
      const model = expectedModel(TREND_CUBE_FIXTURE);
      const point = topicOf(model, topic).pooled.points[model.lastFull]!;
      const texts = await reading(page).locator("> span").allTextContents();
      expect(texts).toEqual([home("trend.share", { year: point.year }), share1(point.share), home("trend.papers", { count: count(point.count), total: count(point.total) })]);
      const href = (await papers(page).getByRole("link").getAttribute("href"))!;
      const labels = await axisLabels(chart(page));
      const years = await chart(page).locator("[data-year-label]").allTextContents();
      // 圖的每一個值和趨勢頁放大那一張相同：用縱軸的比例換回來比（兩張大小不同）。
      const ratios = () =>
        chart(page).or(page.locator("[data-trend-main-chart] svg")).evaluate((svg) => {
          const lines = [...svg.querySelectorAll("g > line")].map((line) => Number(line.getAttribute("y1")));
          return [...svg.querySelectorAll("circle")].map((dot) => Math.round(((lines[0]! - Number(dot.getAttribute("cy"))) / (lines[0]! - lines[2]!)) * 1e6) / 1e6);
        });
      const homeDots = await ratios();
      expect(homeDots).toHaveLength(model.years.years.length);

      await openTrend(page, `topic=${topic}`);
      const readout = page.locator("[data-trend-readout]");
      await expect(readout).toHaveText(`${point.year}${share1(point.share)}${tr("readout.shareLine", { count: count(point.count), total: count(point.total) })}`);
      await expect(readout.getByRole("link", { name: `${count(point.count)} ${tr("readout.unit")}`, exact: true })).toHaveAttribute("href", href);
      const main = page.locator("[data-trend-main-chart] svg");
      expect(await axisLabels(main)).toEqual(labels);
      expect(await ratios()).toEqual(homeDots);
      const mainYears = await main.locator("[data-year-label]").allTextContents();
      expect(years).toEqual([mainYears[0], mainYears[mainYears.length >> 1], mainYears.at(-1)]);
    });
  }

  test("the axis is the topic's own range, not one range shared by the six topics", async ({ page }) => {
    await openTrend(page);
    const shared = await axisLabels(page.locator("[data-trend-card='erp'] svg"));
    expect(shared.at(-1)).toBe("20%");
    await openHome(page);
    await pick(page, "erp");
    const own = await axisLabels(chart(page));
    expect(own[0]).toBe("0");
    expect(own.at(-1)).not.toBe("20%");
    expect(Number.parseFloat(own.at(-1)!)).toBeLessThan(5);
  });

  test("the papers link opens search with that topic and that one year; see-all opens the trend page zoomed in on the topic", async ({ page }) => {
    await openHome(page);
    await pick(page, AI);
    // 篇數有常駐的細底線（和趨勢頁的篇數同一種）。
    await expect(papers(page).getByRole("link")).toHaveCSS("text-decoration-line", "underline");
    await expect(papers(page).getByRole("link")).toHaveCSS("text-decoration-thickness", "1px");
    await papers(page).getByRole("link").click();
    await expect(page).toHaveURL(/\/search\?/);
    const search = new URL(page.url()).searchParams;
    expect(Object.fromEntries(search)).toEqual({ topic: AI, from: "2025", to: "2025" });
    // 找論文真的照這兩個條件篩（篩選標籤寫出選的值，實心底只有這兩個）。
    const filters = page.locator("[data-filter-chip]").filter({ visible: true });
    await expect(filters.filter({ hasText: topicName(AI) })).toHaveText(`${tr("search.filter.topic", {}, "search")}·${topicName(AI)}`);
    await expect(filters.filter({ hasText: "2025" })).toHaveText(`${tr("search.filter.year", {}, "search")}·2025`);
    await expect(filters.filter({ hasText: "·" })).toHaveCount(2);

    await openHome(page);
    await pick(page, AI);
    await seeAll(page).click();
    await expect(page).toHaveURL(`${MEMBER.baseURL}/trend?topic=${AI}`);
    await expect(page.locator(`[data-trend-focus='${AI}']`)).toBeVisible();
  });

  const PARTIALS: { name: string; cube: CubeResponse; year: number; text: () => string }[] = [
    { name: "this year counts", cube: TREND_CUBE_FIXTURE, year: 2025, text: () => home("trend.partialIncluded", { year: 2026, month: 11, day: 12 }) },
    { name: "before the 6-month cutoff", cube: cubeAt("2026-03-04T02:00:00Z"), year: 2025, text: () => home("trend.partialBeforeCutoff", { year: 2026, month: 3, day: 4 }) },
    { name: "the last day before the cutoff", cube: cubeAt("2026-06-30T02:00:00Z"), year: 2025, text: () => home("trend.partialBeforeCutoff", { year: 2026, month: 6, day: 30 }) },
    { name: "the cutoff day itself in Taipei", cube: cubeAt("2026-06-30T17:00:00Z"), year: 2025, text: () => home("trend.partialIncluded", { year: 2026, month: 7, day: 1 }) },
    { name: "past the cutoff but no papers this year", cube: cubeAt(TREND_CUBE_FIXTURE.snapshot!.as_of, 2026), year: 2025, text: () => home("trend.partialCurrentEmpty", { year: 2026, month: 11, day: 12 }) },
    { name: "a snapshot of another year", cube: cubeAt("2025-12-31T02:00:00Z"), year: 2024, text: () => home("trend.partialIncluded", { year: 2025, month: 12, day: 31 }) },
  ];
  for (const entry of PARTIALS) {
    test(`the line under the chart: ${entry.name}`, async ({ page, apiMock }) => {
      apiMock.cubeBody = entry.cube;
      await openHome(page);
      await pick(page, AI);
      await expect(partial(page)).toHaveText(entry.text());
      await expect(reading(page).locator("> span").first()).toHaveText(home("trend.share", { year: entry.year }));
      const model = expectedModel(entry.cube);
      // 當年度的年份下面是同一個日期；首頁沒有成長排名與期刊篩選，這兩種字都不出現。
      await expect(chart(page).getByText(tr("axis.partial", { date: model.partial }), { exact: true })).toHaveCount(1);
      const [, journals, ranking] = tr("notes.partialCurrentEmpty", { year: 2026, month: 1, day: 1 }).split(/\p{P}/u);
      const banned = [journals!.slice(0, 4), ranking!.slice(-4)];
      const shown = (await page.locator("[data-home-block='start']").textContent())!;
      for (const text of banned) expect(shown).not.toContain(text);
      // 當年度沒有論文時那一點不畫（空年），其他時候是一個空心點加一段虛線。
      const empty = model.topics[0]!.pooled.points[model.current]!.share === null;
      await expect(chart(page).locator("circle.fill-background")).toHaveCount(empty ? 0 : 1);
      await expect(chart(page).locator("path[stroke-dasharray='3 4']")).toHaveCount(empty ? 0 : 1);
      // 完整年度是一條實線，走過每一個完整年度。
      const solid = chart(page).locator("path:not([stroke-dasharray])");
      await expect(solid).toHaveCount(1);
      expect((await solid.getAttribute("d"))!.match(/[ML]/g)).toHaveLength(model.lastFull + 1);
      await expect(solid).not.toHaveCSS("stroke", "none");
      await expect(solid).toHaveCSS("opacity", "1");
    });
  }

  test("the chart does nothing: no links or buttons in it, Tab skips it, hovering and clicking change nothing", async ({ page, browserName }) => {
    await openHome(page);
    await pick(page, AI);
    const area = chart(page).locator("xpath=..");
    await expect(area.locator("a, button, [tabindex], [role='button'], [role='link'], title")).toHaveCount(0);
    expect(await area.evaluate((element) => [element, ...element.querySelectorAll("*")].some((node) => (node as HTMLElement).tabIndex >= 0))).toBe(false);
    // Tab：篇數 → 看完整趨勢 → 第三步的第一個連結，中間沒有別的停留點。
    await expect(rows(page).first()).toBeVisible();
    await fromTop(page);
    await tabTo(page, browserName, papers(page).getByRole("link"), "papers link");
    await tabNext(page, browserName, seeAll(page), "see all");
    await tabNext(page, browserName, rows(page).first().getByRole("link").first(), "first paper");
    await fromTop(page);
    // 等淡入跑完，滑過與點每一年的位置，第二步的內容一個字都沒變、網址沒變、焦點沒到圖上。
    await trend(page).evaluate((element) => Promise.all(element.parentElement!.getAnimations({ subtree: true }).map((animation) => animation.finished)));
    const state = () => step(page, 2).evaluate((element) => element.innerHTML);
    const before = await state();
    await chart(page).scrollIntoViewIfNeeded();
    const dots = await chart(page).locator("circle").all();
    expect(dots.length).toBeGreaterThan(5);
    for (const dot of dots) {
      const box = (await dot.boundingBox())!;
      const at = [box.x + box.width / 2, box.y + box.height / 2] as const;
      await page.mouse.move(...at);
      expect(await page.evaluate(([x, y]) => getComputedStyle(document.elementFromPoint(x!, y!)!).cursor, at)).not.toBe("pointer");
      await page.mouse.click(...at);
      expect(await state()).toBe(before);
    }
    expect(page.url()).toBe(`${MEMBER.baseURL}/`);
    expect(await page.evaluate(() => document.activeElement === document.body)).toBe(true);
  });

  test("screen readers get every year's share and counts in a table that is not on the screen (Story 9.6)", async ({ page, apiMock }) => {
    // 2019 年拿掉：那一年沒有論文。
    apiMock.cubeBody = cubeAt(TREND_CUBE_FIXTURE.snapshot!.as_of, 2019);
    await openHome(page);
    await pick(page, AI);
    // 圖唸出名稱，緊接著就是表格；同樣的名稱不唸第二次。
    const table = trend(page).getByRole("table");
    await expect(table).toHaveCount(1);
    await expect(trend(page).getByRole("img")).toHaveAccessibleName(tr("card.chartShare", { topic: topicName(AI) }));
    await expect(table).toHaveAccessibleName("");
    expect(await chart(page).evaluate((svg) => svg.parentElement!.nextElementSibling!.querySelector("table") !== null)).toBe(true);
    const cells = await table.locator("tr").evaluateAll((lines) => lines.map((line) => [...line.children].map((cell) => cell.textContent)));
    const model = expectedModel(apiMock.cubeBody);
    expect(cells).toEqual([
      ["year", "share", "papers", "allPapers"].map((key) => tr(`detail.${key}`)),
      ...topicOf(model, AI).pooled.points.map((point, at) => [
        at === model.current ? tr("readout.partialYear", { year: point.year, date: model.partial }) : String(point.year),
        ...(point.share === null ? [tr("readout.emptyYear")] : [share1(point.share), count(point.count), count(point.total)]),
      ]),
    ]);
    expect(cells.filter((line) => line[1] === tr("readout.emptyYear"))).toHaveLength(1);
    const box = (await table.locator("xpath=..").boundingBox())!;
    expect([box.width, box.height]).toEqual([1, 1]);
  });

  test("a last full year without any papers shows a dash and no papers line", async ({ page, apiMock }) => {
    apiMock.cubeBody = cubeAt(TREND_CUBE_FIXTURE.snapshot!.as_of, 2025);
    await openHome(page);
    await pick(page, AI);
    await expect(reading(page).locator("> span")).toHaveText([home("trend.share", { year: 2025 }), DASH]);
    await expect(reading(page).getByRole("link")).toHaveCount(0);
  });
});

test.describe("home step 2: states", () => {
  test("loading: step 2 is a skeleton only after picking a topic; step 3 lists its papers; then both appear with one read of the counts", async ({ page, apiMock }) => {
    apiMock.cubeBody = TREND_CUBE_FIXTURE;
    const [cubeGate, release] = gate();
    apiMock.cubeGate = cubeGate;
    try {
      await openHome(page);
      await expect(skeleton(dataBlock(page))).toBeVisible();
      await expect(skeleton(step(page, 2))).toHaveCount(0);
      await chip(page, AI).click();
      await expect(skeleton(step(page, 2))).toBeVisible();
      await expect(trend(page)).toHaveCount(0);
      await expect(rows(page)).toHaveCount(paperRows(apiMock, AI));
      await expect(skeleton(step(page, 3))).toHaveCount(0);
    } finally {
      release();
    }
    await expect(chart(page)).toHaveCount(1);
    await expect(skeleton(step(page, 2))).toHaveCount(0);
    await expect(dataBlock(page).locator("[data-reading]").first()).toBeVisible();
    expect(cubeReads(apiMock)).toBe(1);
  });

  for (const [failure, from] of [
    ["the read fails", "step 2"],
    ["there is no snapshot", "step 2"],
    ["the read fails", "the data block"],
    ["there is no snapshot", "the data block"],
  ] as const) {
    test(`error: ${failure}; step 2 and the data block each show the bar and recover together from the button in ${from}, which only reads the counts`, async ({ page, apiMock }) => {
      if (failure === "the read fails") apiMock.cube = "failed";
      else apiMock.cubeBody = { ...TREND_CUBE_FIXTURE, snapshot: null };
      await openHome(page);
      await expect(errorBar(dataBlock(page))).toBeVisible();
      // 還沒選領域：第二步只有標題，沒有訊息條。
      await expect(errorBar(step(page, 2))).toHaveCount(0);
      await chip(page, AI).click();
      await expect(errorBar(step(page, 2))).toBeVisible();
      await expect(errorBar(page.locator("main"))).toHaveCount(2);
      await expect(trend(page)).toHaveCount(0);
      await expect(rows(page)).toHaveCount(paperRows(apiMock, AI));
      await expect(errorBar(step(page, 3))).toHaveCount(0);
      await expect(library(page).locator("[data-library-row]").first()).toBeVisible();
      apiMock.cube = "ok";
      apiMock.cubeBody = TREND_CUBE_FIXTURE;
      const before = apiMock.requests.length;
      const button = reload(from === "step 2" ? step(page, 2) : dataBlock(page));
      const [cubeGate, release] = gate();
      apiMock.cubeGate = cubeGate;
      try {
        await button.click();
        // 沒有快照時讀取本身是成功的，重讀期間按鈕還在：連按也只送一個請求。讀取失敗時按下去就變骨架。
        if (failure === "there is no snapshot") for (let press = 0; press < 2; press += 1) await button.click();
        else await expect(skeleton(step(page, 2))).toBeVisible();
      } finally {
        release();
      }
      await expect(chart(page)).toHaveCount(1);
      await expect(dataBlock(page).locator("[data-reading]").first()).toBeVisible();
      await expect(errorBar(page.locator("main"))).toHaveCount(0);
      expect(pathsSince(apiMock, before)).toEqual(["/api/v1/cube"]);
    });
  }

  test("error: counts that do not add up are an error in step 2 as on the trend page, not a share above 100%", async ({ page, apiMock }) => {
    const bad = TREND_CUBE_FIXTURE.rows.find((row) => row.dim === "topic" && row.key_a === AI)!;
    apiMock.cubeBody = { ...TREND_CUBE_FIXTURE, rows: TREND_CUBE_FIXTURE.rows.map((row) => (row === bad ? { ...row, n: 999_999 } : row)) };
    await openHome(page);
    await chip(page, AI).click();
    // 只有主題的篇數對不上：「資料現況」的總篇數沒問題，照常顯示。
    await expect(errorBar(page.locator("main"))).toHaveCount(1);
    await expect(errorBar(step(page, 2))).toBeVisible();
    await expect(dataBlock(page).locator("[data-reading]").first()).toBeVisible();
    await expect(rows(page)).toHaveCount(paperRows(apiMock, AI));
    apiMock.cubeBody = TREND_CUBE_FIXTURE;
    const before = apiMock.requests.length;
    await reload(step(page, 2)).click();
    await expect(chart(page)).toHaveCount(1);
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/cube"]);
  });

  test("a snapshot without any papers on the topic is 0 papers, drawn as a line on 0, not an error (the default counts)", async ({ page, apiMock }) => {
    expect(apiMock.cubeBody).toBe(CUBE_FIXTURE);
    expect(CUBE_FIXTURE.rows.filter((row) => row.dim === "topic")).toEqual([]);
    await openHome(page);
    await pick(page, "erp");
    const model = expectedModel(CUBE_FIXTURE);
    const point = topicOf(model, "erp").pooled.points[model.lastFull]!;
    expect([point.share, point.count]).toEqual([0, 0]);
    await expect(reading(page).locator("> span")).toHaveText([
      home("trend.share", { year: point.year }),
      "0.0%",
      home("trend.papers", { count: "0", total: count(point.total) }),
    ]);
    await expect(reading(page).getByRole("link")).toHaveCount(0);
    await expect(errorBar(page.locator("main"))).toHaveCount(0);
    // 有論文的每一年都在 0 那條格線上。
    const flat = await chart(page).evaluate((svg) => {
      const zero = Number(svg.querySelector("g > line")!.getAttribute("y1"));
      return [...svg.querySelectorAll("circle")].map((dot) => Number(dot.getAttribute("cy")) - zero);
    });
    expect(flat.length).toBeGreaterThan(0);
    expect(flat.every((gap) => gap === 0)).toBe(true);
  });

  test("another person signs in: while the swap is going on step 2 keeps its chart; step 3 and my library are skeletons (ADR-0055)", async ({ page, apiMock: state }) => {
    state.cubeBody = TREND_CUBE_FIXTURE;
    libraryOf(state, MEMBERS[1]!.member_id).items = [];
    await openHome(page);
    await pick(page, AI);
    await expect(rows(page)).toHaveCount(paperRows(state, AI));
    const [meGate, releaseMe] = gate();
    state.meGate = meGate;
    state.member = MEMBERS[1]!;
    try {
      // 換一個領域：第三步的清單用甲的身分讀，被拒絕（409），開始換人。
      await pick(page, "supply_chain");
      await expect(skeleton(step(page, 3))).toBeVisible();
      await expect(skeleton(library(page))).toBeVisible();
      await expect(chart(page)).toHaveCount(1);
      await expect(skeleton(step(page, 2))).toHaveCount(0);
      await expect(reading(page)).toBeVisible();
    } finally {
      state.meGate = null;
      releaseMe();
    }
    await expect(library(page).locator("[data-library-empty]")).toBeVisible();
  });
});

interface Frame {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** 第二步看得到的每一段字的框（每一行一個）：比有沒有疊在一起。 */
async function textBoxes(page: Page) {
  return step(page, 2).evaluate((root) => {
    const boxes: { text: string; left: number; right: number; top: number; bottom: number }[] = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
      if ((node.textContent ?? "").trim() === "" || node.parentElement!.closest(".sr-only") !== null) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      for (const rect of range.getClientRects()) boxes.push({ text: node.textContent!, left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom });
    }
    return boxes;
  });
}

test.describe("home step 2: layout", () => {
  test.beforeEach(({ apiMock }) => {
    apiMock.cubeBody = TREND_CUBE_FIXTURE;
  });

  for (const width of [1440, 1280, 1200, 1199, 1000, 900, 899, 500, 390, 320]) {
    test(`${width}: where the reading, the chart, the line and the link are; nothing overlaps or scrolls sideways; tap areas are 44×44`, async ({ page }) => {
      await openHome(page, { width, height: 900 });
      for (const topic of [AI, "information_economics"]) {
        await pick(page, topic);
        // 五個框在同一個瞬間量。
        const [read, svg, line, all, area] = await step(page, 2).evaluate((root) =>
          ["[data-home-trend-reading]", "svg[data-trend-chart]", "[data-home-trend-partial]", "[data-home-trend-all]", null].map((selector) => {
            const { x, y, width, height } = (selector === null ? root : root.querySelector(selector)!).getBoundingClientRect();
            return { x, y, width, height };
          }),
        ) as [Frame, Frame, Frame, Frame, Frame];
        const phone = width < 900;
        expect(svg.height).toBeCloseTo(phone ? 162 : 168, 0);
        const room = phone ? area.width : area.width - 40;
        expect(svg.width).toBeCloseTo(Math.min(phone ? 350 : 520, room), 0);
        expect(line.y).toBeGreaterThanOrEqual(svg.y + svg.height);
        if (width >= 1200) {
          expect(read.x - (svg.x + svg.width)).toBeCloseTo(56, 0);
          expect(all.x).toBeCloseTo(read.x, 0);
          expect(read.y).toBeCloseTo(svg.y, 0);
          expect(all.y).toBeGreaterThanOrEqual(read.y + read.height);
          expect(all.y + all.height).toBeLessThan(svg.y + svg.height);
        } else {
          // 讀數是一列：三段字在同一行，在圖上面；圖下面依序是當年度那一行與連結。
          const bottoms = await reading(page).locator("> span").evaluateAll((spans) => spans.map((span) => span.getBoundingClientRect().bottom));
          if (width >= 390) expect(Math.max(...bottoms) - Math.min(...bottoms)).toBeLessThan(12);
          expect(read.y + read.height).toBeLessThanOrEqual(svg.y);
          expect(read.x).toBeCloseTo(svg.x, 0);
          expect(all.y + 6).toBeGreaterThanOrEqual(line.y + line.height);
        }
        expect(await noSideScroll(page)).toBe(true);
        const texts = await textBoxes(page);
        for (const [at, a] of texts.entries()) {
          for (const b of texts.slice(at + 1)) {
            const across = Math.min(a.right, b.right) - Math.max(a.left, b.left);
            const down = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
            expect(across > 0.5 && down > 0.5, `${a.text} / ${b.text}`).toBe(false);
          }
        }
        const taps = await page.locator("[data-step] a[href], [data-step] button").evaluateAll((links) =>
          links.map((link) => {
            const { left, right, top, bottom } = link.getBoundingClientRect();
            return { left, right, top, bottom, mine: link.closest("[data-step='2']") !== null };
          }),
        );
        const mine = taps.filter((tap) => tap.mine);
        expect(mine).toHaveLength(2);
        for (const tap of mine) {
          // 焦點外框往外 5px（ADR-0037：外擴 4px、線寬 1px），左右都要在畫面裡。
          expect(tap.left).toBeGreaterThanOrEqual(5);
          expect(tap.right).toBeLessThanOrEqual(width - 5);
          expect(tap.right - tap.left).toBeGreaterThanOrEqual(44);
          expect(tap.bottom - tap.top).toBeGreaterThanOrEqual(44);
          for (const other of taps) {
            if (other === tap) continue;
            const overlap = Math.min(tap.right, other.right) - Math.max(tap.left, other.left) > 0.5 && Math.min(tap.bottom, other.bottom) - Math.max(tap.top, other.top) > 0.5;
            expect(overlap).toBe(false);
          }
        }
      }
    });
  }

  for (const size of [DESKTOP, PHONE]) {
    test(`${size.width}: no axe violations with a topic picked`, async ({ page }) => {
      await openHome(page, size);
      await pick(page, AI);
      await expect(rows(page).first()).toBeVisible();
      await trend(page).evaluate((element) => Promise.all(element.parentElement!.getAnimations({ subtree: true }).map((animation) => animation.finished)));
      const results = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(AXE_TAGS).analyze();
      expect(results.violations.map((violation) => `${violation.id}: ${violation.help}`)).toEqual([]);
    });
  }

  for (const shot of ["ai", "loading", "error"] as const) {
    test(`home trend ${shot}: screenshots at 1440, 1000 and 500`, async ({ page, apiMock, browserName }) => {
      const [cubeGate, release] = gate();
      if (shot === "loading") apiMock.cubeGate = cubeGate;
      if (shot === "error") apiMock.cube = "failed";
      try {
        for (const width of [1440, 1000, 500]) {
          await openHome(page, { width, height: 900 });
          await chip(page, AI).click();
          if (shot === "ai") await expect(chart(page)).toHaveCount(1);
          else if (shot === "loading") await expect(skeleton(step(page, 2))).toBeVisible();
          else await expect(errorBar(step(page, 2))).toBeVisible();
          await expect(rows(page)).toHaveCount(paperRows(apiMock, AI));
          await expect(library(page).locator("[data-library-row]").first()).toBeVisible();
          if (shot === "ai") await expect(dataBlock(page).locator("[data-reading]").first()).toBeVisible();
          expect(await noSideScroll(page)).toBe(true);
          if (browserName === "chromium") {
            await page.screenshot({ path: `${SCREENSHOT_DIR}home-trend-${shot}-${width}.png`, fullPage: true, animations: "disabled" });
          }
        }
      } finally {
        release();
      }
    });
  }
});
