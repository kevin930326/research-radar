// 系統首頁：兩步版（Story 4.5；EXPERIENCE.md 畫面 11、State Patterns「11. 系統首頁」；設計稿 home-member-two-step.html；
// epic-4h TASK「Kevin 2026-12-02 的決定」）。State Patterns 的五種狀態（文獻庫是空的、選的領域沒有最近的論文、載入中時搜尋框可以用、
// 只有失敗的區塊顯示訊息條、本週新增 0 篇）各一個測試；另外：領域選取與取消、第二步只畫有研究問題的那一行、文獻庫有論文時的區塊順序、
// 讀數的連結與不是連結、送出搜尋、品牌與登入後到 /、品牌的「目前這一頁」、找論文的「有摘要」標籤可以移除；三種寬度的整頁截圖（AR-69）。
// 資料是 fixtures/paper-list.json 的假清單與 fixtures/cube.json（自己編的）；預期的篇數用替身同一套規則算，不另寫一份數字。
import { fileURLToPath } from "node:url";

import type { Page } from "@playwright/test";

import QUESTIONS from "./fixtures/home-questions.json" with { type: "json" };

import { CUBE_FIXTURE, LIST_FIXTURES, PAPER_FIXTURES, filterListRows, gate, type ApiMockState, type ListFixtureRow } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
/** 第一步的六個領域（決定第 7 點；順序照設計稿）。 */
const TOPICS = ["erp", "supply_chain", "e_commerce", "it_project_management", "information_economics", "ai_data_analytics"];
const NUMBER = new Intl.NumberFormat("en-US");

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

