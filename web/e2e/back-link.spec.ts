// 「← 返回」（back-link-1210；Kevin 2026-12-10 看過預覽頁定案；設計稿 paper.html、paper-demo.html、coverage.html、
// login-account.html 的「進來的方式：從別頁點進來」；components/BackButton.tsx）。
// 論文頁（成員版、示範站）、資料涵蓋範圍（成員版、示範站）、使用須知的主欄最上面一顆按鈕「返回」，按了等於瀏覽器的上一頁。
// 同一個分頁按一次上一頁確定回到站內另一頁才顯示：直接開網址、新分頁、從站外進來都沒有；點進來之後重新整理、
// 回清單再按下一頁都還在；每一種狀態（正常、載入中、錯誤、找不到）同一條規則。
// 樣子：導覽列的文字（14px、字距 0.04em、第二層文字色）、看得到的高 28；主內容上方留白 64（手機 32）、下面 24；
// 可點範圍至少 44×44、只往上補（不和資料日期、標題、頁首導覽的可點範圍重疊）。
// 既有的測試、截圖、開頁的函式都沒有動；這個檔是另外寫的。
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route } from "@playwright/test";

import { gate, installApiMock, paperId } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES, demoPaperId } from "./pages.ts";

const member = SITES.find((site) => site.name === "member")!;
const demo = SITES.find((site) => site.name === "demo")!;
const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
/** accent-gold（#e3b466）與文字色的計算值。 */
const GOLD = "rgb(227, 180, 102)";
const TEXT_SECONDARY = "rgb(168, 162, 148)";
const TEXT_PRIMARY = "rgb(239, 234, 224)";

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`missing text ${key}`);
  return value;
}

const BACK = text("nav:nav.back.label");
const back = (page: Page) => page.getByRole("button", { name: BACK, exact: true });
const backCount = (page: Page) => page.locator("[data-back]").count();
const searchRows = (page: Page) => page.locator("[data-paper-row]");
const searchBox = (page: Page) => page.getByRole("textbox", { name: text("search:search.box.label") });
const footerLink = (page: Page, key: string) => page.locator("footer[data-site-footer]").getByRole("link", { name: text(key), exact: true });
const NORMAL_PAPER = `/papers/${paperId("normal")}`;
const DEMO_PAPER = `/papers/${demoPaperId(1)}`;

/** 三種頁面（加上示範站的兩種）直接開的網址，與畫好時看得到的東西。 */
const PAGES: { name: string; url: string; ready: (page: Page) => Locator }[] = [
  { name: "member paper", url: `${member.baseURL}${NORMAL_PAPER}`, ready: (page) => page.locator("[data-page='paper']") },
  { name: "member coverage", url: `${member.baseURL}/coverage`, ready: (page) => page.locator("[data-page='coverage'][data-state='ready']") },
  { name: "member notice", url: `${member.baseURL}/notice`, ready: (page) => page.locator("main h1") },
  { name: "demo paper", url: `${demo.baseURL}${DEMO_PAPER}`, ready: (page) => page.locator("[data-page='paper']") },
  { name: "demo coverage", url: `${demo.baseURL}/coverage`, ready: (page) => page.locator("[data-page='coverage'][data-state='ready']") },
];

/** 從找論文點第一篇的標題進論文頁（站內點進來）。回傳離開前的網址與那一篇的 ID。 */
async function intoPaperFromSearch(page: Page, query = ""): Promise<{ from: string; id: string }> {
  await page.goto(`${member.baseURL}/search${query}`);
  const first = searchRows(page).first();
  await expect(first).toBeVisible();
  const id = (await first.getAttribute("data-paper-row"))!;
  const from = page.url();
  await first.locator("h3").getByRole("link").click();
  await expect(page).toHaveURL(`${member.baseURL}/papers/${id}`);
  return { from, id };
}

/** 從找論文的頁尾點進資料涵蓋範圍或使用須知（站內點進來）。 */
async function intoFromFooter(page: Page, key: "common:footer.links.coverage" | "common:footer.links.notice", base = member.baseURL, start = "/search") {
  await page.goto(`${base}${start}`);
  await expect(page.locator("main h1")).toBeVisible();
  await footerLink(page, key).click();
  await expect(page).toHaveURL(`${base}${key === "common:footer.links.coverage" ? "/coverage" : "/notice"}`);
}

