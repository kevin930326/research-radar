// 趨勢頁「主題交集」的兩項修正（epic-9e PR 1；Kevin 2026-12-12 對 epic-9d 決定 8、9 的回覆）：
// - 決定 8 D：桌機「展開各期刊」的年份欄縮窄（108＋10×53＋64＝702），右欄放得下（1278 寬以上、1118～1231）就不滑；
//   放不下時照舊左右滑（「左右滑看其他年份」、捲軸、框可以聚焦），打開捲到最右（看得到當年度）。
// - 決定 9 B：讀者點過的組合（含清單的第一名）寫進網址，換期刊、占比或原始篇數、圖或表格都不拿掉；網址上沒寫時選當下清單的
//   第一名、網址不寫；不認得的組合整理掉。
// 預期的數字一律在測試裡呼叫 web/src/stats/ 的函式對同一份資料（fixtures/trend-cube.json）算，不寫死。
// 可點範圍的兩個量法照 trend-pairs.spec.ts（同一份寫法；e2e 檔之間不互相 import 測試檔）。
// ESLint 不准 e2e 字串裡有中文，所以測試標題寫英文。WebKit 預設 Tab 不走連結，用 Alt+Tab（tabKey）。
import type { Locator, Page } from "@playwright/test";

import { pairRanking } from "../src/stats/trend.ts";
import { expect, test } from "./fixtures.ts";
import { ALL_JOURNALS, DESKTOP, FOCUS, MEMBER, PHONE, TREND_CUBE_FIXTURE, TREND_URL, expectedModel, journalName, openTrend, searchOf, tabKey, tabNext, topicName, tr } from "./trend-helpers.ts";

type Keys = [string, string];

/** 六個重點主題兩兩一組（15 組）：照設定的順序（測試自己排，不用產品的 focusPairs）。 */
const PAIRS: Keys[] = FOCUS.flatMap((first, at) => FOCUS.slice(at + 1).map((second): Keys => [first, second]));
const pairKey = (keys: readonly string[]) => keys.join(",");

/** 選這幾本期刊時清單的順序（pairRanking）。 */
function ranking(journals: readonly string[]): Keys[] {
  return pairRanking(TREND_CUBE_FIXTURE.rows, TREND_CUBE_FIXTURE.params, journals, TREND_CUBE_FIXTURE.snapshot!.as_of, PAIRS).entries.map((entry) => entry.keys as Keys);
}

const ALL = ranking(ALL_JOURNALS);
/** 拿掉一本期刊之後，全部期刊的第二名變成第一名（換期刊的情境）。 */
const FOUND_DROP = ALL_JOURNALS.find((key) => pairKey(ranking(ALL_JOURNALS.filter((other) => other !== key))[0]!) === pairKey(ALL[1]!));
const DROP = FOUND_DROP ?? "";
const AFTER_DROP = ranking(ALL_JOURNALS.filter((key) => key !== DROP));
/** 每一條用到 DROP 的測試先確認資料裡找得到（資料換了找不到時，訊息寫明原因；審查 T14）。 */
function dropFound(): void {
  expect(FOUND_DROP, "a journal whose removal makes the second pair the first one (trend-cube.json)").toBeDefined();
}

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

const rowOf = (page: Page, keys: readonly string[]) => page.locator(`[data-trend-pair-rows] [data-pair='${pairKey(keys)}']`);
/** 右邊放大的是哪一個組合。 */
const shown = (page: Page, keys: readonly string[]) => page.locator(`[data-trend-pair='${pairKey(keys)}']`);

/** 篩選列的期刊選單：勾掉（或勾回）一本期刊，再關上選單。 */
async function toggleJournal(page: Page, key: string): Promise<void> {
  await page.locator("[data-filter-chip]").click();
  // 點選項看得到的全名（勾選框本身被選項的字蓋住，Playwright 點不到；點字和讀者一樣）。
  const option = page.getByRole("dialog").getByRole("checkbox", { name: new RegExp(journalName(key)) });
  const checked = await option.isChecked();
  await page.getByRole("dialog").getByText(journalName(key), { exact: true }).click();
  await expect(option).toBeChecked({ checked: !checked });
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
}

/** 篩選列的期刊選單：快選「全部 N 本」。 */
async function allJournals(page: Page): Promise<void> {
  await page.locator("[data-filter-chip]").click();
  await page.getByRole("dialog").getByRole("button", { name: tr("journal.quickAll", { count: ALL_JOURNALS.length }) }).click();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator("[data-filter-chip]")).toHaveText(tr("journal.all", { count: ALL_JOURNALS.length }));
}

// ── 決定 9 B：讀者點過的組合留在網址 ─────────────────────────────

