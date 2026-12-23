// 系統首頁：三步版（Story 4.5；EXPERIENCE.md 畫面 11、State Patterns「11. 系統首頁」；設計稿 home-member-three-step.html；
// epic-4h TASK「Kevin 2026-12-02 的決定」）。State Patterns 的五種狀態（文獻庫是空的、選的領域沒有最近的論文、載入中時搜尋框可以用、
// 只有失敗的區塊顯示訊息條、本週新增 0 篇）各一個測試；另外：領域選取與取消、第三步只畫有研究問題的那一行、文獻庫有論文時的區塊順序、
// 讀數的連結與不是連結、送出搜尋、品牌與登入後到 /、品牌的「目前這一頁」、找論文的「有摘要」標籤可以移除；三種寬度的整頁截圖（AR-69）。
// 資料是 fixtures/paper-list.json 的假清單與 fixtures/cube.json（自己編的）；預期的篇數用替身同一套規則算，不另寫一份數字。
// 審查後修正（fix1）補：409 換人（讀取、第三步清單、第三步加入）、各區塊 401 只跳一次、重新整理只重讀那一塊、第三步加入後
// 「我的文獻庫」跟著更新而位置不變、研究問題不在找論文與我的文獻庫、文獻庫 4 篇以上、找論文不能自己加「有摘要」、
// 模型文字與查詢字只當純文字、首頁沒有 AR-67 不放的入口。
// Codex 補審後（D-fix3）補：第三步 409 之後、「我是誰」回來之前取消或換領域也不露出上一位的文獻庫；加入後重讀文獻庫失敗時
// 只有那一區顯示訊息條、按「重新整理」恢復；主控台檢查也比對研究問題的原始字。
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

import QUESTIONS from "./fixtures/home-questions.json" with { type: "json" };

import {
  CUBE_FIXTURE,
  EXPECTED_MEMBER_HEADER,
  LIST_FIXTURES,
  MEMBERS,
  PAPER_FIXTURES,
  filterListRows,
  gate,
  libraryOf,
  type ApiMockState,
  type ListFixtureRow,
} from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
/** 2026-12-10 排版修正的新測試用：手機 500 寬、axe 的標籤（同 a11y.spec.ts）。 */
const PHONE_500 = { width: 500, height: 900 };
const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
/** 第一步的六個領域（決定第 7 點；順序照設計稿）。 */
const TOPICS = ["erp", "supply_chain", "e_commerce", "it_project_management", "information_economics", "ai_data_analytics"];
const NUMBER = new Intl.NumberFormat("en-US");
const A = MEMBERS[0]!;
const B = MEMBERS[1]!;

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

function topicName(key: string): string {
  return PAPER_FIXTURES.displayNames.topics.find((topic) => topic.key === key)!.name;
}

/** 替身依這組網址參數會回的列（同 api-mock.ts 的篩選）。 */
function expectedRows(rows: readonly ListFixtureRow[], query: string): ListFixtureRow[] {
  return filterListRows(rows, new URLSearchParams(query))!;
}

/** 計數方塊的收錄、有摘要（同 stats/coverage.ts 的加總）。 */
function cubeTotals(): { total: number; withAbstract: number } {
  const sum = (dim: string) => CUBE_FIXTURE.rows.filter((row) => row.dim === dim).reduce((total, row) => total + row.n, 0);
  return { total: sum("total"), withAbstract: sum("with_abstract") };
}

/** 整頁的 h1「系統首頁」：用無障礙樹找（display:none、aria-hidden 的找不到；審查 G-t2-H5）。 */
const homeHeading = (page: Page) => page.getByRole("heading", { level: 1, name: text("home:home.page.title") });