/** 版面量測：頁首的底、「返回」（框、看得到的部分）、下一個東西的頂、主內容的左緣。 */
async function backGeometry(page: Page) {
  return page.locator("[data-back]").evaluate((button) => {
    const rect = (element: Element) => {
      const { left, right, top, bottom, width, height } = element.getBoundingClientRect();
      return { left, right, top, bottom, width, height };
    };
    const style = getComputedStyle(button);
    const box = rect(button);
    const visibleTop = box.top + parseFloat(style.paddingTop);
    const row = button.parentElement!;
    let next = row.nextElementSibling;
    while (next !== null && next.getBoundingClientRect().height === 0) next = next.nextElementSibling;
    const header = Array.from(document.querySelectorAll("header")).find((element) => element.getBoundingClientRect().height > 0)!;
    const main = document.querySelector("main")!;
    const mainStyle = getComputedStyle(main);
    // 會擋到的可點範圍：資料日期的連結（往上伸 24）、標題裡的連結、頁首所有的連結與按鈕。資料日期列的「· #N」說明按鈕
    // 2026-12-10 拿掉了（審查 Opus 低 5 當時量的是它）；下一行的 `[data-data-date] button` 留著，日期列再有按鈕時照樣量。
    const others = [
      ...Array.from(document.querySelectorAll("[data-data-date-link], [data-data-date] button, main h1 a")),
      ...Array.from(header.querySelectorAll("a[href], button")),
    ]
      .filter((element) => element.getBoundingClientRect().width > 0)
      .map(rect);
    const aside = Array.from(document.querySelectorAll("main aside")).find((element) => element.getBoundingClientRect().width > 0);
    return {
      box,
      visibleTop,
      visibleBottom: box.bottom - parseFloat(style.paddingBottom),
      paddingBottom: parseFloat(style.paddingBottom),
      headerBottom: rect(header).bottom,
      contentLeft: rect(main).left + parseFloat(mainStyle.paddingLeft),
      next: next === null ? null : rect(next),
      others,
      aside: aside === undefined ? null : rect(aside),
      font: { size: style.fontSize, spacing: style.letterSpacing, color: style.color, decoration: style.textDecorationLine },
    };
  });
}

type Rect = { left: number; right: number; top: number; bottom: number };
const overlaps = (a: Rect, b: Rect) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5;
const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

// --- 1. 直接開：沒有「返回」，上方留白和原本一樣 -------------------------------------------------------------------------

test.describe("back link: opened directly", () => {
  for (const entry of PAGES) {
    for (const viewport of [DESKTOP, PHONE]) {
      test(`${entry.name} at ${viewport.width}: no back button and the top space stays ${viewport.width >= 900 ? 72 : 40}`, async ({ page }) => {
        await page.setViewportSize(viewport);
        await page.goto(entry.url);
        await expect(entry.ready(page)).toBeVisible();
        expect(await backCount(page)).toBe(0);
        const space = await page.locator("main").evaluate((main) => {
          const header = Array.from(document.querySelectorAll("header")).find((element) => element.getBoundingClientRect().height > 0)!;
          const first = Array.from(main.querySelectorAll("*")).find((element) => element.getBoundingClientRect().height > 0)!;
          return { padding: getComputedStyle(main).paddingTop, gap: first.getBoundingClientRect().top - header.getBoundingClientRect().bottom };
        });
        const expected = viewport.width >= 900 ? 72 : 40;
        expect(space.padding).toBe(`${expected}px`);
        expect(Math.abs(space.gap - expected)).toBeLessThanOrEqual(0.5);
      });
    }
  }
});

// --- 2～6. 從站內點進來：有「返回」，按了走瀏覽器的上一頁 ------------------------------------------------------------

