// 趨勢頁「主題交集」的兩項修正（epic-9e PR 1；Kevin 2026-12-12 對 epic-9d 決定 8、9 的回覆）：
// - 決定 8 D：桌機「展開各期刊」的年份欄縮窄（108＋10×53＋64＝702），右欄放得下（1278 寬以上、1118～1231）就不滑；
//   放不下時照舊左右滑（「左右滑看其他年份」、捲軸、框可以聚焦），打開捲到最右（看得到當年度）。
// - 決定 9 B：讀者點過的組合（含清單的第一名）寫進網址，換期刊、占比或原始篇數、圖或表格都不拿掉；網址上沒寫時選當下清單的
//   第一名、網址不寫；不認得的組合整理掉。
// 預期的數字一律在測試裡呼叫 web/src/stats/ 的函式對同一份資料（fixtures/trend-cube.json）算，不寫死。
// 可點範圍的兩個量法照 trend-pairs.spec.ts（同一份寫法；e2e 檔之間不互相 import 測試檔）。
// ESLint 不准 e2e 字串裡有中文，所以測試標題寫英文。WebKit 預設 Tab 不走連結，用 Alt+Tab（tabKey）。
import type { Page } from "@playwright/test";

import { pairRanking } from "../src/stats/trend.ts";
import { expect, test } from "./fixtures.ts";
import { ALL_JOURNALS, DESKTOP, FOCUS, MEMBER, TREND_CUBE_FIXTURE, TREND_URL, expectedModel, journalName, searchOf, tabKey, tabNext, tr } from "./trend-helpers.ts";

type Keys = [string, string];

/** 六個重點主題兩兩一組（15 組）：照設定的順序（測試自己排，不用產品的 focusPairs）。 */
const PAIRS: Keys[] = FOCUS.flatMap((first, at) => FOCUS.slice(at + 1).map((second): Keys => [first, second]));
const pairKey = (keys: readonly string[]) => keys.join(",");

/** 選這幾本期刊時清單的順序（pairRanking）。 */
function ranking(journals: readonly string[]): Keys[] {
  return pairRanking(TREND_CUBE_FIXTURE.rows, TREND_CUBE_FIXTURE.params, journals, TREND_CUBE_FIXTURE.snapshot!.as_of, PAIRS).entries.map((entry) => entry.keys as Keys);
}

const ALL = ranking(ALL_JOURNALS);
/** 拿掉一本期刊之後，全部期刊的第二名變成第一名（換期刊的情境；資料換了找不到時測試直接失敗）。 */
const DROP = ALL_JOURNALS.find((key) => pairKey(ranking(ALL_JOURNALS.filter((other) => other !== key))[0]!) === pairKey(ALL[1]!))!;
const AFTER_DROP = ranking(ALL_JOURNALS.filter((key) => key !== DROP));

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
  expect(DROP, "a journal whose removal makes the second pair the first one").toBeDefined();
  await openPairs(page);
  await rowOf(page, ALL[1]!).locator("button").click();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[1]!));
  await toggleJournal(page, DROP);
  await expect.poll(() => searchOf(page).get("journal")).toBe(ALL_JOURNALS.filter((key) => key !== DROP).join(","));
  // 這一份的第一名就是它：清單第一列是它、選中的是它、網址照樣寫著。
  await expect(page.locator("[data-trend-pair-rows] [data-pair]").first()).toHaveAttribute("data-pair", pairKey(ALL[1]!));
  await expect(shown(page, ALL[1]!)).toBeVisible();
  expect(searchOf(page).get("pair")).toBe(pairKey(ALL[1]!));
  await allJournals(page);
  await expect(shown(page, ALL[1]!)).toBeVisible();
  await expect(rowOf(page, ALL[1]!).locator("button")).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => Object.fromEntries(searchOf(page))).toEqual({ tab: "pair", pair: pairKey(ALL[1]!) });
});

