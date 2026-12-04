// 找相似論文（Story 4.3 前端）：EXPERIENCE.md 畫面 8 第 6 點（論文頁的「找相似論文」，結果開在找論文）、畫面 12 第 5 點
// （搜尋框是空的、篩選那一排多一個可以移除的條件標籤「相似：〈論文標題〉」、結果不含那一篇；右邊「依相關度排序」，
// Kevin 2026-12-02 決定第 8 點）、State Patterns「12. 找論文」的「沒有依據：找相似論文沒有結果」、「8. 論文頁」的手填書目
// 沒有這個按鈕、「全站共用」的「找不到這一頁」（那一篇看不到或不存在，後端 404）與「示範站的後端功能」（示範站沒有）。
// 另外：移除標籤、打字送出時拿掉相似的標籤（後端不收 q 和 similar_to 同時給）、篩選與範圍一起作用、手機的標籤，
// 以及三種寬度的整頁截圖（AR-69；只在 chromium 存檔，自動比對由 design-compare 負責 1280／390）。
// 資料是 fixtures/papers.json 與 fixtures/paper-list.json 的假論文（替身 e2e/api-mock.ts）；預期的列用替身同一套規則算。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import type { Page } from "@playwright/test";

import { similarTagTitle } from "../src/pages/search-filters.ts";
import { LIST_FIXTURES, filterListRows, paperId, paperPage } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { DEMO_PAPER_PAGES, SITES } from "./pages.ts";

const member = SITES[0]!;
const demo = SITES[1]!;
const WEB_ROOT = fileURLToPath(new URL("../", import.meta.url));
const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };

/** 固定文字（expected 的 JSON）；沒有這個鍵就是測試寫錯。 */
function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

/** 替身依這組網址參數會回哪幾篇（同 api-mock.ts 的篩選）。 */
function expectedRows(query: string) {
  return filterListRows(LIST_FIXTURES.rows, new URLSearchParams(query))!;
}

const NORMAL = paperId("normal");
const findButton = (page: Page) => page.getByRole("button", { name: text("paper:paper.similar.open"), exact: true });
const tag = (page: Page) => page.locator("[data-condition='similar']:visible");
const rows = (page: Page) => page.locator("[data-paper-row]");
const box = (page: Page) => page.getByRole("textbox", { name: text("search:search.box.label") });
const similarNone = (page: Page) => page.locator("[data-state='similar-none']");

function listRequests(requests: { path: string }[]): URLSearchParams[] {
  return requests
    .filter((request) => request.path.startsWith("/api/v1/papers?") || request.path === "/api/v1/papers")
    .map((request) => new URL(request.path, member.baseURL).searchParams);
}