async function openHome(page: Page, viewport = DESKTOP): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/`);
  await expect(homeHeading(page)).toBeVisible();
}

function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (_, key: string) => String(values[key]));
}

/** 這位成員文獻庫裡的論文 ID（新加入的在前）。 */
const idsOf = (state: ApiMockState, memberId: string) => libraryOf(state, memberId).items.map((record) => record.id);

/** 下一個 `method` 請求（網址以 `prefix` 開頭）帶的預期成員與替身回的狀態（同 library.spec.ts）。 */
function nextAnswer(page: Page, method: string, prefix: string) {
  return page
    .waitForResponse((response) => {
      const url = new URL(response.url());
      return response.request().method() === method && `${url.pathname}${url.search}`.startsWith(prefix);
    })
    .then(async (response) => ({ expected: (await response.request().allHeaders())[EXPECTED_MEMBER_HEADER], status: response.status() }));
}

/** 第 `nth` 次收到符合 `pattern` 的 GET 時，先把登入的人換成乙再交給替身（另一個分頁換成乙登入；同 library.spec.ts 的 H3）。 */
async function switchToBOnGet(page: Page, state: ApiMockState, pattern: RegExp, nth = 1): Promise<void> {
  let seen = 0;
  await page.route(pattern, async (route) => {
    if (route.request().method() === "GET") {
      seen += 1;
      if (seen === nth) state.member = B;
    }
    await route.fallback();
  });
}

/** 這一刻之後收到的 API 請求的路徑（不含查詢字串）。 */
function pathsSince(state: ApiMockState, from: number): string[] {
  return state.requests.slice(from).map((request) => request.path.split("?")[0]!);
}

/** 主控台印出的每一行（測試最後檢查模型文字、查詢字沒有被印出來）。 */
function consoleLines(page: Page): string[] {
  const lines: string[] = [];
  page.on("console", (message) => lines.push(message.text()));
  return lines;
}

const block = (page: Page, name: "search" | "start" | "library" | "data") => page.locator(`[data-home-block='${name}']`);
const chip = (page: Page, key: string) => page.locator(`button[data-topic='${key}']`);
const rows = (page: Page) => block(page, "start").locator("[data-paper-row]");
const box = (page: Page) => page.getByRole("textbox", { name: text("search:search.box.label") });
const errorBar = (scope: ReturnType<Page["locator"]>) => scope.getByRole("alert").filter({ hasText: text("common:states.loadFailed.message") });
const reading = (page: Page, key: "total" | "withAbstract" | "thisWeek") => block(page, "data").locator(`[data-reading='${key}']`);
const readings = (page: Page) => block(page, "data").locator("[data-reading]");

function listRequests(requests: { path: string }[]): URLSearchParams[] {
  return requests.filter((request) => request.path.startsWith("/api/v1/papers?")).map((request) => new URL(request.path, member.baseURL).searchParams);
}

/** ERP 有摘要的列，其中前兩篇有研究問題（第三篇以後沒有）。 */
function withQuestions(state: ApiMockState, questions: string[]): ListFixtureRow[] {
  let given = 0;
  state.listRows = state.listRows.map((entry) => {
    if (!entry.topics.includes("erp") || !entry.row.has_abstract) return { ...entry, row: { ...entry.row, summary_research_question: null } };
    const question = questions[given] ?? null;
    given += 1;
    return { ...entry, row: { ...entry.row, summary_research_question: question } };
  });
  return expectedRows(state.listRows, "topic=erp&has_abstract=true");
}

test.describe("home page", () => {
  test("screen-reader h1, h2 blocks; a library with papers comes before the three steps (decision 4)", async ({ page }) => {
    await openHome(page);
    // h1 只給螢幕報讀器（決定第 10 點）：只有一個、在無障礙樹裡（審查 G-t2-H5）、畫面上 1×1；不在「找論文」那一區裡（審查 O-L4）。
    await expect(page.locator("h1")).toHaveCount(1);
    await expect(homeHeading(page)).toHaveCount(1);
    expect(await homeHeading(page).evaluate((element) => [element.getBoundingClientRect().width, element.getBoundingClientRect().height])).toEqual([1, 1]);
    await expect(block(page, "search").locator("h1")).toHaveCount(0);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    // 「找論文」那一區也有 h2，只給螢幕報讀器（Kevin 2026-12-04 決定 B 乙）：在那一區裡、是那一區的名稱、畫面上 1×1。
    const searchHeading = block(page, "search").getByRole("heading", { level: 2, name: text("search:search.page.title") });
    await expect(searchHeading).toHaveCount(1);
    expect(await searchHeading.evaluate((element) => [element.getBoundingClientRect().width, element.getBoundingClientRect().height])).toEqual([1, 1]);
    await expect(page.getByRole("region", { name: text("search:search.page.title") })).toHaveAttribute("data-home-block", "search");
    await expect(page.locator("main h2")).toHaveText([
      text("search:search.page.title"),
      text("home:home.library.title"),
      `${text("home:home.start.titleLead")}${text("home:home.start.titleRest")}`,
      text("home:home.data.title"),
    ]);
    // 文獻庫：篇數連到 /library、「看全部」、最近加入（期刊縮寫 · 年份）。
    const library = block(page, "library");
    await expect(library.locator("[data-library-count] a")).toHaveText("2");
    await expect(library.locator("[data-library-count] a")).toHaveAttribute("href", "/library");
    await expect(library.getByRole("link", { name: text("home:home.library.seeAll") })).toHaveAttribute("href", "/library");
    // 最近加入的第一篇是假清單裡第一個 personal 的那一篇（I&O、2026）：期刊寫縮寫（設計稿；I&O 不是代號轉大寫）。
    const newest = LIST_FIXTURES.rows.find((entry) => entry.personal)!.row;
    expect(newest.journal).toBe("io");
    await expect(library.locator("[data-library-row]").first().locator("p").last()).toHaveText(`I&O · ${newest.publication_year}`);
  });

  test("empty: the library has no papers, so one sentence, the upload zone (Story 6.11) and the steps come first (decision 3)", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await openHome(page);
    const library = block(page, "library");
    await expect(library.locator("[data-library-empty]")).toHaveText(text("home:home.library.empty"));
    await expect(library.getByRole("link")).toHaveCount(1);
    await expect(library.getByRole("link", { name: text("home:home.library.drop"), exact: true })).toHaveAttribute("href", "/upload");
    await expect(library.locator("[data-library-count]")).toHaveCount(0);
    await expect(page.locator("main h2")).toHaveText([
      text("search:search.page.title"),
      `${text("home:home.start.titleLead")}${text("home:home.start.titleRest")}`,
      text("home:home.library.title"),
      text("home:home.data.title"),
    ]);
  });

  test("step 1: six topics, one at a time, pressing again cancels; step 3 is dimmed until one is picked", async ({ page, apiMock }) => {
    await openHome(page);
    const start = block(page, "start");
    await expect(start.locator("button[data-topic]")).toHaveText(TOPICS.map(topicName));
    await expect(start.locator("[data-step='3']")).toHaveAttribute("data-dim", "true");
    await expect(rows(page)).toHaveCount(0);

    await chip(page, "erp").click();
    await expect(chip(page, "erp")).toHaveAttribute("aria-pressed", "true");
    await expect(start.locator("[data-step='3']")).not.toHaveAttribute("data-dim", "true");
    const erp = expectedRows(apiMock.listRows, "topic=erp&has_abstract=true");
    await expect(rows(page)).toHaveCount(erp.length);
    const sent = listRequests(apiMock.requests).find((query) => query.get("topic") === "erp")!;
    expect(sent.get("has_abstract")).toBe("true");

    // 換一個：只有一個是選的；超過 5 篇只列前 5 篇。
    await chip(page, "e_commerce").click();
    await expect(chip(page, "erp")).toHaveAttribute("aria-pressed", "false");
    await expect(chip(page, "e_commerce")).toHaveAttribute("aria-pressed", "true");
    expect(expectedRows(apiMock.listRows, "topic=e_commerce&has_abstract=true").length).toBeGreaterThan(5);
    await expect(rows(page)).toHaveCount(5);

    // 再點一次取消：第三步只剩標題、暗一階。
    await chip(page, "e_commerce").click();
    await expect(chip(page, "e_commerce")).toHaveAttribute("aria-pressed", "false");
    await expect(rows(page)).toHaveCount(0);
    await expect(start.locator("[data-step='3']")).toHaveAttribute("data-dim", "true");
  });

  test("step 3: only rows with a research question draw the AI line, as plain text (decision 2)", async ({ page, apiMock }) => {
    const erp = withQuestions(apiMock, [QUESTIONS.markdown, QUESTIONS.html, QUESTIONS.symbols]);
    expect(erp.length).toBeGreaterThan(3);
    const logged = consoleLines(page);
    await openHome(page);
    const before = apiMock.requests.length;
    await chip(page, "erp").click();
    await expect(rows(page)).toHaveCount(erp.length);
    const questions = rows(page).locator("[data-research-question]");
    await expect(questions).toHaveCount(3);
    await expect(rows(page).nth(0).locator("[data-research-question]")).toContainText(text("ai:ai.badge.short"));
    await expect(rows(page).nth(0).locator("[data-ai-text]")).toHaveText(QUESTIONS.markdownPlain);
    // 模型的文字裡的 HTML 不變成元素：標籤整個丟掉（AiText 的 skipHtml），剩下的字是純文字、沒有子元素（審查 G-s2-3）。
    await expect(rows(page).locator("img")).toHaveCount(0);
    await expect(rows(page).nth(1).locator("[data-ai-text]")).toHaveText(QUESTIONS.htmlPlain);
    await expect(rows(page).nth(1).locator("[data-ai-text] *")).toHaveCount(0);
    // 不是標籤的 <、&、# 原樣顯示，也沒有子元素。
    await expect(rows(page).nth(2).locator("[data-ai-text]")).toHaveText(QUESTIONS.symbols);
    await expect(rows(page).nth(2).locator("[data-ai-text] *")).toHaveCount(0);
    // 主控台沒有印出研究問題：原始的字（帶 ** 的）與顯示出來的字都不行（D 補審 #13a）。
    for (const question of [QUESTIONS.markdown, QUESTIONS.html, QUESTIONS.htmlPlain, QUESTIONS.symbols, QUESTIONS.markdownPlain]) {
      expect(logged.filter((line) => line.includes(question))).toEqual([]);
    }
    // 展開第三步只讀清單，不為每篇另外讀論文頁（決定第 1 點；審查 G-t2-M1）。
    expect(pathsSince(apiMock, before).filter((path) => path.startsWith("/api/v1/papers/"))).toEqual([]);
    for (let index = 3; index < erp.length; index += 1) {
      await expect(rows(page).nth(index).locator("[data-research-question]")).toHaveCount(0);
    }
    // 每列：標題連到論文頁、期刊全名、「加入我的文獻庫」與「開啟全文」。
    const first = rows(page).first();
    await expect(first.getByRole("link", { name: erp[0]!.row.title })).toHaveAttribute("href", `/papers/${erp[0]!.row.id}`);
    const journal = PAPER_FIXTURES.displayNames.journals.find((entry) => entry.key === erp[0]!.row.journal)!.name;
    await expect(first).toContainText(journal);
    await expect(first.locator("[data-library='add']")).toBeVisible();
    await expect(first.locator("[data-open-full-text]")).toHaveAttribute("href", erp[0]!.row.doi_url!);
  });

  test("the research question line is only on the home page: not in search or my library (decision 2)", async ({ page, apiMock }) => {
    const erp = withQuestions(apiMock, [QUESTIONS.markdown]);
    const target = erp[0]!.row;
    expect(target.summary_research_question).toBe(QUESTIONS.markdown);
    apiMock.libraryIds = [target.id];
    await page.setViewportSize(DESKTOP);
    // 找論文：同一組條件（領域＋有摘要），先確認那一篇在畫面上，再看沒有研究問題那一行（審查 G-t2-H1）。
    await page.goto(`${member.baseURL}/search?topic=erp&has_abstract=true`);
    await expect(page.locator(`[data-paper-row='${target.id}']`).getByRole("link", { name: target.title })).toBeVisible();
    await expect(page.locator("[data-research-question]")).toHaveCount(0);
    await expect(page.getByText(QUESTIONS.markdownPlain)).toHaveCount(0);
    // 我的文獻庫：那一篇在文獻庫裡。
    await page.goto(`${member.baseURL}/library`);
    await expect(page.getByRole("link", { name: target.title }).first()).toBeVisible();
    await expect(page.locator("[data-research-question]")).toHaveCount(0);
    await expect(page.getByText(QUESTIONS.markdownPlain)).toHaveCount(0);
  });

  test("empty: the picked topic has no recent papers with an abstract, with a link to all its papers (decision 5)", async ({ page, apiMock }) => {
    apiMock.listRows = apiMock.listRows.filter((entry) => !(entry.topics.includes("erp") && entry.row.has_abstract));
    await openHome(page);
    await chip(page, "erp").click();
    const none = block(page, "start").locator("[data-topic-none]");
    await expect(none).toHaveText(text("home:home.topic.none") + text("home:home.topic.toSearch"));
    const link = none.getByRole("link", { name: text("home:home.topic.toSearch") });
    await expect(link).toHaveAttribute("href", "/search?topic=erp");
    await link.click();
    await expect(page).toHaveURL(`${member.baseURL}/search?topic=erp`);
  });

  test("loading: each block shows its own skeleton and the search box already works", async ({ page, apiMock }) => {
    const [namesGate, releaseNames] = gate();
    const [libraryGate, releaseLibrary] = gate();
    const [cubeGate, releaseCube] = gate();
    apiMock.namesGate = namesGate;
    apiMock.libraryGate = libraryGate;
    apiMock.cubeGate = cubeGate;
    // 中途失敗也放行擋著的回應（審查 G-t2-M3）。
    try {
      await openHome(page);
      for (const name of ["start", "library", "data"] as const) {
        await expect(block(page, name).locator("[data-state='loading']")).toBeVisible();
      }
      await expect(block(page, "search").locator("[data-search-example]")).toHaveCount(3);
      await box(page).fill("trust");
      await box(page).press("Enter");
      await expect(page).toHaveURL(`${member.baseURL}/search?q=trust`);
    } finally {
      releaseNames();
      releaseLibrary();
      releaseCube();
    }
  });

  test("error: only the failed block shows the message bar, and retrying it reloads only that block", async ({ page, apiMock }) => {
    apiMock.library = "failed";
    await openHome(page);
    await expect(errorBar(block(page, "library"))).toBeVisible();
    await expect(errorBar(block(page, "start"))).toHaveCount(0);
    await expect(errorBar(block(page, "data"))).toHaveCount(0);
    await expect(block(page, "start").locator("button[data-topic]")).toHaveCount(6);
    await expect(reading(page, "total").locator("[data-reading-number]")).toBeVisible();
    // 還不知道文獻庫有沒有論文：照空的排（三步在上面；第一個 h2 是「找論文」那一區只給螢幕報讀器的標題）。
    await expect(page.locator("main h2").nth(1)).toHaveText(`${text("home:home.start.titleLead")}${text("home:home.start.titleRest")}`);
    // 「重新整理」只重讀那一塊：前後比較送出的請求，只多一個文獻庫的讀取（審查 O-M5）。
    apiMock.library = "ok";
    let before = apiMock.requests.length;
    await block(page, "library").getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/library"]);

    apiMock.cube = "failed";
    await openHome(page);
    await expect(errorBar(block(page, "data"))).toBeVisible();
    await expect(errorBar(block(page, "library"))).toHaveCount(0);
    await expect(errorBar(block(page, "start"))).toHaveCount(0);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    apiMock.cube = "ok";
    before = apiMock.requests.length;
    await block(page, "data").getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/cube"]);
  });

  test("error: step 3's list fails after a topic is picked; only step 3 shows the bar and retrying reads only the list", async ({ page, apiMock }) => {
    await openHome(page);
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    apiMock.list = "failed";
    await chip(page, "erp").click();
    const step3 = block(page, "start").locator("[data-step='3']");
    await expect(errorBar(step3)).toBeVisible();
    await expect(errorBar(block(page, "start"))).toHaveCount(1);
    await expect(block(page, "start").locator("button[data-topic]")).toHaveCount(6);
    await expect(chip(page, "erp")).toHaveAttribute("aria-pressed", "true");
    await expect(errorBar(block(page, "library"))).toHaveCount(0);
    await expect(errorBar(block(page, "data"))).toHaveCount(0);
    apiMock.list = "ok";
    const before = apiMock.requests.length;
    await step3.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(rows(page)).toHaveCount(expectedRows(apiMock.listRows, "topic=erp&has_abstract=true").length);
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/papers"]);
  });

  test("error: the display names fail; only the three steps show the bar and retrying reads only the names", async ({ page, apiMock }) => {
    apiMock.displayNames = "failed";
    await openHome(page);
    await expect(errorBar(block(page, "start"))).toBeVisible();
    await expect(block(page, "start").locator("button[data-topic]")).toHaveCount(0);
    await expect(errorBar(block(page, "library"))).toHaveCount(0);
    await expect(errorBar(block(page, "data"))).toHaveCount(0);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    apiMock.displayNames = "ok";
    const before = apiMock.requests.length;
    await block(page, "start").getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(block(page, "start").locator("button[data-topic]")).toHaveText(TOPICS.map(topicName));
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/display-names"]);
  });

  test("error: the counts are read but cannot be worked out (no snapshot); retrying really reads the counts again (O-M1)", async ({ page, apiMock }) => {
    apiMock.cubeBody = { ...CUBE_FIXTURE, snapshot: null };
    await openHome(page);
    await expect(errorBar(block(page, "data"))).toBeVisible();
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    apiMock.cubeBody = CUBE_FIXTURE;
    const before = apiMock.requests.length;
    await block(page, "data").getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    await expect(errorBar(block(page, "data"))).toHaveCount(0);
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/cube"]);
  });

  test("readings: total is not a link; with-abstract and this-week link to search with the condition (decision 6)", async ({ page, apiMock }) => {
    const { total, withAbstract } = cubeTotals();
    const week = expectedRows(apiMock.listRows, "this_week=true").length;
    expect(week).toBeGreaterThan(0);
    await openHome(page);
    await expect(reading(page, "total").locator("[data-reading-number]")).toHaveText(NUMBER.format(total));
    await expect(reading(page, "total").getByRole("link")).toHaveCount(0);
    await expect(reading(page, "withAbstract").getByRole("link")).toHaveText(NUMBER.format(withAbstract));
    await expect(reading(page, "withAbstract").getByRole("link")).toHaveAttribute("href", "/search?has_abstract=true");
    await expect(reading(page, "thisWeek").getByRole("link")).toHaveText(NUMBER.format(week));
    await expect(reading(page, "thisWeek").getByRole("link")).toHaveAttribute("href", "/search?this_week=true");
    // 資料日期列在首頁不是連結（EXPERIENCE「資料日期列」）：用角色找連結、看日期的字（審查 G-t2-L1）。
    const date = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei" }).format(new Date(CUBE_FIXTURE.snapshot!.as_of));
    const dateBar = block(page, "data").locator("[data-data-date]");
    await expect(dateBar).toContainText(fill(text("common:dataDate.bar.asOf"), { date }));
    await expect(dateBar.getByRole("link")).toHaveCount(0);
    await reading(page, "withAbstract").getByRole("link").click();
    await expect(page).toHaveURL(`${member.baseURL}/search?has_abstract=true`);
    await expect(page.locator("[data-condition='has_abstract']").filter({ visible: true })).toHaveText(text("search:search.condition.hasAbstract"));
  });

  test("this week 0: the 0 is plain text, not a link (decision 5)", async ({ page, apiMock }) => {
    apiMock.listRows = apiMock.listRows.map((entry) => ({ ...entry, this_week: false }));
    await openHome(page);
    await expect(reading(page, "thisWeek").locator("[data-reading-number]")).toHaveText("0");
    await expect(reading(page, "thisWeek")).toContainText(text("home:home.data.unit"));
    await expect(reading(page, "thisWeek").getByRole("link")).toHaveCount(0);
  });

  test("search: submitting and the examples go to /search?q=…; an empty box goes nowhere", async ({ page }) => {
    await openHome(page);
    await box(page).press("Enter");
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await box(page).fill("  algorithm trust ");
    await box(page).press("Enter");
    await expect(page).toHaveURL(`${member.baseURL}/search?q=algorithm+trust`);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(text("search:search.page.title"));

    await openHome(page);
    const example = text("search:search.example.erp");
    await page.locator("[data-search-example]").filter({ hasText: example }).click();
    await expect.poll(() => new URL(page.url()).searchParams.get("q")).toBe(example);
    expect(new URL(page.url()).pathname).toBe("/search");
  });

  test("phone: the shorter placeholder with the hint below the box", async ({ page }) => {
    await openHome(page, PHONE);
    await expect(box(page)).toHaveAttribute("placeholder", text("search:search.box.placeholder"));
    await expect(block(page, "search").getByText(text("home:home.search.hint"), { exact: true })).toBeVisible();
    await page.setViewportSize(DESKTOP);
    await expect(box(page)).toHaveAttribute("placeholder", text("home:home.search.placeholder"));
    await expect(block(page, "search").getByText(text("home:home.search.hint"), { exact: true })).toBeHidden();
  });

  // 確認意見 C-L2：「最近加入」的標題連結是行內的（設計稿的文字寬），可點範圍是字的內容區加上下各 10px；
  // 390 寬（18px）量到每一行剛好 44px。每一行都要至少 44px（ADR-0037），整個連結的框也是。
  test("phone: each line of a recently added title link is at least 44px tall to tap (ADR-0037)", async ({ page }) => {
    await openHome(page, PHONE);
    const links = block(page, "library").locator("[data-library-row] a");
    await expect(links.first()).toBeVisible();
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
    expect(await links.count()).toBeGreaterThan(0);
    for (const link of await links.all()) {
      expect((await link.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      const lines = await link.evaluate((element) => Array.from(element.getClientRects(), (rect) => rect.height));
      expect(lines.length).toBeGreaterThan(0);
      for (const height of lines) expect(height).toBeGreaterThanOrEqual(44);
    }
  });

  test("brand goes to / and is the current page only on /", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search`);
    const brand = page.locator("header").getByRole("link").first();
    await expect(brand).toHaveAttribute("href", "/");
    await expect(brand).not.toHaveAttribute("aria-current", "page");
    await brand.click();
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await expect(homeHeading(page)).toBeVisible();
    await expect(brand).toHaveAttribute("aria-current", "page");
    // 導覽列的「找論文」在首頁不是目前頁。
    await expect(page.locator("header").getByRole("link", { name: text("nav:nav.links.search") })).not.toHaveAttribute("aria-current", "page");
  });

  test("signing in lands on the home page", async ({ page, apiMock }) => {
    apiMock.member = null;
    await page.goto(`${member.baseURL}/login`);
    await page.getByRole("button", { name: text("login:login.button.idle") }).click();
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await expect(homeHeading(page)).toBeVisible();
  });

  test("search: a query with <, & and # goes to /search?q=… encoded, shows as typed, and is not logged", async ({ page }) => {
    const logged = consoleLines(page);
    const query = "a<b & c#d";
    await openHome(page);
    await box(page).fill(query);
    await box(page).press("Enter");
    await expect(page).toHaveURL(/\/search\?/);
    const url = new URL(page.url());
    expect(url.searchParams.get("q")).toBe(query);
    // 網址裡是編碼過的（# 沒有變成網址的片段、& 沒有切開參數）。
    expect(url.hash).toBe("");
    expect([...url.searchParams.keys()]).toEqual(["q"]);
    await expect(box(page)).toHaveValue(query);
    expect(logged.filter((line) => line.includes(query))).toEqual([]);
  });

  test("a long unbroken research question does not make the page scroll sideways (O-L1)", async ({ page, apiMock }) => {
    withQuestions(apiMock, [QUESTIONS.longWord]);
    for (const viewport of [DESKTOP, PHONE]) {
      await openHome(page, viewport);
      await chip(page, "erp").click();
      await expect(rows(page).nth(0).locator("[data-ai-text]")).toHaveText(QUESTIONS.longWord);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    }
  });

  test("no way in to what AR-67 leaves out: ask, relation ranking; the empty library adds the upload page; the three steps add only the link to the trend page", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await openHome(page);
    await chip(page, "erp").click();
    await expect(rows(page).first()).toBeVisible();
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    await expect(page.locator("[data-step]")).toHaveCount(3);
    await expect(block(page, "start").locator("[data-step='2']").getByRole("link", { name: text("home:home.trend.seeAll"), exact: true })).toBeVisible();
    // 首頁主要區域的每一個連結只到找論文、我的文獻庫、論文頁、全文（DOI），與選的那個領域的趨勢頁（Story 9.6；剛好一個）。
    const hrefs = await page.locator("main a[href]").evaluateAll((links) => links.map((link) => link.getAttribute("href") ?? ""));
    expect(hrefs.length).toBeGreaterThan(0);
    expect(hrefs.filter((href) => href.startsWith("/trend"))).toEqual(["/trend?topic=erp"]);
    const allowed = /^(\/search(\?.*)?|\/library|\/upload|\/papers\/[0-9a-f-]+|\/trend\?topic=erp|https:\/\/doi\.org\/.+)$/;
    expect(hrefs.filter((href) => !allowed.test(href))).toEqual([]);
  });

  test("library with more than 3 papers: the count is the total, only the 3 newest are listed, titles link to the paper page", async ({ page, apiMock }) => {
    const ids = LIST_FIXTURES.rows.slice(0, 5).map((entry) => entry.row.id);
    apiMock.libraryIds = ids;
    await openHome(page);
    const library = block(page, "library");
    await expect(library.locator("[data-library-count] a")).toHaveText("5");
    await expect(library.locator("[data-library-row]")).toHaveCount(3);
    for (const [index, id] of ids.slice(0, 3).entries()) {
      const title = LIST_FIXTURES.rows.find((entry) => entry.row.id === id)!.row.title;
      await expect(library.locator("[data-library-row]").nth(index).getByRole("link", { name: title })).toHaveAttribute("href", `/papers/${id}`);
    }
  });

  test("step 3 add and remove: the PUT carries the member, the row turns 'added', my library follows and stays where it was (O-H1)", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await openHome(page);
    const library = block(page, "library");
    await expect(library.locator("[data-library-empty]")).toBeVisible();
    const steps = `${text("home:home.start.titleLead")}${text("home:home.start.titleRest")}`;
    const order = [text("search:search.page.title"), steps, text("home:home.library.title"), text("home:home.data.title")];
    await expect(page.locator("main h2")).toHaveText(order);
    await chip(page, "erp").click();
    const target = expectedRows(apiMock.listRows, "topic=erp&has_abstract=true")[0]!.row;
    const row = block(page, "start").locator(`[data-paper-row='${target.id}']`);
    const added = nextAnswer(page, "PUT", "/api/v1/library/");
    await row.locator("[data-library='add']").click();
    expect(await added).toEqual({ expected: A.member_id, status: 200 });
    await expect(row.locator("[data-library='added']")).toBeVisible();
    expect(idsOf(apiMock, A.member_id)).toEqual([target.id]);
    // 「我的文獻庫」跟著更新：篇數、最近加入那一篇；位置不變（第一次讀到時是空的，排在三步下面）。
    await expect(library.locator("[data-library-count] a")).toHaveText("1");
    await expect(library.locator("[data-library-row]")).toHaveCount(1);
    await expect(library.locator("[data-library-row]").getByRole("link", { name: target.title })).toHaveAttribute("href", `/papers/${target.id}`);
    await expect(page.locator("main h2")).toHaveText(order);

    // 移出：又回到空的那一句，位置還是不變。
    const removed = nextAnswer(page, "DELETE", "/api/v1/library/");
    await row.locator("[data-library='remove']").click();
    expect((await removed).expected).toBe(A.member_id);
    await expect(row.locator("[data-library='add']")).toBeVisible();
    await expect(library.locator("[data-library-empty]")).toHaveText(text("home:home.library.empty"));
    await expect(library.locator("[data-library-row]")).toHaveCount(0);
    await expect(page.locator("main h2")).toHaveText(order);
  });

  // epic-6g PR 6 第 1 輪修正 W6：首頁第三步是另一種列，移出被擋（409）時照舊只退回按鈕、不寫原因。
  test("step 3 remove refused (409, my own PDF): the row goes back to 'added' and no reason is written", async ({ page, apiMock }) => {
    const target = expectedRows(apiMock.listRows, "topic=erp&has_abstract=true")[0]!.row;
    apiMock.libraryIds = [target.id];
    apiMock.myPdf.refuseRemove[target.id] = "library_item_has_pdf";
    await openHome(page);
    await chip(page, "erp").click();
    const row = block(page, "start").locator(`[data-paper-row='${target.id}']`);
    const before = await row.innerText();
    const answered = nextAnswer(page, "DELETE", "/api/v1/library/");
    await row.locator("[data-library='remove']").click();
    expect((await answered).status).toBe(409);
    await expect(row.locator("[data-library='remove']")).toBeFocused();
    expect(await row.innerText()).toBe(before);
    await expect(page.locator("[data-library-why]")).toHaveCount(0);
  });

  // D 補審 #4：react-query 重讀失敗時留著上一次的資料（空的），不能一邊「已加入」一邊「還沒有論文」、又沒有「重新整理」。
  test("step 3 add succeeds but re-reading my library fails: only my library shows the bar, and retrying it shows the new count", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await openHome(page);
    const library = block(page, "library");
    await expect(library.locator("[data-library-empty]")).toBeVisible();
    await chip(page, "erp").click();
    const erp = expectedRows(apiMock.listRows, "topic=erp&has_abstract=true");
    await expect(rows(page)).toHaveCount(erp.length);
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    const target = erp[0]!.row;
    const row = block(page, "start").locator(`[data-paper-row='${target.id}']`);
    apiMock.library = "failed";
    const added = nextAnswer(page, "PUT", "/api/v1/library/");
    const reread = nextAnswer(page, "GET", "/api/v1/library");
    const listReread = nextAnswer(page, "GET", "/api/v1/papers?");
    await row.locator("[data-library='add']").click();
    expect(await added).toEqual({ expected: A.member_id, status: 200 });
    expect(await reread).toEqual({ expected: A.member_id, status: 500 });
    expect((await listReread).status).toBe(200);
    await expect(row.locator("[data-library='added']")).toBeVisible();
    // 只有「我的文獻庫」有訊息條：不留空的那一句、也沒有篇數；三步與資料現況照舊。
    await expect(errorBar(library)).toBeVisible();
    await expect(library.locator("[data-library-empty]")).toHaveCount(0);
    await expect(library.locator("[data-library-count]")).toHaveCount(0);
    await expect(errorBar(block(page, "start"))).toHaveCount(0);
    await expect(errorBar(block(page, "data"))).toHaveCount(0);
    await expect(rows(page)).toHaveCount(erp.length);
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    // 「重新整理」只重讀這一區，讀到之後是新的篇數與最近加入。
    apiMock.library = "ok";
    const before = apiMock.requests.length;
    await library.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(library.locator("[data-library-count] a")).toHaveText("1");
    await expect(library.locator("[data-library-row]")).toHaveCount(1);
    await expect(library.locator("[data-library-row]").getByRole("link", { name: target.title })).toHaveAttribute("href", `/papers/${target.id}`);
    await expect(errorBar(library)).toHaveCount(0);
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/library"]);
  });
});