test("decision 9 B: the second pair, picked, stays picked through a journal filter where it is the first one, and back on all journals", async ({ page }) => {
  dropFound();
  await openPairs(page);
  await rowOf(page, ALL[1]!).locator("button").click();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[1]!));
  await toggleJournal(page, DROP);
  await expect.poll(() => searchOf(page).get("journal")).toBe(ALL_JOURNALS.filter((key) => key !== DROP).join(","));
  // 這一份的第一名就是它：清單第一列是它、選中的是它、網址照樣寫著。
  await expect(page.locator("[data-trend-pair-rows] [data-pair]").first()).toHaveAttribute("data-pair", pairKey(ALL[1]!));
  await expect(shown(page, ALL[1]!)).toBeVisible();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[1]!));
  await allJournals(page);
  await expect(shown(page, ALL[1]!)).toBeVisible();
  await expect(rowOf(page, ALL[1]!).locator("button")).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", pair: pairKey(ALL[1]!) });
});

test("decision 9 B: the first pair, clicked, is written and stays through a journal filter whose first one is another pair; share, table and by journal keep it too", async ({ page }) => {
  dropFound();
  await openPairs(page);
  await rowOf(page, ALL[0]!).locator("button").click();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[0]!));
  await toggleJournal(page, DROP);
  expect(pairKey(AFTER_DROP[0]!)).not.toBe(pairKey(ALL[0]!));
  // 網址整理（canonicalTrendParams）在換期刊之後才跑：等期刊寫進網址、再看組合還在（審查 T12）。
  await expect.poll(() => searchOf(page).get("journal")).toBe(ALL_JOURNALS.filter((key) => key !== DROP).join(","));
  await expect(shown(page, ALL[0]!)).toBeVisible();
  await expect(rowOf(page, ALL[0]!).locator("button")).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[0]!));
  await page.getByRole("button", { name: tr("mode.share"), exact: true }).click();
  await page.getByRole("button", { name: tr("view.table"), exact: true }).click();
  await page.getByRole("button", { name: tr("journals.expand") }).click();
  await expect(page.locator("[data-trend-table='journals']")).toBeVisible();
  await expect(shown(page, ALL[0]!)).toBeVisible();
  await expect
    .poll(() => Object.fromEntries(searchOf(page)))
    .toEqual({ tab: "pair", journal: ALL_JOURNALS.filter((key) => key !== DROP).join(","), pair: pairKey(ALL[0]!), mode: "share", view: "table", by_journal: "true" });
});

test("decision 9 B: no pair in the url picks the list's first one and writes nothing, on all journals and after a journal filter (never clicked)", async ({ page }) => {
  dropFound();
  await openPairs(page);
  await expect(shown(page, ALL[0]!)).toBeVisible();
  await expect(rowOf(page, ALL[0]!).locator("button")).toHaveAttribute("aria-pressed", "true");
  expect(Object.fromEntries(searchOf(page))).toEqual({ tab: "pair" });
  await toggleJournal(page, DROP);
  await expect(shown(page, AFTER_DROP[0]!)).toBeVisible();
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal: ALL_JOURNALS.filter((key) => key !== DROP).join(",") });
});

test("decision 9 B: a pair the page does not know is cleaned away, the first one is shown, the other parameters stay and the page does not break", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  for (const pair of ["erp,erp", "erp,nope", "platforms,erp", "erp", "erp,supply_chain,e_commerce", "%3Cscript%3E", ""]) {
    await openPairs(page, `pair=${pair}&mode=share&view=table`);
    await expect(shown(page, ALL[0]!), pair).toBeVisible();
    await expect(rowOf(page, ALL[0]!).locator("button"), pair).toHaveAttribute("aria-pressed", "true");
    await expect.poll(() => Object.fromEntries(searchOf(page)), pair).toEqual({ tab: "pair", mode: "share", view: "table" });
  }
  // 寫反了照現在的解析規則認得、照設定的順序寫回去（不是整理掉）。
  await openPairs(page, `pair=${ALL[1]![1]},${ALL[1]![0]}`);
  await expect(shown(page, ALL[1]!)).toBeVisible();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[1]!));
  expect(errors).toEqual([]);
});

