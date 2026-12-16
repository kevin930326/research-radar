// 問答的四個入口（Story 5.5、AR-67）：導覽列「問答」、帳號選單與手機選單的「我的問答紀錄」、使用須知第 1 段、找論文結果下面的
// 「把這句話帶到問答」。最後是示範站的防線：expect-missing/paper.txt 拿掉了「問答」（成員版現在有），示範站既有的測試拿那份清單
// 當「不得出現」，所以這裡另外明確檢查（同 classification-fix.spec.ts 的前例）。
import type { Page } from "@playwright/test";

import { LIST_FIXTURES, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { expectValidLanding, recordDocumentResponses } from "./landing.ts";
import { DEMO_PAPER_PAGES, SITES } from "./pages.ts";

const member = SITES[0]!;
const demo = SITES.find((site) => site.name === "demo")!;
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 500, height: 844 };

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}
const QA = text("nav:nav.links.qa");
const HISTORY = text("nav:nav.account.history");

const entry = (page: Page) => page.locator("[data-to-qa]");
const input = (page: Page) => page.getByRole("textbox", { name: text("qa:qa.box.label") });
const scopeButton = (page: Page, scope: "tracked" | "lab" | "personal") => page.getByRole("button", { name: text(`search:search.scope.${scope}`), exact: true });
const asked = (state: ApiMockState) => state.requests.filter((request) => request.path === "/api/v1/qa");

test("the nav bar's link opens the question page and marks it, also on the records address", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/search`);
  const link = page.locator("header").getByRole("link", { name: QA, exact: true });
  const responses = recordDocumentResponses(page);
  await link.click();
  await expectValidLanding(page, member, responses, "nav link");
  await expect(page).toHaveURL(`${member.baseURL}/qa`);
  await expect(link).toHaveAttribute("data-status", "active");
  await page.goto(`${member.baseURL}/qa?tab=history`);
  await expect(link).toHaveAttribute("data-status", "active");
});

// 「我的問答紀錄」：桌機看得到右欄，手機直接在「紀錄」分頁。
for (const [label, viewport, openIt] of [
  ["account menu, desktop", DESKTOP, async (page: Page) => {
    await page.getByRole("button", { name: text("nav:nav.account.trigger"), exact: true }).click();
    await page.getByRole("menuitem", { name: HISTORY, exact: true }).click();
  }],
  ["full-screen menu, phone", PHONE, async (page: Page) => {
    await page.getByRole("button", { name: text("nav:nav.menu.open"), exact: true }).click();
    await page.getByRole("dialog").getByRole("link", { name: HISTORY, exact: true }).click();
  }],
  ["notice, desktop", DESKTOP, async (page: Page) => page.locator("[data-qa-history-link]").click()],
  ["notice, phone", PHONE, async (page: Page) => page.locator("[data-qa-history-link]").click()],
] as const) {
  test(`'my records' from the ${label}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.goto(`${member.baseURL}/notice`);
    const responses = recordDocumentResponses(page);
    await openIt(page);
    await expectValidLanding(page, member, responses, label);
    await expect(page.locator("[data-qa-record]").first()).toBeVisible();
    if (viewport === PHONE) {
      await expect(page.locator("[data-qa-tab='history']")).toHaveAttribute("aria-pressed", "true");
      await expect(input(page)).toBeHidden();
    } else {
      await expect(page.locator("main aside [data-qa-record]").first()).toBeVisible();
      await expect(input(page)).toBeVisible();
    }
  });
}

test("already on the question page on a phone: 'my records' in the menu switches the tab", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto(`${member.baseURL}/qa`);
  await input(page).fill("half a question");
  await page.getByRole("button", { name: text("nav:nav.menu.open"), exact: true }).click();
  await page.getByRole("dialog").getByRole("link", { name: HISTORY, exact: true }).click();
  await expect(page.locator("[data-qa-record]").first()).toBeVisible();
  await page.locator("[data-qa-tab='ask']").click();
  await expect(input(page)).toHaveValue("half a question");
});