// 登入過期（401）：五個讀取（文獻庫、第三步清單、顯示名稱、計數方塊、本週新增）任一個回 401 → 回登入頁、帶 next=/ 與 expired，
// 而且只跳一次（審查 O-M4）。第三步清單要先點領域；本週新增和第三步是同一個端點，所以清單一開始就回 401 的是本週新增。
const EXPIRED: { name: string; setup: (state: ApiMockState) => void; afterLoad?: (page: Page, state: ApiMockState) => Promise<void> }[] = [
  { name: "library", setup: (state) => void (state.library = "expired") },
  {
    name: "list (step 3)",
    setup: () => {},
    afterLoad: async (page, state) => {
      await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
      state.list = "expired";
      await chip(page, "erp").click();
    },
  },
  { name: "displayNames", setup: (state) => void (state.displayNames = "expired") },
  { name: "cube", setup: (state) => void (state.cube = "expired") },
  { name: "this week", setup: (state) => void (state.list = "expired") },
];

test.describe("home page: an expired login", () => {
  for (const expired of EXPIRED) {
    test(`${expired.name} answers 401: back to the login page with next=/ and expired, only once`, async ({ page, apiMock }) => {
      // 數「換到登入頁」寫進瀏覽器歷史紀錄幾次（站內換頁走 history 的 pushState／replaceState；同一個網址換兩次也數得到）。
      await page.addInitScript(() => {
        const jumps = window as unknown as { loginJumps?: number };
        for (const name of ["pushState", "replaceState"] as const) {
          const original = history[name].bind(history);
          history[name] = (data: unknown, unused: string, url?: string | URL | null) => {
            if (url !== undefined && url !== null && new URL(url, location.href).pathname === "/login") jumps.loginJumps = (jumps.loginJumps ?? 0) + 1;
            original(data, unused, url);
          };
        }
      });
      expired.setup(apiMock);
      await page.setViewportSize(DESKTOP);
      await page.goto(`${member.baseURL}/`);
      await expired.afterLoad?.(page, apiMock);
      await expect(page).toHaveURL(`${member.baseURL}/login?next=%2F&expired=true`);
      await expect(page.locator("[data-login-note='expired']")).toBeVisible();
      await expect(page.getByRole("button", { name: text("login:login.button.idle") })).toBeVisible();
      expect(await page.evaluate(() => (window as unknown as { loginJumps?: number }).loginJumps)).toBe(1);
      await expect(page).toHaveURL(`${member.baseURL}/login?next=%2F&expired=true`);
    });
  }
});