test("decision 9 B: the first pair, clicked, is written and stays through a journal filter whose first one is another pair; share, table and by journal keep it too", async ({ page }) => {
  await openPairs(page);
  await rowOf(page, ALL[0]!).locator("button").click();
  await expect.poll(() => searchOf(page).get("pair")).toBe(pairKey(ALL[0]!));
  await toggleJournal(page, DROP);
  expect(pairKey(AFTER_DROP[0]!)).not.toBe(pairKey(ALL[0]!));
  await expect(shown(page, ALL[0]!)).toBeVisible();
  await expect(rowOf(page, ALL[0]!).locator("button")).toHaveAttribute("aria-pressed", "true");
  expect(searchOf(page).get("pair")).toBe(pairKey(ALL[0]!));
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

for (const [name, query] of [
  ["raw counts", "by_journal=true"],
  ["share", "mode=share&by_journal=true"],
] as const) {
  for (const width of [1280, 1440]) {
    test(`decision 8 D: at ${width}px the pair tab's by-journal table fits (${name}) — no swipe hint, no scrollbar, the box takes no focus, all 11 year columns inside, the current year whole; 44×44, no overlap`, async ({ page }) => {
      await openPairs(page, query, { width, height: 900 });
      const found = await layout(page);
      expect(found).toMatchObject({ overflow: false, scrollLeft: 0, tabindex: null, role: null, currentWhole: true });
      expect(found.years).toBe(expectedModel(TREND_CUBE_FIXTURE).years.years.length);
      expect(found.yearsInside).toBe(found.years);
      await expect(hint(page)).toHaveCount(0);
      expect(await smallTargets(page)).toEqual([]);
      expect(await overlappingTargets(page)).toEqual([]);
    });
  }
  // 放不下：1232（右欄最窄 656）、1277（放不下的最寬，右欄 701）、1000（900～1117 之間）。
  for (const width of [1232, 1277, 1000]) {
    test(`decision 8 D: at ${width}px the pair tab's by-journal table swipes (${name}) — the hint, a focusable box opened at the right end with the current year whole; covered cells cannot be clicked and Tab brings them out from under the journal column; the keyboard scrolls; 44×44, no overlap`, async ({ page, browserName }) => {
      // 這個組合在 trend-cube.json 有一列的連結在第一年（同 trend-pairs.spec.ts 的 Q4）：打開捲到最右時有連結在期刊欄下面。
      await openPairs(page, `${query}&pair=supply_chain,information_economics`, { width, height: 900 });
      const found = await layout(page);
      expect(found).toMatchObject({ overflow: true, tabindex: "0", role: "region", currentWhole: true });
      expect(found.scrollLeft).toBeGreaterThan(0);
      expect(found.rest).toBeLessThanOrEqual(1);
      await expect(hint(page)).toBeVisible();
      expect(await smallTargets(page)).toEqual([]);
      expect(await overlappingTargets(page)).toEqual([]);
      // 被固定的期刊欄蓋住（左緣在期刊欄右緣左邊）的篇數連結：被蓋住的那一段裡的一點，點到的是期刊欄、不是連結（點不到）。
      // 先把那一列捲到視窗中間（elementFromPoint 只看得到視窗裡的；只捲頁面，不動左右滑的框）。
      const links = page.locator("[data-trend-table='journals'] a");
      const covered = await links.evaluateAll((all) =>
        all.flatMap((link, index) => {
          const header = link.closest("[role=row]")!.querySelector("[role=rowheader]")!;
          const first = link.getBoundingClientRect();
          if (first.left >= header.getBoundingClientRect().right - 0.5) return [];
          window.scrollBy(0, first.top + first.height / 2 - window.innerHeight / 2);
          const rect = link.getBoundingClientRect();
          const stuck = header.getBoundingClientRect();
          const x = Math.min(Math.max(rect.left + rect.width / 2, stuck.left + 1), stuck.right - 1);
          const hit = document.elementFromPoint(x, rect.top + rect.height / 2);
          return [{ index, hit: hit === null ? "nothing" : link.contains(hit) ? "link" : header.contains(hit) ? "journal column" : hit.tagName }];
        }),
      );
      // 1277 只多 1px（捲 1px，沒有連結被蓋住）；其他兩個寬度一定有。
      if (width !== 1277) expect(covered.length, "some count links start under the sticky journal column").toBeGreaterThan(0);
      expect(covered.filter((entry) => entry.hit !== "journal column")).toEqual([]);
      if (covered.length > 0) {
        // 焦點從前一個連結（不捲動）用 Tab 走到第一個被蓋住的：捲到期刊欄右邊。
        const at = covered[0]!.index;
        if (at > 0) await links.nth(at - 1).evaluate((link: HTMLElement) => link.focus({ preventScroll: true }));
        else await page.locator("[data-trend-scroll]").evaluate((box: HTMLElement) => box.focus({ preventScroll: true }));
        await page.keyboard.press(tabKey(browserName));
        await expect(links.nth(at)).toBeFocused();
        const link = (await links.nth(at).boundingBox())!;
        const sticky = (await links.nth(at).locator("xpath=ancestor::*[@role='row'][1]").locator("[role=rowheader]").boundingBox())!;
        expect(link.x, `link ${link.x} vs journal column right ${sticky.x + sticky.width}`).toBeGreaterThanOrEqual(sticky.x + sticky.width - 0.5);
      }
      // 鍵盤：「展開各期刊」之後 Tab 停在框上，左鍵往左、End 回到最右。
      const box = page.locator("[data-trend-scroll]");
      await box.evaluate((element) => {
        element.scrollLeft = element.scrollWidth;
      });
      await page.getByRole("button", { name: tr("journals.expand") }).focus();
      await tabNext(page, browserName, box, "scroll box");
      const before = await box.evaluate((element) => element.scrollLeft);
      await page.keyboard.press("ArrowLeft");
      await expect.poll(() => box.evaluate((element) => element.scrollLeft)).toBeLessThan(before);
      await page.keyboard.press("End");
      await expect.poll(() => box.evaluate((element) => element.scrollWidth - element.clientWidth - element.scrollLeft)).toBeLessThanOrEqual(1);
    });
  }
}
