// 問答頁（Story 5.4，成員版）：EXPERIENCE.md 畫面 16 與 State Patterns「16. 問答」的每一種狀態。回答是 qa-mock.ts 的假串流
// （內容照設計稿的示範，論文全是假的）；要看串流中途的樣子時用 stepQaStream 一個事件一個事件放行。
// 示範站的建置沒有問答另外在 qa-demo-build.spec.ts 檢查。
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

import { EXPECTED_MEMBER_HEADER, gate, KEEP_QA_NOTE, MEMBERS, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { axeSourceFor } from "./axe-source.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { QA_FIXTURES, stepQaStream, type QaEventFixture } from "./qa-mock.ts";

const member = SITES[0]!;
const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 500, height: 844 };
const { answers, papers } = QA_FIXTURES;
const PROVENANCE = (answers.answer.events.at(-1)![1] as { provenance: unknown }).provenance;
const DONE = { dropped_citations: 0, grounded: true, provenance: PROVENANCE, no_abstract: [] };

function text(key: string, values: Record<string, string | number> = {}): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

const input = (page: Page) => page.getByRole("textbox", { name: text("qa:qa.box.label") });
const send = (page: Page) => page.locator("[data-qa-send]");
const scopeButton = (page: Page, scope: "tracked" | "lab" | "personal") => page.getByRole("button", { name: text(`search:search.scope.${scope}`), exact: true });
const run = (page: Page) => page.locator("[data-qa-run]");
const cites = (page: Page) => page.locator("[data-qa-answer] [data-qa-cite]");
const sources = (page: Page) => page.locator("[data-qa-source]");
const remaining = (page: Page) => page.locator("[data-qa-remaining]");
const announced = (page: Page) => page.locator("[data-qa-announce]");
const failed = (page: Page) => page.locator("[data-qa-run='failed'] [data-state='error']");

/** 假回答裡第幾段文字事件（最後一個換行之後的那一截）。 */
const textAt = (name: "answer" | "dropped", index: number) =>
  (answers[name].events.filter(([event]) => event === "text")[index]![1] as { text: string }).text.split("\n").at(-1)!;
/** 送出去的問答請求的本文。 */
const asked = (state: ApiMockState) => state.requests.filter((request) => request.path === "/api/v1/qa").map((request) => request.body);
/** 讀了哪幾篇論文的資料。 */
const paperReads = (state: ApiMockState) => state.requests.filter((request) => request.path.startsWith("/api/v1/papers/")).map((request) => request.path.split("/").at(-1)!);
const paperAt = (index: number) => papers[index - 1]!;