// 換人（ADR-0055）：另一個分頁換成乙登入之後，首頁成員專屬的讀取與寫入帶的是甲，替身回 409；畫面換成乙的資料、不顯示甲的，
// 乙的文獻庫不變（審查 O-M3）。換人還沒處理完時「我的文獻庫」與第三步都是骨架（審查 G-s1-H）。
test.describe("home page: another tab signs in as someone else (409, ADR-0055)", () => {
  const ROWS = LIST_FIXTURES.rows;
  const libraryRow = (page: Page, id: string) => block(page, "library").locator(`[data-library-row='${id}']`);

  test("my library is read as A after B signed in: refused; the page becomes B's and never shows A's papers", async ({ page, apiMock: state }) => {
    const aIds = idsOf(state, A.member_id);
    expect(aIds.length).toBeGreaterThan(0);
    const bOnly = ROWS.find((entry) => !aIds.includes(entry.row.id))!.row.id;
    libraryOf(state, B.member_id).items = [{ id: bOnly, addedAt: "2026-11-01T00:00:00.000Z" }];
    await switchToBOnGet(page, state, /\/api\/v1\/library(\?|$)/);
    const read = nextAnswer(page, "GET", "/api/v1/library");
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    expect(await read).toEqual({ expected: A.member_id, status: 409 });
    await expect(libraryRow(page, bOnly)).toBeVisible();
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(1);
    await expect(block(page, "library").locator("[data-library-count] a")).toHaveText("1");
    for (const id of aIds) await expect(libraryRow(page, id)).toHaveCount(0);
    expect(idsOf(state, B.member_id)).toEqual([bOnly]);
  });

  test("step 3's list is read as A after B signed in: refused; until the swap is done my library is a skeleton, then the page becomes B's", async ({ page, apiMock: state }) => {
    const aIds = idsOf(state, A.member_id);
    const bOnly = ROWS.find((entry) => !aIds.includes(entry.row.id))!.row.id;
    libraryOf(state, B.member_id).items = [{ id: bOnly, addedAt: "2026-11-01T00:00:00.000Z" }];
    await openHome(page);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(aIds.length);
    state.member = B;
    // 換人流程先問「我是誰」：擋著，看換人還沒處理完時的畫面。
    const [meGate, releaseMe] = gate();
    state.meGate = meGate;
    const meAsked = state.requests.filter((request) => request.path === "/api/v1/me").length;
    const read = nextAnswer(page, "GET", "/api/v1/papers?");
    await chip(page, "erp").click();
    expect(await read).toEqual({ expected: A.member_id, status: 409 });
    await expect.poll(() => state.requests.filter((request) => request.path === "/api/v1/me").length).toBeGreaterThan(meAsked);
    // 換人還沒處理完：甲的文獻庫不留在畫面上（骨架），第三步也是骨架。
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(0);
    await expect(block(page, "library").locator("[data-library-count]")).toHaveCount(0);
    await expect(block(page, "library").locator("[data-state='loading']")).toBeVisible();
    await expect(rows(page)).toHaveCount(0);
    state.meGate = null;
    releaseMe();
    await expect(libraryRow(page, bOnly)).toBeVisible();
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(1);
    for (const id of aIds) await expect(libraryRow(page, id)).toHaveCount(0);
    expect(idsOf(state, B.member_id)).toEqual([bOnly]);
  });

  test("step 3 add after B signed in: refused with 409, nothing goes into B's library, the page becomes B's", async ({ page, apiMock: state }) => {
    const aIds = idsOf(state, A.member_id);
    const erp = expectedRows(state.listRows, "topic=erp&has_abstract=true");
    const target = erp.find((entry) => !aIds.includes(entry.row.id))!.row.id;
    const bOnly = ROWS.find((entry) => !aIds.includes(entry.row.id) && entry.row.id !== target)!.row.id;
    libraryOf(state, B.member_id).items = [{ id: bOnly, addedAt: "2026-11-01T00:00:00.000Z" }];
    await openHome(page);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(aIds.length);
    await chip(page, "erp").click();
    await expect(rows(page)).toHaveCount(erp.length);
    state.member = B;
    const write = nextAnswer(page, "PUT", "/api/v1/library/");
    await block(page, "start").locator(`[data-paper-row='${target}'] [data-library='add']`).click();
    expect(await write).toEqual({ expected: A.member_id, status: 409 });
    await expect(libraryRow(page, bOnly)).toBeVisible();
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(1);
    for (const id of aIds) await expect(libraryRow(page, id)).toHaveCount(0);
    expect(idsOf(state, B.member_id)).toEqual([bOnly]);
    expect(idsOf(state, A.member_id)).toEqual(aIds);
  });

  // 確認意見 C-M1：第三步的列是甲讀到的、清單本身不會 409；只有加入成功後重讀文獻庫時才 409。換人還沒處理完時第三步也要是骨架
  // （只拿掉 TopicRows 的「switching 時畫骨架」那一句，這條會紅）。
  test("step 3 add succeeds as A, then re-reading my library is refused (B signed in): until the swap is done step 3 is a skeleton too", async ({ page, apiMock: state }) => {
    const aIds = idsOf(state, A.member_id);
    const erp = expectedRows(state.listRows, "topic=erp&has_abstract=true");
    const target = erp.find((entry) => !aIds.includes(entry.row.id))!.row.id;
    const bOnly = ROWS.find((entry) => !aIds.includes(entry.row.id) && entry.row.id !== target)!.row.id;
    libraryOf(state, B.member_id).items = [{ id: bOnly, addedAt: "2026-11-01T00:00:00.000Z" }];
    await openHome(page);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(aIds.length);
    await chip(page, "erp").click();
    await expect(rows(page)).toHaveCount(erp.length);
    // 這之後第一次讀文獻庫（加入成功後的重讀）時換成乙；換人流程先問「我是誰」：擋著，看換人還沒處理完時的畫面。
    await switchToBOnGet(page, state, /\/api\/v1\/library(\?|$)/);
    const [meGate, releaseMe] = gate();
    state.meGate = meGate;
    const meAsked = state.requests.filter((request) => request.path === "/api/v1/me").length;
    const write = nextAnswer(page, "PUT", "/api/v1/library/");
    const reread = nextAnswer(page, "GET", "/api/v1/library");
    await block(page, "start").locator(`[data-paper-row='${target}'] [data-library='add']`).click();
    expect(await write).toEqual({ expected: A.member_id, status: 200 });
    expect(await reread).toEqual({ expected: A.member_id, status: 409 });
    await expect.poll(() => state.requests.filter((request) => request.path === "/api/v1/me").length).toBeGreaterThan(meAsked);
    // 換人還沒處理完：第三步不留甲讀到的列（含「已加入」），是骨架；文獻庫也是骨架。
    try {
      await expect(rows(page)).toHaveCount(0);
      await expect(block(page, "start").locator("[data-state='loading']")).toBeVisible();
      await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(0);
      await expect(block(page, "library").locator("[data-state='loading']")).toBeVisible();
    } finally {
      state.meGate = null;
      releaseMe();
    }
    await expect(libraryRow(page, bOnly)).toBeVisible();
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(1);
    for (const id of aIds) await expect(libraryRow(page, id)).toHaveCount(0);
    expect(idsOf(state, B.member_id)).toEqual([bOnly]);
  });

  // D 補審 #1：第三步回 409 之後、「我是誰」回來之前取消領域（或換一個），第三步的查詢換了鍵、沒有 409；
  // 這時也不能露出快取裡甲的「我的文獻庫」（篇數、標題）與第三步的列。
  test("after step 3's 409 and before 'who am I' answers, cancelling or changing the topic never brings back A's library", async ({ page, apiMock: state }) => {
    const aIds = idsOf(state, A.member_id);
    expect(aIds.length).toBeGreaterThan(0);
    const aTitles = aIds.map((id) => ROWS.find((entry) => entry.row.id === id)!.row.title);
    const bOnly = ROWS.find((entry) => !aIds.includes(entry.row.id))!.row.id;
    libraryOf(state, B.member_id).items = [{ id: bOnly, addedAt: "2026-11-01T00:00:00.000Z" }];
    await openHome(page);
    const library = block(page, "library");
    await expect(library.locator("[data-library-row]")).toHaveCount(aIds.length);
    await expect(library.locator("[data-library-count] a")).toHaveText(String(aIds.length));
    state.member = B;
    const [meGate, releaseMe] = gate();
    state.meGate = meGate;
    const meAsked = state.requests.filter((request) => request.path === "/api/v1/me").length;
    const noAOnScreen = async () => {
      await expect(library.locator("[data-library-row]")).toHaveCount(0);
      await expect(library.locator("[data-library-count]")).toHaveCount(0);
      await expect(library.locator("[data-state='loading']")).toBeVisible();
      for (const title of aTitles) await expect(page.getByText(title, { exact: true })).toHaveCount(0);
      await expect(rows(page)).toHaveCount(0);
    };
    try {
      const read = nextAnswer(page, "GET", "/api/v1/papers?");
      await chip(page, "erp").click();
      expect(await read).toEqual({ expected: A.member_id, status: 409 });
      await expect.poll(() => state.requests.filter((request) => request.path === "/api/v1/me").length).toBeGreaterThan(meAsked);
      await noAOnScreen();
      // 再點一次同一個領域：取消（第三步沒有內容），「我的文獻庫」還是骨架。
      await chip(page, "erp").click();
      await expect(chip(page, "erp")).toHaveAttribute("aria-pressed", "false");
      await noAOnScreen();
      // 換一個領域：第三步是骨架，「我的文獻庫」還是骨架。
      await chip(page, "supply_chain").click();
      await expect(chip(page, "supply_chain")).toHaveAttribute("aria-pressed", "true");
      await expect(block(page, "start").locator("[data-step='3'] [data-state='loading']")).toBeVisible();
      await noAOnScreen();
    } finally {
      state.meGate = null;
      releaseMe();
    }
    // 放開之後整頁換成乙。
    await expect(libraryRow(page, bOnly)).toBeVisible();
    await expect(library.locator("[data-library-row]")).toHaveCount(1);
    await expect(library.locator("[data-library-count] a")).toHaveText("1");
    for (const id of aIds) await expect(libraryRow(page, id)).toHaveCount(0);
    expect(idsOf(state, B.member_id)).toEqual([bOnly]);
  });
});

