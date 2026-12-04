// 找論文的搜尋框（Story 4.2）：EXPERIENCE.md 畫面 12 第 1、3、4 點與 State Patterns「12. 找論文」的
// 「空的：還沒搜尋」「載入中」「錯誤」「沒有依據：找不到相關的論文」，網址帶 q（分享、重新整理還在）、q 和篩選一起作用、
// 清空鈕、例句、錯誤時字與篩選留著（含兩種 503 與 422），以及每種狀態三種寬度的整頁截圖（AR-69）。
// 資料是 fixtures/paper-list.json 的假清單（自己編的）；替身照「標題含查詢字的每一個詞」篩（api-mock.ts），
// 預期的篇數用替身同一套規則算，不另寫一份數字。
import { fileURLToPath } from "node:url";

import type { Page } from "@playwright/test";

import { LIST_FIXTURES, PAPER_FIXTURES, QUERY_MAX_LENGTH, filterListRows, gate, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
const PAGE_SIZE = LIST_FIXTURES.clientConfig.paper_list_page_size;

/** 主題的顯示名稱（假資料的 display-names）。 */
const ECOMMERCE = PAPER_FIXTURES.displayNames.topics.find((topic) => topic.key === "e_commerce")!.name;

/** 固定文字（expected 的 JSON）；沒有這個鍵就是測試寫錯。 */
function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

/** 替身依這組網址參數會回幾篇（同 api-mock.ts 的篩選）。 */
function expectedTotal(query: string): number {
  return filterListRows(LIST_FIXTURES.rows, new URLSearchParams(query))!.length;
}

async function openSearch(page: Page, query = "", viewport = DESKTOP): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/search${query}`);
  await expect(page.locator("h1")).toHaveText(text("search:search.page.title"));
}

function listRequests(requests: { path: string }[]): URLSearchParams[] {
  return requests
    .filter((request) => request.path.startsWith("/api/v1/papers?") || request.path === "/api/v1/papers")
    .map((request) => new URL(request.path, member.baseURL).searchParams);
}

async function lastListRequest(requests: { path: string }[]): Promise<URLSearchParams> {
  await expect.poll(() => listRequests(requests).length).toBeGreaterThan(0);
  return listRequests(requests).at(-1)!;
}

/** 等到替身收到帶這個 q 的清單請求（畫面先換網址、請求可能還沒到）。 */
async function expectSentQuery(requests: { path: string }[], query: string): Promise<void> {
  await expect.poll(() => listRequests(requests).at(-1)?.get("q")).toBe(query);
}

const rows = (page: Page) => page.locator("[data-paper-row]");
const box = (page: Page) => page.getByRole("textbox", { name: text("search:search.box.label") });
const clearButton = (page: Page) => page.getByRole("button", { name: text("search:search.box.clear") });
const chip = (page: Page, key: string) => page.locator("[data-filter-chip]").filter({ hasText: text(key) });
const errorBar = (page: Page) => page.getByRole("alert").filter({ hasText: text("common:states.loadFailed.message") });
/** 網址上的 q（瀏覽器會把空白寫成 +，用 URL 讀回來比）。 */
const urlQuery = (page: Page) => new URL(page.url()).searchParams.get("q");

/** 「找到 N 篇」整句。 */
function foundText(total: number): string {
  return fill(text("search:search.results.found"), { count: total });
}

/** 「找不到相關的論文」三行（State Patterns「12. 找論文」的「沒有依據」）。 */
async function expectNone(page: Page): Promise<void> {
  const none = page.locator("[data-state='none']");
  await expect(none.locator("p")).toHaveText([
    text("search:search.none.message"),
    text("search:search.none.hint"),
    text("search:search.none.titleOnly"),
  ]);
  await expect(rows(page)).toHaveCount(0);
  await expect(page.locator("[data-state='zero']")).toHaveCount(0);
}

test.describe("search box: states", () => {
  test("not searched yet: an empty box with the hint, three examples, no clear button", async ({ page }) => {
    await openSearch(page);
    await expect(box(page)).toHaveValue("");
    await expect(box(page)).toHaveAttribute("placeholder", text("search:search.box.placeholder"));
    await expect(clearButton(page)).toHaveCount(0);
    const examples = page.locator("[data-search-examples]");
    await expect(examples).toContainText(text("search:search.example.label"));
    await expect(examples.getByRole("button")).toHaveText([
      text("search:search.example.trust"),
      text("search:search.example.erp"),
      text("search:search.example.supplyChain"),
    ]);
    // 下面照舊是本週新增。
    await expect(page.locator("[data-state='start']")).toBeVisible();
  });

  test("an example searches that sentence, puts it in the box and the address, and moves focus to the box", async ({ page, apiMock }) => {
    await openSearch(page);
    const example = text("search:search.example.erp");
    await page.getByRole("button", { name: example }).click();
    await expect.poll(() => urlQuery(page)).toBe(example);
    await expect(box(page)).toHaveValue(example);
    await expect(box(page)).toBeFocused();
    await expect(page.locator("[data-search-examples]")).toHaveCount(0);
    await expectSentQuery(apiMock.requests, example);
    // 假清單的標題是英文，中文例句一篇都找不到：「找不到相關的論文」。
    expect(expectedTotal(`q=${encodeURIComponent(example)}`)).toBe(0);
    await expectNone(page);
  });

  test("typing and pressing Enter searches: count, the title-only sentence and 'by relevance'", async ({ page, apiMock }) => {
    await openSearch(page);
    const total = expectedTotal("q=trust");
    expect(total).toBeGreaterThan(0);
    expect(total).toBeLessThan(LIST_FIXTURES.rows.length);
    await box(page).fill("  trust ");
    await box(page).press("Enter");
    await expect.poll(() => urlQuery(page)).toBe("trust");
    await expectSentQuery(apiMock.requests, "trust");
    await expect(page.locator("[data-result-count]")).toHaveText(foundText(total));
    await expect(page.locator("[data-title-only]")).toHaveText(text("search:search.results.titleOnly"));
    await expect(page.locator("main").getByText(text("search:search.results.byRelevance"), { exact: true })).toBeVisible();
    await expect(page.locator("main").getByText(text("search:search.results.byYear"), { exact: true })).toHaveCount(0);
    await expect(rows(page)).toHaveCount(total);
  });

  test("the magnifier button searches too", async ({ page }) => {
    await openSearch(page);
    await box(page).fill("ledger");
    await page.getByRole("button", { name: text("search:search.box.submit") }).click();
    await expect.poll(() => urlQuery(page)).toBe("ledger");
    await expect(rows(page)).toHaveCount(expectedTotal("q=ledger"));
  });

  test("searching loads 20 at a time with 'shown 20 / N' and 'load 20 more'", async ({ page }) => {
    const total = expectedTotal("q=example");
    expect(total).toBeGreaterThan(PAGE_SIZE);
    await openSearch(page, "?q=example");
    await expect(rows(page)).toHaveCount(PAGE_SIZE);
    await expect(page.locator("[data-shown]")).toHaveText(fill(text("search:search.results.shown"), { shown: PAGE_SIZE, total }));
    await page.getByRole("button", { name: fill(text("search:search.results.more"), { count: PAGE_SIZE }) }).click();
    await expect(rows(page)).toHaveCount(total);
    await expect(page).toHaveURL(new RegExp(`shown=${PAGE_SIZE * 2}`));
    expect(urlQuery(page)).toBe("example");
  });

  test("nothing related found: three lines, even with filters on", async ({ page }) => {
    await openSearch(page, "?q=quantum");
    await expectNone(page);
    await expect(box(page)).toHaveValue("quantum");
    // 有 q、又有篩選、0 篇：一樣是「找不到相關的論文」（那一列的提示就是「放寬期刊與年份」），不是「沒有符合的論文」。
    expect(expectedTotal("q=trust&topic=it_project_management")).toBe(0);
    await openSearch(page, "?q=trust&topic=it_project_management");
    await expectNone(page);
    // 篩選列的「清除篩選」照樣在（桌機）。
    await expect(page.locator("[data-clear-all]:visible")).toHaveCount(1);
  });

  test("loading: six skeleton rows named 'searching'; the box and the filters can still be changed", async ({ page, apiMock }) => {
    const [listGate, release] = gate();
    apiMock.listGate = listGate;
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search?q=trust`);
    const loading = page.locator("[data-state='loading']");
    await expect(loading.getByRole("status")).toHaveAccessibleName(text("search:search.results.searching"));
    await expect(loading.locator("[aria-hidden='true'] > div")).toHaveCount(6);
    await expect(rows(page)).toHaveCount(0);
    // 搜尋框可以打字、篩選可以改（改了寫進網址，q 留著）。
    await box(page).fill("trust ledger");
    await expect(box(page)).toHaveValue("trust ledger");
    await chip(page, "search:search.filter.topic").click();
    await page.getByRole("checkbox", { name: ECOMMERCE }).click();
    await expect(page.getByRole("checkbox", { name: ECOMMERCE })).toBeChecked();
    await page.keyboard.press("Escape");
    // 網址是換篩選之後才寫的：等到寫進去再比（主題與 q 在同一個網址裡）。
    await expect
      .poll(() => {
        const address = new URL(page.url()).searchParams;
        return [address.get("topic"), address.get("q")];
      })
      .toEqual(["e_commerce", "trust"]);
    // 還沒送出的字留在框裡（換篩選不會蓋掉）。
    await expect(box(page)).toHaveValue("trust ledger");
    release();
    await expect(loading).toHaveCount(0);
    await expect(rows(page)).toHaveCount(expectedTotal("q=trust&topic=e_commerce"));
  });

  test("without a query the skeleton is still named 'loading'", async ({ page, apiMock }) => {
    const [listGate, release] = gate();
    apiMock.listGate = listGate;
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search?topic=e_commerce`);
    await expect(page.locator("[data-state='loading']").getByRole("status")).toHaveAccessibleName(text("search:search.results.loading"));
    release();
    await expect(rows(page)).toHaveCount(expectedTotal("topic=e_commerce"));
  });

  for (const [search, label] of [
    ["quota", "today's search quota is used up (503 search_quota_exhausted)"],
    ["unavailable", "the embedding service is unreachable (503 search_embedding_unavailable)"],
  ] as const) {
    test(`error when ${label}: 'did not load' + 'reload'; the words and the filters stay`, async ({ page, apiMock }) => {
      apiMock.search = search;
      await openSearch(page, "?q=trust&topic=e_commerce");
      await expect(errorBar(page)).toBeVisible();
      await expect(errorBar(page).getByRole("button")).toHaveText(text("common:states.loadFailed.action"));
      // EXPERIENCE 沒有這兩種錯誤專屬的句子：不出現別的字（決定第 9 點）。
      await expect(page.locator("[data-state='error']")).toHaveText(
        `${text("common:states.loadFailed.message")}${text("common:states.loadFailed.action")}`,
      );
      await expect(box(page)).toHaveValue("trust");
      await expect(chip(page, "search:search.filter.topic")).toHaveText(`${text("search:search.filter.topic")}·${ECOMMERCE}`);
      expect(urlQuery(page)).toBe("trust");
      apiMock.search = "ok";
      await errorBar(page).getByRole("button", { name: text("common:states.loadFailed.action") }).click();
      await expect(rows(page)).toHaveCount(expectedTotal("q=trust&topic=e_commerce"));
      await expect(box(page)).toHaveValue("trust");
    });
  }

  test("error when the query is rejected (422, too long): 'did not load' + 'reload'; the words stay", async ({ page, apiMock }) => {
    const long = "a".repeat(QUERY_MAX_LENGTH + 1);
    await openSearch(page, "?topic=e_commerce");
    await box(page).fill(long);
    await box(page).press("Enter");
    await expect(errorBar(page)).toBeVisible();
    await expectSentQuery(apiMock.requests, long);
    await expect(box(page)).toHaveValue(long);
    await expect(chip(page, "search:search.filter.topic")).toHaveText(`${text("search:search.filter.topic")}·${ECOMMERCE}`);
  });

  test("an error after typing keeps the words that were not sent yet", async ({ page, apiMock }) => {
    await openSearch(page, "?q=trust");
    await expect(rows(page)).toHaveCount(expectedTotal("q=trust"));
    apiMock.search = "quota";
    await box(page).fill("ledger");
    await box(page).press("Enter");
    await expect(errorBar(page)).toBeVisible();
    await expect(box(page)).toHaveValue("ledger");
  });
});

test.describe("search box: address and filters", () => {
  test("the query is in the address: sharing or reloading keeps the words and the results", async ({ page }) => {
    await openSearch(page, "?q=trust%20ledger");
    const total = expectedTotal("q=trust ledger");
    await expect(box(page)).toHaveValue("trust ledger");
    await expect(rows(page)).toHaveCount(total);
    await page.reload();
    await expect(box(page)).toHaveValue("trust ledger");
    await expect(rows(page)).toHaveCount(total);
    await expect(page.locator("[data-title-only]")).toBeVisible();
  });

  test("the query and the filters and the scope work together; clearing the filters keeps the query", async ({ page, apiMock }) => {
    await openSearch(page, "?q=trust&scope=lab&topic=e_commerce");
    const sent = await lastListRequest(apiMock.requests);
    expect(sent.get("q")).toBe("trust");
    expect(sent.get("scope")).toBe("lab");
    expect(sent.getAll("topic")).toEqual(["e_commerce"]);
    await expect(rows(page)).toHaveCount(expectedTotal("q=trust&scope=lab&topic=e_commerce"));
    // 換範圍：q 留著。
    await page.getByRole("button", { name: text("search:search.scope.tracked") }).click();
    await expect.poll(() => new URL(page.url()).searchParams.get("scope")).toBeNull();
    expect(urlQuery(page)).toBe("trust");
    await expect(rows(page)).toHaveCount(expectedTotal("q=trust&topic=e_commerce"));
    // 「清除篩選」：拿掉主題，q 與範圍留著（設計稿的「清除篩選」只清選單與條件標籤）。
    await page.locator("[data-clear-all]:visible").click();
    await expect.poll(() => new URL(page.url()).searchParams.get("topic")).toBeNull();
    expect(urlQuery(page)).toBe("trust");
    await expect(box(page)).toHaveValue("trust");
    await expect(rows(page)).toHaveCount(expectedTotal("q=trust"));
  });

  test("the clear button empties the box and keeps focus there without searching; sending it empty goes back to the start", async ({ page, apiMock }) => {
    await openSearch(page, "?q=trust");
    await expect(rows(page)).toHaveCount(expectedTotal("q=trust"));
    await expect(clearButton(page)).toBeVisible();
    const before = listRequests(apiMock.requests).length;
    await clearButton(page).click();
    await expect(box(page)).toHaveValue("");
    await expect(box(page)).toBeFocused();
    await expect(clearButton(page)).toHaveCount(0);
    // 只清框裡的字：網址與結果不變（沒有多查一次，在最後數）。
    expect(urlQuery(page)).toBe("trust");
    await expect(rows(page)).toHaveCount(expectedTotal("q=trust"));
    // 打字之後清空鈕又出現；空著送出就是拿掉 q：回到還沒搜尋。
    await box(page).fill("x");
    await expect(clearButton(page)).toBeVisible();
    await box(page).fill("   ");
    await box(page).press("Enter");
    await expect(page).toHaveURL(`${member.baseURL}/search`);
    await expect(page.locator("[data-state='start']")).toBeVisible();
    await expect(page.locator("[data-search-examples]")).toBeVisible();
    // 沒有多查一次：先等替身收到空著送出的那一個請求（沒有 q），再數按清空鈕之後的清單請求。
    // 清空鈕如果多查了一次，那一個比空著送出早發，到這裡一定已經收到、數得到。
    await expect.poll(() => listRequests(apiMock.requests).slice(before).some((sent) => !sent.has("q"))).toBe(true);
    expect(listRequests(apiMock.requests).slice(before).map((sent) => sent.get("q"))).toEqual([null]);
  });

  test("a new search after 'load 20 more' goes back to 20 and drops the paging from the address", async ({ page }) => {
    const before = expectedTotal("q=example");
    const after = expectedTotal("q=paper");
    expect(before).toBeGreaterThan(PAGE_SIZE);
    expect(after).toBeGreaterThan(PAGE_SIZE);
    await openSearch(page, "?q=example");
    await expect(rows(page)).toHaveCount(PAGE_SIZE);
    await page.getByRole("button", { name: fill(text("search:search.results.more"), { count: PAGE_SIZE }) }).click();
    await expect(rows(page)).toHaveCount(before);
    await expect.poll(() => new URL(page.url()).searchParams.get("shown")).toBe(String(PAGE_SIZE * 2));
    await box(page).fill("paper");
    await box(page).press("Enter");
    await expect.poll(() => urlQuery(page)).toBe("paper");
    expect(new URL(page.url()).searchParams.get("shown")).toBeNull();
    await expect(page.locator("[data-result-count]")).toHaveText(foundText(after));
    await expect(rows(page)).toHaveCount(PAGE_SIZE);
    await expect(page.locator("[data-shown]")).toHaveText(fill(text("search:search.results.shown"), { shown: PAGE_SIZE, total: after }));
  });

  test("back from a paper page: the words in the box and the results are still there", async ({ page }) => {
    const total = expectedTotal("q=trust");
    await openSearch(page, "?q=trust");
    await expect(rows(page)).toHaveCount(total);
    const first = rows(page).first();
    const firstId = await first.getAttribute("data-paper-row");
    await first.locator("h3").getByRole("link").click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${firstId}`);
    await expect(page.locator("[data-page='paper']")).toBeVisible();
    await page.goBack();
    await expect.poll(() => urlQuery(page)).toBe("trust");
    await expect(box(page)).toHaveValue("trust");
    await expect(page.locator("[data-result-count]")).toHaveText(foundText(total));
    await expect(rows(page)).toHaveCount(total);
    expect(await rows(page).first().getAttribute("data-paper-row")).toBe(firstId);
  });

  test("when the address changes inside the app the box follows it (the nav link to Search empties it)", async ({ page }) => {
    await openSearch(page, "?q=trust");
    await expect(box(page)).toHaveValue("trust");
    await page.locator("header").getByRole("link", { name: text("nav:nav.links.search") }).first().click();
    await expect(page).toHaveURL(`${member.baseURL}/search`);
    await expect(box(page)).toHaveValue("");
    await expect(page.locator("[data-state='start']")).toBeVisible();
  });

  test("the words are only plain text: markup is not rendered and the query is not logged", async ({ page, apiMock }) => {
    const logged: string[] = [];
    page.on("console", (message) => logged.push(message.text()));
    const markup = '<img src=x onerror="window.__injected=1">';
    await openSearch(page, `?q=${encodeURIComponent(markup)}`);
    await expect(box(page)).toHaveValue(markup);
    await expectSentQuery(apiMock.requests, markup);
    await expect(page.locator("main img")).toHaveCount(0);
    expect(await page.evaluate(() => (window as unknown as { __injected?: number }).__injected)).toBeUndefined();
    await box(page).fill("secret words");
    await box(page).press("Enter");
    await expect.poll(() => urlQuery(page)).toBe("secret words");
    await expect(page.locator("[data-state='none'], [data-paper-row]").first()).toBeVisible();
    expect(logged.filter((line) => line.includes("secret words") || line.includes("onerror"))).toEqual([]);
  });
});