test("decision 9 B: after picking the first pair and filtering journals, a reload and a count link then the browser's back show the same view and url", async ({ page }) => {
  dropFound();
  await openPairs(page);
  await rowOf(page, ALL[0]!).locator("button").click();
  await toggleJournal(page, DROP);
  await page.getByRole("button", { name: tr("mode.share"), exact: true }).click();
  const wanted = { tab: "pair", journal: ALL_JOURNALS.filter((key) => key !== DROP).join(","), pair: pairKey(ALL[0]!), mode: "share" };
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual(wanted);
  await page.reload();
  await pairReady(page);
  await expect(shown(page, ALL[0]!)).toBeVisible();
  expect(Object.fromEntries(searchOf(page))).toEqual(wanted);
  await page.locator("[data-trend-readout] a").first().click();
  await expect(page).toHaveURL(new RegExp(`^${MEMBER.baseURL}/search`));
  await page.goBack();
  await pairReady(page);
  await expect(shown(page, ALL[0]!)).toBeVisible();
  await expect(rowOf(page, ALL[0]!).locator("button")).toHaveAttribute("aria-pressed", "true");
  expect(Object.fromEntries(searchOf(page))).toEqual(wanted);
});

test("decision 9 B on the phone: the first pair picked from the full-width list button is written, and stays through a journal filter whose first one is another pair", async ({ page }) => {
  dropFound();
  await openPairs(page, "", PHONE);
  const toggle = page.locator("[data-trend-pair-toggle]");
  await toggle.click();
  const list = page.locator(`[id='${await toggle.getAttribute("aria-controls")}']`);
  await expect(list.locator("[data-pair]")).toHaveCount(15);
  await list.locator(`[data-pair='${pairKey(ALL[0]!)}'] button`).click();
  await expect(list).toHaveCount(0);
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[0]!));
  await toggleJournal(page, DROP);
  expect(pairKey(AFTER_DROP[0]!)).not.toBe(pairKey(ALL[0]!));
  await expect.poll(() => searchOf(page).get("journal")).toBe(ALL_JOURNALS.filter((key) => key !== DROP).join(","));
  await expect(shown(page, ALL[0]!)).toBeVisible();
  await expect(toggle).toHaveText(tr("pairs.plain", { a: topicName(ALL[0]![0]), b: topicName(ALL[0]![1]) }));
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", journal: ALL_JOURNALS.filter((key) => key !== DROP).join(","), pair: pairKey(ALL[0]!) });
});

// ── 決定 8 D：展開各期刊的年份欄縮窄、放不下時打開捲到最右 ──────────────────

const INTERACTIVE = "a[href], button, [role=button], [role=tab], summary, input, select, textarea";

/** 看得到的可點元素，可點範圍（連結加上看不見的 ::after）小於 44×44 的（同 trend-pairs.spec.ts）。 */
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

/** 兩個可點範圍互相蓋住的（同 trend-pairs.spec.ts；放大表格上下兩列容許 2px，epic-9d 決定 2）。 */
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

interface Layout {
  overflow: boolean;
  scrollLeft: number;
  rest: number;
  tabindex: string | null;
  role: string | null;
  /** 年份欄的表頭（11 個）在框裡、沒被固定的期刊欄蓋住的有幾個。 */
  yearsInside: number;
  years: number;
  /** 當年度那一欄（表頭與每一列最後一格）整格在框裡、在固定的期刊欄右邊。 */
  currentWhole: boolean;
}

/** 展開各期刊左右滑的框現在的樣子。 */
async function layout(page: Page): Promise<Layout> {
  return page.locator("[data-trend-scroll]").evaluate((box) => {
    const frame = box.getBoundingClientRect();
    const rows = [...box.querySelectorAll("[role=row]")];
    const inside = (cell: Element, row: Element) => {
      const rect = cell.getBoundingClientRect();
      const stuck = row.firstElementChild!.getBoundingClientRect().right;
      return rect.left >= stuck - 0.5 && rect.left >= frame.left - 0.5 && rect.right <= frame.right + 0.5;
    };
    const head = rows[0]!;
    const heads = [...head.querySelectorAll("[role=columnheader]")].slice(1);
    return {
      overflow: box.scrollWidth > box.clientWidth,
      scrollLeft: box.scrollLeft,
      rest: box.scrollWidth - box.clientWidth - box.scrollLeft,
      tabindex: box.getAttribute("tabindex"),
      role: box.getAttribute("role"),
      yearsInside: heads.filter((cell) => inside(cell, head)).length,
      years: heads.length,
      currentWhole: rows.every((row) => inside(row.lastElementChild!, row)),
    };
  });
}

const hint = (page: Page) => page.locator("[data-trend-journals]").getByText(tr("table.swipe"), { exact: true });

/** 按「展開各期刊」打開（讀者的做法；網址直開見 trend-pairs.spec.ts 的 Q3、Q4。審查 T10）。 */
async function expandJournals(page: Page): Promise<void> {
  const button = page.getByRole("button", { name: tr("journals.expand") });
  await expect(button).toHaveAttribute("aria-expanded", "false");
  await button.click();
  await expect(button).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator("[data-trend-table='journals']")).toBeVisible();
  await expect.poll(() => searchOf(page).get("by_journal")).toBe("true");
}