async function open(page: Page, viewport = DESKTOP): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/qa`);
  await expect(page.locator("h1")).toHaveText(text("qa:qa.page.title"));
  // 題數（或今天用完、本月用完）讀到了才開始。
  await expect(page.locator("[data-qa-remaining], [data-state='limited'], [data-state='month']").first()).toBeVisible();
}

async function ask(page: Page, question: string): Promise<void> {
  await input(page).fill(question);
  await send(page).click();
}

/** 一個只有一段字、一個出處的回答；中間可以插別的事件。 */
function shortAnswer(words: string, done: object = {}): QaEventFixture[] {
  return [
    ["status", { code: "searching" }],
    ["status", { code: "composing" }],
    ["route", { route: "answer", topic_key: null }],
    ["text", { text: words }],
    ["citation", { number: 1, paper_id: paperAt(1).id }],
    ["done", { ...DONE, ...done }],
  ];
}

async function recordClipboard(page: Page): Promise<() => Promise<string[]>> {
  await page.addInitScript(() => {
    const written: string[] = [];
    (window as unknown as { __clipboard: string[] }).__clipboard = written;
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: (value: string) => {
          written.push(value);
          return Promise.resolve();
        },
      },
    });
  });
  return () => page.evaluate(() => (window as unknown as { __clipboard: string[] }).__clipboard);
}

// --- 1 空的 -----------------------------------------------------------------------------------------
test.describe("nothing asked yet", () => {
  test("three examples fill the box, take the focus there, and send nothing", async ({ page, apiMock: state }) => {
    await open(page);
    await expect(page).toHaveTitle(new RegExp(text("qa:qa.page.title")));
    await expect(page.locator("main")).toContainText(text("qa:qa.page.intro"));
    await expect(input(page)).toHaveAttribute("placeholder", text("qa:qa.box.placeholder"));
    await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 97 }));
    await expect(input(page)).toHaveAttribute("maxlength", "500");
    const examples = page.locator("[data-qa-example]");
    const words = ["directions", "trust", "remote"].map((key) => text(`qa:qa.example.${key}`));
    await expect(examples).toHaveText(words);
    for (const [index, word] of words.entries()) {
      await examples.nth(index).click();
      await expect(input(page)).toHaveValue(word);
      await expect(input(page)).toBeFocused();
    }
    await expect(run(page)).toHaveCount(0);
    expect(asked(state)).toEqual([]);
  });

  test("an empty box sends nothing; the question goes out as one clean line with its scope and member", async ({ page, apiMock: state }) => {
    const headers: (string | undefined)[] = [];
    page.on("request", (request) => {
      if (request.url().endsWith("/api/v1/qa")) headers.push(request.headers()[EXPECTED_MEMBER_HEADER.toLowerCase()]);
    });
    await open(page);
    await input(page).fill(" \n ");
    await send(page).click();
    await expect(input(page)).toBeFocused();
    expect(asked(state)).toEqual([]);
    await scopeButton(page, "lab").click();
    await expect(scopeButton(page, "lab")).toHaveAttribute("aria-pressed", "true");
    await input(page).fill("  first line\nsecond line​ ");
    await input(page).press("Enter");
    expect(asked(state)).toEqual([]);
    await input(page).press("ControlOrMeta+Enter");
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    expect(asked(state)).toEqual([{ question: "first line second line", scope: "lab" }]);
    expect(headers).toEqual([MEMBERS[0]!.member_id]);
    await expect(page.locator("[data-qa-question]")).toHaveText("first line second line");
    await expect(page.locator("[data-qa-meta]")).toContainText(text("search:search.scope.lab"));
  });
});

// --- 2 載入中 ---------------------------------------------------------------------------------------
test("loading: the two status lines come one after the other, the box is off, then the text arrives piece by piece", async ({ page, apiMock: state }) => {
  await page.clock.setFixedTime(new Date("2026-11-13T17:05:00Z"));
  const stream = await stepQaStream(page);
  const [hold, letGo] = gate();
  state.qa.askGate = hold;
  await open(page);
  // 給報讀器的那一塊在送出之前就在、換題不重建，依序是哪幾句都記下來。
  await expect(announced(page)).toHaveText("");
  await announced(page).evaluate((element) => {
    const heard: string[] = [];
    (window as unknown as { __heard: string[] }).__heard = heard;
    new MutationObserver(() => heard.push(element.textContent ?? "")).observe(element, { childList: true, characterData: true, subtree: true });
  });
  await ask(page, answers.answer.question);
  const status = page.locator("[data-qa-status]");
  await expect(status).toHaveText(text("qa:qa.status.searching"));
  await expect(input(page)).toBeDisabled();
  await expect(input(page)).toHaveValue("");
  await expect(send(page)).toBeDisabled();
  await expect(page.locator("[data-qa-question]")).toHaveText(answers.answer.question);
  await expect(page.locator("[data-qa-question]")).toBeFocused();
  await expect(page.locator("[data-qa-examples], [data-qa-note]")).toHaveCount(0);
  letGo();
  await stream.release(2);
  await expect(status).toHaveText(text("qa:qa.status.composing"));
  // 標題下面那一行：範圍與台北時間。
  await expect(page.locator("[data-qa-meta]")).toHaveText(`${text("search:search.scope.tracked")} · 2026-11-14 01:05`);
  // route 與第一段字。
  await stream.release(2);
  await expect(page.locator("[data-qa-answer]")).toHaveText(textAt("answer", 0));
  // AI 標章與「複製引用」等答完才有。
  await expect(page.locator("[data-ai-badge], [data-qa-copy]")).toHaveCount(0);
  await stream.release(2);
  await expect(cites(page)).toHaveCount(1);
  await expect(sources(page)).toHaveCount(1);
  await stream.release();
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await expect(status).toHaveCount(0);
  await expect(input(page)).toBeEnabled();
  expect(await stream.aborted()).toBe(0);
  // 報讀器只聽到三句短句，不逐字念回答；回答不在任何會自己念的區塊裡。
  expect(await page.evaluate(() => (window as unknown as { __heard: string[] }).__heard)).toEqual([
    text("qa:qa.status.searching"),
    text("qa:qa.status.composing"),
    text("qa:qa.status.done"),
  ]);
  await expect(page.locator("[aria-live] [data-qa-answer], [role='status'] [data-qa-answer]")).toHaveCount(0);
});

test("leaving the page stops the stream", async ({ page }) => {
  const stream = await stepQaStream(page);
  await open(page);
  await ask(page, answers.answer.question);
  await stream.release(4);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await page.locator("header").getByRole("link", { name: text("search:search.page.title"), exact: true }).click();
  await expect(page).toHaveURL(`${member.baseURL}/search`);
  await expect.poll(() => stream.aborted()).toBe(1);
});

// --- 3 回答 -----------------------------------------------------------------------------------------
test("answer: text, numbers, sources, AI badge, copied citations, and the last line", async ({ page, apiMock: state }) => {
  const clipboard = await recordClipboard(page);
  await open(page);
  await ask(page, answers.dropped.question);
  await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
  // 本文：一段一段，編號在字裡面。
  const paragraphs = page.locator("[data-qa-answer] > p");
  await expect(paragraphs).toHaveCount(4);
  await expect(paragraphs.nth(1)).toContainText(textAt("dropped", 0));
  await expect(cites(page)).toHaveCount(3);
  await expect(page.getByRole("link", { name: text("qa:qa.answer.cite", { number: 2 }), exact: true })).toContainText("[2]");
  // 出處清單：標題連到論文頁、期刊全名 · 年份。
  await expect(sources(page)).toHaveCount(3);
  for (const [index, number] of [9, 10, 11].entries()) {
    const paper = paperAt(number);
    const row = sources(page).nth(index);
    await expect(row).toContainText(`[${index + 1}]`);
    await expect(row.getByRole("link", { name: paper.title, exact: true })).toHaveAttribute("href", `/papers/${paper.id}`);
    await expect(row).toContainText(`Journal of Management Information Systems · ${paper.publication_year}`);
  }
  await expect(page.locator("[data-qa-sources]")).toContainText(text("qa:qa.answer.sourceCount", { count: 3 }));
  await expect(run(page).getByRole("button", { name: new RegExp(text("ai:ai.badge.full")) })).toBeVisible();
  await expect(page.locator("[data-qa-single]")).toHaveText(text("qa:qa.answer.single"));
  // 一題一篇只讀一次；有出處的回答少一題。
  expect(paperReads(state).sort()).toEqual([9, 10, 11].map((number) => paperAt(number).id).sort());
  await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 96 }));
  // 複製引用：一篇一段 APA（寫死，和 formatApa 的規則對）。沒有「複製回答」。
  const copy = page.locator("[data-qa-copy]");
  await expect(copy).toHaveText(text("qa:qa.answer.copy"));
  await copy.click();
  await expect(copy).toHaveText(text("qa:qa.answer.copied"));
  expect(await clipboard()).toEqual([APA]);
  await expect(page.locator("[data-qa-run] button", { hasText: text("qa:qa.answer.copy").slice(0, 2) })).toHaveCount(1);
});

/** 出處 9、10、11 的 APA（formatApa 的格式，人工核對過）。 */
const APA = [
  "Example, A., & Sample, J. (2025). Mixed Signals: The Effects of Online Rating Discrepancy on User Trust. Journal of Management Information Systems, 12(3), 101–124. https://doi.org/10.5555/qa.9",
  "Example, A. (2023). Trust in Online Ride-Sharing Transactions: Impacts of Heterogeneous Order Features. Journal of Management Information Systems, 12(3), 101–124. https://doi.org/10.5555/qa.10",
  "Example, A., & Sample, J. (2023). Influence of Media Capabilities on Trust in the Sharing Economy. Journal of Management Information Systems, 12(3), 101–124. https://doi.org/10.5555/qa.11",
].join("\n");

test("a number jumps to its paper in the list, with the keyboard too", async ({ page }) => {
  await open(page, { width: 1280, height: 500 });
  await ask(page, answers.answer.question);
  await expect(cites(page)).toHaveCount(5);
  const last = sources(page).nth(4);
  await expect(last).not.toBeInViewport();
  await cites(page).nth(4).click();
  await expect(last).toBeInViewport();
  await expect(last).toBeFocused();
  await expect(last.locator("[data-qa-hit]")).toHaveCount(1);
  expect(new URL(page.url()).hash).toBe("");
  await cites(page).nth(1).focus();
  await page.keyboard.press("Enter");
  await expect(sources(page).nth(1)).toBeFocused();
  await expect(page.locator("[data-qa-hit]")).toHaveCount(1);
});

test("one paper under two numbers is listed and read once; a paper that cannot be read does not hide the others", async ({ page, apiMock: state }) => {
  const clipboard = await recordClipboard(page);
  state.qa.missingPapers = [paperAt(2).id];
  state.qa.events = [
    ["route", { route: "answer", topic_key: null }],
    ["text", { text: "one" }],
    ["citation", { number: 1, paper_id: paperAt(1).id }],
    ["citation", { number: 2, paper_id: paperAt(2).id }],
    ["text", { text: "two" }],
    ["citation", { number: 3, paper_id: paperAt(1).id }],
    ["done", { ...DONE, no_abstract: [{ paper_id: paperAt(2).id, cited_by_count: 3, publication_year: 2019 }] }],
  ];
  await open(page);
  await ask(page, "a question");
  await expect(cites(page)).toHaveCount(3);
  await expect(sources(page)).toHaveCount(2);
  await expect(sources(page).nth(0)).toContainText(paperAt(1).title);
  await expect(sources(page).nth(1)).toHaveText(`[2]${text("common:states.loadFailed.message")}`);
  expect(paperReads(state).sort()).toEqual([paperAt(1).id, paperAt(2).id].sort());
  await page.locator("[data-qa-copy]").click();
  await expect(page.locator("[data-qa-copy]")).toHaveText(text("qa:qa.answer.copied"));
  const [copied] = await clipboard();
  expect(copied!.split("\n")).toHaveLength(1);
  expect(copied).toContain(paperAt(1).title);
  // 第三個編號指到同一篇：跳到第一列。
  await cites(page).nth(2).click();
  await expect(sources(page).nth(0)).toBeFocused();
});

test("papers still being read are placeholders and cannot be copied yet", async ({ page, apiMock: state }) => {
  const [hold, letGo] = gate();
  await open(page);
  state.paperGate = hold;
  await ask(page, answers.dropped.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await expect(page.locator("[data-qa-source] [data-state='loading']")).toHaveCount(3);
  await expect(page.locator("[data-qa-copy]")).toBeDisabled();
  letGo();
  await expect(page.locator("[data-qa-source] [data-state='loading']")).toHaveCount(0);
  await expect(page.locator("[data-qa-copy]")).toBeEnabled();
});

test("without the display names: counting questions go to the trend overview and nothing half-named can be copied", async ({ page, apiMock: state }) => {
  state.displayNames = "failed";
  await open(page);
  await ask(page, answers.count.question);
  await expect(page.locator("[data-qa-trend]")).toHaveText(text("qa:qa.count.all"));
  await expect(page.locator("[data-qa-trend]")).toHaveAttribute("href", "/trend");
  await ask(page, answers.dropped.question);
  await expect(sources(page).nth(2)).toContainText(paperAt(11).title);
  await expect(page.locator("[data-qa-copy]")).toBeDisabled();
});

// --- 4、5 不信任模型的字 -----------------------------------------------------------------------------
test("only citation events make sources: a [9] written in the text is just text", async ({ page, apiMock: state }) => {
  state.qa.events = shortAnswer("trust drops [9], and also [10](#qa-source-1) says so");
  await open(page);
  await ask(page, "a question");
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await expect(page.locator("[data-qa-answer]")).toContainText("trust drops [9]");
  await expect(page.locator("[data-qa-answer] a")).toHaveCount(1);
  await expect(cites(page)).toHaveText(["⁠[1]⁠"]);
  await expect(sources(page)).toHaveCount(1);
  await expect(page.locator("[data-qa-sources]")).not.toContainText("[9]");
});

test("model text is cleaned: tags, links and scripts do not become elements", async ({ page, apiMock: state }) => {
  const dialogs: string[] = [];
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.message());
    void dialog.dismiss();
  });
  state.qa.events = shortAnswer(
    'before <img src=x onerror="window.__xss=1"><script>window.__xss=2</script><a href="https://example.com/a">one</a>[two](https://example.com/b)' +
      "[three](javascript:window.__xss=3)![four](https://example.com/c.png)<https://example.com/d> after",
  );
  await open(page);
  await ask(page, "a question");
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  const answer = page.locator("[data-qa-answer]");
  await expect(answer).toContainText("before ");
  await expect(answer).toContainText(" after");
  expect(await page.locator("[data-qa-answer] [data-ai-text]").count()).toBeGreaterThan(0);
  await expect(answer.locator("[data-ai-text]").locator("a, img, script, iframe, style, svg, [onclick], [onerror], [href], [src]")).toHaveCount(0);
  await expect(answer.locator("a")).toHaveCount(1);
  expect(await page.evaluate(() => (window as unknown as { __xss?: number }).__xss)).toBeUndefined();
  expect(dialogs).toEqual([]);
});

// --- 6 部分出處沒通過驗證 ---------------------------------------------------------------------------
for (const dropped of [0, 2]) {
  test(`${dropped} sources failed the check: ${dropped === 0 ? "no line" : "the line says how many"}`, async ({ page, apiMock: state }) => {
    state.qa.events = shortAnswer("one", { dropped_citations: dropped });
    await open(page);
    await ask(page, "a question");
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    const line = page.getByText(text("qa:qa.answer.dropped", { count: 2 }), { exact: true });
    await expect(line).toHaveCount(dropped === 0 ? 0 : 1);
    if (dropped === 0) await expect(run(page)).not.toContainText(text("qa:qa.answer.dropped", { count: 0 }));
  });
}

// --- 7 找不到、計數題、研究問題 ---------------------------------------------------------------------
test.describe("not found", () => {
  test("says which scope; 'find papers' takes the sentence and the scope to the search page", async ({ page, apiMock: state }) => {
    await open(page);
    await scopeButton(page, "lab").click();
    await ask(page, answers.notFound.question);
    const area = page.locator("[data-qa-route='not_found']");
    await expect(area).toContainText(text("qa:qa.notFound.message", { scope: text("search:search.scope.lab") }));
    await expect(page.locator("[data-ai-badge], [data-qa-answer], [data-qa-sources], [data-qa-single]")).toHaveCount(0);
    await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 97 }));
    await area.getByRole("link", { name: text("qa:qa.notFound.search") }).click();
    await expect(page.locator("h1")).toHaveText(text("search:search.page.title"));
    const params = new URL(page.url()).searchParams;
    expect(params.get("q")).toBe(answers.notFound.question);
    expect(params.get("scope")).toBe("lab");
    expect(asked(state)).toHaveLength(1);
  });

  test("'another scope' puts the question back and moves to the scopes without sending", async ({ page, apiMock: state }) => {
    await open(page);
    await ask(page, answers.notFound.question);
    await page.getByRole("button", { name: text("qa:qa.notFound.scope") }).click();
    await expect(input(page)).toHaveValue(answers.notFound.question);
    await expect(scopeButton(page, "tracked")).toBeFocused();
    expect(asked(state)).toHaveLength(1);
  });

  test("an answer with nothing verified is shown as not found, without its text", async ({ page, apiMock: state }) => {
    state.qa.events = [["route", { route: "answer", topic_key: null }], ["text", { text: "words without support" }], ["done", { ...DONE, grounded: false, dropped_citations: 1 }]];
    await open(page);
    await ask(page, "a question");
    await expect(page.locator("[data-qa-route='not_found']")).toBeVisible();
    await expect(page.getByText("words without support")).toHaveCount(0);
  });
});

test.describe("counting questions", () => {
  test("with a topic: the link opens the trend page on that very topic, and no question is used", async ({ page }) => {
    await open(page);
    await ask(page, answers.count.question);
    const area = page.locator("[data-qa-route='count_redirect']");
    await expect(area).toContainText(text("qa:qa.count.message"));
    await expect(area).toContainText(text("qa:qa.count.free"));
    await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 97 }));
    const link = area.getByRole("link");
    await expect(link).toHaveText(text("qa:qa.count.topic", { topic: "ERP " }));
    await link.click();
    await expect(page).toHaveURL(`${member.baseURL}/trend?topic=erp`);
    await expect(page.locator("[data-trend-title]")).toContainText("ERP");
  });

  for (const [label, key] of [["no topic", null], ["a topic that is not in the list", "nope"]] as const) {
    test(`${label}: the link opens the trend page`, async ({ page, apiMock: state }) => {
      state.qa.events = [["route", { route: "count_redirect", topic_key: key }], ["done", { ...DONE, grounded: false }]];
      await open(page);
      await ask(page, "how many a year?");
      const link = page.locator("[data-qa-route='count_redirect']").getByRole("link");
      await expect(link).toHaveText(text("qa:qa.count.all"));
      await link.click();
      await expect(page).toHaveURL(`${member.baseURL}/trend`);
    });
  }
});

test("research questions: one way out, no question used; it asks for the existing work and answers (AR-59)", async ({ page, apiMock: state }) => {
  await open(page);
  await ask(page, answers.research.question);
  const area = page.locator("[data-qa-route='research_question']");
  await expect(area).toContainText(text("qa:qa.research.message"));
  await expect(area.locator("a, button")).toHaveCount(1);
  await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 97 }));
  await area.getByRole("button", { name: text("qa:qa.research.organize") }).click();
  await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
  const question = `${text("qa:qa.research.prefix")}${answers.research.question}`;
  await expect(page.locator("[data-qa-question]")).toHaveText(question);
  await expect(cites(page)).toHaveCount(5);
  expect(asked(state)).toEqual([{ question: answers.research.question, scope: "tracked" }, { question, scope: "tracked" }]);
  await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 96 }));
});

// --- 8 錯誤 -----------------------------------------------------------------------------------------
test.describe("the question did not finish", () => {
  const HALF = answers.answer.events.slice(0, 6);
  const BROKEN: [string, (state: ApiMockState) => void][] = [
    ["an error event after half an answer", (state) => (state.qa.events = [...HALF, ["error", { code: "qa_failed" }]])],
    ["the stream ends half way", (state) => (state.qa.events = HALF)],
    ["an event with a wrong type", (state) => (state.qa.events = [...HALF, ["citation", { number: "2", paper_id: paperAt(2).id }]])],
    ["503", (state) => (state.qa.ask = "unavailable")],
    ["429 request_rejected", (state) => (state.qa.ask = "rejected")],
  ];
  for (const [label, breakIt] of BROKEN) {
    test(`${label}: nothing of the answer stays, and retry sends the same question and scope`, async ({ page, apiMock: state }) => {
      breakIt(state);
      await open(page);
      await scopeButton(page, "lab").click();
      await ask(page, answers.answer.question);
      await expect(failed(page)).toContainText(text("qa:qa.failed.message"));
      await expect(failed(page)).toContainText(text("qa:qa.count.free"));
      await expect(page.locator("[data-qa-answer], [data-qa-sources], [data-qa-no-abstract], [data-ai-badge]")).toHaveCount(0);
      await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 97 }));
      await expect(input(page)).toBeEnabled();
      // 送出後才換範圍、打別的字：重試還是原來那一題、那個範圍。
      await scopeButton(page, "tracked").click();
      await input(page).fill("another question");
      state.qa.events = null;
      state.qa.ask = "auto";
      await failed(page).getByRole("button", { name: text("qa:qa.failed.retry") }).click();
      await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
      await expect(cites(page)).toHaveCount(5);
      // 正在打的那一句還在。
      await expect(input(page)).toHaveValue("another question");
      const same = { question: answers.answer.question, scope: "lab" };
      expect(asked(state)).toEqual([same, same]);
    });
  }

  test("half an answer that was already on the screen is taken away", async ({ page, apiMock: state }) => {
    const stream = await stepQaStream(page);
    state.qa.events = [...HALF, ["error", { code: "qa_failed" }]];
    await open(page);
    await ask(page, answers.answer.question);
    await stream.release(6);
    await expect(page.locator("[data-qa-answer]")).toContainText(textAt("answer", 0));
    await expect(sources(page)).toHaveCount(1);
    // 焦點剛好在要拿掉的那一列上：移回標題，不掉到頁面最上面。
    await cites(page).first().click();
    await expect(sources(page).first()).toBeFocused();
    await stream.release();
    await expect(failed(page)).toBeVisible();
    await expect(page.locator("[data-qa-question]")).toBeFocused();
    await expect(announced(page)).toHaveText(text("qa:qa.failed.message"));
    await expect(page.locator("[data-qa-answer], [data-qa-sources]")).toHaveCount(0);
    await expect(run(page)).not.toContainText(textAt("answer", 0));
  });
});

// --- 9 今天用完、本月用完 ---------------------------------------------------------------------------
test.describe("today's questions are used up", () => {
  test("from the start: the box is off, no link without a sentence; the number comes from the API", async ({ page, apiMock: state }) => {
    state.qa.status = { remaining_questions: 0, daily_question_limit: 30, qa_retrieval_only: false, processing_uploads: 0, unseen_uploads: 0, awaiting_confirmation: 0 };
    await open(page);
    const notice = page.locator("[data-state='limited']");
    await expect(notice).toHaveText(text("qa:qa.limit.message", { count: 30 }));
    await expect(input(page)).toBeDisabled();
    await expect(send(page)).toBeDisabled();
    await expect(remaining(page)).toHaveCount(0);
    await expect(page.locator("[data-qa-find-papers], [data-qa-examples]")).toHaveCount(0);
  });

  test("429 on sending: the sentence stays in the box and the link takes it to the search page", async ({ page, apiMock: state }) => {
    state.qa.ask = "limit";
    await open(page);
    await scopeButton(page, "lab").click();
    await ask(page, answers.answer.question);
    const notice = page.locator("[data-state='limited']");
    await expect(notice).toContainText(text("qa:qa.limit.message", { count: 100 }));
    await expect(notice).toBeFocused();
    await expect(input(page)).toHaveValue(answers.answer.question);
    await expect(input(page)).toBeDisabled();
    await expect(send(page)).toBeDisabled();
    await expect(run(page)).toHaveCount(0);
    expect(asked(state)).toHaveLength(1);
    await notice.getByRole("link", { name: text("qa:qa.notFound.search") }).click();
    await expect(page.locator("h1")).toHaveText(text("search:search.page.title"));
    const params = new URL(page.url()).searchParams;
    expect(params.get("q")).toBe(answers.answer.question);
    expect(params.get("scope")).toBe("lab");
  });
});

// epic-6g PR 6 第 1 輪修正 W1、W6：本月用完時列出的論文和找論文同一種列，移出被擋（409）也在那一列下面寫原因。
test("this month's questions are used up: a found paper with my own PDF is not removed, the reason is under that row; titles keep their column from 1200 to 1232px", async ({ page, apiMock: state }) => {
  state.qa.status = { ...state.qa.status, qa_retrieval_only: true };
  state.libraryIds = state.listRows.map((entry) => entry.row.id);
  await open(page);
  await ask(page, "Trust");
  const found = page.locator("[data-qa-found] [data-paper-row]");
  await expect(found.first()).toBeVisible();
  for (const width of [1200, 1210, 1231, 1232]) {
    await page.setViewportSize({ width, height: 900 });
    for (const current of await found.all()) {
      const title = (await current.locator("h3").boundingBox())!;
      const actions = (await current.locator("[data-library='add'], [data-library='added']").boundingBox())!;
      expect(title.width, `${width} title`).toBeGreaterThan(400);
      expect(actions.x, `${width} actions beside the title`).toBeGreaterThanOrEqual(title.x + title.width);
    }
  }
  const id = (await found.first().getAttribute("data-paper-row"))!;
  const row = page.locator(`[data-qa-found] [data-paper-row="${id}"]`);
  state.myPdf.refuseRemove[id] = "library_item_has_pdf";
  await row.locator("[data-library='remove']").click();
  await expect(row.locator("[data-library-why]")).toHaveText(text("library:library.why.hasPdf"));
  await expect(page.locator("[data-library-why]")).toHaveCount(1);
  await expect(row.locator("[data-library='added']")).toBeVisible();
});

test.describe("my status cannot be read, is slow, or comes back old", () => {
  const openWithoutStatus = async (page: Page) => {
    await page.setViewportSize(DESKTOP);
    const read = page.waitForResponse((response) => response.url().endsWith("/api/v1/me/status"));
    await page.goto(`${member.baseURL}/qa`);
    await read;
  };

  test("a question still goes out, only the number is missing", async ({ page, apiMock: state }) => {
    state.qa.statusResult = "failed";
    await openWithoutStatus(page);
    await expect(remaining(page)).toHaveCount(0);
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
  });

  test("429 then leaves a way out and the focus on it", async ({ page, apiMock: state }) => {
    state.qa.statusResult = "failed";
    state.qa.ask = "limit";
    await openWithoutStatus(page);
    await scopeButton(page, "lab").click();
    await ask(page, answers.answer.question);
    const notice = page.locator("[data-state='limited']");
    await expect(notice).toBeFocused();
    await expect(notice).toHaveText(text("qa:qa.notFound.search"));
    await expect(notice.getByRole("link")).toHaveAttribute("href", /scope=lab/);
    await expect(input(page)).toBeDisabled();
    await expect(input(page)).toHaveValue(answers.answer.question);
  });

  test("sent before the status is known: waits for it, and does not ask when the month is used up", async ({ page, apiMock: state }) => {
    const [hold, letGo] = gate();
    state.qa.status = { ...state.qa.status, qa_retrieval_only: true };
    state.qa.statusGate = hold;
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/qa`);
    await ask(page, "Trust");
    await expect(page.locator("[data-qa-status]")).toBeVisible();
    letGo();
    await expect(page.locator("[data-state='month']")).toBeFocused();
    await expect(page.locator("[data-qa-found] [data-paper-row]").first()).toBeVisible();
    expect(asked(state)).toEqual([]);
  });

  test("an older status that arrives late does not undo what the answer said", async ({ page, apiMock: state }) => {
    await open(page);
    const [hold, letGo] = gate();
    state.qa.statusGate = hold;
    const late = page.waitForRequest((request) => request.url().endsWith("/api/v1/me/status"));
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
    const request = await late;
    await ask(page, answers.answer.question);
    await expect(remaining(page)).toHaveText(text("qa:qa.box.remaining", { count: 96 }));
    // 記下之後畫面上出現過的每一個題數：再問一題會把數字寫回 96，只看最後的數字看不出中間被蓋掉過。
    await page.locator("main").evaluate((main) => {
      const seen: string[] = [];
      (window as unknown as { __seen: string[] }).__seen = seen;
      new MutationObserver(() => {
        const now = main.querySelector("[data-qa-remaining]")?.textContent;
        if (now !== undefined && now !== null) seen.push(now);
      }).observe(main, { childList: true, characterData: true, subtree: true });
    });
    const answered = request.response();
    letGo();
    await (await answered)?.finished();
    await ask(page, answers.research.question);
    await expect(run(page)).toHaveAttribute("data-qa-route", "research_question");
    const seen = await page.evaluate(() => (window as unknown as { __seen: string[] }).__seen);
    expect([...new Set(seen)]).toEqual([text("qa:qa.box.remaining", { count: 96 })]);
  });
});