test.describe("search page: the has-abstract condition from the home page", () => {
  test("is a removable tag and is sent to the API; removing it drops it from the address", async ({ page, apiMock }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search?has_abstract=true`);
    const tag = page.locator("[data-condition='has_abstract']").filter({ visible: true });
    await expect(tag).toHaveText(text("search:search.condition.hasAbstract"));
    await expect.poll(() => listRequests(apiMock.requests).at(-1)?.get("has_abstract")).toBe("true");
    const total = expectedRows(apiMock.listRows, "has_abstract=true").length;
    await expect(page.locator("[data-paper-row]")).toHaveCount(Math.min(total, LIST_FIXTURES.clientConfig.paper_list_page_size));
    await tag.getByRole("button", { name: text("search:search.filter.removeCondition") }).click();
    await expect(page.locator("[data-condition='has_abstract']")).toHaveCount(0);
    expect(new URL(page.url()).searchParams.has("has_abstract")).toBe(false);
    // 移除之後下一次清單請求不帶 has_abstract（審查 G-t2-H3）。
    await expect.poll(() => listRequests(apiMock.requests).at(-1)?.has("has_abstract")).toBe(false);
  });

  test("cannot be added on the search page: no filter menu offers it (only links from the home page bring it in)", async ({ page }) => {
    const label = text("search:search.condition.hasAbstract");
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search`);
    await expect(page.locator("[data-paper-row]").first()).toBeVisible();
    await expect(page.getByText(label, { exact: true })).toHaveCount(0);
    const chips = page.locator("[data-filter-chip]");
    const count = await chips.count();
    expect(count).toBeGreaterThan(0);
    for (let index = 0; index < count; index += 1) {
      await chips.nth(index).click();
      const menu = page.getByRole("dialog");
      await expect(menu).toBeVisible();
      await expect(menu.getByText(label, { exact: true })).toHaveCount(0);
      await page.keyboard.press("Escape");
      await expect(menu).toHaveCount(0);
    }
    // 手機的「篩選」面板也沒有。
    await page.setViewportSize(PHONE);
    await page.locator("[data-mobile-filter]").click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page.getByRole("dialog").getByText(label, { exact: true })).toHaveCount(0);
  });
});