async function openHome(page: Page, viewport = DESKTOP): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/`);
  await expect(page.locator("h1")).toHaveText(text("home:home.page.title"));
}

const block = (page: Page, name: "search" | "start" | "library" | "data") => page.locator(`[data-home-block='${name}']`);
const chip = (page: Page, key: string) => page.locator(`button[data-topic='${key}']`);
const rows = (page: Page) => block(page, "start").locator("[data-paper-row]");
const box = (page: Page) => page.getByRole("textbox", { name: text("search:search.box.label") });
const errorBar = (scope: ReturnType<Page["locator"]>) => scope.getByRole("alert").filter({ hasText: text("common:states.loadFailed.message") });
const reading = (page: Page, key: "total" | "withAbstract" | "thisWeek") => block(page, "data").locator(`[data-reading='${key}']`);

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
    // h1 只給螢幕報讀器（決定第 10 點）：只有一個、畫面上 1×1。
    await expect(page.locator("h1")).toHaveCount(1);
    expect(await page.locator("h1").evaluate((element) => element.getBoundingClientRect().width)).toBeLessThanOrEqual(1);
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);
    await expect(page.locator("main h2")).toHaveText([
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
    const erp = withQuestions(apiMock, [QUESTIONS.markdown, QUESTIONS.html]);
    expect(erp.length).toBeGreaterThan(2);
    await openHome(page);
    await chip(page, "erp").click();
    await expect(rows(page)).toHaveCount(erp.length);
    const questions = rows(page).locator("[data-research-question]");
    await expect(questions).toHaveCount(2);
    await expect(rows(page).nth(0).locator("[data-research-question]")).toContainText(text("ai:ai.badge.short"));
    await expect(rows(page).nth(0).locator("[data-ai-text]")).toHaveText(QUESTIONS.markdownPlain);
    // 模型的文字裡的 HTML 不變成元素。
    await expect(rows(page).locator("img")).toHaveCount(0);
    for (let index = 2; index < erp.length; index += 1) {
      await expect(rows(page).nth(index).locator("[data-research-question]")).toHaveCount(0);
    }
    // 每列：標題連到論文頁、期刊全名、「加入我的文獻庫」與「開啟全文」。
    const first = rows(page).first();
    await expect(first.getByRole("link", { name: erp[0]!.row.title })).toHaveAttribute("href", `/papers/${erp[0]!.row.id}`);
    const journal = PAPER_FIXTURES.displayNames.journals.find((entry) => entry.key === erp[0]!.row.journal)!.name;
    await expect(first).toContainText(journal);
    await expect(first.locator("[data-library='add']")).toBeVisible();
    await expect(first.locator("[data-open-full-text]")).toHaveAttribute("href", erp[0]!.row.doi_url!);
    // 研究問題只在首頁：找論文的同一篇不畫。
    await page.goto(`${member.baseURL}/search?topic=erp`);
    await expect(page.locator("[data-paper-row]").first()).toBeVisible();
    await expect(page.locator("[data-research-question]")).toHaveCount(0);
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
    await openHome(page);
    for (const name of ["start", "library", "data"] as const) {
      await expect(block(page, name).locator("[data-state='loading']")).toBeVisible();
    }
    await expect(block(page, "search").locator("[data-search-example]")).toHaveCount(3);
    await box(page).fill("trust");
    await box(page).press("Enter");
    await expect(page).toHaveURL(`${member.baseURL}/search?q=trust`);
    releaseNames();
    releaseLibrary();
    releaseCube();
  });

  test("error: only the failed block shows the message bar, and retrying it reloads only that block", async ({ page, apiMock }) => {
    apiMock.library = "failed";
    await openHome(page);
    await expect(errorBar(block(page, "library"))).toBeVisible();
    await expect(errorBar(block(page, "start"))).toHaveCount(0);
    await expect(errorBar(block(page, "data"))).toHaveCount(0);
    await expect(block(page, "start").locator("button[data-topic]")).toHaveCount(6);
    await expect(reading(page, "total").locator("[data-reading-number]")).toBeVisible();
    // 還不知道文獻庫有沒有論文：照空的排（兩步在上面）。
    await expect(page.locator("main h2").first()).toHaveText(`${text("home:home.start.titleLead")}${text("home:home.start.titleRest")}`);
    apiMock.library = "ok";
    await block(page, "library").getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(block(page, "library").locator("[data-library-row]")).toHaveCount(2);

    apiMock.cube = "failed";
    await openHome(page);
    await expect(errorBar(block(page, "data"))).toBeVisible();
    await expect(errorBar(block(page, "library"))).toHaveCount(0);
    await expect(errorBar(block(page, "start"))).toHaveCount(0);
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
    // 資料日期列在首頁不是連結（EXPERIENCE「資料日期列」）。
    await expect(block(page, "data").locator("[data-data-date]")).toBeVisible();
    await expect(block(page, "data").locator("[data-data-date-link]")).toHaveCount(0);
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
    await expect(page.locator("h1")).toHaveText(text("search:search.page.title"));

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

  test("brand goes to / and is the current page only on /", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search`);
    const brand = page.locator("header").getByRole("link").first();
    await expect(brand).toHaveAttribute("href", "/");
    await expect(brand).not.toHaveAttribute("aria-current", "page");
    await brand.click();
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await expect(page.locator("h1")).toHaveText(text("home:home.page.title"));
    await expect(brand).toHaveAttribute("aria-current", "page");
    // 導覽列的「找論文」在首頁不是目前頁。
    await expect(page.locator("header").getByRole("link", { name: text("nav:nav.links.search") })).not.toHaveAttribute("aria-current", "page");
  });

  test("signing in lands on the home page", async ({ page, apiMock }) => {
    apiMock.member = null;
    await page.goto(`${member.baseURL}/login`);
    await page.getByRole("button", { name: text("login:login.button.idle") }).click();
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await expect(page.locator("h1")).toHaveText(text("home:home.page.title"));
  });

  test("an expired login on any block goes back to the login page", async ({ page, apiMock }) => {
    apiMock.cube = "expired";
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page).toHaveURL(/\/login\?/);
    expect(new URL(page.url()).searchParams.get("next")).toBe("/");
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
      await expect(reading(page, "total").locator("[data-reading-number]")).toBeVisible();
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
    },
  },
];

for (const shot of SHOTS) {
  test(`home ${shot.name}: screenshots at 1440, 1000 and 500 without horizontal scrolling`, async ({ page, apiMock, browserName }) => {
    const release = shot.setup?.(apiMock);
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
    release?.();
  });
}