interface Ring {
  /** 焦點框外框（連結的盒子往外 outline-width＋outline-offset）的左右緣。 */
  left: number;
  right: number;
  /** 那一列的期刊欄右緣；期刊欄是固定的（sticky，畫在格子上面）時才會蓋住焦點框。 */
  stuck: number;
  covering: boolean;
  frameLeft: number;
  frameRight: number;
  focused: boolean;
  visible: boolean;
}

/** 篇數連結的焦點框外框，和會蓋住它、切掉它的東西（固定的期刊欄、框的左右緣）。 */
async function ringOf(link: Locator): Promise<Ring> {
  return link.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    const out = parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset);
    const header = element.closest("[role=row]")!.querySelector("[role=rowheader]")!;
    const frame = element.closest("[data-trend-scroll]")!.getBoundingClientRect();
    return {
      left: rect.left - out,
      right: rect.right + out,
      stuck: header.getBoundingClientRect().right,
      covering: getComputedStyle(header).position === "sticky",
      frameLeft: frame.left,
      frameRight: frame.right,
      focused: element === document.activeElement,
      visible: element.matches(":focus-visible"),
    };
  });
}

/** 焦點框整個看得到：沒被固定的期刊欄蓋住、沒被框的左右緣切掉（ADR-0037；審查 T1）。 */
function expectWholeRing(ring: Ring, what: string): void {
  expect(ring.focused && ring.visible, `${what}: focused with the keyboard`).toBe(true);
  const detail = `${what}: ring ${ring.left.toFixed(1)}–${ring.right.toFixed(1)}, journal column right ${ring.stuck.toFixed(1)} (${ring.covering ? "sticky" : "not sticky"}), box ${ring.frameLeft.toFixed(1)}–${ring.frameRight.toFixed(1)}`;
  if (ring.covering) expect(ring.left, detail).toBeGreaterThanOrEqual(ring.stuck - 0.5);
  expect(ring.left, detail).toBeGreaterThanOrEqual(ring.frameLeft - 0.5);
  expect(ring.right, detail).toBeLessThanOrEqual(ring.frameRight + 0.5);
}

/** 焦點先放在前一個連結（第一個連結時是框本身；不捲動），再按一次 Tab 走到第 `at` 個連結。 */
async function tabInto(page: Page, browserName: string, links: Locator, at: number): Promise<void> {
  const before = at > 0 ? links.nth(at - 1) : page.locator("[data-trend-scroll]");
  await before.evaluate((element: HTMLElement) => element.focus({ preventScroll: true }));
  await page.keyboard.press(tabKey(browserName));
  await expect(links.nth(at)).toBeFocused();
}

/** 每個篇數連結的位置（框的捲動位置不動）：被固定的期刊欄蓋住多少、在不在框的右緣外面、在第幾年那一欄。 */
async function linkSpots(links: Locator): Promise<{ index: number; column: number; under: "whole" | "half" | null; pastRight: boolean }[]> {
  return links.evaluateAll((all) =>
    all.map((link, index) => {
      const row = link.closest("[role=row]")!;
      const rect = link.getBoundingClientRect();
      const stuck = row.querySelector("[role=rowheader]")!.getBoundingClientRect();
      const frame = link.closest("[data-trend-scroll]")!.getBoundingClientRect();
      const under = rect.right <= stuck.right + 0.5 ? "whole" : rect.left < stuck.right - 0.5 ? "half" : null;
      return { index, column: [...row.querySelectorAll("[role=cell]")].indexOf(link.closest("[role=cell]")!), under, pastRight: rect.right > frame.right + 0.5 };
    }),
  );
}