test.describe("'take this sentence to the questions' under the search results", () => {
  for (const scope of ["tracked", "lab", "personal"] as const) {
    test(`takes the sentence and the scope (${scope}), and asks nothing`, async ({ page, apiMock: state }) => {
      await page.setViewportSize(DESKTOP);
      await page.goto(`${member.baseURL}/search?q=Trust${scope === "tracked" ? "" : `&scope=${scope}`}`);
      await expect(entry(page)).toContainText(text("search:search.toQa.prompt"));
      const link = entry(page).getByRole("link", { name: text("search:search.toQa.link"), exact: true });
      const responses = recordDocumentResponses(page);
      await link.click();
      await expectValidLanding(page, member, responses, `search, ${scope}`);
      await expect(input(page)).toHaveValue("Trust");
      await expect(scopeButton(page, scope)).toHaveAttribute("aria-pressed", "true");
      // 收下之後從網址拿掉；沒有送出。
      await expect(page).toHaveURL(`${member.baseURL}/qa`);
      await expect(page.locator("[data-qa-run]")).toHaveCount(0);
      expect(asked(state)).toEqual([]);
      // 重新整理不會再帶一次；回上一頁是找論文。
      await page.reload();
      await expect(input(page)).toHaveValue("");
      await page.goBack();
      await expect(page).toHaveURL(/\/search\?q=Trust/);
    });
  }

  test("below the list; after 'load more' too", async ({ page, apiMock: state }) => {
    const base = LIST_FIXTURES.rows[0]!;
    const extra = Array.from({ length: 30 }, (_, index) => ({
      ...base,
      row: { ...base.row, id: `39000000-0000-4000-8000-1${String(index).padStart(11, "0")}`, title: `Trust Paper ${index + 1}` },
    }));
    state.listRows = [...LIST_FIXTURES.rows, ...extra];
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search?q=Trust`);
    const below = async (selector: string) => {
      const above = (await page.locator(selector).last().boundingBox())!;
      expect((await entry(page).boundingBox())!.y).toBeGreaterThanOrEqual(above.y + above.height);
    };
    const rows = page.locator("[data-paper-row]");
    const more = page.locator("[data-load-more]");
    await expect(more).toBeVisible();
    await below("[data-paper-row]");
    await below("[data-load-more]");
    await more.click();
    await expect(rows.last()).toHaveAttribute("data-paper-row", extra.at(-1)!.row.id);
    await below("[data-paper-row]");
  });

  test("not there without a sentence, or with no results", async ({ page, apiMock: state }) => {
    await page.setViewportSize(DESKTOP);
    for (const path of ["/search", "/search?journal=misq", "/search?scope=lab"]) {
      await page.goto(`${member.baseURL}${path}`);
      await expect(page.locator("[data-paper-row]").first()).toBeVisible();
      await expect(entry(page), path).toHaveCount(0);
    }
    state.listRows = [];
    await page.goto(`${member.baseURL}/search?q=Trust`);
    await expect(page.getByText(text("search:search.none.message"))).toBeVisible();
    await expect(entry(page)).toHaveCount(0);
  });

  test("a hand-written address: an over-long or meaningless part is dropped, not sent", async ({ page, apiMock: state }) => {
    await page.goto(`${member.baseURL}/qa?q=%20&scope=everything&tab=nothing`);
    await expect(input(page)).toHaveValue("");
    await expect(scopeButton(page, "tracked")).toHaveAttribute("aria-pressed", "true");
    await page.goto(`${member.baseURL}/qa?q=Trust&scope=everything`);
    await expect(input(page)).toHaveValue("Trust");
    await expect(scopeButton(page, "tracked")).toHaveAttribute("aria-pressed", "true");
    await page.goto(`${member.baseURL}/qa?q=${"a".repeat(600)}&scope=lab`);
    await expect(input(page)).toHaveValue("a".repeat(500));
    await expect(scopeButton(page, "lab")).toHaveAttribute("aria-pressed", "true");
    expect(asked(state)).toEqual([]);
  });
});

test("the demo site has no questions: not in the nav, the phone menu, the paper list or the paper pages", async ({ page }) => {
  expect(DEMO_PAPER_PAGES.length).toBeGreaterThan(0);
  const none = async (path: string) => {
    for (const words of [QA, HISTORY, text("search:search.toQa.prompt"), text("search:search.toQa.link")]) {
      await expect(page.getByText(words, { exact: true }), `${path}: ${words}`).toHaveCount(0);
    }
    // 看解析後的路徑：寫成完整網址或相對路徑的也算。
    const links = await page.locator("a[href]").evaluateAll((all) => all.map((link) => new URL((link as HTMLAnchorElement).href).pathname));
    expect(links.length, path).toBeGreaterThan(0);
    expect(links.filter((to) => /^\/qa(\/|$)/.test(to)), path).toEqual([]);
  };
  for (const path of [...DEMO_PAPER_PAGES, "/papers", "/papers?topic=erp", "/trend", "/coverage"]) {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${demo.baseURL}${path}`);
    await expect(page.locator("main h1")).toBeVisible();
    await expect(page.locator("header nav a").first()).toBeVisible();
    // 清單的內容讀到了才算看過。
    if (/^\/papers(\?|$)/.test(path)) await expect(page.locator("[data-paper-row]").first()).toBeVisible();
    await none(path);
  }
  for (const path of [DEMO_PAPER_PAGES[0]!, "/papers"]) {
    await page.setViewportSize(PHONE);
    await page.goto(`${demo.baseURL}${path}`);
    await page.getByRole("button", { name: text("nav:nav.menu.open"), exact: true }).click();
    await expect(page.getByRole("dialog").locator("a").first()).toBeVisible();
    await none(`${path}, phone menu`);
  }
});