test.describe("back link: from another page of the site", () => {
  test("search → paper: a button whose name is exactly the label; it goes back with the words, results and first paper unchanged", async ({ page }) => {
    const { from, id } = await intoPaperFromSearch(page, "?q=trust");
    await expect(back(page)).toBeVisible();
    await expect(back(page)).toHaveAttribute("type", "button");
    await expect(back(page)).toHaveAccessibleName(BACK);
    await expect(back(page)).toHaveText(BACK);
    await expect(back(page).locator("svg")).toHaveAttribute("aria-hidden", "true");
    await back(page).click();
    await expect(page).toHaveURL(from);
    await expect(searchBox(page)).toHaveValue("trust");
    await expect(searchRows(page).first()).toHaveAttribute("data-paper-row", id);
    await expect(page.locator("[data-result-count]")).toBeVisible();
  });

  test("search → paper: the result count and the first rows are the same after going back", async ({ page }) => {
    await page.goto(`${member.baseURL}/search?q=trust`);
    await expect(searchRows(page).first()).toBeVisible();
    const countBefore = await page.locator("[data-result-count]").textContent();
    const idsBefore = await searchRows(page).evaluateAll((items) => items.map((item) => item.getAttribute("data-paper-row")));
    const from = page.url();
    await searchRows(page).first().locator("h3").getByRole("link").click();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(from);
    await expect(page.locator("[data-result-count]")).toHaveText(countBefore!);
    await expect.poll(() => searchRows(page).evaluateAll((items) => items.map((item) => item.getAttribute("data-paper-row")))).toEqual(idsBefore);
  });

  test("search scrolled to the middle → paper → back: the scroll position comes back", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 700 });
    await page.goto(`${member.baseURL}/search?q=paper`);
    await expect(searchRows(page).first()).toBeVisible();
    await expect.poll(() => searchRows(page).count()).toBeGreaterThan(6);
    const total = await searchRows(page).count();
    const middle = searchRows(page).nth(Math.floor(total / 2));
    await middle.scrollIntoViewIfNeeded();
    const before = await page.evaluate(() => window.scrollY);
    expect(before).toBeGreaterThan(300);
    const id = (await middle.getAttribute("data-paper-row"))!;
    await middle.locator("h3").getByRole("link").click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${id}`);
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/search?q=paper`);
    // 各瀏覽器還原捲動可能差 1px 以內的小數（審查 Codex、agy），容許 2px。
    await expect.poll(() => page.evaluate((y) => Math.abs(window.scrollY - y), before)).toBeLessThanOrEqual(2);
  });

  test("library → paper → back: back on my library", async ({ page }) => {
    await page.goto(`${member.baseURL}/library`);
    const first = page.locator("[data-library-rows] > li").first();
    await expect(first).toBeVisible();
    await first.locator("h3").getByRole("link").click();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/library`);
    await expect(page.locator("[data-library-rows] > li").first()).toBeVisible();
  });

  test("home (recently added) → paper → back: back on the home page", async ({ page }) => {
    await page.goto(`${member.baseURL}/`);
    const recent = page.locator("[data-library-recent] [data-library-row]").first();
    await expect(recent).toBeVisible();
    await recent.getByRole("link").first().click();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await expect(page.locator("[data-library-recent]")).toBeVisible();
  });

  test("home (step 2) → paper → back: back on the home page", async ({ page }) => {
    await page.goto(`${member.baseURL}/`);
    await page.locator("button[data-topic='erp']").click();
    const row = page.locator("[data-home-block='start'] [data-paper-row]").first();
    await expect(row).toBeVisible();
    const from = page.url();
    const id = (await row.getAttribute("data-paper-row"))!;
    await row.locator("h3").getByRole("link").click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${id}`);
    await back(page).click();
    await expect(page).toHaveURL(from);
    await expect(page.locator("[data-home-block='start']")).toBeVisible();
  });

  test("footer → coverage and footer → notice: both have the button and go back to search", async ({ page }) => {
    for (const key of ["common:footer.links.coverage", "common:footer.links.notice"] as const) {
      await intoFromFooter(page, key);
      await expect(back(page)).toBeVisible();
      await back(page).click();
      await expect(page).toHaveURL(`${member.baseURL}/search`);
    }
  });

  test("account menu → notice: the button is there and goes back", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/library`);
    await expect(page.locator("main h1")).toBeVisible();
    await page.getByRole("button", { name: text("nav:nav.account.trigger") }).click();
    await page.getByRole("menuitem", { name: text("nav:nav.account.notice") }).click();
    await expect(page).toHaveURL(`${member.baseURL}/notice`);
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/library`);
  });

  test("paper → data date → coverage → back → paper (still has the button) → back → search", async ({ page }) => {
    const { from, id } = await intoPaperFromSearch(page);
    await page.locator("[data-data-date-link]").click();
    await expect(page).toHaveURL(`${member.baseURL}/coverage`);
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${id}`);
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(from);
  });

  test("after a reload the button is still there and still goes back", async ({ page }) => {
    const { from } = await intoPaperFromSearch(page);
    await expect(back(page)).toBeVisible();
    await page.reload();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(from);
    await expect(searchRows(page).first()).toBeVisible();
  });

  test("back to the list, then the browser's forward: the button is there", async ({ page }) => {
    const { from, id } = await intoPaperFromSearch(page);
    await back(page).click();
    await expect(page).toHaveURL(from);
    await page.goForward();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${id}`);
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await expect(back(page)).toBeVisible();
  });

  test("a double click goes back one page only, never past the list to the site before", async ({ page }) => {
    // 前一頁是站外（示範站，另一個來源），再從找論文點進論文頁：連按兩下只能回到找論文（審查 Opus 中 1、agy）。
    // 兩下在同一段程式裡送出，一定都落在按鈕上（審查 Opus 複查中 3：分開送時第二下可能點到找論文同一位置的連結）。
    const me = await holdWhoAmI(page);
    await page.goto(`${demo.baseURL}/papers`);
    await expect(page.locator("main h1")).toBeVisible();
    const { from } = await intoPaperFromSearch(page);
    await expect(back(page)).toBeVisible();
    await back(page).evaluate((button) => {
      (button as HTMLElement).click();
      (button as HTMLElement).click();
    });
    await expect(page).toHaveURL(from);
    await expect(searchRows(page).first()).toBeVisible();
    expect(await me.backCalls()).toBe(1);
  });

  // 正式環境每次換頁都要先等一趟「我是誰」（/me）才畫新的頁面；本機的假後端立刻回，所以擋住它來模擬（審查 Opus 複查中 1、中 2）。
  // 記下瀏覽器的上一頁被叫了幾次（存在 sessionStorage，換頁也還在）。
  async function holdWhoAmI(page: Page) {
    await page.addInitScript(() => {
      const original = History.prototype.back;
      History.prototype.back = function back(this: History) {
        sessionStorage.setItem("back-calls", String(Number(sessionStorage.getItem("back-calls") ?? "0") + 1));
        original.call(this);
      };
    });
    let held: [Promise<void>, () => void] | null = null;
    await page.route("**/api/v1/me", async (route: Route) => {
      if (held !== null) await held[0];
      await route.fallback();
    });
    return {
      hold: () => {
        held = gate();
      },
      release: () => held?.[1](),
      backCalls: () => page.evaluate(() => Number(sessionStorage.getItem("back-calls") ?? "0")),
    };
  }

  test("while the way back waits on who-am-I, the old page keeps the button in place and a second press does nothing", async ({ page }) => {
    const me = await holdWhoAmI(page);
    // 找論文是直接開的（序號 0）：目的地沒有「返回」，舊頁面也不能在等待期間先把那一列拿掉。
    const { from } = await intoPaperFromSearch(page);
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    const before = (await back(page).boundingBox())!;
    me.hold();
    await back(page).click();
    await expect(page).toHaveURL(from);
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    expect((await back(page).boundingBox())!.y).toBeCloseTo(before.y, 0);
    await back(page).click();
    me.release();
    await expect(searchRows(page).first()).toBeVisible();
    await expect(page).toHaveURL(from);
    expect(await me.backCalls()).toBe(1);
  });

  test("while the way back waits on who-am-I, pressing twice still goes back one page only", async ({ page }) => {
    const me = await holdWhoAmI(page);
    // 我的文獻庫（0）→ 論文頁（1）→ 資料日期進資料涵蓋範圍（2）：目的地論文頁也有「返回」，第二下不能再退到我的文獻庫。
    await page.goto(`${member.baseURL}/library`);
    const first = page.locator("[data-library-rows] > li").first();
    await expect(first).toBeVisible();
    await first.locator("h3").getByRole("link").click();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    const paperUrl = page.url();
    await page.locator("[data-data-date-link]").click();
    await expect(page).toHaveURL(`${member.baseURL}/coverage`);
    await expect(page.locator("[data-page='coverage'][data-state='ready']")).toBeVisible();
    me.hold();
    await back(page).click();
    await expect(page).toHaveURL(paperUrl);
    await back(page).click();
    me.release();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await expect(page).toHaveURL(paperUrl);
    expect(await me.backCalls()).toBe(1);
  });

  test("pressing back while a link from this page is still waiting comes back to this page, and the button works again after", async ({ page }) => {
    // 論文頁點資料日期、/me 還沒回時按「返回」：回到同一筆紀錄；之後再按要照常退回找論文（審查 Opus 複查第二輪中 1）。
    const me = await holdWhoAmI(page);
    const { from, id } = await intoPaperFromSearch(page);
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    me.hold();
    await page.locator("[data-data-date-link]").click();
    await expect(page).toHaveURL(`${member.baseURL}/coverage`);
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${id}`);
    me.release();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    // 放行後論文頁本來就在畫面上，換頁做完之前按會被擋（這是對的）；所以重按到上一頁被叫第 2 次為止（審查 Opus 複查第三輪）。
    // 擋法永遠不解除時一直是 1 次，會紅。
    await expect(async () => {
      await back(page).click();
      expect(await me.backCalls()).toBe(2);
    }).toPass();
    await expect(page).toHaveURL(from);
    await expect(searchRows(page).first()).toBeVisible();
  });
});

// --- 7. 新分頁、從站外進來：沒有 -------------------------------------------------------------------------------------

test.describe("back link: a new tab or arriving from another site", () => {
  test("a new tab opened straight on the paper page has no button", async ({ page, context, apiMock }) => {
    await page.goto(`${member.baseURL}/search`);
    await expect(searchRows(page).first()).toBeVisible();
    const tab = await context.newPage();
    await installApiMock(tab, apiMock);
    await tab.goto(`${member.baseURL}${NORMAL_PAPER}`);
    await expect(tab.locator("[data-page='paper']")).toBeVisible();
    expect(await tab.locator("[data-back]").count()).toBe(0);
    await tab.close();
  });

  for (const target of ["paper", "coverage", "notice"] as const) {
    test(`another site first, then the member ${target} page in the same tab: no button`, async ({ page }) => {
      // 示範站是另一個來源（埠不同）：上一頁是別的網站。
      await page.goto(`${demo.baseURL}/papers`);
      await expect(page.locator("main h1")).toBeVisible();
      const url = target === "paper" ? `${member.baseURL}${NORMAL_PAPER}` : `${member.baseURL}/${target}`;
      await page.goto(url);
      await expect(page.locator("main h1")).toBeVisible();
      expect(await page.evaluate(() => history.length)).toBeGreaterThan(1);
      expect(await backCount(page)).toBe(0);
    });
  }

  test("a paper page that fails to load, opened directly: the message is there without the button", async ({ page }) => {
    // 每一種狀態同一條規則（審查 Codex）：直接開的錯誤畫面也沒有「返回」。
    await page.route(`**/api/v1/papers/${paperId("normal")}`, (route: Route) =>
      route.fulfill({ status: 500, contentType: "application/problem+json", body: JSON.stringify({ code: "internal_error" }) }),
    );
    await page.goto(`${member.baseURL}${NORMAL_PAPER}`);
    await expect(page.locator("main h1")).toHaveText(text("common:states.loadFailed.message"));
    expect(await backCount(page)).toBe(0);
  });
});

// --- 8. 登入的兩種情況 ----------------------------------------------------------------------------------------------

test.describe("back link: logging in", () => {
  test("opening a paper while signed out → login → back on the paper: no button (going back would leave the site)", async ({ page, apiMock }) => {
    apiMock.member = null;
    await page.goto(`${member.baseURL}${NORMAL_PAPER}`);
    await expect(page).toHaveURL(/\/login\?/);
    await page.getByRole("button", { name: text("login:login.button.idle") }).click();
    await expect(page).toHaveURL(`${member.baseURL}${NORMAL_PAPER}`);
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    expect(await backCount(page)).toBe(0);
  });

  test("a few pages in, the login runs out → login → back: the button is there and goes to the page before, not the login page", async ({ page, apiMock }) => {
    const { id } = await intoPaperFromSearch(page);
    await expect(back(page)).toBeVisible();
    apiMock.member = null;
    await page.locator("[data-data-date-link]").click();
    await expect(page).toHaveURL(/\/login\?/);
    await page.getByRole("button", { name: text("login:login.button.idle") }).click();
    await expect(page).toHaveURL(`${member.baseURL}/coverage`);
    await expect(page.locator("[data-page='coverage'][data-state='ready']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${id}`);
    await expect(page.locator("[data-page='paper']")).toBeVisible();
  });
});