for (const [name, query] of [
  ["raw counts", ""],
  ["share", "mode=share"],
] as const) {
  // 放得下：1118（右欄 702，放得下的最窄一段的起點）、1278（1232 以上放得下的最窄）、1280、1440（審查 T14）。
  for (const width of [1118, 1278, 1280, 1440]) {
    test(`decision 8 D: at ${width}px the pair tab's by-journal table fits (${name}) — no swipe hint, no scrollbar, the box takes no focus, all 11 year columns inside, the current year whole; Tab goes straight to the count links and every focus ring is whole; 44×44, no overlap`, async ({ page, browserName }) => {
      await openPairs(page, `${query}&pair=supply_chain,information_economics`, { width, height: 900 });
      await expandJournals(page);
      const found = await layout(page);
      expect(found).toMatchObject({ overflow: false, scrollLeft: 0, tabindex: null, role: null, currentWhole: true });
      expect(found.years).toBe(expectedModel(TREND_CUBE_FIXTURE).years.years.length);
      expect(found.yearsInside).toBe(found.years);
      // 捲軸只在真的有東西可捲時出現（overflow-x: auto，不是 scroll）。
      expect(await page.locator("[data-trend-scroll]").evaluate((box) => getComputedStyle(box).overflowX)).toBe("auto");
      await expect(hint(page)).toHaveCount(0);
      const links = page.locator("[data-trend-table='journals'] a");
      expect(await links.count(), "count links to measure").toBeGreaterThan(0);
      expect(await smallTargets(page)).toEqual([]);
      expect(await overlappingTargets(page)).toEqual([]);
      // 框不在 Tab 順序裡：「展開各期刊」的下一個就是第一個篇數連結；一路走過每個連結，焦點框都整個看得到
      // （最早那一年的焦點框伸進期刊欄的右內距，期刊欄不固定、不蓋住它；審查 T1）。
      const spots = await linkSpots(links);
      expect(spots.some((spot) => spot.column === 0), "a count link in the first year").toBe(true);
      await page.getByRole("button", { name: tr("journals.expand") }).focus();
      for (let at = 0; at < spots.length; at += 1) {
        await tabNext(page, browserName, links.nth(at), `count link ${at}`);
        expectWholeRing(await ringOf(links.nth(at)), `count link ${at} (year column ${spots[at]!.column})`);
      }
    });
  }
  // 放不下：1000（900～1117 之間、捲得最遠）、1117（放不下的最寬，多 1px）、1232（右欄最窄 656）、1277（放不下的最寬，多 1px）。
  for (const width of [1000, 1117, 1232, 1277]) {
    test(`decision 8 D: at ${width}px the pair tab's by-journal table swipes (${name}) — the hint, a focusable box opened at the right end with the current year whole; covered cells cannot be clicked; Tab brings covered and cut links out with the whole focus ring; the keyboard scrolls; 44×44, no overlap`, async ({ page, browserName }) => {
      // 這個組合在 trend-cube.json 有一列的連結在第一年（同 trend-pairs.spec.ts 的 Q4）：打開捲到最右時有連結在期刊欄下面。
      await openPairs(page, `${query}&pair=supply_chain,information_economics`, { width, height: 900 });
      await expandJournals(page);
      const found = await layout(page);
      expect(found).toMatchObject({ overflow: true, tabindex: "0", role: "region", currentWhole: true });
      expect(found.scrollLeft).toBeGreaterThan(0);
      expect(found.rest).toBeLessThanOrEqual(1);
      await expect(hint(page)).toBeVisible();
      const links = page.locator("[data-trend-table='journals'] a");
      expect(await links.count(), "count links to measure").toBeGreaterThan(0);
      expect(await smallTargets(page)).toEqual([]);
      expect(await overlappingTargets(page)).toEqual([]);
      // 被固定的期刊欄蓋住（左緣在期刊欄右緣左邊）的篇數連結：連結和期刊欄重疊那一段的正中間，點到的是期刊欄、不是連結。
      // 先把那一列捲到視窗中間（elementFromPoint 只看得到視窗裡的；只捲頁面，不動左右滑的框）。
      const covered = await links.evaluateAll((all) =>
        all.flatMap((link, index) => {
          const header = link.closest("[role=row]")!.querySelector("[role=rowheader]")!;
          const first = link.getBoundingClientRect();
          if (first.left >= header.getBoundingClientRect().right - 0.5) return [];
          window.scrollBy(0, first.top + first.height / 2 - window.innerHeight / 2);
          const rect = link.getBoundingClientRect();
          const stuck = header.getBoundingClientRect();
          const from = Math.max(rect.left, stuck.left);
          const to = Math.min(rect.right, stuck.right);
          if (to - from < 1) return [{ index, hit: `no overlap with the journal column (${from.toFixed(1)}–${to.toFixed(1)})` }];
          const hit = document.elementFromPoint((from + to) / 2, rect.top + rect.height / 2);
          return [{ index, hit: hit === null ? "nothing" : link.contains(hit) ? "link" : header.contains(hit) ? "journal column" : hit.tagName }];
        }),
      );
      // 1117、1277 只多 1px（捲幾 px，沒有連結被蓋住）；1000、1232 一定有。
      const deep = width === 1000 || width === 1232;
      if (deep) expect(covered.length, "some count links start under the sticky journal column").toBeGreaterThan(0);
      expect(covered.filter((entry) => entry.hit !== "journal column")).toEqual([]);
      const spots = await linkSpots(links);
      if (deep) {
        // 整個被蓋住、在第一年那一欄的連結：Tab 走到它，捲到最左附近，焦點框整個在期刊欄右邊（第一個年份欄多留的空間）。
        const first = spots.find((spot) => spot.under === "whole" && spot.column === 0);
        expect(first, "a count link in the first year, wholly under the journal column").toBeDefined();
        await tabInto(page, browserName, links, first!.index);
        expectWholeRing(await ringOf(links.nth(first!.index)), "first-year link under the journal column");
      }
      if (width === 1000) {
        // 被蓋一半的連結（瀏覽器自己看會當成「看得到」、不捲）：Tab 走到它，焦點框整個在期刊欄右邊（審查 T1、T8）。
        const box = page.locator("[data-trend-scroll]");
        await box.evaluate((element) => {
          element.scrollLeft = element.scrollWidth;
        });
        const half = (await linkSpots(links)).find((spot) => spot.under === "half");
        expect(half, "a count link half under the journal column").toBeDefined();
        await tabInto(page, browserName, links, half!.index);
        expectWholeRing(await ringOf(links.nth(half!.index)), "link half under the journal column");
        // 右緣：捲到最左，從左往右 Tab 走到第一個在框右緣外面的連結，焦點框整個在框的右緣左邊。
        await box.evaluate((element) => {
          element.scrollLeft = 0;
        });
        const past = (await linkSpots(links)).find((spot) => spot.pastRight);
        expect(past, "a count link past the box's right edge").toBeDefined();
        await tabInto(page, browserName, links, past!.index);
        expectWholeRing(await ringOf(links.nth(past!.index)), "link past the right edge");
      }
      // 鍵盤：「展開各期刊」之後 Tab 停在框上，左鍵往左、End 回到最右（每一步都有實際移動）。
      const box = page.locator("[data-trend-scroll]");
      await box.evaluate((element) => {
        element.scrollLeft = element.scrollWidth;
      });
      await page.getByRole("button", { name: tr("journals.expand") }).focus();
      await tabNext(page, browserName, box, "scroll box");
      const before = await box.evaluate((element) => element.scrollLeft);
      await page.keyboard.press("ArrowLeft");
      await expect.poll(() => box.evaluate((element) => element.scrollLeft)).toBeLessThan(before);
      const moved = await box.evaluate((element) => element.scrollLeft);
      await page.keyboard.press("End");
      await expect.poll(() => box.evaluate((element) => element.scrollLeft)).toBeGreaterThan(moved);
      await expect.poll(() => box.evaluate((element) => element.scrollWidth - element.clientWidth - element.scrollLeft)).toBeLessThanOrEqual(1);
    });
  }
}