/** 三種寬度的截圖（AR-69）：每一種狀態都等畫面穩定、沒有橫向捲動才拍。 */
const SHOTS: {
  name: string;
  setup?: (state: ApiMockState) => (() => void) | void;
  topic?: string;
  ready: (page: Page) => Promise<void>;
}[] = [
  {
    name: "library-full-erp",
    setup: (state) => void withQuestions(state, QUESTIONS.design),
    topic: "erp",
    ready: async (page) => {
      await expect(rows(page).locator("[data-research-question]")).toHaveCount(2);
      await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
      await expect(readings(page)).toHaveCount(3);
    },
  },
  {
    name: "library-empty",
    setup: (state) => {
      state.libraryIds = [];
    },
    ready: async (page) => {
      await expect(block(page, "library").locator("[data-library-empty]")).toBeVisible();
      await expect(reading(page, "thisWeek").getByRole("link")).toBeVisible();
      await expect(readings(page)).toHaveCount(3);
      await expect(chip(page, "erp")).toBeVisible();
    },
  },
  {
    name: "topic-none",
    setup: (state) => {
      state.listRows = state.listRows.filter((entry) => !(entry.topics.includes("erp") && entry.row.has_abstract));
    },
    topic: "erp",
    ready: async (page) => {
      await expect(block(page, "start").locator("[data-topic-none]")).toBeVisible();
      await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
      await expect(readings(page)).toHaveCount(3);
    },
  },
  {
    name: "loading",
    setup: (state) => {
      const [names, releaseNames] = gate();
      const [library, releaseLibrary] = gate();
      const [cube, releaseCube] = gate();
      state.namesGate = names;
      state.libraryGate = library;
      state.cubeGate = cube;
      return () => {
        releaseNames();
        releaseLibrary();
        releaseCube();
      };
    },
    ready: async (page) => {
      await expect(page.locator("[data-state='loading']")).toHaveCount(3);
    },
  },
  {
    name: "library-error",
    setup: (state) => {
      state.library = "failed";
    },
    ready: async (page) => {
      await expect(errorBar(block(page, "library"))).toBeVisible();
      await expect(readings(page)).toHaveCount(3);
      await expect(chip(page, "erp")).toBeVisible();
    },
  },
  {
    name: "week-0",
    setup: (state) => {
      state.listRows = state.listRows.map((entry) => ({ ...entry, this_week: false }));
    },
    ready: async (page) => {
      await expect(reading(page, "thisWeek").locator("[data-reading-number]")).toHaveText("0");
      await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
      await expect(readings(page)).toHaveCount(3);
      await expect(chip(page, "erp")).toBeVisible();
    },
  },
];

for (const shot of SHOTS) {
  test(`home ${shot.name}: screenshots at 1440, 1000 and 500 without horizontal scrolling`, async ({ page, apiMock, browserName }) => {
    const release = shot.setup?.(apiMock);
    // 中途失敗也放行擋著的回應（審查 G-t2-M3）。
    try {
      await shootAll(page, shot, browserName);
    } finally {
      release?.();
    }
  });
}

