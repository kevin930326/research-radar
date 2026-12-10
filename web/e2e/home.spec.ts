// 系統首頁：兩步版（Story 4.5；EXPERIENCE.md 畫面 11、State Patterns「11. 系統首頁」；設計稿 home-member-two-step.html；
// epic-4h TASK「Kevin 2026-12-02 的決定」）。State Patterns 的五種狀態（文獻庫是空的、選的領域沒有最近的論文、載入中時搜尋框可以用、
// 只有失敗的區塊顯示訊息條、本週新增 0 篇）各一個測試；另外：領域選取與取消、第二步只畫有研究問題的那一行、文獻庫有論文時的區塊順序、
// 讀數的連結與不是連結、送出搜尋、品牌與登入後到 /、品牌的「目前這一頁」、找論文的「有摘要」標籤可以移除；三種寬度的整頁截圖（AR-69）。
// 資料是 fixtures/paper-list.json 的假清單與 fixtures/cube.json（自己編的）；預期的篇數用替身同一套規則算，不另寫一份數字。
// 審查後修正（fix1）補：409 換人（讀取、第二步清單、第二步加入）、各區塊 401 只跳一次、重新整理只重讀那一塊、第二步加入後
// 「我的文獻庫」跟著更新而位置不變、研究問題不在找論文與我的文獻庫、文獻庫 4 篇以上、找論文不能自己加「有摘要」、
// 模型文字與查詢字只當純文字、首頁沒有 AR-67 不放的入口。
// Codex 補審後（D-fix3）補：第二步 409 之後、「我是誰」回來之前取消或換領域也不露出上一位的文獻庫；加入後重讀文獻庫失敗時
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
  test("screen-reader h1, h2 blocks; a library with papers comes before the two steps (decision 4)", async ({ page }) => {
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

  test("empty: the library has no papers, so only one sentence and the steps come first (decision 3)", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await openHome(page);
    const library = block(page, "library");
    await expect(library.locator("[data-library-empty]")).toHaveText(text("home:home.library.empty"));
    await expect(library.getByRole("link")).toHaveCount(0);
    await expect(library.locator("[data-library-count]")).toHaveCount(0);
    await expect(page.locator("main h2")).toHaveText([
      text("search:search.page.title"),
      `${text("home:home.start.titleLead")}${text("home:home.start.titleRest")}`,
      text("home:home.library.title"),
      text("home:home.data.title"),
    ]);
  });

  test("step 1: six topics, one at a time, pressing again cancels; step 2 is dimmed until one is picked", async ({ page, apiMock }) => {
    await openHome(page);
    const start = block(page, "start");
    await expect(start.locator("button[data-topic]")).toHaveText(TOPICS.map(topicName));
    await expect(start.locator("[data-step='2']")).toHaveAttribute("data-dim", "true");
    await expect(rows(page)).toHaveCount(0);

    await chip(page, "erp").click();
    await expect(chip(page, "erp")).toHaveAttribute("aria-pressed", "true");
    await expect(start.locator("[data-step='2']")).not.toHaveAttribute("data-dim", "true");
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

    // 再點一次取消：第二步只剩標題、暗一階。
    await chip(page, "e_commerce").click();
    await expect(chip(page, "e_commerce")).toHaveAttribute("aria-pressed", "false");
    await expect(rows(page)).toHaveCount(0);
    await expect(start.locator("[data-step='2']")).toHaveAttribute("data-dim", "true");
  });

  test("step 2: only rows with a research question draw the AI line, as plain text (decision 2)", async ({ page, apiMock }) => {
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
    // 展開第二步只讀清單，不為每篇另外讀論文頁（決定第 1 點；審查 G-t2-M1）。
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
    // 還不知道文獻庫有沒有論文：照空的排（兩步在上面；第一個 h2 是「找論文」那一區只給螢幕報讀器的標題）。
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

  test("error: step 2's list fails after a topic is picked; only step 2 shows the bar and retrying reads only the list", async ({ page, apiMock }) => {
    await openHome(page);
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    apiMock.list = "failed";
    await chip(page, "erp").click();
    const step2 = block(page, "start").locator("[data-step='2']");
    await expect(errorBar(step2)).toBeVisible();
    await expect(errorBar(block(page, "start"))).toHaveCount(1);
    await expect(block(page, "start").locator("button[data-topic]")).toHaveCount(6);
    await expect(chip(page, "erp")).toHaveAttribute("aria-pressed", "true");
    await expect(errorBar(block(page, "library"))).toHaveCount(0);
    await expect(errorBar(block(page, "data"))).toHaveCount(0);
    apiMock.list = "ok";
    const before = apiMock.requests.length;
    await step2.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(rows(page)).toHaveCount(expectedRows(apiMock.listRows, "topic=erp&has_abstract=true").length);
    expect(pathsSince(apiMock, before)).toEqual(["/api/v1/papers"]);
  });

  test("error: the display names fail; only the two steps show the bar and retrying reads only the names", async ({ page, apiMock }) => {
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

  test("no way in to what AR-67 leaves out: upload, ask, trends, relation ranking (and no step 3)", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await openHome(page);
    await chip(page, "erp").click();
    await expect(rows(page).first()).toBeVisible();
    await expect(block(page, "data").locator("[data-reading]")).toHaveCount(3);
    await expect(page.locator("input[type='file']")).toHaveCount(0);
    await expect(page.locator("[data-step]")).toHaveCount(2);
    // 首頁主要區域的每一個連結只到找論文、我的文獻庫、論文頁與全文（DOI）。
    const hrefs = await page.locator("main a[href]").evaluateAll((links) => links.map((link) => link.getAttribute("href") ?? ""));
    expect(hrefs.length).toBeGreaterThan(0);
    const allowed = /^(\/search(\?.*)?|\/library|\/papers\/[0-9a-f-]+|https:\/\/doi\.org\/.+)$/;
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

  test("step 2 add and remove: the PUT carries the member, the row turns 'added', my library follows and stays where it was (O-H1)", async ({ page, apiMock }) => {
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
    // 「我的文獻庫」跟著更新：篇數、最近加入那一篇；位置不變（第一次讀到時是空的，排在兩步下面）。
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

  // D 補審 #4：react-query 重讀失敗時留著上一次的資料（空的），不能一邊「已加入」一邊「還沒有論文」、又沒有「重新整理」。
  test("step 2 add succeeds but re-reading my library fails: only my library shows the bar, and retrying it shows the new count", async ({ page, apiMock }) => {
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
    // 只有「我的文獻庫」有訊息條：不留空的那一句、也沒有篇數；兩步與資料現況照舊。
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

// 登入過期（401）：五個讀取（文獻庫、第二步清單、顯示名稱、計數方塊、本週新增）任一個回 401 → 回登入頁、帶 next=/ 與 expired，
// 而且只跳一次（審查 O-M4）。第二步清單要先點領域；本週新增和第二步是同一個端點，所以清單一開始就回 401 的是本週新增。
const EXPIRED: { name: string; setup: (state: ApiMockState) => void; afterLoad?: (page: Page, state: ApiMockState) => Promise<void> }[] = [
  { name: "library", setup: (state) => void (state.library = "expired") },
  {
    name: "list (step 2)",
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
// 乙的文獻庫不變（審查 O-M3）。換人還沒處理完時「我的文獻庫」與第二步都是骨架（審查 G-s1-H）。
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

  test("step 2's list is read as A after B signed in: refused; until the swap is done my library is a skeleton, then the page becomes B's", async ({ page, apiMock: state }) => {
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
    // 換人還沒處理完：甲的文獻庫不留在畫面上（骨架），第二步也是骨架。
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

  test("step 2 add after B signed in: refused with 409, nothing goes into B's library, the page becomes B's", async ({ page, apiMock: state }) => {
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

  // 確認意見 C-M1：第二步的列是甲讀到的、清單本身不會 409；只有加入成功後重讀文獻庫時才 409。換人還沒處理完時第二步也要是骨架
  // （只拿掉 TopicRows 的「switching 時畫骨架」那一句，這條會紅）。
  test("step 2 add succeeds as A, then re-reading my library is refused (B signed in): until the swap is done step 2 is a skeleton too", async ({ page, apiMock: state }) => {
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
    // 換人還沒處理完：第二步不留甲讀到的列（含「已加入」），是骨架；文獻庫也是骨架。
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

  // D 補審 #1：第二步回 409 之後、「我是誰」回來之前取消領域（或換一個），第二步的查詢換了鍵、沒有 409；
  // 這時也不能露出快取裡甲的「我的文獻庫」（篇數、標題）與第二步的列。
  test("after step 2's 409 and before 'who am I' answers, cancelling or changing the topic never brings back A's library", async ({ page, apiMock: state }) => {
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
      // 再點一次同一個領域：取消（第二步沒有內容），「我的文獻庫」還是骨架。
      await chip(page, "erp").click();
      await expect(chip(page, "erp")).toHaveAttribute("aria-pressed", "false");
      await noAOnScreen();
      // 換一個領域：第二步是骨架，「我的文獻庫」還是骨架。
      await chip(page, "supply_chain").click();
      await expect(chip(page, "supply_chain")).toHaveAttribute("aria-pressed", "true");
      await expect(block(page, "start").locator("[data-step='2'] [data-state='loading']")).toBeVisible();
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
// 三個兩欄區塊左欄 220、間距 40；資料現況左欄的日期不換行；第二步 1200px 以上文字最寬 600、右邊 168 的動作欄上下疊放靠右，
// 1199px 以下動作在文字下面一行；期刊 · 年份和找論文同一種排法；只有第一個快照（本週新增＝收錄）不畫本週新增。
// 既有的測試、SHOTS、shootAll 都沒有動；這一段是另外寫的。

type Rect = { left: number; right: number; top: number; bottom: number; width: number; height: number };

/** 第二步每一篇的文字欄、動作欄、各個動作（可點範圍的框）。 */
async function rowGeometry(page: Page) {
  return rows(page).evaluateAll((elements) =>
    elements.map((row) => {
      const rect = (element: Element) => {
        const { left, right, top, bottom, width, height } = element.getBoundingClientRect();
        return { left, right, top, bottom, width, height };
      };
      const [text, rail] = Array.from(row.children);
      return {
        id: row.getAttribute("data-paper-row"),
        row: rect(row),
        text: rect(text!),
        rail: rect(rail!),
        actions: Array.from(rail!.children).map(rect),
      };
    }),
  );
}

const overlaps = (a: Rect, b: Rect) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 0.5;

/** 收錄等於本週新增（只有第一個快照）的計數方塊：一格收錄＝本週新增的篇數，快照編號 1。 */
function firstSnapshotCube(state: ApiMockState): number {
  const week = expectedRows(state.listRows, "this_week=true").length;
  expect(week).toBeGreaterThan(1);
  const cell = { journal: CUBE_FIXTURE.rows[0]!.journal, year: CUBE_FIXTURE.rows[0]!.year, key_a: null, key_b: null };
  state.cubeBody = {
    ...CUBE_FIXTURE,
    rows: [
      { ...cell, dim: "total", n: week },
      { ...cell, dim: "with_abstract", n: week - 1 },
    ],
    snapshot: { ...CUBE_FIXTURE.snapshot!, number: 1 },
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
  test("1440: step 2 rows keep text at most 600 wide and stack the two actions on the right without overlapping tap areas", async ({ page, apiMock }) => {
    const expected = withQuestions(apiMock, QUESTIONS.design);
    await openHome(page, { width: 1440, height: 900 });
    await chip(page, "erp").click();
    await expect(rows(page)).toHaveCount(Math.min(expected.length, 5));
    const geometry = await rowGeometry(page);
    let stacked = 0;
    for (const row of geometry) {
      expect(row.rail.left, `${row.id}: actions right of the text`).toBeGreaterThanOrEqual(row.text.right - 0.5);
      expect(row.text.width, `${row.id}: text at most 600`).toBeLessThanOrEqual(600.5);
      expect(Math.abs(row.rail.left - row.text.right - 48) <= 0.5 || row.text.width >= 599.5, `${row.id}: 48 between text and actions`).toBe(true);
      expect(row.rail.width, `${row.id}: actions column 168`).toBeCloseTo(168, 0);
      for (const action of row.actions) {
        expect(Math.abs(action.right - row.row.right), `${row.id}: right edges line up`).toBeLessThanOrEqual(1);
      }
      if (row.actions.length === 2) {
        stacked += 1;
        const [first, second] = row.actions as [Rect, Rect];
        expect(second.top, `${row.id}: stacked`).toBeGreaterThanOrEqual(first.bottom - 0.5);
        expect(first.height, `${row.id}: add tap area`).toBeGreaterThanOrEqual(44);
        expect(second.height, `${row.id}: open tap area`).toBeGreaterThanOrEqual(44);
        expect(overlaps(first, second), `${row.id}: tap areas do not overlap`).toBe(false);
      }
    }
    // 假資料裡 ERP 有一篇沒有 DOI（只有一顆）、其他都有兩顆。
    expect(stacked).toBeGreaterThan(0);
    expect(geometry.some((row) => row.actions.length === 1)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });

  test("1000: step 2 rows put the actions under the text, side by side", async ({ page, apiMock }) => {
    withQuestions(apiMock, QUESTIONS.design);
    await openHome(page, { width: 1000, height: 900 });
    await chip(page, "erp").click();
    await expect(rows(page).first()).toBeVisible();
    for (const row of await rowGeometry(page)) {
      expect(row.rail.top, `${row.id}: actions under the text`).toBeGreaterThanOrEqual(row.text.bottom - 0.5);
      if (row.actions.length === 2) {
        const [first, second] = row.actions as [Rect, Rect];
        expect(Math.abs(first.top - second.top), `${row.id}: one line`).toBeLessThanOrEqual(1);
        expect(second.left, `${row.id}: side by side`).toBeGreaterThanOrEqual(first.right - 0.5);
      }
    }
  });

  for (const width of [1440, 1000]) {
    test(`${width}: the three two-column blocks start their right column 260 after the left one (220 + 40)`, async ({ page }) => {
      await openHome(page, { width, height: 900 });
      await expect(readings(page)).toHaveCount(3);
      for (const name of ["start", "library", "data"] as const) {
        const [left, right] = await block(page, name).evaluate((section) =>
          Array.from(section.children).map((child) => child.getBoundingClientRect().left),
        );
        expect(right! - left!, name).toBeCloseTo(260, 0);
      }
    });

    test(`${width}: the data date in the left column stays on one line`, async ({ page }) => {
      await openHome(page, { width, height: 900 });
      const bar = block(page, "data").locator("[data-data-date]");
      await expect(bar).toBeVisible();
      const { dateTop, dateHeight, lineHeight, numberTop } = await bar.evaluate((element) => {
        const date = Array.from(element.children).find((child) => child.tagName === "SPAN" && child.getAttribute("aria-hidden") !== "true")!;
        const number = element.querySelector("button span")!;
        const range = document.createRange();
        range.selectNodeContents(date);
        const lines = new Set(Array.from(range.getClientRects()).map((rect) => Math.round(rect.top)));
        return {
          dateTop: date.getBoundingClientRect().top,
          dateHeight: lines.size,
          lineHeight: number.getBoundingClientRect().height,
          numberTop: number.getBoundingClientRect().top,
        };
      });
      expect(lineHeight).toBeGreaterThan(0);
      expect(dateHeight, "the date is one line").toBe(1);
      expect(Math.abs(dateTop - numberTop), "the date and #N start on the same line").toBeLessThanOrEqual(2);
    });
  }

  for (const width of [500, 1440]) {
    test(`${width}: a very long journal name keeps the year on its last line (the default Meta layout)`, async ({ page, apiMock }) => {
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
      const { journalLines, journalLastTop, yearTop } = await row.evaluate(
        (element, { journal, year }) => {
          const spans = Array.from(element.querySelectorAll("span"));
          const journalSpan = spans.find((span) => span.textContent === journal)!;
          const yearSpan = spans.find((span) => span.textContent === year)!;
          // 用文字範圍量每一行（期刊名是行內文字或一整塊都量得到）。
          const range = document.createRange();
          range.selectNodeContents(journalSpan);
          const rects = Array.from(range.getClientRects()).filter((rect) => rect.width > 0);
          const tops = [...new Set(rects.map((rect) => Math.round(rect.top)))].sort((a, b) => a - b);
          return { journalLines: tops.length, journalLastTop: tops[tops.length - 1]!, yearTop: yearSpan.getBoundingClientRect().top };
        },
        { journal: long, year: String(first.publication_year) },
      );
      expect(journalLines, "the long journal name wraps").toBeGreaterThan(1);
      expect(Math.abs(yearTop - journalLastTop), "the year sits on the journal's last line").toBeLessThanOrEqual(2);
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
      // 空著的那一格：看不到、裡面沒有東西、不在無障礙樹裡（dl 的報讀只有兩組）。
      const slot = block(page, "data").locator("[data-reading-slot]");
      await expect(slot).toHaveCount(1);
      await expect(slot).toBeHidden();
      expect(await slot.evaluate((element) => ({ children: element.childNodes.length, visibility: getComputedStyle(element).visibility }))).toEqual({
        children: 0,
        visibility: "hidden",
      });
      const tree = await block(page, "data").locator("[data-readings]").ariaSnapshot();
      expect(tree.match(/- term:/g)?.length ?? 0).toBe(2);
      const axe = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).include("[data-home-block='data']").withTags(AXE_TAGS).analyze();
      expect(axe.violations).toEqual([]);
    }
    // 手機只有兩列，空格不佔位置。
    await openHome(page, PHONE_500);
    await expect(readings(page)).toHaveCount(2);
    const tops = await readings(page).evaluateAll((elements) => elements.map((element) => Math.round(element.getBoundingClientRect().top)));
    expect(new Set(tops).size).toBe(2);
    expect(await block(page, "data").locator("[data-reading-slot]").evaluate((element) => getComputedStyle(element).display)).toBe("none");
    // Tab 走過整頁，不會停在資料現況的讀數以外的地方（空格裡沒有可以聚焦的東西）。
    await expect(block(page, "data").locator("[data-reading-slot] a, [data-reading-slot] button, [data-reading-slot] [tabindex]")).toHaveCount(0);
  });

  test("this week 0 with a total above 0 is not the first snapshot: all three readings stay, the 0 is plain text", async ({ page, apiMock }) => {
    apiMock.listRows = apiMock.listRows.map((entry) => ({ ...entry, this_week: false }));
    expect(cubeTotals().total).toBeGreaterThan(0);
    await openHome(page, { width: 1440, height: 900 });
    await expect(readings(page)).toHaveCount(3);
    await expect(reading(page, "thisWeek").locator("[data-reading-number]")).toHaveText("0");
    await expect(reading(page, "thisWeek").getByRole("link")).toHaveCount(0);
    await expect(block(page, "data").locator("[data-reading-slot]")).toHaveCount(0);
  });

  test("home first-snapshot: screenshots at 1440, 1000 and 500 without horizontal scrolling", async ({ page, apiMock, browserName }) => {
    firstSnapshotCube(apiMock);
    for (const width of [1440, 1000, 500]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(`${member.baseURL}/`);
      await expect(readings(page)).toHaveCount(2);
      await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
      await expect(chip(page, "erp")).toBeVisible();
      const tops = await readings(page).evaluateAll((elements) => elements.map((element) => Math.round(element.getBoundingClientRect().top)));
      expect(new Set(tops).size).toBe(width >= 900 ? 1 : 2);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      if (browserName === "chromium") {
        await page.screenshot({ path: `${SCREENSHOT_DIR}home-first-snapshot-${width}.png`, fullPage: true, animations: "disabled" });
      }
    }
  });
});