test("decision 8 D: opened where the table fits, then the window made narrower so it does not — the box scrolls to the right end once (the current year whole); a later resize after the reader scrolled leaves it where the reader put it", async ({ page }) => {
  await openPairs(page, "pair=supply_chain,information_economics", { width: 1440, height: 900 });
  await expandJournals(page);
  expect(await layout(page)).toMatchObject({ overflow: false, scrollLeft: 0 });
  await page.setViewportSize({ width: 1240, height: 900 });
  await expect.poll(async () => (await layout(page)).overflow).toBe(true);
  await expect.poll(async () => (await layout(page)).rest).toBeLessThanOrEqual(1);
  expect(await layout(page)).toMatchObject({ tabindex: "0", currentWhole: true });
  await expect(hint(page)).toBeVisible();
  // 讀者往左捲到最左，視窗再改：照讀者放的位置，不搶回最右。
  const box = page.locator("[data-trend-scroll]");
  await box.evaluate((element) => {
    element.scrollLeft = 0;
  });
  await page.setViewportSize({ width: 1000, height: 900 });
  await expect.poll(() => box.evaluate((element) => element.clientWidth)).toBeLessThan(664);
  expect(await box.evaluate((element) => element.scrollLeft)).toBe(0);
});

/**
 * 改完視窗大小、等版面穩定（不固定等幾秒）：視窗寬已經是 width，而且框的寬、表格寬、捲動位置隔兩個畫面都沒再變
 * （ResizeObserver、重畫、捲動事件都跑完了）。回傳那時框的樣子。
 */
async function settle(page: Page, width: number): Promise<Layout> {
  const box = page.locator("[data-trend-scroll]");
  await expect
    .poll(() =>
      box.evaluate(async (element, wanted) => {
        const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
        const read = () => [window.innerWidth, element.clientWidth, element.scrollWidth, element.scrollLeft].join(",");
        const before = read();
        await frame();
        await frame();
        return window.innerWidth === wanted && read() === before;
      }, width),
    )
    .toBe(true);
  return layout(page);
}