// --- 9. 載入中、錯誤、找不到：從別頁點進來也有，按了回得去 ----------------------------------------------------------

test.describe("back link: loading, error and not found", () => {
  test("member paper loading: the skeleton has the button and it goes back", async ({ page, apiMock }) => {
    await page.goto(`${member.baseURL}/search`);
    await expect(searchRows(page).first()).toBeVisible();
    const [wait, release] = gate();
    apiMock.paperGate = wait;
    await searchRows(page).first().locator("h3").getByRole("link").click();
    await expect(page.locator("[data-state='loading']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/search`);
    release();
  });

  for (const [status, key] of [
    [500, "common:states.loadFailed.message"],
    [404, "common:states.notFound.message"],
  ] as const) {
    test(`member paper ${status}: the message has the button and it goes back`, async ({ page }) => {
      await page.goto(`${member.baseURL}/search`);
      await expect(searchRows(page).first()).toBeVisible();
      const id = (await searchRows(page).first().getAttribute("data-paper-row"))!;
      await page.route(`**/api/v1/papers/${id}`, (route: Route) =>
        route.fulfill({ status, contentType: "application/problem+json", body: JSON.stringify({ code: status === 404 ? "not_found" : "internal_error" }) }),
      );
      await searchRows(page).first().locator("h3").getByRole("link").click();
      await expect(page.locator("main h1")).toHaveText(text(key));
      await expect(back(page)).toBeVisible();
      await back(page).click();
      await expect(page).toHaveURL(`${member.baseURL}/search`);
    });
  }

  test("member coverage loading and error: the button is there in both and goes back", async ({ page, apiMock }) => {
    const [wait, release] = gate();
    apiMock.cubeGate = wait;
    await intoFromFooter(page, "common:footer.links.coverage");
    await expect(page.locator("[data-page='coverage'][data-state='loading']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/search`);
    release();
    apiMock.cubeGate = null;
    apiMock.cube = "failed";
    await footerLink(page, "common:footer.links.coverage").click();
    await expect(page.locator("[data-page='coverage'][data-state='error']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${member.baseURL}/search`);
  });

  test("demo paper loading and error: the button is there in both and goes back", async ({ page }) => {
    await page.goto(`${demo.baseURL}/papers`);
    await expect(searchRows(page).first()).toBeVisible();
    const [wait, release] = gate();
    await page.route("**/preview/*/papers/*.json", async (route: Route) => {
      await wait;
      await route.fulfill({ status: 500, body: "" });
    });
    await searchRows(page).first().locator("h3").getByRole("link").click();
    await expect(page.locator("[data-state='loading']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    release();
    await expect(page.locator("main h1")).toHaveText(text("common:states.loadFailed.message"));
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${demo.baseURL}/papers`);
  });

  test("demo coverage loading and error: the button is there in both and goes back", async ({ page }) => {
    const [wait, release] = gate();
    await page.route("**/preview/*/cube.json", async (route: Route) => {
      await wait;
      await route.fulfill({ status: 500, body: "" });
    });
    await intoFromFooter(page, "common:footer.links.coverage", demo.baseURL, "/papers");
    await expect(page.locator("[data-page='coverage'][data-state='loading']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    release();
    await expect(page.locator("[data-page='coverage'][data-state='error']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${demo.baseURL}/papers`);
  });

  test("demo paper not found: the message has the button and it goes back", async ({ page }) => {
    // 示範站的論文頁找不到（審查 Opus 低 4、agy、Codex）。示範站只有「ID 不在索引裡」才是找不到，而清單和論文頁用同一份
    // 索引，站內點不到這種論文；用瀏覽器的上一頁、下一頁走到一筆指向不存在論文的歷史紀錄（序號＝清單＋1），路由照樣載入那一頁。
    const missing = "01a256be-0000-7000-8000-000000000000";
    await page.goto(`${demo.baseURL}/papers`);
    await expect(searchRows(page).first()).toBeVisible();
    await page.evaluate((url) => {
      const state = history.state as { __TSR_index?: number } | null;
      history.pushState({ ...state, __TSR_index: (state?.__TSR_index ?? 0) + 1, key: "missing", __TSR_key: "missing" }, "", url);
    }, `/papers/${missing}`);
    await page.goBack();
    await expect(page).toHaveURL(`${demo.baseURL}/papers`);
    await page.goForward();
    await expect(page).toHaveURL(`${demo.baseURL}/papers/${missing}`);
    await expect(page.locator("main h1")).toHaveText(text("common:states.notFound.message"));
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${demo.baseURL}/papers`);
  });
});

// --- 10. 版面 ---------------------------------------------------------------------------------------------------------

const INTO: { name: string; open: (page: Page) => Promise<void> }[] = [
  {
    name: "paper",
    open: async (page) => {
      await intoPaperFromSearch(page);
      await expect(page.locator("[data-page='paper']")).toBeVisible();
    },
  },
  {
    name: "coverage",
    open: async (page) => {
      await intoFromFooter(page, "common:footer.links.coverage");
      await expect(page.locator("[data-page='coverage'][data-state='ready']")).toBeVisible();
    },
  },
  {
    name: "notice",
    open: async (page) => {
      await intoFromFooter(page, "common:footer.links.notice");
    },
  },
];

test.describe("back link: layout", () => {
  for (const width of [1440, 1000, 500]) {
    for (const entry of INTO) {
      test(`${entry.name} at ${width}: top of the main column, ${width >= 900 ? 64 : 32} below the header, 24 above the next thing, 44×44 upwards only`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        await entry.open(page);
        await expect(back(page)).toBeVisible();
        const geometry = await backGeometry(page);
        // 主欄最上面、靠左：左緣＝主內容的左緣。
        expect(Math.abs(geometry.box.left - geometry.contentLeft)).toBeLessThanOrEqual(0.5);
        // 頁首的底到看得到的頂：64（899px 以下 32）。
        expect(Math.abs(geometry.visibleTop - geometry.headerBottom - (width >= 900 ? 64 : 32))).toBeLessThanOrEqual(0.5);
        // 看得到的高 28；下一個東西的頂到看得到的底 24。
        expect(Math.abs(geometry.visibleBottom - geometry.visibleTop - 28)).toBeLessThanOrEqual(0.5);
        expect(geometry.next).not.toBeNull();
        expect(Math.abs(geometry.next!.top - geometry.visibleBottom - 24)).toBeLessThanOrEqual(0.5);
        // 可點範圍至少 44×44，不往下補（框的底＝看得到的底），和頁首、資料日期、標題的可點範圍不重疊。
        expect(geometry.box.width).toBeGreaterThanOrEqual(44);
        expect(geometry.box.height).toBeGreaterThanOrEqual(44);
        expect(geometry.paddingBottom).toBe(0);
        for (const other of geometry.others) expect(overlaps(geometry.box, other), JSON.stringify(other)).toBe(false);
        // 論文頁 900px 以上的輔助欄：頁首的底＋64＋32（設計稿）。
        if (entry.name === "paper" && width >= 900) {
          expect(geometry.aside).not.toBeNull();
          expect(Math.abs(geometry.aside!.top - geometry.headerBottom - 96)).toBeLessThanOrEqual(0.5);
        }
        // 字和導覽列一樣：14px、0.04em、第二層文字色、沒有底線。
        // 字距 0.04em＝0.56px；firefox 的版面以 1/60px 為單位，可能回 0.566667px，所以比數字、容許 0.02。
        expect({ ...geometry.font, spacing: undefined }).toEqual({ size: "14px", spacing: undefined, color: TEXT_SECONDARY, decoration: "none" });
        expect(Math.abs(parseFloat(geometry.font.spacing) - 0.56)).toBeLessThanOrEqual(0.02);
        expect(await noSideScroll(page)).toBe(true);
      });
    }
  }

  test("hovering turns the words to the primary text colour without an underline", async ({ page }) => {
    await intoPaperFromSearch(page);
    await back(page).hover();
    await expect(back(page)).toHaveCSS("color", TEXT_PRIMARY);
    await expect(back(page)).toHaveCSS("text-decoration-line", "none");
  });
});

// --- 11. 鍵盤 ---------------------------------------------------------------------------------------------------------

/** 從頁面最上面按 Tab，第一個停在主內容裡的元素。webkit 的 Tab 預設只走表單元件，Alt+Tab 才走全部（同 a11y-floor.spec.ts）。 */
async function firstTabStopInMain(page: Page, browserName: string): Promise<string | null> {
  await page.evaluate(() => {
    (document.activeElement as HTMLElement | null)?.blur();
    window.scrollTo(0, 0);
  });
  await page.locator("body").focus();
  for (let index = 0; index < 30; index += 1) {
    await page.keyboard.press(browserName === "webkit" ? "Alt+Tab" : "Tab");
    const where = await page.evaluate(() => {
      const active = document.activeElement;
      if (active === null || active === document.body) return null;
      return active.closest("main") === null ? "outside" : (active.getAttribute("data-back") !== null ? "back" : active.outerHTML.slice(0, 80));
    });
    if (where !== null && where !== "outside") return where;
  }
  return null;
}

test.describe("back link: keyboard", () => {
  for (const key of ["Enter", " "] as const) {
    test(`the first tab stop in the main content; ${key === " " ? "Space" : key} goes back; the gold focus ring shows`, async ({ page, browserName }) => {
      const { from } = await intoPaperFromSearch(page);
      await expect(back(page)).toBeVisible();
      expect(await firstTabStopInMain(page, browserName)).toBe("back");
      await expect(back(page)).toBeFocused();
      const ring = await back(page).evaluate((element) => {
        const style = getComputedStyle(element);
        return { visible: element.matches(":focus-visible"), outline: `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor}`, offset: style.outlineOffset };
      });
      expect(ring).toEqual({ visible: true, outline: `solid 1px ${GOLD}`, offset: "4px" });
      // 聚焦時字變主要文字色（字色有 200ms 的過場，等它跑完）。
      await expect(back(page)).toHaveCSS("color", TEXT_PRIMARY);
      await page.keyboard.press(key);
      await expect(page).toHaveURL(from);
    });
  }
});

// --- 12. 無障礙：有「返回」的狀態跑 axe 與最低標準 ------------------------------------------------------------------

const INTO_ALL: { name: string; open: (page: Page) => Promise<void> }[] = [
  ...INTO,
  {
    name: "demo paper",
    open: async (page) => {
      await page.goto(`${demo.baseURL}/papers`);
      await searchRows(page).first().locator("h3").getByRole("link").click();
      await expect(page.locator("[data-page='paper']")).toBeVisible();
    },
  },
  {
    name: "demo coverage",
    open: async (page) => {
      await intoFromFooter(page, "common:footer.links.coverage", demo.baseURL, "/papers");
      await expect(page.locator("[data-page='coverage'][data-state='ready']")).toBeVisible();
    },
  },
];

test.describe("back link: accessibility with the button shown", () => {
  for (const entry of INTO_ALL) {
    test(`${entry.name}: axe finds nothing; one h1; the button is at least 44×44; 200% zoom has no side scroll or overlap`, async ({ page }) => {
      await entry.open(page);
      await expect(back(page)).toBeVisible();
      const results = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(AXE_TAGS).exclude("[data-base-ui-focus-guard]").analyze();
      expect(results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`)).toEqual([]);
      await expect(page.locator("h1")).toHaveCount(1);
      const box = (await back(page).boundingBox())!;
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(44);
      // 1440 放大 200%＝720×450：沒有橫向捲動，「返回」和下一個東西的字不重疊。
      await page.setViewportSize({ width: 720, height: 450 });
      await expect(back(page)).toBeVisible();
      expect(await noSideScroll(page)).toBe(true);
      const geometry = await backGeometry(page);
      expect(geometry.next).not.toBeNull();
      expect(geometry.next!.top).toBeGreaterThanOrEqual(geometry.visibleBottom);
    });
  }
});

// 全站那組最低標準的整頁版（審查 Opus 中 2、Codex）：a11y-floor.spec.ts 都是直接開頁（沒有「返回」），這裡在「有返回」的狀態
// 照同樣的量法再跑一次焦點外框（Tab 走完整頁）、每個看得到的按鈕與連結 44×44、200% 放大整頁文字不重疊。
// 邏輯照抄 a11y-floor.spec.ts（那個檔與它的函式都沒有動）。
const INTERACTIVE = "a[href], button, [role=button], summary, input, select, textarea";

/** Tab 走完一圈：每個走到的元素都要是金色 1px、外擴 4px 的焦點外框，而且每個可以走到的都走到。 */
async function walkFocus(page: Page, browserName: string): Promise<{ expected: number; visited: string[]; problems: string[] }> {
  const expected = await page.evaluate((selector) => {
    const elements = [...document.querySelectorAll<HTMLElement>(`${selector}, [tabindex]`)].filter((element) => {
      if (element.matches(":disabled") || element.tabIndex < 0) return false;
      const rect = element.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && getComputedStyle(element).visibility !== "hidden";
    });
    elements.forEach((element, index) => element.setAttribute("data-tabbable", String(index)));
    return elements.length;
  }, INTERACTIVE);
  const key = browserName === "webkit" ? "Alt+Tab" : "Tab";
  const visited: string[] = [];
  const problems: string[] = [];
  for (let presses = 0; presses < 230; presses += 1) {
    await page.keyboard.press(key);
    const focused = await page.evaluate(() => {
      const element = document.activeElement as HTMLElement | null;
      if (element === null || element === document.body) return null;
      const style = getComputedStyle(element);
      return {
        id: element.getAttribute("data-tabbable") ?? element.outerHTML.slice(0, 80),
        focusVisible: element.matches(":focus-visible"),
        outline: `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor}`,
        offset: style.outlineOffset,
      };
    });
    if (focused === null) {
      if (visited.length > 0 || expected === 0) break;
      continue;
    }
    if (visited.includes(focused.id)) break;
    visited.push(focused.id);
    if (!focused.focusVisible || focused.outline !== `solid 1px ${GOLD}` || focused.offset !== "4px") {
      problems.push(`${focused.id}: focus-visible=${focused.focusVisible} outline=${focused.outline} offset=${focused.offset}`);
    }
  }
  return { expected, visited, problems };
}

/** 看得到的按鈕與連結裡比 44×44 小的。 */
function smallTargets(page: Page): Promise<string[]> {
  return page.evaluate((selector) => {
    return [...document.querySelectorAll<HTMLElement>(selector)]
      .filter((element) => getComputedStyle(element).visibility !== "hidden")
      .map((element) => ({ element, rect: element.getBoundingClientRect() }))
      .filter(({ rect }) => rect.width > 0 && rect.height > 0)
      .filter(({ rect }) => rect.width < 44 - 0.5 || rect.height < 44 - 0.5)
      .map(({ element, rect }) => `${element.outerHTML.slice(0, 80)} ${rect.width}×${rect.height}`);
  }, INTERACTIVE);
}

/** 整頁直接含有文字的元素互相重疊的（論文頁手機版底部的固定列照 a11y-floor 的放寬）。 */
function overlappingText(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const pinned = (element: HTMLElement) => element.closest("[data-full-text='bar']") !== null;
    const elements = [...document.querySelectorAll<HTMLElement>("body *")].filter((element) => {
      const hasText = [...element.childNodes].some((node) => node.nodeType === Node.TEXT_NODE && (node.textContent ?? "").trim() !== "");
      if (!hasText) return false;
      const rect = element.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && getComputedStyle(element).visibility !== "hidden";
    });
    const found: string[] = [];
    for (let i = 0; i < elements.length; i += 1) {
      for (let j = i + 1; j < elements.length; j += 1) {
        const a = elements[i]!;
        const b = elements[j]!;
        if (a.contains(b) || b.contains(a)) continue;
        if (pinned(a) !== pinned(b)) continue;
        const ra = a.getBoundingClientRect();
        const rb = b.getBoundingClientRect();
        const width = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
        const height = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
        if (width > 1 && height > 1) found.push(`${a.textContent?.slice(0, 30)} × ${b.textContent?.slice(0, 30)}`);
      }
    }
    return found;
  });
}

test.describe("back link: the site's accessibility floor with the button shown", () => {
  for (const entry of INTO_ALL) {
    test(`${entry.name}: every focusable element shows the gold ring; every button and link is at least 44×44`, async ({ page, browserName }) => {
      await entry.open(page);
      await expect(back(page)).toBeVisible();
      // 點進來之後瀏覽器的 Tab 起點停在剛才點的地方；重新整理（「返回」還在）讓焦點從頁面最上面開始，和 a11y-floor 一樣。
      await page.reload();
      await expect(back(page)).toBeVisible();
      await expect(page.locator("[data-state='loading']")).toHaveCount(0);
      expect(await smallTargets(page)).toEqual([]);
      const walk = await walkFocus(page, browserName);
      expect(walk.problems).toEqual([]);
      expect([...walk.visited].sort()).toEqual(Array.from({ length: walk.expected }, (_, index) => String(index)).sort());
    });

    test(`${entry.name}: 200% zoom (720×450) has no overlapping text anywhere on the page`, async ({ page }) => {
      await page.setViewportSize({ width: 720, height: 450 });
      await entry.open(page);
      await expect(back(page)).toBeVisible();
      await expect(page.locator("[data-state='loading']")).toHaveCount(0);
      await page.evaluate(() => document.fonts.ready);
      expect(await noSideScroll(page)).toBe(true);
      expect(await overlappingText(page)).toEqual([]);
    });
  }
});

// --- 13. 示範站 -------------------------------------------------------------------------------------------------------

test.describe("back link: demo site", () => {
  test("paper list → paper: the button is there and goes back to the list with its conditions", async ({ page }) => {
    await page.goto(`${demo.baseURL}/papers?abstract=true`);
    await expect(searchRows(page).first()).toBeVisible();
    const from = page.url();
    await searchRows(page).first().locator("h3").getByRole("link").click();
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(from);
  });

  test("footer → coverage: the button is there and goes back", async ({ page }) => {
    await intoFromFooter(page, "common:footer.links.coverage", demo.baseURL, "/papers");
    await expect(back(page)).toBeVisible();
    await back(page).click();
    await expect(page).toHaveURL(`${demo.baseURL}/papers`);
  });
});

// --- 15. 截圖（另外拍，不動既有的 SHOTS） ------------------------------------------------------------------------------

test.describe("back link: screenshots", () => {
  for (const entry of INTO) {
    test(`${entry.name} with the back button at 1440, 1000 and 500`, async ({ page, browserName }) => {
      for (const width of [1440, 1000, 500]) {
        await page.setViewportSize({ width, height: 900 });
        await entry.open(page);
        await expect(back(page)).toBeVisible();
        // 點頁尾的連結進來後滑鼠還停在原地；資料涵蓋範圍的表格滑過一格就會選定那一格（移開不會取消），
        // 選不選得到看瀏覽器有沒有補送滑鼠移動。先移開滑鼠再重新整理，從乾淨的狀態拍（序號重新整理後還在，按鈕照樣顯示）。
        await page.mouse.move(0, 0);
        await page.reload();
        await expect(back(page)).toBeVisible();
        await expect(page.locator("main h1")).toBeVisible();
        if (entry.name === "coverage") await expect(page.locator("[data-page='coverage'][data-state='ready']")).toBeVisible();
        if (entry.name === "paper") await expect(page.locator("[data-page='paper']")).toBeVisible();
        await page.evaluate(() => document.fonts.ready);
        await page.evaluate(() => window.scrollTo(0, 0));
        expect(await noSideScroll(page)).toBe(true);
        if (browserName === "chromium") {
          await page.screenshot({ path: `${SCREENSHOT_DIR}back-${entry.name}-${width}.png`, fullPage: true, animations: "disabled" });
        }
      }
    });
  }
});