test.describe("this month's quota is used up", () => {
  const searches = (requests: string[]) => requests.map((url) => new URL(url).searchParams).filter((params) => params.get("q") !== null);

  test("sending searches for papers and never asks", async ({ page, apiMock: state }) => {
    const lists: string[] = [];
    page.on("request", (request) => {
      if (new URL(request.url()).pathname === "/api/v1/papers") lists.push(request.url());
    });
    // 今天的題數也用完時照本月的：找論文不用題數。
    state.qa.status = { remaining_questions: 0, daily_question_limit: 100, qa_retrieval_only: true, processing_uploads: 0, unseen_uploads: 0, awaiting_confirmation: 0 };
    await open(page);
    await expect(page.locator("[data-state='month']")).toHaveText(text("qa:qa.month.message"));
    await expect(page.locator("[data-state='limited']")).toHaveCount(0);
    await expect(send(page)).toHaveText(text("qa:qa.box.find"));
    await scopeButton(page, "lab").click();
    await ask(page, "Trust");
    const found = page.locator("[data-qa-found]");
    await expect(found.locator("[data-paper-row]").first()).toBeVisible();
    expect(await found.locator("[data-paper-row]").count()).toBeLessThanOrEqual(3);
    await expect(input(page)).toHaveValue("Trust");
    expect(asked(state)).toEqual([]);
    const sent = searches(lists);
    expect(sent).toHaveLength(1);
    expect([sent[0]!.get("q"), sent[0]!.get("scope")]).toEqual(["Trust", "lab"]);
    await found.getByRole("link", { name: text("qa:qa.month.all") }).click();
    await expect(page.locator("h1")).toHaveText(text("search:search.page.title"));
    const params = new URL(page.url()).searchParams;
    expect([params.get("q"), params.get("scope")]).toEqual(["Trust", "lab"]);
  });

  test("the server says so only after sending: the page turns into the same view", async ({ page, apiMock: state }) => {
    state.qa.events = answers.retrieval.events;
    await open(page);
    await expect(page.locator("[data-state='month']")).toHaveCount(0);
    await ask(page, "Trust");
    await expect(page.locator("[data-state='month']")).toBeFocused();
    await expect(page.locator("[data-qa-found] [data-paper-row]").first()).toBeVisible();
    await expect(run(page)).toHaveCount(0);
    expect(asked(state)).toHaveLength(1);
    // 再送一次不再問。
    await ask(page, "Ledger");
    await expect(page.locator("[data-qa-found] [data-paper-row]").first()).toContainText("Ledger");
    expect(asked(state)).toHaveLength(1);
  });

  test("nothing found, or the search fails", async ({ page, apiMock: state }) => {
    state.qa.status = { ...state.qa.status, qa_retrieval_only: true };
    await open(page);
    await ask(page, "zzz nothing like this");
    await expect(page.locator("[data-state='none']")).toHaveText(text("search:search.none.message"));
    await expect(page.locator("[data-qa-see-all]")).toHaveCount(0);
    state.list = "failed";
    await ask(page, "Trust");
    await expect(page.getByText(text("common:states.loadFailed.message"))).toBeVisible();
    state.list = "ok";
    await page.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(page.locator("[data-qa-found] [data-paper-row]").first()).toBeVisible();
    // 「找到 N 篇」和畫面上那一句相同（數字前後的空白不比）。
    const heard = (await announced(page).textContent()) ?? "";
    expect(heard).toMatch(/\d/);
    expect(((await page.locator("[data-qa-found]").textContent()) ?? "").replace(/\s/g, "")).toContain(heard.replace(/\s/g, ""));
    expect(asked(state)).toEqual([]);
  });

  test("used up after an answer: the papers found take its place", async ({ page, apiMock: state }) => {
    await open(page);
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    state.qa.status = { ...state.qa.status, qa_retrieval_only: true };
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
    await expect(page.locator("[data-state='month']")).toBeVisible();
    await expect(run(page)).toHaveCount(1);
    await ask(page, "Trust");
    await expect(page.locator("[data-qa-found] [data-paper-row]").first()).toBeVisible();
    await expect(run(page)).toHaveCount(0);
    expect(asked(state)).toHaveLength(1);
  });
});