/** 用拖的改視窗寬：從 from 每次改 step（負的是改窄）到 to，每一步等版面穩定，交給 check 看。 */
async function drag(page: Page, from: number, to: number, step: number, check: (width: number, now: Layout) => void): Promise<void> {
  for (let width = from + step; step < 0 ? width >= to : width <= to; width += step) {
    await page.setViewportSize({ width, height: 900 });
    check(width, await settle(page, width));
  }
}

test("decision 8 D: dragging the window narrower from 1440 to 1000 step by step — at every width the current year stays whole (the box stays at the right end while it swipes)", async ({ page }) => {
  await openPairs(page, "pair=supply_chain,information_economics", { width: 1440, height: 900 });
  await expandJournals(page);
  expect(await settle(page, 1440)).toMatchObject({ overflow: false, currentWhole: true });
  const seen = new Set<boolean>();
  await drag(page, 1440, 1000, -10, (width, now) => {
    seen.add(now.overflow);
    expect(now.currentWhole, `${width}px: the current year whole (scrollLeft ${now.scrollLeft}, rest ${now.rest})`).toBe(true);
    if (now.overflow) expect(now.rest, `${width}px: at the right end`).toBeLessThanOrEqual(1);
  });
  // 拖的路上放得下、放不下兩種都經過（1270、1100 放不下，1280、1220 放得下）。
  expect([...seen].sort()).toEqual([false, true]);
});

test("decision 8 D: where the table swipes, the reader scrolls away from the right end, then drags the window narrower — the box stays where the reader put it", async ({ page }) => {
  await openPairs(page, "pair=supply_chain,information_economics", { width: 1110, height: 900 });
  await expandJournals(page);
  const opened = await settle(page, 1110);
  expect(opened).toMatchObject({ overflow: true, currentWhole: true });
  expect(opened.rest).toBeLessThanOrEqual(1);
  const box = page.locator("[data-trend-scroll]");
  const put = Math.floor(opened.scrollLeft / 2);
  expect(put, "room to scroll away from both ends").toBeGreaterThan(1);
  await box.evaluate((element, left) => {
    element.scrollLeft = left;
  }, put);
  expect((await settle(page, 1110)).scrollLeft).toBe(put);
  await drag(page, 1110, 1000, -10, (width, now) => {
    expect(now.overflow, `${width}px swipes`).toBe(true);
    expect(now.scrollLeft, `${width}px: where the reader put it`).toBe(put);
    expect(now.rest, `${width}px: not pulled back to the right end`).toBeGreaterThan(1);
  });
});

// 真的用滑鼠拖視窗時，每個畫面都是新的寬，不會等版面穩定（確認審查 D1）：程式自己捲到最右之後，捲動事件晚一個畫面才到，
// 那時框已經又變窄，不能被當成讀者捲走。每次改 2～10px、中間不等，最後一次才等穩定。
test("decision 8 D: resizing the window narrower fast, from 1440 to 1000 without waiting between sizes — the box ends at the right end with the current year whole", async ({ page }) => {
  await openPairs(page, "pair=supply_chain,information_economics", { width: 1440, height: 900 });
  await expandJournals(page);
  expect(await settle(page, 1440)).toMatchObject({ overflow: false, currentWhole: true });
  const steps = [2, 5, 10, 3, 7, 4, 9, 6, 8];
  for (let width = 1440, at = 0; width > 1000; at += 1) {
    width = Math.max(1000, width - steps[at % steps.length]!);
    await page.setViewportSize({ width, height: 900 });
  }
  const end = await settle(page, 1000);
  expect(end, `1000px after the fast resize (scrollLeft ${end.scrollLeft}, rest ${end.rest})`).toMatchObject({ overflow: true, currentWhole: true });
  expect(end.rest).toBeLessThanOrEqual(1);
});

// 讀者只捲離最右一點點（2px）再改窄：位置不被搶回（確認審查 D3）。2 是「不在最右」最小的整數距離：停在最右的容許值是 ≤1
// （縮放時 scrollLeft 可能有小數），容許值放寬到 2 以上這條就紅。1000 打開可以捲 123，拖到 900 一路都要滑。
test("decision 8 D: the reader scrolls just 2px away from the right end, then drags the window narrower — the box stays where the reader put it", async ({ page }) => {
  await openPairs(page, "pair=supply_chain,information_economics", { width: 1000, height: 900 });
  await expandJournals(page);
  const opened = await settle(page, 1000);
  expect(opened).toMatchObject({ overflow: true, currentWhole: true });
  expect(opened.rest).toBeLessThanOrEqual(1);
  const box = page.locator("[data-trend-scroll]");
  const put = await box.evaluate((element) => {
    element.scrollLeft = element.scrollWidth - element.clientWidth - 2;
    return element.scrollLeft;
  });
  expect(await settle(page, 1000)).toMatchObject({ scrollLeft: put, rest: 2 });
  await drag(page, 1000, 900, -10, (width, now) => {
    expect(now.overflow, `${width}px swipes`).toBe(true);
    expect(now.scrollLeft, `${width}px: where the reader put it`).toBe(put);
    expect(now.rest, `${width}px: not pulled back to the right end`).toBeGreaterThan(2);
  });
});