/** 一種狀態的三種寬度：等這個狀態該有的區塊都到齊才量、才拍（載入中以外，資料現況的三個讀數也要在；審查 G-t2-M3）。 */
async function shootAll(page: Page, shot: (typeof SHOTS)[number], browserName: string): Promise<void> {
  for (const width of [1440, 1000, 500]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(`${member.baseURL}/`);
    if (shot.topic !== undefined) await chip(page, shot.topic).click();
    await shot.ready(page);
    // 桌機三個讀數並排、手機一列一個。
    if (shot.name !== "loading") {
      const tops = await block(page, "data")
        .locator("[data-reading]")
        .evaluateAll((elements) => elements.map((element) => Math.round(element.getBoundingClientRect().top)));
      expect(new Set(tops).size).toBe(width >= 900 ? 1 : 3);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (browserName === "chromium") {
      // 領域標籤選中時底色有 200ms 的過場：截圖時讓過場直接跑完，才不會拍到半灰的標籤。
      await page.screenshot({ path: `${SCREENSHOT_DIR}home-${shot.name}-${width}.png`, fullPage: true, animations: "disabled" });
    }
  }
}

// --- 2026-12-10 排版修正（home-fix-1210；Kevin 同一天看過預覽頁定案；設計稿 home-member-two-step.html 2026-12-10 版） ---------
// 三個兩欄區塊左欄 220、間距 40；資料現況左欄的日期不換行；第三步 1200px 以上文字最寬 600、右邊 168 的動作欄上下疊放靠右，
// 1199px 以下動作在文字下面一行；期刊 · 年份和找論文同一種排法；只有第一個快照（本週新增＝收錄）不畫本週新增。
// 既有的測試、SHOTS、shootAll 都沒有動；這一段是另外寫的。

type Rect = { left: number; right: number; top: number; bottom: number; width: number; height: number };

/** 第三步每一篇的文字欄、動作欄、各個可以點的東西（按鈕與連結的框＝可點範圍）。 */
async function rowGeometry(page: Page) {
  return rows(page).evaluateAll((elements) =>
    elements.map((row) => {
      const rect = (element: Element) => {
        const { left, right, top, bottom, width, height } = element.getBoundingClientRect();
        return { left, right, top, bottom, width, height };
      };
      const [text, rail] = Array.from(row.children);
      return {
        id: row.getAttribute("data-paper-row")!,
        row: rect(row),
        text: rect(text!),
        textMaxWidth: getComputedStyle(text!).maxWidth,
        rail: rect(rail!),
        actions: Array.from(rail!.querySelectorAll("a[href], button"))
          .map(rect)
          .sort((a, b) => a.top - b.top || a.left - b.left),
      };
    }),
  );
}

const overlaps = (a: Rect, b: Rect) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5;

/** 畫面沒有橫向捲動（用不含捲軸的寬度比；審查 Codex）。 */
const noSideScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

/** 第三步每一篇應該有幾個動作：有 DOI 的兩個（加入、開啟全文），沒有的一個。 */
const actionCount = (state: ApiMockState) => new Map(state.listRows.map((entry) => [entry.row.id, entry.row.doi_url ? 2 : 1]));

/** 1200px 以上：動作欄 168、在文字右邊至少 48、頂端對齊；每個可點範圍至少 44 高、右緣對齊列的右緣、上下相鄰不重疊（看得到的框距 10）。 */
async function expectStackedRows(page: Page, counts: Map<string, number>, width: number) {
  const geometry = await rowGeometry(page);
  expect(geometry.length).toBeGreaterThan(0);
  for (const row of geometry) {
    const label = `${width} ${row.id}`;
    expect(row.textMaxWidth, `${label}: text max 600`).toBe("600px");
    expect(row.text.width, `${label}: text at most 600`).toBeLessThanOrEqual(600.5);
    const gap = row.rail.left - row.text.right;
    expect(gap, `${label}: at least 48 between text and actions`).toBeGreaterThanOrEqual(47.5);
    if (row.text.width < 599.5) expect(Math.abs(gap - 48), `${label}: 48 between text and actions`).toBeLessThanOrEqual(0.5);
    expect(row.rail.width, `${label}: actions column 168`).toBeCloseTo(168, 0);
    expect(Math.abs(row.rail.right - row.row.right), `${label}: actions column on the right`).toBeLessThanOrEqual(0.5);
    expect(Math.abs(row.rail.top - row.text.top), `${label}: actions start level with the title`).toBeLessThanOrEqual(1);
    expect(row.actions.length, `${label}: actions`).toBe(counts.get(row.id));
    for (const action of row.actions) {
      expect(action.height, `${label}: tap area`).toBeGreaterThanOrEqual(44);
      expect(Math.abs(action.right - row.row.right), `${label}: right edges line up`).toBeLessThanOrEqual(1);
    }
    for (let index = 1; index < row.actions.length; index += 1) {
      const [upper, lower] = [row.actions[index - 1]!, row.actions[index]!];
      expect(overlaps(upper, lower), `${label}: tap areas do not overlap`).toBe(false);
      // 可點範圍各往外伸 5（負外距）：剛好相鄰＝看得到的框距 10。
      expect(Math.abs(lower.top - upper.bottom), `${label}: tap areas touch (10 between the visible boxes)`).toBeLessThanOrEqual(0.5);
    }
  }
  expect(await noSideScroll(page)).toBe(true);
  return geometry;
}

/** 收錄等於本週新增的計數方塊：一格收錄＝本週新增的篇數，快照編號照參數（只有第一個快照是 1）。 */
function firstSnapshotCube(state: ApiMockState, number = 1): number {
  const week = expectedRows(state.listRows, "this_week=true").length;
  expect(week).toBeGreaterThan(1);
  const cell = { journal: CUBE_FIXTURE.rows[0]!.journal, year: CUBE_FIXTURE.rows[0]!.year, key_a: null, key_b: null };
  state.cubeBody = {
    ...CUBE_FIXTURE,
    rows: [
      { ...cell, dim: "total", n: week },
      { ...cell, dim: "with_abstract", n: week - 1 },
    ],
    snapshot: { ...CUBE_FIXTURE.snapshot!, number },
  } as typeof CUBE_FIXTURE;
  return week;
}

/** 讀數格的左緣與寬度（四捨五入到 0.1px）。 */
async function readingBoxes(page: Page) {
  return readings(page).evaluateAll((elements) =>
    elements.map((element) => {
      const { left, width } = element.getBoundingClientRect();
      return { key: element.getAttribute("data-reading"), left: Math.round(left * 10) / 10, width: Math.round(width * 10) / 10 };
    }),
  );
}

test.describe("home page layout (2026-12-10)", () => {
  for (const width of [1440, 1231, 1200]) {
    test(`${width}: step 3 rows keep text at most 600 wide and stack the actions on the right without overlapping tap areas`, async ({ page, apiMock }) => {
      const expected = withQuestions(apiMock, QUESTIONS.design);
      await openHome(page, { width, height: 900 });
      await chip(page, "erp").click();
      await expect(rows(page)).toHaveCount(Math.min(expected.length, 5));
      const geometry = await expectStackedRows(page, actionCount(apiMock), width);
      // 假資料裡 ERP 有一篇沒有 DOI（只有一顆）、其他都有兩顆。
      expect(geometry.some((row) => row.actions.length === 2)).toBe(true);
      expect(geometry.some((row) => row.actions.length === 1)).toBe(true);
      // 1231：整頁外框在 1232 以下沒有 1088 的上限（ADR-0054），文字欄會碰到 600 的上限。
      if (width === 1231) expect(geometry.every((row) => Math.abs(row.text.width - 600) <= 0.5)).toBe(true);
    });
  }

  for (const width of [1440, 1200]) {
    test(`${width}: an added paper ("added" + remove) keeps its tap areas apart and inside the row`, async ({ page, apiMock }) => {
      const expected = withQuestions(apiMock, QUESTIONS.design);
      const target = expected.find((entry) => entry.row.doi_url)!.row;
      apiMock.libraryIds = [target.id, ...apiMock.libraryIds.filter((id) => id !== target.id)];
      await openHome(page, { width, height: 900 });
      await chip(page, "erp").click();
      const row = page.locator(`[data-paper-row='${target.id}']`);
      await expect(row.locator("[data-library='add']")).toHaveCount(0);
      await expect(row.locator("[data-open-full-text]")).toBeVisible();
      const geometry = (await rowGeometry(page)).find((entry) => entry.id === target.id)!;
      expect(geometry.actions.length).toBe(2);
      const [upper, lower] = geometry.actions as [Rect, Rect];
      expect(upper.height).toBeGreaterThanOrEqual(44);
      expect(lower.height).toBeGreaterThanOrEqual(44);
      expect(overlaps(upper, lower)).toBe(false);
      for (const action of geometry.actions) expect(action.right).toBeLessThanOrEqual(geometry.row.right + 0.5);
      expect(await noSideScroll(page)).toBe(true);
    });
  }

  for (const width of [1199, 1000]) {
    test(`${width}: step 3 rows put the actions under the text, side by side`, async ({ page, apiMock }) => {
      withQuestions(apiMock, QUESTIONS.design);
      const counts = actionCount(apiMock);
      await openHome(page, { width, height: 900 });
      await chip(page, "erp").click();
      await expect(rows(page).first()).toBeVisible();
      for (const row of await rowGeometry(page)) {
        expect(row.rail.top, `${row.id}: actions under the text`).toBeGreaterThanOrEqual(row.text.bottom - 0.5);
        expect(row.actions.length, `${row.id}: actions`).toBe(counts.get(row.id));
        if (row.actions.length === 2) {
          const [first, second] = row.actions as [Rect, Rect];
          expect(Math.abs(first.top - second.top), `${row.id}: one line`).toBeLessThanOrEqual(1);
          expect(second.left, `${row.id}: side by side`).toBeGreaterThanOrEqual(first.right - 0.5);
        }
      }
      expect(await noSideScroll(page)).toBe(true);
    });
  }

  for (const width of [1440, 1000]) {
    test(`${width}: the three two-column blocks have a 220 left column and a 40 gap`, async ({ page }) => {
      await openHome(page, { width, height: 900 });
      await expect(readings(page)).toHaveCount(3);
      for (const name of ["start", "library", "data"] as const) {
        const [left, right] = await block(page, name).evaluate((section) =>
          Array.from(section.children).map((child) => {
            const { left: x, right: end, width: w } = child.getBoundingClientRect();
            return { x, end, w };
          }),
        );
        expect(left!.w, `${name}: left column`).toBeCloseTo(220, 0);
        expect(right!.x - left!.end, `${name}: gap`).toBeCloseTo(40, 0);
      }
      // 資料現況左欄的日期整條在左欄裡（沒有溢出到右欄）。
      const data = block(page, "data");
      const leftEnd = await data.evaluate((section) => section.children[0]!.getBoundingClientRect().right);
      const barEnd = await data.locator("[data-data-date]").evaluate((element) => element.getBoundingClientRect().right);
      expect(barEnd).toBeLessThanOrEqual(leftEnd + 0.5);
    });

    test(`${width}: the data date in the left column stays on one line`, async ({ page }) => {
      await openHome(page, { width, height: 900 });
      const bar = block(page, "data").locator("[data-data-date]");
      await expect(bar).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      const { lines, whiteSpace, buttons } = await bar.evaluate(
        (element) => {
          // 一段文字實際佔了哪幾行：用文字範圍量，上緣差 4px 以內算同一行（各瀏覽器的字型度量不同）。
          const lineTops = (node: Element) => {
            const range = document.createRange();
            range.selectNodeContents(node);
            const tops: number[] = [];
            for (const rect of Array.from(range.getClientRects())) {
              if (rect.width > 0 && !tops.some((top) => Math.abs(top - rect.top) <= 4)) tops.push(rect.top);
            }
            return tops.sort((a, b) => a - b);
          };
          const date = Array.from(element.children).find((child) => child.tagName === "SPAN" && child.getAttribute("aria-hidden") !== "true")!;
          return { lines: lineTops(date).length, whiteSpace: getComputedStyle(element).whiteSpace, buttons: element.querySelectorAll("button").length };
        },
      );
      // 不換行是排法定的（不是剛好放得下）。
      expect(whiteSpace).toBe("nowrap");
      expect(lines, "the date is one line").toBe(1);
      // 快照編號（「· #N」與說明框的按鈕）2026-12-10 拿掉：日期列裡沒有按鈕。
      expect(buttons, "no button in the data date bar").toBe(0);
    });
  }

  for (const width of [500, 1440]) {
    test(`${width}: a very long journal name keeps "· year" on its last line (the default Meta layout)`, async ({ page, apiMock }) => {
      withQuestions(apiMock, QUESTIONS.design);
      const first = expectedRows(apiMock.listRows, "topic=erp&has_abstract=true")[0]!.row;
      const long = "Journal of Management Information Systems and Organizational Information Technology Research Studies";
      // 假資料裡最長的期刊名在 1440 寬放得下一行：這一條把第一篇的期刊顯示名稱換成很長的（只在這個測試）。
      await page.route("**/api/v1/display-names", (route) =>
        route.fulfill({
          json: {
            ...PAPER_FIXTURES.displayNames,
            journals: PAPER_FIXTURES.displayNames.journals.map((entry) => (entry.key === first.journal ? { ...entry, name: long } : entry)),
          },
        }),
      );
      await openHome(page, { width, height: 900 });
      await chip(page, "erp").click();
      const row = rows(page).filter({ hasText: long }).first();
      await expect(row).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      const measured = await row.evaluate(
        (element, { journal, year }) => {
          // 一段文字實際佔了哪幾行：用文字範圍量，上緣差 4px 以內算同一行（各瀏覽器的字型度量不同）。
          const lineTops = (node: Element) => {
            const range = document.createRange();
            range.selectNodeContents(node);
            const tops: number[] = [];
            for (const rect of Array.from(range.getClientRects())) {
              if (rect.width > 0 && !tops.some((top) => Math.abs(top - rect.top) <= 4)) tops.push(rect.top);
            }
            return tops.sort((a, b) => a - b);
          };
          const spans = Array.from(element.querySelectorAll("span"));
          const journalSpan = spans.find((span) => span.textContent === journal)!;
          const yearSpan = spans.find((span) => span.textContent === year)!;
          const separator = yearSpan.previousElementSibling!;
          const meta = journalSpan.parentElement!;
          return {
            journal: lineTops(journalSpan),
            year: lineTops(yearSpan),
            separator: lineTops(separator),
            separatorText: separator.textContent,
            lineHeight: parseFloat(getComputedStyle(meta).lineHeight),
            fontSize: parseFloat(getComputedStyle(meta).fontSize),
          };
        },
        { journal: long, year: String(first.publication_year) },
      );
      expect(measured.journal.length, "the long journal name wraps").toBeGreaterThan(1);
      expect(measured.year.length).toBe(1);
      expect(measured.separatorText).toBe("·");
      const last = measured.journal[measured.journal.length - 1]!;
      expect(Math.abs(measured.year[0]! - last), "the year sits on the journal's last line").toBeLessThanOrEqual(4);
      expect(Math.abs(measured.separator[0]! - measured.year[0]!), "the · stays with the year").toBeLessThanOrEqual(4);
      // Meta 預設那一支的行高 1.55。
      expect(measured.lineHeight / measured.fontSize).toBeCloseTo(1.55, 2);
    });
  }

  test("only the first snapshot (this week = total): no this-week reading; the other two keep their place; the gap is empty and hidden", async ({ page, apiMock }) => {
    // 先量一般情況（三格都在）的位置。
    const normal: Record<number, Awaited<ReturnType<typeof readingBoxes>>> = {};
    for (const width of [1440, 1000]) {
      await openHome(page, { width, height: 900 });
      await expect(readings(page)).toHaveCount(3);
      normal[width] = (await readingBoxes(page)).slice(0, 2);
    }
    const total = firstSnapshotCube(apiMock);
    for (const width of [1440, 1000]) {
      await openHome(page, { width, height: 900 });
      await expect(reading(page, "total").locator("[data-reading-number]")).toHaveText(NUMBER.format(total));
      await expect(readings(page)).toHaveCount(2);
      expect(await readingBoxes(page)).toEqual(normal[width]);
      await expect(block(page, "data")).not.toContainText(text("home:home.data.thisWeek"));
      await expect(block(page, "data").locator("a[href*='this_week=true']")).toHaveCount(0);
      // 空著的那一格是 dl 的偽元素：dl 底下只有兩組 dt／dd（沒有多放元素），偽元素看不到、沒有內容；報讀只有兩組。
      const list = block(page, "data").locator("[data-readings]");
      expect(await list.evaluate((element) => element.children.length)).toBe(2);
      expect(
        await list.evaluate((element) => {
          const after = getComputedStyle(element, "::after");
          return { content: after.content, visibility: after.visibility, display: after.display };
        }),
      ).toEqual({ content: '""', visibility: "hidden", display: "block" });
      const tree = await list.ariaSnapshot();
      expect(tree.match(/- term:/g)?.length ?? 0).toBe(2);
      const axe = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).include("[data-home-block='data']").withTags(AXE_TAGS).analyze();
      expect(axe.violations).toEqual([]);
    }
    // 手機只有兩列，空格不佔位置。
    await openHome(page, PHONE_500);
    await expect(readings(page)).toHaveCount(2);
    const tops = await readings(page).evaluateAll((elements) => elements.map((element) => Math.round(element.getBoundingClientRect().top)));
    expect(new Set(tops).size).toBe(2);
    expect(await block(page, "data").locator("[data-readings]").evaluate((element) => getComputedStyle(element, "::after").content)).toBe("none");
  });

  test("equal counts on a later snapshot are also hidden: the rule only compares the two numbers", async ({ page, apiMock }) => {
    firstSnapshotCube(apiMock, 12);
    await openHome(page, { width: 1440, height: 900 });
    await expect(readings(page)).toHaveCount(2);
    await expect(reading(page, "thisWeek")).toHaveCount(0);
  });

  test("this week 0 with a total above 0 is not the first snapshot: all three readings stay, the 0 is plain text", async ({ page, apiMock }) => {
    apiMock.listRows = apiMock.listRows.map((entry) => ({ ...entry, this_week: false }));
    expect(cubeTotals().total).toBeGreaterThan(0);
    await openHome(page, { width: 1440, height: 900 });
    await expect(readings(page)).toHaveCount(3);
    await expect(reading(page, "thisWeek").locator("[data-reading-number]")).toHaveText("0");
    await expect(reading(page, "thisWeek").getByRole("link")).toHaveCount(0);
    expect(await block(page, "data").locator("[data-readings]").evaluate((element) => getComputedStyle(element, "::after").content)).toBe("none");
  });

  test("total 0 and this week 0 is not the first snapshot either: all three readings stay at 0", async ({ page, apiMock }) => {
    apiMock.listRows = apiMock.listRows.map((entry) => ({ ...entry, this_week: false }));
    apiMock.cubeBody = { ...CUBE_FIXTURE, rows: [] } as typeof CUBE_FIXTURE;
    await openHome(page, { width: 1440, height: 900 });
    await expect(readings(page)).toHaveCount(3);
    for (const key of ["total", "withAbstract", "thisWeek"] as const) {
      await expect(reading(page, key).locator("[data-reading-number]")).toHaveText("0");
    }
  });

  test("home first-snapshot: screenshots at 1440, 1000 and 500 without horizontal scrolling", async ({ page, apiMock, browserName }) => {
    firstSnapshotCube(apiMock);
    for (const width of [1440, 1000, 500]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(`${member.baseURL}/`);
      await expect(readings(page)).toHaveCount(2);
      await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
      await expect(chip(page, "erp")).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      const tops = await readings(page).evaluateAll((elements) => elements.map((element) => Math.round(element.getBoundingClientRect().top)));
      expect(new Set(tops).size).toBe(width >= 900 ? 1 : 2);
      expect(await noSideScroll(page)).toBe(true);
      if (browserName === "chromium") {
        await page.screenshot({ path: `${SCREENSHOT_DIR}home-first-snapshot-${width}.png`, fullPage: true, animations: "disabled" });
      }
    }
  });
});