async function openSimilar(page: Page, query: string, viewport = DESKTOP): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/search?${query}`);
  await expect(page.locator("h1")).toHaveText(text("search:search.page.title"));
}

/** 相似的標籤上整句（標題照 similarTagTitle 截短；它的規則在單元測試 find-similar.test.tsx）。 */
function tagText(title: string): string {
  return fill(text("search:search.condition.similar"), { title: similarTagTitle(title) });
}

test.describe("find similar papers", () => {
  test("the paper page's button opens find papers with an empty box, the similar tag and results by relevance without that paper", async ({ page, apiMock }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/papers/${NORMAL}`);
    const title = paperPage("normal").paper.title;
    await expect(page.locator("main h1")).toHaveText(title);
    // 主要欄最後一個（原文摘要之後），上面一條髮線。
    await expect(findButton(page)).toBeVisible();
    const order = await page.evaluate(() => {
      const abstract = document.querySelector("[data-block='abstract']")!;
      const similar = document.querySelector("[data-find-similar]")!;
      return {
        after: Boolean(abstract.compareDocumentPosition(similar) & Node.DOCUMENT_POSITION_FOLLOWING),
        inAside: similar.closest("aside") !== null,
        border: getComputedStyle(similar).borderTopWidth,
      };
    });
    expect(order).toEqual({ after: true, inAside: false, border: "1px" });

    apiMock.requests.length = 0;
    await findButton(page).click();
    await expect(page).toHaveURL(new RegExp(`/search\\?similar_to=${NORMAL}$`));
    await expect(page.locator("h1")).toHaveText(text("search:search.page.title"));
    await expect(box(page)).toHaveValue("");
    await expect(tag(page)).toHaveText(tagText(title));
    await expect(page.locator("[data-search-examples]")).toHaveCount(0);

    const expected = expectedRows(`similar_to=${NORMAL}`);
    expect(expected.map((entry) => entry.row.id)).not.toContain(NORMAL);
    await expect(page.locator("[data-result-count]")).toHaveText(fill(text("search:search.results.found"), { count: expected.length }));
    await expect(rows(page).first()).toContainText(expected[0]!.row.title);
    await expect(page.locator("[data-paper-row]", { hasText: LIST_FIXTURES.rows.find((entry) => entry.row.id === NORMAL)!.row.title })).toHaveCount(0);
    await expect(page.getByText(text("search:search.results.byRelevance"), { exact: true })).toBeVisible();
    await expect(page.getByText(text("search:search.results.byYear"), { exact: true })).toHaveCount(0);
    // 「沒有摘要的論文只比對標題…」不接（設計稿沒有相似有結果的狀態，列給 Kevin）。
    await expect(page.locator("[data-title-only]")).toHaveCount(0);
    // 清單只帶 similar_to、不帶 q；標題用論文頁那一份（從論文頁過來，快取裡有），沒有每一列多讀一次。
    await expect.poll(() => listRequests(apiMock.requests).length).toBeGreaterThan(0);
    for (const params of listRequests(apiMock.requests)) {
      expect(params.get("similar_to")).toBe(NORMAL);
      expect(params.has("q")).toBe(false);
    }
    expect(apiMock.requests.filter((request) => request.path.startsWith("/api/v1/papers/"))).toEqual([]);

    // 上一頁回到論文頁。
    await page.goBack();
    await expect(page.locator("main h1")).toHaveText(title);
  });

  test("opened directly: the title is read once from the paper and a long title is cut on the tag", async ({ page, apiMock }) => {
    const id = paperId("long-100");
    const title = paperPage("long-100").paper.title;
    expect([...title].length).toBeGreaterThan(56);
    await openSimilar(page, `similar_to=${id}`);
    await expect(tag(page)).toBeVisible();
    await expect(tag(page)).toHaveText(tagText(title));
    const shown = (await tag(page).textContent())!;
    expect(shown.endsWith("…")).toBe(true);
    expect(title.startsWith(shown.slice(fill(text("search:search.condition.similar"), { title: "" }).length, -1))).toBe(true);
    expect(apiMock.requests.filter((request) => request.path === `/api/v1/papers/${id}`)).toHaveLength(1);
    await expect(rows(page)).toHaveCount(Math.min(expectedRows(`similar_to=${id}`).length, LIST_FIXTURES.clientConfig.paper_list_page_size));
  });

  test("no similar papers: the message bar 'no papers similar enough'", async ({ page, apiMock }) => {
    apiMock.similar = "none";
    await openSimilar(page, `similar_to=${NORMAL}`);
    await expect(similarNone(page)).toHaveText(text("search:search.similar.none"));
    await expect(similarNone(page)).toHaveAttribute("role", "status");
    await expect(tag(page)).toBeVisible();
    await expect(rows(page)).toHaveCount(0);
    await expect(page.locator("[data-result-count]")).toHaveCount(0);
    // 不是搜尋沒找到、也不是篩到 0 篇。
    await expect(page.locator("[data-state='none'], [data-state='zero']")).toHaveCount(0);
  });

  test("no similar papers with filters on is still 'no papers similar enough'", async ({ page, apiMock }) => {
    apiMock.similar = "none";
    await openSimilar(page, `similar_to=${NORMAL}&topic=e_commerce&topic_match=all`);
    await expect(similarNone(page)).toHaveText(text("search:search.similar.none"));
    await expect(page.locator("[data-state='zero']")).toHaveCount(0);
  });

  test("removing the tag drops similar_to and goes back to the start", async ({ page }) => {
    await openSimilar(page, `similar_to=${NORMAL}`);
    await tag(page).getByRole("button", { name: text("search:search.filter.removeCondition") }).click();
    await expect.poll(() => new URL(page.url()).searchParams.has("similar_to")).toBe(false);
    await expect(page.locator("[data-condition='similar']")).toHaveCount(0);
    await expect(page.locator("[data-search-examples]")).toBeVisible();
    await expect(page.locator("[data-state='start']")).toBeVisible();
  });

  test("'clear filters' removes the similar tag together with the filters", async ({ page }) => {
    await openSimilar(page, `similar_to=${NORMAL}&topic=e_commerce`);
    await page.locator("[data-clear-all]:visible").click();
    await expect.poll(() => [...new URL(page.url()).searchParams.keys()]).toEqual([]);
    await expect(page.locator("[data-condition='similar']")).toHaveCount(0);
  });

  test("typing and sending a query drops the similar tag (the API takes one of the two)", async ({ page, apiMock }) => {
    await openSimilar(page, `similar_to=${NORMAL}&topic=e_commerce`);
    await expect(tag(page)).toBeVisible();
    await box(page).fill("trust");
    await box(page).press("Enter");
    await expect.poll(() => new URL(page.url()).searchParams.get("q")).toBe("trust");
    const address = new URL(page.url()).searchParams;
    expect(address.has("similar_to")).toBe(false);
    expect(address.get("topic")).toBe("e_commerce");
    await expect(page.locator("[data-condition='similar']")).toHaveCount(0);
    await expect.poll(() => listRequests(apiMock.requests).at(-1)?.get("q")).toBe("trust");
    expect(listRequests(apiMock.requests).at(-1)!.has("similar_to")).toBe(false);
    // 空著送出不動相似的標籤。
    await openSimilar(page, `similar_to=${NORMAL}`);
    await box(page).press("Enter");
    await expect(tag(page)).toBeVisible();
    expect(new URL(page.url()).searchParams.get("similar_to")).toBe(NORMAL);
  });

  test("an address with both q and similar_to keeps only the query", async ({ page, apiMock }) => {
    await openSimilar(page, `q=trust&similar_to=${NORMAL}`);
    await expect(box(page)).toHaveValue("trust");
    await expect(page.locator("[data-condition='similar']")).toHaveCount(0);
    await expect.poll(() => listRequests(apiMock.requests).length).toBeGreaterThan(0);
    for (const params of listRequests(apiMock.requests)) expect(params.has("similar_to")).toBe(false);
  });

  test("the filters and the scope work together with similar_to", async ({ page, apiMock }) => {
    await openSimilar(page, `similar_to=${NORMAL}&topic=erp&scope=lab`);
    await expect(tag(page)).toBeVisible();
    const expected = expectedRows(`similar_to=${NORMAL}&topic=erp&scope=lab`);
    // 只用篩選不用範圍時比較多：確認範圍真的有作用。
    expect(expectedRows(`similar_to=${NORMAL}&topic=erp`).length).toBeGreaterThanOrEqual(expected.length);
    expect(expected.length).toBeGreaterThan(0);
    await expect(page.locator("[data-result-count]")).toHaveText(fill(text("search:search.results.found"), { count: expected.length }));
    await expect(rows(page)).toHaveCount(expected.length);
    const sent = listRequests(apiMock.requests).at(-1)!;
    expect(sent.get("similar_to")).toBe(NORMAL);
    expect(sent.getAll("topic")).toEqual(["erp"]);
    expect(sent.get("scope")).toBe("lab");
    await expect(page.getByText(text("search:search.results.byRelevance"), { exact: true })).toBeVisible();
  });

  test("the paper is not visible or does not exist (404): the shared not found", async ({ page, apiMock }) => {
    const notFound = text("common:states.notFound.message");
    await openSimilarRaw(page, `similar_to=${paperId("not-found")}`);
    await expect(page.locator("main h1")).toHaveText(notFound);
    await expect(page.locator("h1")).toHaveCount(1);
    await expect(page).toHaveTitle(notFound);
    await expect(page.locator("[data-condition='similar']")).toHaveCount(0);

    // 論文頁讀得到、但清單回 404（後端說「被排除」也是 404）：同一個畫面。後加的 route 先接到清單的請求。
    await page.route(
      (url) => url.pathname === "/api/v1/papers" && url.searchParams.has("similar_to"),
      (route) =>
        route.fulfill({
          status: 404,
          contentType: "application/problem+json",
          body: JSON.stringify({ type: "about:blank", title: "Not Found", status: 404, code: "not_found" }),
        }),
    );
    await openSimilarRaw(page, `similar_to=${NORMAL}`);
    await expect(page.locator("main h1")).toHaveText(notFound);

    // 不是論文 ID：不送請求，同一個畫面。
    apiMock.requests.length = 0;
    await openSimilarRaw(page, "similar_to=not-a-paper");
    await expect(page.locator("main h1")).toHaveText(notFound);
    expect(apiMock.requests.filter((request) => request.path.startsWith("/api/v1/papers"))).toEqual([]);
  });

  test("only the paper is not found (404) while the list is fine: the shared not found", async ({ page, apiMock }) => {
    // 只有讀那一篇回 404，清單照替身正常回（審查 O2）。
    const notFound = text("common:states.notFound.message");
    await page.route(
      (url) => url.pathname === `/api/v1/papers/${NORMAL}`,
      (route) =>
        route.fulfill({
          status: 404,
          contentType: "application/problem+json",
          body: JSON.stringify({ type: "about:blank", title: "Not Found", status: 404, code: "not_found" }),
        }),
    );
    await openSimilarRaw(page, `similar_to=${NORMAL}`);
    await expect(page.locator("main h1")).toHaveText(notFound);
    await expect(page.locator("[data-condition='similar']")).toHaveCount(0);
    // 清單真的有回 200（不是清單的 404 帶出來的）。
    await expect.poll(() => listRequests(apiMock.requests).length).toBeGreaterThan(0);
  });

  test("reading the paper fails (500) while the list is fine: load failed, and trying again reads the paper again", async ({ page }) => {
    let failing = true;
    let reads = 0;
    await page.route(
      (url) => url.pathname === `/api/v1/papers/${NORMAL}`,
      async (route) => {
        reads += 1;
        if (!failing) return route.fallback();
        return route.fulfill({
          status: 500,
          contentType: "application/problem+json",
          body: JSON.stringify({ type: "about:blank", title: "Internal Server Error", status: 500 }),
        });
      },
    );
    await openSimilar(page, `similar_to=${NORMAL}`);
    const error = page.getByRole("alert").filter({ hasText: text("common:states.loadFailed.message") });
    await expect(error).toBeVisible();
    await expect(page.locator("[data-condition='similar']")).toHaveCount(0);
    const before = reads;
    expect(before).toBeGreaterThan(0);
    failing = false;
    await error.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect.poll(() => reads).toBeGreaterThan(before);
    await expect(tag(page)).toHaveText(tagText(paperPage("normal").paper.title));
    await expect(error).toHaveCount(0);
    await expect(rows(page).first()).toBeVisible();
  });

  test("a list without similar_to answering 404 (the API does not) is load failed, not a skeleton", async ({ page }) => {
    // 只有帶 similar_to 的 404 才是「找不到這一頁」；其他 404 照錯誤處理（審查 O1）。
    let failing = true;
    await page.route(
      (url) => url.pathname === "/api/v1/papers" && !url.searchParams.has("similar_to"),
      (route) =>
        failing
          ? route.fulfill({
              status: 404,
              contentType: "application/problem+json",
              body: JSON.stringify({ type: "about:blank", title: "Not Found", status: 404, code: "not_found" }),
            })
          : route.fallback(),
    );
    await openSimilar(page, "topic=e_commerce");
    const error = page.getByRole("alert").filter({ hasText: text("common:states.loadFailed.message") });
    await expect(error).toBeVisible();
    await expect(error.getByRole("button", { name: text("common:states.loadFailed.action") })).toBeVisible();
    await expect(page.locator("main h1")).toHaveText(text("search:search.page.title"));
    failing = false;
    await error.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(rows(page)).toHaveCount(expectedRows("topic=e_commerce").length);
  });

  test("a manually entered paper has no 'find similar papers' button", async ({ page }) => {
    const manual = paperPage("not-applicable");
    expect(manual.paper.origin).toBe("manual");
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/papers/${paperId("not-applicable")}`);
    await expect(page.locator("main h1")).toHaveText(manual.paper.title);
    await expect(findButton(page)).toHaveCount(0);
    await expect(page.locator("[data-find-similar]")).toHaveCount(0);
  });

  test("phone: the button is full width at the end of the main column; the tag fits next to the filter button", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await page.goto(`${member.baseURL}/papers/${NORMAL}`);
    await expect(findButton(page)).toBeVisible();
    const widths = await page.evaluate(() => {
      const button = document.querySelector("[data-find-similar] button")!.getBoundingClientRect();
      const column = document.querySelector("[data-find-similar]")!.getBoundingClientRect();
      return { button: Math.round(button.width), column: Math.round(column.width) };
    });
    expect(widths.button).toBe(widths.column);
    await findButton(page).click();
    await expect(tag(page)).toBeVisible();
    const fits = await page.evaluate(() => {
      const box = document.querySelector("[data-condition='similar']")!.getBoundingClientRect();
      return box.right <= window.innerWidth && document.documentElement.scrollWidth <= window.innerWidth;
    });
    expect(fits).toBe(true);
    // 手機不顯示排序那一句（設計稿；同搜尋）。
    await expect(page.getByText(text("search:search.results.byRelevance"), { exact: true })).toBeHidden();
  });

  test("the demo site's paper pages have no 'find similar papers'", async ({ page }) => {
    // 示範站的既有測試拿 expect-missing/paper.txt 當「示範站不得出現」的防線；之後清單拿掉「找相似論文」時
    // 那道防線會少這一項，所以這裡先明確斷言（既有的 demo-paper.spec.ts 不動；同 3.11、3.12）。
    expect(DEMO_PAPER_PAGES.length).toBeGreaterThan(0);
    for (const path of DEMO_PAPER_PAGES) {
      await page.goto(`${demo.baseURL}${path}`);
      await expect(page.locator("main h1")).toBeVisible();
      await expect(page.getByText(text("paper:paper.similar.open"), { exact: true }), path).toHaveCount(0);
      await expect(page.locator("[data-find-similar]"), path).toHaveCount(0);
    }
  });

  test("demo build has no find similar papers", () => {
    const js = (outDir: string) =>
      readdirSync(`${WEB_ROOT}${outDir}/assets/`)
        .filter((name) => name.endsWith(".js"))
        .map((name) => readFileSync(`${WEB_ROOT}${outDir}/assets/${name}`, "utf-8"))
        .join("\n");
    const memberJs = js("dist");
    const demoJs = js("dist-demo");
    for (const marker of ["data-find-similar"]) {
      expect(memberJs.includes(marker), `member has ${marker}`).toBe(true);
      expect(demoJs.includes(marker), `demo has ${marker}`).toBe(false);
    }
  });
});

/** 打開找論文（不等標題是「找論文」：404 時標題是「找不到這一頁」）。 */
async function openSimilarRaw(page: Page, query: string): Promise<void> {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/search?${query}`);
}