test.describe("search box: phone", () => {
  test("phone: the title-only sentence is on its own line and the sort is not shown; the box and the examples are there", async ({ page }) => {
    await openSearch(page, "", PHONE);
    await expect(box(page)).toHaveAttribute("placeholder", text("search:search.box.placeholder"));
    await expect(page.locator("[data-search-example]")).toHaveCount(3);
    await page.locator("[data-search-example]").first().click();
    await expectNone(page);
    await openSearch(page, "?q=trust", PHONE);
    const count = page.locator("[data-result-count]");
    const sentence = page.locator("[data-title-only]");
    await expect(sentence).toBeVisible();
    const countBox = (await count.boundingBox())!;
    const sentenceBox = (await sentence.boundingBox())!;
    expect(sentenceBox.y).toBeGreaterThan(countBox.y + countBox.height - 1);
    await expect(page.locator("main").getByText(text("search:search.results.byRelevance"), { exact: true })).toBeHidden();
  });
});

// 每種狀態三種寬度的整頁截圖（AR-69）：只在 chromium 存檔（其他瀏覽器照樣跑版面檢查）。
interface Shot {
  name: string;
  query: string;
  /** 打開前改替身的情境；回傳放行的函式（載入中）。 */
  setup?: (state: ApiMockState) => (() => void) | void;
  /** 等到這個狀態畫好。 */
  ready: (page: Page) => Promise<void>;
}