// 手機照舊（確認審查 D2）：打開捲到最右（#235），之後改視窗大小不跟著留在最右（只有主題交集桌機跟）。
for (const [name, open] of [
  ["phone pair tab", "pair"],
  ["phone topic trends zoomed", "topic"],
] as const) {
  test(`decision 8 D: on the phone the box opens at the right end and a narrower window leaves it where it was (${name})`, async ({ page }) => {
    if (open === "pair") await openPairs(page, "by_journal=true&pair=supply_chain,information_economics", PHONE);
    else await openTrend(page, "topic=ai_data_analytics&by_journal=true", PHONE);
    const opened = await settle(page, PHONE.width);
    expect(opened.overflow).toBe(true);
    expect(opened.rest).toBeLessThanOrEqual(1);
    await page.setViewportSize({ width: PHONE.width - 30, height: PHONE.height });
    const now = await settle(page, PHONE.width - 30);
    expect(now.scrollLeft, "where it was").toBe(opened.scrollLeft);
    expect(now.rest, "not kept at the right end").toBeGreaterThan(1);
  });
}

// 鍵盤聚焦時把連結捲出來（onCellFocus）只在主題交集桌機要滑的框：手機（主題交集與主題趨勢的展開各期刊）不掛（審查 T7）。
// 量法：讓一個連結被期刊欄蓋一半，焦點用 preventScroll 放上去（瀏覽器自己不捲）、而且是鍵盤焦點（:focus-visible），
// 框有沒有被程式捲動。桌機 1000 是對照組（一定會捲），手機兩種都不能捲。
for (const [name, open, size, moves] of [
  ["desktop pair tab 1000px (control)", "pair", { width: 1000, height: 900 }, true],
  ["phone pair tab", "pair", PHONE, false],
  ["phone topic trends zoomed", "topic", PHONE, false],
] as const) {
  test(`decision 8 D: keyboard focus on a half-covered count link scrolls the box only on the desktop pair tab (${name})`, async ({ page, browserName }) => {
    if (open === "pair") await openPairs(page, "by_journal=true&pair=supply_chain,information_economics", size);
    else await openTrend(page, "topic=ai_data_analytics&by_journal=true", size);
    const links = page.locator("[data-trend-table='journals'] a");
    // 捲得到「左緣在期刊欄右緣左邊 20px」的連結（不是第一個，前面要有一個連結放焦點）。
    const at = await links.evaluateAll((all) =>
      all.findIndex((link, index) => {
        const scroller = link.closest<HTMLElement>("[data-trend-scroll]")!;
        const stuck = link.closest("[role=row]")!.querySelector("[role=rowheader]")!.getBoundingClientRect().right;
        const wanted = scroller.scrollLeft + link.getBoundingClientRect().left - (stuck - 20);
        return index > 0 && wanted >= 1 && wanted <= scroller.scrollWidth - scroller.clientWidth - 1;
      }),
    );
    expect(at, "a count link that can be scrolled half under the journal column").toBeGreaterThan(0);
    // 先用鍵盤（Tab）把焦點放到前一個連結，之後程式移焦點也算鍵盤焦點。
    await links.nth(at).evaluate((link: HTMLElement) => link.focus({ preventScroll: true }));
    await page.keyboard.press(tabKey(browserName, true));
    await expect(links.nth(at - 1)).toBeFocused();
    const target = links.nth(at);
    const before = await target.evaluate((link) => {
      const scroller = link.closest<HTMLElement>("[data-trend-scroll]")!;
      const stuck = link.closest("[role=row]")!.querySelector("[role=rowheader]")!.getBoundingClientRect().right;
      scroller.scrollLeft += link.getBoundingClientRect().left - (stuck - 20);
      const rect = link.getBoundingClientRect();
      return { left: scroller.scrollLeft, half: rect.left < stuck - 0.5 && rect.right > stuck + 0.5 };
    });
    expect(before.half, "the link is half under the journal column").toBe(true);
    await target.evaluate((link: HTMLElement) => link.focus({ preventScroll: true }));
    expect(await target.evaluate((link) => link === document.activeElement && link.matches(":focus-visible")), "keyboard focus on the link").toBe(true);
    const after = await page.locator("[data-trend-scroll]").evaluate((box) => box.scrollLeft);
    if (moves) expect(after).toBeLessThan(before.left);
    else expect(after).toBe(before.left);
  });
}