// --- 10 文獻庫是空的 --------------------------------------------------------------------------------
test.describe("scope is my library", () => {
  test("an empty library: not asked; 'all tracked journals' switches and sends", async ({ page, apiMock: state }) => {
    state.libraryIds = [];
    await open(page);
    await scopeButton(page, "personal").click();
    await ask(page, answers.answer.question);
    const notice = page.locator("[data-state='library-empty']");
    await expect(notice).toContainText(text("qa:qa.library.empty"));
    await expect(notice).toBeFocused();
    await expect(notice.getByRole("button")).toHaveText([text("qa:qa.library.tracked")]);
    // 「上傳或匯入」（Story 6.11）：到上傳頁、長得像按鈕的連結（決定第 189 項）。
    await expect(notice.getByRole("link")).toHaveText([text("qa:qa.library.upload")]);
    await expect(notice.getByRole("link")).toHaveAttribute("href", "/upload");
    await expect(input(page)).toHaveValue(answers.answer.question);
    expect(asked(state)).toEqual([]);
    await notice.getByRole("button").click();
    await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
    await expect(scopeButton(page, "tracked")).toHaveAttribute("aria-pressed", "true");
    await expect(notice).toHaveCount(0);
    expect(asked(state)).toEqual([{ question: answers.answer.question, scope: "tracked" }]);
  });

  test("an empty library on a phone: choosing another scope keeps the focus there", async ({ page, apiMock: state }) => {
    state.libraryIds = [];
    await open(page, PHONE);
    await scopeButton(page, "personal").click();
    await ask(page, answers.answer.question);
    await expect(page.locator("[data-state='library-empty']")).toBeFocused();
    await expect(page.locator("[data-qa-dock]")).toHaveCount(0);
    await scopeButton(page, "lab").focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("[data-qa-dock]")).toBeVisible();
    await expect(scopeButton(page, "lab")).toBeFocused();
    await expect(input(page)).toHaveValue(answers.answer.question);
  });

  test("an emptied box and 'all tracked journals': the notice goes away, nothing is sent", async ({ page, apiMock: state }) => {
    state.libraryIds = [];
    await open(page);
    await scopeButton(page, "personal").click();
    await ask(page, "a question");
    // 等焦點移到說明之後才動輸入框（清空是全選再按刪除鍵，焦點還在移的話會落空）。
    await expect(page.locator("[data-state='library-empty']")).toBeFocused();
    await input(page).fill("");
    await page.locator("[data-qa-ask-all]").click();
    await expect(page.locator("[data-state='library-empty']")).toHaveCount(0);
    await expect(input(page)).toBeFocused();
    expect(asked(state)).toEqual([]);
  });

  test("with papers in it the question goes out", async ({ page, apiMock: state }) => {
    await open(page);
    await scopeButton(page, "personal").click();
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
    expect(asked(state)).toEqual([{ question: answers.answer.question, scope: "personal" }]);
  });
});