const SHOTS: Shot[] = [
  {
    name: "start",
    query: "",
    ready: async (page) => {
      await expect(page.locator("[data-search-examples]")).toBeVisible();
      await expect(rows(page)).toHaveCount(3);
    },
  },
  {
    name: "results",
    query: "?q=example",
    ready: async (page) => {
      await expect(rows(page)).toHaveCount(PAGE_SIZE);
      await expect(page.locator("[data-title-only]")).toBeVisible();
    },
  },
  {
    name: "none",
    query: "?q=quantum",
    ready: async (page) => {
      await expect(page.locator("[data-state='none']")).toBeVisible();
    },
  },
  {
    name: "loading",
    query: "?q=trust",
    setup: (state) => {
      const [listGate, release] = gate();
      state.listGate = listGate;
      return release;
    },
    ready: async (page) => {
      await expect(page.locator("[data-state='loading']")).toBeVisible();
    },
  },
  {
    name: "error",
    query: "?q=trust",
    setup: (state) => {
      state.search = "quota";
    },
    ready: async (page) => {
      await expect(errorBar(page)).toBeVisible();
    },
  },
];

for (const shot of SHOTS) {
  test(`search box ${shot.name}: screenshots at 1440, 1000 and 500 without horizontal scrolling`, async ({ page, apiMock, browserName }) => {
    const release = shot.setup?.(apiMock);
    for (const width of [1440, 1000, 500]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(`${member.baseURL}/search${shot.query}`);
      await shot.ready(page);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      if (browserName === "chromium") {
        await page.screenshot({ path: `${SCREENSHOT_DIR}search-box-${shot.name}-${width}.png`, fullPage: true });
      }
    }
    release?.();
  });
}