// --- 2026-12-10「移出」對齊（back-link-1210；Kevin 同一天決定第 8 點） ----------------------------------------------------
// 系統首頁第三步 1200px 以上，加入之後「● 已加入＋移出」整塊靠右；「移出」最小寬 44、字靠右、右邊沒有內距與負外距：
// 按鈕的框右緣＝那一列的右緣＝下面「開啟全文」的右緣，字也貼齊。找論文、我的文獻庫、首頁 1199px 以下排法不變。
// 既有的測試、SHOTS、shootAll、上面幾段的函式都沒有動；這一段是另外寫的。

/** 一列裡「移出」的框、字（文字節點）、內距、外距，和「開啟全文」的框、「已加入」的字、整列的框。 */
async function removeGeometry(row: ReturnType<Page["locator"]>) {
  return row.evaluate((element) => {
    const rect = (target: Element) => {
      const { left, right, top, bottom, width, height } = target.getBoundingClientRect();
      return { left, right, top, bottom, width, height };
    };
    // 我的文獻庫每列有桌機與手機兩顆，只量看得到的那一顆。
    const remove = Array.from(element.querySelectorAll<HTMLElement>("[data-library='remove']")).find((button) => button.getBoundingClientRect().width > 0)!;
    const range = document.createRange();
    range.selectNodeContents(remove);
    const words = range.getBoundingClientRect();
    const style = getComputedStyle(remove);
    const added = element.querySelector("[data-library='added']");
    const open = element.querySelector("[data-open-full-text]");
    return {
      row: rect(element),
      box: rect(remove),
      wordsLeft: words.left,
      wordsRight: words.right,
      paddingRight: style.paddingRight,
      marginRight: style.marginRight,
      groupJustify: added === null ? null : getComputedStyle(added.parentElement!).justifyContent,
      addedRight: added === null ? null : added.getBoundingClientRect().right,
      open: open === null ? null : rect(open),
    };
  });
}

/** 首頁第三步：把一篇有 DOI 的 ERP 論文放進文獻庫、點 ERP，回傳那一列。 */
async function openAddedRow(page: Page, apiMock: ApiMockState, width: number) {
  const expected = withQuestions(apiMock, QUESTIONS.design);
  const target = expected.find((entry) => entry.row.doi_url)!.row;
  apiMock.libraryIds = [target.id, ...apiMock.libraryIds.filter((id) => id !== target.id)];
  await openHome(page, { width, height: 900 });
  await chip(page, "erp").click();
  const row = page.locator(`[data-paper-row='${target.id}']`);
  await expect(row.locator("[data-library='remove']")).toBeVisible();
  await expect(row.locator("[data-open-full-text]")).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  return row;
}

test.describe("home page: remove lines up with open full text (2026-12-10)", () => {
  for (const width of [1440, 1200]) {
    test(`${width}: the remove button's box, its words and open full text all end at the row's right edge`, async ({ page, apiMock }) => {
      const row = await openAddedRow(page, apiMock, width);
      const geometry = await removeGeometry(row);
      const right = geometry.row.right;
      expect(Math.abs(geometry.box.right - right)).toBeLessThanOrEqual(1);
      expect(Math.abs(geometry.wordsRight - right)).toBeLessThanOrEqual(1);
      expect(Math.abs(geometry.open!.right - right)).toBeLessThanOrEqual(1);
      expect(geometry.paddingRight).toBe("0px");
      expect(geometry.marginRight).toBe("0px");
      expect(geometry.box.width).toBeGreaterThanOrEqual(44);
      expect(geometry.box.height).toBeGreaterThanOrEqual(44);
      // 「已加入」到「移出」的字仍然約 18（和找論文一樣；框寬 44 跟著字寬，差 1.5px 以內）。
      expect(Math.abs(geometry.wordsLeft - geometry.addedRight! - 18)).toBeLessThanOrEqual(1.5);
      const open = geometry.open!;
      const apart = Math.min(geometry.box.bottom, open.bottom) - Math.max(geometry.box.top, open.top) <= 0.5;
      expect(apart).toBe(true);
      expect(await noSideScroll(page)).toBe(true);
    });
  }

  test("1199: the added row keeps the old arrangement (9 inside and -9 outside on the right, words 18 after added)", async ({ page, apiMock }) => {
    const row = await openAddedRow(page, apiMock, 1199);
    const geometry = await removeGeometry(row);
    expect(geometry.paddingRight).toBe("9px");
    expect(geometry.marginRight).toBe("-9px");
    expect(Math.abs(geometry.box.right - 9 - geometry.wordsRight)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(geometry.wordsLeft - geometry.addedRight! - 18)).toBeLessThanOrEqual(0.5);
    expect(geometry.groupJustify).toBe("normal");
  });

  test("search: an added row keeps the old arrangement", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${member.baseURL}/search?q=paper`);
    const row = page.locator("[data-paper-row]").filter({ has: page.locator("[data-library='remove']") }).first();
    await expect(row).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const geometry = await removeGeometry(row);
    expect(geometry.paddingRight).toBe("9px");
    expect(geometry.marginRight).toBe("-9px");
    expect(Math.abs(geometry.box.right - 9 - geometry.wordsRight)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(geometry.wordsLeft - geometry.addedRight! - 18)).toBeLessThanOrEqual(0.5);
    expect(geometry.groupJustify).toBe("normal");
  });

  test("my library: the remove button keeps the old arrangement", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${member.baseURL}/library`);
    const row = page.locator("[data-library-rows] > li").first();
    await expect(row.locator("[data-library='remove']:visible")).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const geometry = await removeGeometry(row);
    expect(geometry.paddingRight).toBe("9px");
    expect(geometry.marginRight).toBe("-9px");
    expect(Math.abs(geometry.box.right - 9 - geometry.wordsRight)).toBeLessThanOrEqual(0.5);
  });

  test("1440: pressing add on a row turns it into the lined-up remove in place", async ({ page, apiMock }) => {
    // 不先放進文獻庫，真的按「加入我的文獻庫」再量（審查 Codex）。
    const expected = withQuestions(apiMock, QUESTIONS.design);
    const target = expected.find((entry) => entry.row.doi_url && !apiMock.libraryIds.includes(entry.row.id))!.row;
    await openHome(page, { width: 1440, height: 900 });
    await chip(page, "erp").click();
    const row = page.locator(`[data-paper-row='${target.id}']`);
    await row.locator("[data-library='add']").click();
    await expect(row.locator("[data-library='remove']")).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const geometry = await removeGeometry(row);
    const right = geometry.row.right;
    expect(Math.abs(geometry.box.right - right)).toBeLessThanOrEqual(1);
    expect(Math.abs(geometry.wordsRight - right)).toBeLessThanOrEqual(1);
    expect(Math.abs(geometry.open!.right - right)).toBeLessThanOrEqual(1);
    expect(Math.abs(geometry.wordsLeft - geometry.addedRight! - 18)).toBeLessThanOrEqual(1.5);
  });

  test("home added row: screenshot at 1440", async ({ page, apiMock, browserName }) => {
    const row = await openAddedRow(page, apiMock, 1440);
    if (browserName === "chromium") {
      await row.screenshot({ path: `${SCREENSHOT_DIR}home-added-row-1440.png`, animations: "disabled" });
    }
  });
});