// --- 11 可能相關、但沒有摘要 -------------------------------------------------------------------------
test.describe("possibly related, without an abstract", () => {
  const block = (page: Page) => page.locator("[data-qa-no-abstract]");

  test("under an answer: heading, count, citations only when known; not a source", async ({ page }) => {
    const clipboard = await recordClipboard(page);
    await open(page);
    await ask(page, answers.answer.question);
    await expect(block(page)).toContainText(text("qa:qa.noAbstract.heading"));
    await expect(block(page)).toContainText(text("qa:qa.noAbstract.count", { count: 3 }));
    const rows = page.locator("[data-qa-no-abstract-paper]");
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0)).toContainText(`MIS Quarterly · 2022 · ${text("qa:qa.noAbstract.cited", { count: 214 })}`);
    await expect(rows.nth(0).getByRole("link")).toHaveAttribute("href", `/papers/${paperAt(6).id}`);
    await expect(rows.nth(2)).toContainText("Journal of Management Information Systems · 2019");
    await expect(rows.nth(2)).not.toContainText(text("qa:qa.noAbstract.cited", { count: "" }).trim().slice(0, 3));
    await expect(block(page)).not.toContainText("[");
    await page.locator("[data-qa-copy]").click();
    await expect(page.locator("[data-qa-copy]")).toHaveText(text("qa:qa.answer.copied"));
    expect((await clipboard())[0]).not.toContain(paperAt(6).title);
  });

  test("under not found; never under counting and research questions", async ({ page, apiMock: state }) => {
    await open(page);
    await ask(page, answers.notFound.question);
    await expect(page.locator("[data-qa-no-abstract-paper]")).toHaveCount(1);
    for (const question of [answers.count.question, answers.research.question]) {
      await ask(page, question);
      await expect(page.locator("[data-qa-question]")).toHaveText(question);
      await expect(run(page)).toHaveAttribute("data-qa-run", "done");
      await expect(block(page)).toHaveCount(0);
    }
    // 那兩種路由的假資料裡也有一篇：沒有去讀它。
    expect(paperReads(state)).toEqual([paperAt(12).id]);
  });

  test("at most five; none at all leaves no block", async ({ page, apiMock: state }) => {
    const items = papers.slice(5, 11).map((paper) => ({ paper_id: paper.id, cited_by_count: 0, publication_year: paper.publication_year }));
    state.qa.events = shortAnswer("one", { no_abstract: items });
    await open(page);
    await ask(page, "question one");
    await expect(page.locator("[data-qa-no-abstract-paper]")).toHaveCount(5);
    await expect(block(page)).toContainText(text("qa:qa.noAbstract.count", { count: 5 }));
    await expect(page.locator("[data-qa-no-abstract-paper]").first()).toContainText(text("qa:qa.noAbstract.cited", { count: 0 }));
    state.qa.events = shortAnswer("two");
    await ask(page, "question two");
    await expect(page.locator("[data-qa-question]")).toHaveText("question two");
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    await expect(block(page)).toHaveCount(0);
    await expect(page.getByText(text("qa:qa.noAbstract.heading"))).toHaveCount(0);
  });
});