const SHOTS: { name: string; path: string; similar?: "none"; ready: (page: Page) => Promise<void> }[] = [
  {
    name: "results",
    path: `/search?similar_to=${NORMAL}`,
    ready: async (page) => {
      await expect(tag(page)).toBeVisible();
      await expect(rows(page).first()).toBeVisible();
    },
  },
  {
    name: "none",
    path: `/search?similar_to=${NORMAL}`,
    similar: "none",
    ready: async (page) => {
      await expect(tag(page)).toBeVisible();
      await expect(similarNone(page)).toBeVisible();
    },
  },
  {
    name: "paper",
    path: `/papers/${NORMAL}`,
    ready: async (page) => {
      await expect(findButton(page)).toBeVisible();
    },
  },
];

for (const shot of SHOTS) {
  test(`find similar ${shot.name}: screenshots at 1440, 1000 and 500 without horizontal scrolling`, async ({ page, apiMock, browserName }) => {
    if (shot.similar !== undefined) apiMock.similar = shot.similar;
    for (const width of [1440, 1000, 500]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(`${member.baseURL}${shot.path}`);
      await shot.ready(page);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      if (browserName === "chromium") {
        await page.screenshot({ path: `${SCREENSHOT_DIR}find-similar-${shot.name}-${width}.png`, fullPage: true });
      }
    }
  });
}