// --- 12 第一次進來的說明 -----------------------------------------------------------------------------
test("the first-time note: closed once, it stays closed; the browser keeps one mark and nothing about the question", async ({ page }) => {
  await open(page);
  const note = page.locator("[data-qa-note]");
  await expect(note).toContainText(text("qa:qa.note.text"));
  await expect(note.getByRole("link", { name: text("qa:qa.note.link") })).toHaveAttribute("href", "/notice");
  // 沒關就一直在（替身平常每次開頁都清掉記號，先請它留著）。
  await page.evaluate((key) => window.sessionStorage.setItem(key, "1"), KEEP_QA_NOTE);
  await page.reload();
  await expect(note).toBeVisible();
  expect(await page.evaluate(() => window.localStorage.length)).toBe(0);
  await note.getByRole("button", { name: text("qa:qa.note.close") }).click();
  await expect(note).toHaveCount(0);
  await expect(input(page)).toBeFocused();
  await ask(page, answers.answer.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  expect(await page.evaluate(() => Object.entries(window.localStorage))).toEqual([["research-radar:qa-note-closed", "1"]]);
  const session = await page.evaluate(() => JSON.stringify(Object.entries(window.sessionStorage)));
  expect(session).not.toContain(answers.answer.question);
  // 網址只多這一筆紀錄的編號，沒有問題的字；重新整理還是同一題。
  await expect(page).toHaveURL(`${member.baseURL}/qa?entry=5f1e0000-0000-4000-8000-000000000006`);
  expect(decodeURIComponent(page.url())).not.toContain(answers.answer.question);
  await page.reload();
  await expect(page.locator("[data-qa-question]")).toHaveText(answers.answer.question);
  await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
  await expect(page.locator("[data-qa-examples]")).toHaveCount(0);
  await expect(note).toHaveCount(0);
});

// --- 13 登入過期、換人 ------------------------------------------------------------------------------
test.describe("signed out or someone else", () => {
  for (const [label, expire] of [
    ["sending a question", (state: ApiMockState) => (state.qa.ask = "expired")],
    ["reading my status", (state: ApiMockState) => (state.qa.statusResult = "expired")],
  ] as const) {
    test(`401 on ${label} goes to the login page and comes back here`, async ({ page, apiMock: state }) => {
      if (label === "reading my status") {
        expire(state);
        await page.goto(`${member.baseURL}/qa`);
      } else {
        await open(page);
        expire(state);
        await ask(page, answers.answer.question);
      }
      await expect(page).toHaveURL(/\/login\?/);
      const params = new URL(page.url()).searchParams;
      expect([params.get("next"), params.get("expired")]).toEqual(["/qa", "true"]);
      expect(page.url()).not.toContain(encodeURIComponent(answers.answer.question));
    });
  }

  test("409 member_changed: the page becomes the other member's, with nothing of the question left", async ({ page, apiMock: state }) => {
    await open(page);
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    const other = MEMBERS[1]!;
    state.member = other;
    await ask(page, "question after the switch");
    await expect(run(page)).toHaveCount(0);
    await expect(input(page)).toHaveValue("");
    await expect(page).toHaveURL(`${member.baseURL}/qa`);
    await expect(remaining(page)).toBeVisible();
    await page.getByRole("button", { name: text("nav:nav.account.trigger"), exact: true }).click();
    await expect(page.getByRole("menu")).toContainText(other.display_name);
    await page.keyboard.press("Escape");
    // 之後問的是新的那一位。
    const header = page.waitForRequest((request) => request.url().endsWith("/api/v1/qa"));
    await ask(page, answers.count.question);
    expect((await header).headers()[EXPECTED_MEMBER_HEADER.toLowerCase()]).toBe(other.member_id);
    await expect(run(page)).toHaveAttribute("data-qa-route", "count_redirect");
  });
});

test("someone else signs in while an answer is arriving: the answer is hidden and the stream stops at once", async ({ page, apiMock: state }) => {
  const stream = await stepQaStream(page);
  await open(page);
  await ask(page, answers.answer.question);
  await stream.release(5);
  await expect(page.locator("[data-qa-answer]")).toContainText(textAt("answer", 0));
  // 另一位登入：下一個出處讀論文時回 409；「我是誰」還沒回來之前就先藏起來。
  const [hold, letGo] = gate();
  state.member = MEMBERS[1]!;
  state.meGate = hold;
  await stream.release(1);
  await expect(run(page)).toHaveCount(0);
  await expect(page.getByText(textAt("answer", 0))).toHaveCount(0);
  await expect(send(page)).toBeDisabled();
  expect(await stream.aborted()).toBe(1);
  await expect(announced(page)).toHaveText("");
  letGo();
  await expect(send(page)).toBeEnabled();
  await expect(run(page)).toHaveCount(0);
  await expect(input(page)).toHaveValue("");
});

test("someone else signs in with a sentence still in the box: it is hidden while we check who it is", async ({ page, apiMock: state }) => {
  await open(page);
  await input(page).fill("a half written question");
  const [hold, letGo] = gate();
  state.member = MEMBERS[1]!;
  state.meGate = hold;
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(send(page)).toBeDisabled();
  await expect(input(page)).toHaveValue("");
  letGo();
  await expect(send(page)).toBeEnabled();
  await expect(input(page)).toHaveValue("");
});

for (const result of ["expired", "memberChanged"] as const) {
  test(`my status answers '${result}' while a question waits for it: the question is not sent`, async ({ page, apiMock: state }) => {
    const [hold, letGo] = gate();
    state.qa.statusGate = hold;
    await page.setViewportSize(DESKTOP);
    const read = page.waitForRequest((request) => request.url().endsWith("/api/v1/me/status"));
    await page.goto(`${member.baseURL}/qa`);
    await ask(page, answers.answer.question);
    await read;
    await expect(page.locator("[data-qa-status]")).toBeVisible();
    state.qa.statusResult = result;
    if (result === "memberChanged") state.member = MEMBERS[1]!;
    // 走到登入頁，或問到現在是誰：那時這一題如果會送，早就送了。
    const settled = result === "expired" ? page.waitForURL(/\/login/) : page.waitForResponse((response) => response.url().endsWith("/api/v1/me"));
    letGo();
    await settled;
    await expect(run(page)).toHaveCount(0);
    expect(asked(state)).toEqual([]);
  });
}

// --- 14 版面與截圖 ----------------------------------------------------------------------------------
test.describe("layout", () => {
  const top = async (page: Page, selector: string) => (await page.locator(selector).boundingBox())!.y;

  test("desktop: the box is above the answer, 760px wide, and scrolls away", async ({ page }) => {
    await open(page, { width: 1440, height: 900 });
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    expect((await page.locator("[data-qa-composer]").boundingBox())!.width).toBe(760);
    expect(await top(page, "[data-qa-composer]")).toBeLessThan(await top(page, "[data-qa-question]"));
    await expect(page.locator("[data-qa-dock]")).toHaveCount(0);
  });

  test("phone: the box stays at the bottom of the screen and never covers what is focused", async ({ page }) => {
    await open(page, PHONE);
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    const dock = page.locator("[data-qa-dock]");
    const bottom = async () => {
      const box = (await dock.boundingBox())!;
      return Math.round(box.y + box.height);
    };
    expect(await bottom()).toBe(PHONE.height);
    await page.mouse.move(200, 300);
    await page.mouse.wheel(0, 300);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(200);
    expect(await bottom()).toBe(PHONE.height);
    // 按編號跳到的那一篇、每一個連結聚焦時都在輸入框上面。
    const above = async (selector: string, index: number) => {
      const box = (await page.locator(selector).nth(index).boundingBox())!;
      const edge = (await dock.boundingBox())!.y;
      expect(box.y, `${selector} ${index} top`).toBeGreaterThanOrEqual(0);
      expect(box.y + box.height, `${selector} ${index} bottom`).toBeLessThanOrEqual(edge + 1);
    };
    await page.evaluate(() => window.scrollTo(0, 0));
    await cites(page).nth(4).focus();
    await page.keyboard.press("Enter");
    await expect(sources(page).nth(4)).toBeFocused();
    await above("[data-qa-source]", 4);
    // 那一列本來就在畫面裡、只是被輸入框蓋住：也要捲出來。
    for (const index of [0, 2]) {
      await sources(page).nth(index).evaluate((row) => window.scrollBy(0, row.getBoundingClientRect().bottom - window.innerHeight + 10));
      await cites(page).nth(index).evaluate((link: HTMLElement) => link.click());
      await expect(sources(page).nth(index)).toBeFocused();
      await above("[data-qa-source]", index);
    }
    const links = page.locator("[data-qa-no-abstract-paper] a");
    for (let index = 0; index < (await links.count()); index += 1) {
      await links.nth(index).focus();
      await above("[data-qa-no-abstract-paper] a", index);
    }
  });

  test("phone: a very long question without spaces does not widen the page", async ({ page }) => {
    await open(page, PHONE);
    await ask(page, "x".repeat(500));
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(PHONE.width);
  });

  test("a low screen does not pin the box", async ({ page }) => {
    await open(page, { width: 500, height: 400 });
    await expect(page.locator("[data-qa-dock]")).toHaveCSS("position", "static");
  });

  for (const width of [1440, 1000, 500]) {
    test(`qa screenshots at ${width}px`, async ({ page, browserName }) => {
      test.skip(browserName !== "chromium", "screenshots are taken in chromium only");
      // 畫面上有送出的時間：固定時鐘，同一個畫面每次截出來都一樣。
      await page.clock.setFixedTime(new Date("2026-11-13T06:20:00Z"));
      await open(page, { width, height: 900 });
      const fits = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
      expect(await fits()).toBe(true);
      // 按鈕恢復可用有 0.25 秒的顏色過場：animations 直接截過場結束的樣子。
      await page.screenshot({ path: `${SCREENSHOT_DIR}qa-${width}.png`, fullPage: true, animations: "disabled" });
      await ask(page, answers.answer.question);
      await expect(sources(page).nth(4)).toContainText(paperAt(5).title);
      await expect(page.locator("[data-qa-no-abstract-paper]").nth(2)).toContainText(paperAt(8).title);
      expect(await fits()).toBe(true);
      await page.screenshot({ path: `${SCREENSHOT_DIR}qa-answer-${width}.png`, fullPage: true, animations: "disabled" });
    });
  }
});

// --- 每一種畫面的可點大小與 axe（a11y-floor 與 a11y 兩個測試只看剛打開的 /qa）--------------------------------
test.describe("every state: 44×44 and axe", () => {
  const month = (state: ApiMockState) => (state.qa.status = { ...state.qa.status, qa_retrieval_only: true });
  const STATES: [string, string, ((state: ApiMockState) => unknown) | null, string][] = [
    ["answer", answers.answer.question, null, "[data-qa-route='answer']"],
    ["not found", answers.notFound.question, null, "[data-qa-route='not_found']"],
    ["counting", answers.count.question, null, "[data-qa-route='count_redirect']"],
    ["research question", answers.research.question, null, "[data-qa-route='research_question']"],
    ["failed", "a question", (state) => (state.qa.ask = "unavailable"), "[data-qa-run='failed']"],
    ["today used up", "a question", (state) => (state.qa.ask = "limit"), "[data-state='limited']"],
    ["month used up", "Trust", month, "[data-qa-found]"],
    ["empty library", "a question", (state) => (state.libraryIds = []), "[data-state='library-empty']"],
  ];
  for (const [label, question, prepare, shown] of STATES) {
    for (const viewport of [DESKTOP, PHONE]) {
      test(`${label} at ${viewport.width}px`, async ({ page, apiMock: state }) => {
        prepare?.(state);
        // 按鈕恢復可用時顏色有 0.25 秒的過場：關掉動態，量到的就是最後的顏色。
        await page.emulateMedia({ reducedMotion: "reduce" });
        await open(page, viewport);
        if (label === "empty library") await scopeButton(page, "personal").click();
        await ask(page, question);
        await expect(page.locator(shown)).toBeVisible();
        await expect(page.locator("main [data-state='loading']")).toHaveCount(0);
        await page.evaluate(() => document.fonts.ready);
        const small = await page.locator("main").evaluate((main) =>
          [...main.querySelectorAll<HTMLElement>("a[href], button, textarea")]
            .map((element) => ({ element, rect: element.getBoundingClientRect() }))
            .filter(({ rect }) => rect.width > 0 && rect.height > 0 && (rect.width < 43.5 || rect.height < 43.5))
            .map(({ element, rect }) => `${element.outerHTML.slice(0, 80)} ${rect.width}×${rect.height}`),
        );
        expect(small).toEqual([]);
        const { violations } = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        expect(violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.html).join(" | ").slice(0, 300)}`)).toEqual([]);
      });
    }
  }
});
