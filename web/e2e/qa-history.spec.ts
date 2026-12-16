// 我的問答紀錄（Story 5.5，成員版）：EXPERIENCE.md 畫面 16 第 6 點、State Patterns「刪除紀錄」。假資料在 fixtures/qa-history.json
// （5 筆四種路由都有、47 筆三頁），後端替身在 qa-mock.ts：每位成員各自一份，答完一題多一筆。
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

import { gate, MEMBERS, type ApiMockState } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { QA_FIXTURES, qaRecords, recordsOf, stepQaStream } from "./qa-mock.ts";

const member = SITES[0]!;
const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 500, height: 844 };
const ME = MEMBERS[0]!.member_id;
const { answers, papers } = QA_FIXTURES;
const few = qaRecords("few");
const many = qaRecords("many");
const HISTORY_PATH = "/api/v1/qa/history";

function text(key: string, values: Record<string, string | number> = {}): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

const panel = (page: Page) => page.locator("[data-qa-history]");
const rows = (page: Page) => page.locator("[data-qa-record]");
const row = (page: Page, index: number) => rows(page).nth(index);
const openButton = (page: Page, index: number) => row(page, index).locator("[data-qa-record-open]");
const deleteButton = (page: Page, index: number) => row(page, index).locator("[data-qa-record-delete]");
const confirmButton = (page: Page) => page.locator("[data-qa-record-confirm]");
const run = (page: Page) => page.locator("[data-qa-run]");
const question = (page: Page) => page.locator("[data-qa-question]");
const more = (page: Page) => page.locator("[data-qa-more]");
const shown = (page: Page) => page.locator("[data-qa-shown]");
const dialog = (page: Page) => page.getByRole("dialog");
const deleteAll = (page: Page) => page.locator("[data-qa-delete-all]");
const tab = (page: Page, name: "ask" | "history") => page.locator(`[data-qa-tab='${name}']`);
const input = (page: Page) => page.getByRole("textbox", { name: text("qa:qa.box.label") });
const send = (page: Page) => page.locator("[data-qa-send]");
const ids = (page: Page) => rows(page).evaluateAll((items) => items.map((item) => (item as HTMLElement).dataset.qaRecord));

const deletes = (state: ApiMockState) => state.requests.filter((request) => request.method === "DELETE").map((request) => request.path);
const lists = (state: ApiMockState) => state.requests.filter((request) => request.method === "GET" && request.path === HISTORY_PATH).length;
const asked = (state: ApiMockState) => state.requests.filter((request) => request.path === "/api/v1/qa").length;

async function open(page: Page, viewport = DESKTOP, path = "/qa"): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}${path}`);
  await expect(page.locator("h1")).toHaveText(text("qa:qa.page.title"));
}
const openPhoneHistory = (page: Page) => open(page, PHONE, "/qa?tab=history");

async function ask(page: Page, words: string): Promise<void> {
  await input(page).fill(words);
  await send(page).click();
}

// --- 清單 ---------------------------------------------------------------------------------------------
test("the newest 20 first; 'load more' adds the next 20 until all 47 are shown, each once", async ({ page, apiMock: state }) => {
  state.qa.records[ME] = qaRecords("many");
  await open(page);
  await expect(rows(page)).toHaveCount(20);
  expect(await ids(page)).toEqual(many.slice(0, 20).map((record) => record.id));
  await expect(openButton(page, 0)).toHaveText(many[0]!.question);
  await expect(row(page, 1)).toContainText("2026-11-10");
  await expect(more(page)).toHaveText(text("qa:qa.history.more", { count: 20 }));
  await expect(shown(page)).toHaveText(text("search:search.results.shown", { shown: 20, total: 47 }));

  await more(page).click();
  await expect(rows(page)).toHaveCount(40);
  // 最後一頁只剩 7 筆，按鈕照實寫。
  await expect(more(page)).toHaveText(text("qa:qa.history.more", { count: 7 }));
  await expect(shown(page)).toHaveText(text("search:search.results.shown", { shown: 40, total: 47 }));
  await more(page).click();
  await expect(rows(page)).toHaveCount(47);
  expect(await ids(page)).toEqual(many.map((record) => record.id));
  // 讀完了：按鈕與「已顯示」都不在，焦點接到新讀到的第一筆。
  await expect(more(page)).toHaveCount(0);
  await expect(shown(page)).toHaveCount(0);
  await expect(openButton(page, 40)).toBeFocused();
});

test("a record deleted or added elsewhere between two pages: nothing repeated, nothing skipped", async ({ page, apiMock: state }) => {
  state.qa.records[ME] = qaRecords("many");
  await open(page);
  await expect(rows(page)).toHaveCount(20);
  // 另一個分頁刪掉第 3 筆。
  const records = recordsOf(state.qa, ME);
  records.splice(2, 1);
  await more(page).click();
  await expect(rows(page)).toHaveCount(40);
  const now = await ids(page);
  expect(new Set(now).size).toBe(40);
  expect(now.slice(20)).toEqual(many.slice(20, 40).map((record) => record.id));
  await expect(shown(page)).toHaveText(text("search:search.results.shown", { shown: 40, total: 46 }));
});

test("no records: says so, and still says who can see them, with the way to the notice", async ({ page, apiMock: state }) => {
  state.qa.records[ME] = [];
  await open(page);
  await expect(panel(page).locator("[data-state='no-records']")).toHaveText(text("qa:qa.history.empty"));
  await expect(deleteAll(page)).toHaveCount(0);
  await expect(panel(page)).toContainText(text("qa:qa.history.private"));
  const link = panel(page).getByRole("link", { name: text("qa:qa.note.link"), exact: true });
  await link.click();
  await expect(page).toHaveURL(`${member.baseURL}/notice`);
  await expect(page.locator("main section").first()).toContainText(text("notice:notice.qa.private"));
});

test("with records: 'only you can see these' and the link are there too", async ({ page }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  await expect(panel(page)).toContainText(text("qa:qa.history.private"));
  await expect(panel(page).locator("[data-qa-history-notice]")).toHaveAttribute("href", "/notice");
});

test("the list cannot be read: says so, 'reload' reads it again; asking still works", async ({ page, apiMock: state }) => {
  state.qa.historyResult = "failed";
  await open(page);
  const failed = panel(page).locator("[data-state='history-error']");
  await expect(failed).toContainText(text("common:states.loadFailed.message"));
  await expect(page.locator("[data-state='no-records']")).toHaveCount(0);
  await ask(page, answers.count.question);
  await expect(run(page)).toHaveAttribute("data-qa-route", "count_redirect");
  state.qa.historyResult = "ok";
  await failed.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
  await expect(rows(page)).toHaveCount(6);
});

// --- 看一筆 -------------------------------------------------------------------------------------------
test.describe("opening a record shows the answer of that time", () => {
  for (const [index, route] of [
    [0, "answer"],
    [1, "answer"],
    [2, "not_found"],
    [3, "count_redirect"],
    [4, "research_question"],
  ] as const) {
    test(`record ${index + 1} (${route})`, async ({ page, apiMock: state }) => {
      await open(page);
      await openButton(page, index).click();
      await expect(run(page)).toHaveAttribute("data-qa-route", route);
      await expect(question(page)).toHaveText(few[index]!.question);
      await expect(question(page)).toBeFocused();
      // 時間是當時的（台北），範圍也是當時的。
      const at = new Date(Date.parse(few[index]!.created_at) + 8 * 3600_000).toISOString();
      await expect(page.locator("[data-qa-meta]")).toHaveText(`${text("search:search.scope.tracked")} · ${at.slice(0, 10)} ${at.slice(11, 16)}`);
      await expect(openButton(page, index)).toHaveAttribute("aria-current", "true");
      await expect(page.locator("[data-qa-record-open][aria-current]")).toHaveCount(1);
      if (route === "answer") {
        await expect(page.locator("[data-qa-source]").first()).toContainText(papers.find((paper) => few[index]!.answer.segments.some((part) => "paper_id" in part && part.paper_id === paper.id))!.title);
        await expect(page.locator("[data-qa-answer]")).toBeVisible();
      } else await expect(page.locator("[data-qa-answer]")).toHaveCount(0);
      // 沒有摘要的那幾篇：回答與找不到照樣顯示，計數題與研究問題不顯示。
      const listed = route === "answer" || route === "not_found" ? Math.min(5, few[index]!.no_abstract.length) : 0;
      await expect(page.locator("[data-qa-no-abstract-paper]")).toHaveCount(listed);
      // 只是看，沒有再問一次。
      expect(asked(state)).toBe(0);
    });
  }

  test("ask again from a record: 'another scope' fills the box; a new question takes the record's place", async ({ page, apiMock: state }) => {
    await open(page);
    await openButton(page, 2).click();
    await page.locator("[data-qa-change-scope]").click();
    await expect(input(page)).toHaveValue(few[2]!.question);
    expect(asked(state)).toBe(0);
    await ask(page, answers.count.question);
    await expect(question(page)).toHaveText(answers.count.question);
    await expect(run(page)).toHaveAttribute("data-qa-route", "count_redirect");
    // 現在標起來的是剛問完的那一筆。
    await expect(openButton(page, 0)).toHaveAttribute("aria-current", "true");
    await expect(page.locator("[data-qa-record-open][aria-current]")).toHaveCount(1);
  });

  test("while it is being read: the question and a placeholder, not the old answer", async ({ page, apiMock: state }) => {
    await open(page);
    await openButton(page, 1).click();
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    const [hold, letGo] = gate();
    state.qa.recordGate = hold;
    await openButton(page, 2).click();
    await expect(question(page)).toHaveText(few[2]!.question);
    await expect(run(page).locator("[data-state='loading']")).toBeVisible();
    await expect(page.locator("[data-qa-answer]")).toHaveCount(0);
    await expect(page.locator("[data-qa-meta]")).not.toContainText(text("search:search.scope.tracked"));
    letGo();
    await expect(run(page)).toHaveAttribute("data-qa-route", "not_found");
  });

  test("deleted in another tab: says it did not load, and the list catches up", async ({ page, apiMock: state }) => {
    await open(page);
    await expect(rows(page)).toHaveCount(5);
    recordsOf(state.qa, ME).splice(1, 1);
    await openButton(page, 1).click();
    await expect(run(page).locator("[data-state='error']")).toContainText(text("common:states.loadFailed.message"));
    await expect(rows(page)).toHaveCount(4);
    expect(await ids(page)).not.toContain(few[1]!.id);
  });

  test("a failed read can be tried again", async ({ page, apiMock: state }) => {
    state.qa.recordResult = "failed";
    await open(page);
    await openButton(page, 1).click();
    const error = run(page).locator("[data-state='error']");
    await expect(error).toBeVisible();
    state.qa.recordResult = "ok";
    await error.getByRole("button", { name: text("common:states.loadFailed.action") }).click();
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
  });

  test("opened while a question is still being answered: the question goes on and lands in the list", async ({ page }) => {
    const stream = await stepQaStream(page);
    await open(page);
    await ask(page, answers.answer.question);
    await stream.release(5);
    await openButton(page, 3).click();
    await expect(run(page)).toHaveAttribute("data-qa-route", "count_redirect");
    await expect(send(page)).toBeDisabled();
    await stream.release();
    await expect(rows(page)).toHaveCount(6);
    await expect(openButton(page, 0)).toHaveText(answers.answer.question);
    // 正在看的不會被換掉。
    await expect(question(page)).toHaveText(few[3]!.question);
    await expect(send(page)).toBeEnabled();
    expect(await stream.aborted()).toBe(0);
  });

  test("opened while a question fails: the question comes back with 'retry'", async ({ page, apiMock: state }) => {
    const [hold, letGo] = gate();
    state.qa.askGate = hold;
    state.qa.ask = "unavailable";
    await open(page);
    await ask(page, answers.answer.question);
    await openButton(page, 3).click();
    await expect(run(page)).toHaveAttribute("data-qa-route", "count_redirect");
    letGo();
    await expect(page.locator("[data-qa-run='failed']")).toBeVisible();
    await expect(question(page)).toHaveText(answers.answer.question);
  });
});

// --- 問完一題 -----------------------------------------------------------------------------------------
for (const route of ["answer", "notFound", "count", "research"] as const) {
  test(`after asking (${route}): one more record on top, once, and the total is one more`, async ({ page, apiMock: state }) => {
    state.qa.records[ME] = qaRecords("many");
    await open(page);
    await more(page).click();
    await expect(rows(page)).toHaveCount(40);
    await ask(page, answers[route].question);
    await expect(shown(page)).toHaveText(text("search:search.results.shown", { shown: 40, total: 48 }));
    await expect(openButton(page, 0)).toHaveText(answers[route].question);
    await expect(openButton(page, 0)).toHaveAttribute("aria-current", "true");
    const now = await ids(page);
    expect(new Set(now).size).toBe(40);
    expect(now.slice(1)).toEqual(many.slice(0, 39).map((record) => record.id));
  });
}

test("after a question that is not kept (no more this month): the list stays the same", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  // 我的狀態先說還可以問，送出後後端才說只檢索。
  state.qa.events = answers.retrieval.events;
  await ask(page, "Trust");
  await expect(page.locator("[data-state='month']")).toBeVisible();
  await expect(rows(page)).toHaveCount(5);
  // 本月用完也看得到以前的回答。
  await openButton(page, 1).click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page.locator("[data-qa-found]")).toHaveCount(0);
});

// --- 刪一筆 -------------------------------------------------------------------------------------------
test.describe("deleting one record", () => {
  test("asks again in place; 'cancel' changes nothing; 'delete' takes that one away", async ({ page, apiMock: state }) => {
    await open(page);
    await deleteButton(page, 2).click();
    const confirming = row(page, 2).locator("[data-qa-record-confirming]");
    await expect(confirming).toContainText(text("qa:qa.history.irreversible"));
    await expect(confirmButton(page)).toHaveText(text("qa:qa.history.confirm"));
    // 焦點在「取消」，不在不能復原的那一個上；報讀器知道是哪一筆、刪了不能復原。
    const cancel = page.locator("[data-qa-record-cancel]");
    await expect(cancel).toBeFocused();
    await expect(cancel).toHaveAccessibleDescription(`${few[2]!.question} ${text("qa:qa.history.irreversible")}`);
    await expect(confirmButton(page)).toHaveAccessibleDescription(few[2]!.question);
    await cancel.click();
    await expect(confirming).toHaveCount(0);
    await expect(deleteButton(page, 2)).toBeFocused();
    expect(deletes(state)).toEqual([]);
    // 鍵盤連按兩次 Enter：打開再取消，不會刪掉。
    await page.keyboard.press("Enter");
    await expect(cancel).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(confirming).toHaveCount(0);
    expect(deletes(state)).toEqual([]);

    await deleteButton(page, 2).click();
    await confirmButton(page).click();
    await expect(rows(page)).toHaveCount(4);
    expect(await ids(page)).toEqual([few[0]!, few[1]!, few[3]!, few[4]!].map((record) => record.id));
    expect(deletes(state)).toEqual([`${HISTORY_PATH}/${few[2]!.id}`]);
    // 焦點接到下一筆。
    await expect(openButton(page, 2)).toBeFocused();
    await page.reload();
    await expect(rows(page)).toHaveCount(4);
  });

  test("with 47: the total is one less and the list fills up to 20 again", async ({ page, apiMock: state }) => {
    state.qa.records[ME] = qaRecords("many");
    await open(page);
    await deleteButton(page, 0).click();
    await confirmButton(page).click();
    await expect(shown(page)).toHaveText(text("search:search.results.shown", { shown: 20, total: 46 }));
    expect(await ids(page)).toEqual(many.slice(1, 21).map((record) => record.id));
  });

  test("the one on the screen: the page goes back to nothing asked", async ({ page }) => {
    await open(page);
    await openButton(page, 1).click();
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    await deleteButton(page, 1).click();
    await confirmButton(page).click();
    await expect(run(page)).toHaveCount(0);
    await expect(page.locator("[data-qa-examples]")).toBeVisible();
  });

  test("another one: the answer on the screen stays", async ({ page }) => {
    await open(page);
    await openButton(page, 1).click();
    await deleteButton(page, 3).click();
    await confirmButton(page).click();
    await expect(rows(page)).toHaveCount(4);
    await expect(question(page)).toHaveText(few[1]!.question);
  });

  test("the question just answered: its answer goes too", async ({ page }) => {
    await open(page);
    await ask(page, answers.answer.question);
    await expect(openButton(page, 0)).toHaveAttribute("aria-current", "true");
    await expect(rows(page)).toHaveCount(6);
    await deleteButton(page, 0).click();
    await confirmButton(page).click();
    await expect(rows(page)).toHaveCount(5);
    await expect(run(page)).toHaveCount(0);
  });

  test("the last one left: 'no records yet', with the focus there", async ({ page, apiMock: state }) => {
    state.qa.records[ME] = [qaRecords("few")[0]!];
    await open(page);
    await deleteButton(page, 0).click();
    await confirmButton(page).click();
    await expect(page.locator("[data-state='no-records']")).toBeVisible();
    await expect(panel(page)).toBeFocused();
  });

  test("it fails: the record and the question stay, and it can be tried again", async ({ page, apiMock: state }) => {
    state.qa.deleteResult = "failed";
    await open(page);
    await openButton(page, 2).click();
    await deleteButton(page, 2).click();
    const refused = page.waitForResponse((response) => response.request().method() === "DELETE");
    await confirmButton(page).click();
    expect((await refused).status()).toBe(500);
    await expect(confirmButton(page)).not.toHaveAttribute("aria-busy");
    await expect(rows(page)).toHaveCount(5);
    await expect(question(page)).toHaveText(few[2]!.question);
    state.qa.deleteResult = "ok";
    await confirmButton(page).click();
    await expect(rows(page)).toHaveCount(4);
    expect(deletes(state)).toHaveLength(2);
  });

  test("already gone (404, deleted in another tab): it leaves the list", async ({ page, apiMock: state }) => {
    await open(page);
    await deleteButton(page, 1).click();
    recordsOf(state.qa, ME).splice(1, 1);
    await confirmButton(page).click();
    await expect(rows(page)).toHaveCount(4);
    expect(await ids(page)).not.toContain(few[1]!.id);
  });

  test("pressed twice: sent once", async ({ page, apiMock: state }) => {
    const [hold, letGo] = gate();
    state.qa.deleteGate = hold;
    await open(page);
    await deleteButton(page, 1).click();
    await confirmButton(page).click();
    await expect(confirmButton(page)).toHaveAttribute("aria-busy", "true");
    await confirmButton(page).click({ force: true });
    letGo();
    await expect(rows(page)).toHaveCount(4);
    expect(deletes(state)).toHaveLength(1);
  });

  test("a list read that started before the delete and comes back after it does not bring the record back", async ({ page, apiMock: state }) => {
    await open(page);
    await expect(rows(page)).toHaveCount(5);
    const [hold, letGo] = gate();
    state.qa.historyGate = hold;
    const before = lists(state);
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
    await expect.poll(() => lists(state)).toBe(before + 1);
    state.qa.historyGate = null;
    await deleteButton(page, 1).click();
    await confirmButton(page).click();
    await expect(rows(page)).toHaveCount(4);
    letGo();
    await expect.poll(() => lists(state)).toBeGreaterThan(before + 1);
    await expect(rows(page)).toHaveCount(4);
    expect(await ids(page)).not.toContain(few[1]!.id);
  });
});

// --- 全部刪除 -----------------------------------------------------------------------------------------
test.describe("deleting everything", () => {
  const confirmAll = (page: Page) => page.locator("[data-qa-delete-all-confirm]");

  test("the window counts all 47, not the 20 on the screen; confirming empties the list", async ({ page, apiMock: state }) => {
    state.qa.records[ME] = qaRecords("many");
    await open(page);
    await openButton(page, 1).click();
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    await deleteAll(page).click();
    await expect(dialog(page)).toHaveAccessibleName(text("qa:qa.history.allTitle"));
    await expect(dialog(page)).toHaveAccessibleDescription(text("qa:qa.history.allText", { count: 47 }));
    await confirmAll(page).click();
    await expect(dialog(page)).toHaveCount(0);
    await expect(page.locator("[data-state='no-records']")).toBeVisible();
    await expect(rows(page)).toHaveCount(0);
    await expect(run(page)).toHaveCount(0);
    expect(deletes(state)).toEqual([HISTORY_PATH]);
    expect(recordsOf(state.qa, ME)).toEqual([]);
    await expect(panel(page)).toBeFocused();
  });

  test("the number is read again when the window opens", async ({ page, apiMock: state }) => {
    await open(page);
    await expect(rows(page)).toHaveCount(5);
    recordsOf(state.qa, ME).pop();
    await deleteAll(page).click();
    await expect(dialog(page)).toContainText(text("qa:qa.history.allText", { count: 4 }));
  });

  for (const [label, close] of [
    ["'cancel'", (page: Page) => page.locator("[data-qa-delete-all-cancel]").click()],
    ["Escape", (page: Page) => page.keyboard.press("Escape")],
  ] as const) {
    test(`${label} closes it, deletes nothing, and the focus goes back to the button`, async ({ page, apiMock: state }) => {
      await open(page);
      await deleteAll(page).click();
      // 打開時焦點在「取消」，不在不能復原的那一個。
      await expect(page.locator("[data-qa-delete-all-cancel]")).toBeFocused();
      await close(page);
      await expect(dialog(page)).toHaveCount(0);
      await expect(deleteAll(page)).toBeFocused();
      await expect(rows(page)).toHaveCount(5);
      expect(deletes(state)).toEqual([]);
    });
  }

  test("it fails: the window and the records stay, and it can be tried again", async ({ page, apiMock: state }) => {
    state.qa.deleteResult = "failed";
    await open(page);
    await deleteAll(page).click();
    const refused = page.waitForResponse((response) => response.request().method() === "DELETE");
    await confirmAll(page).click();
    expect((await refused).status()).toBe(500);
    await expect(confirmAll(page)).not.toHaveAttribute("aria-busy");
    await expect(dialog(page)).toBeVisible();
    await expect(rows(page)).toHaveCount(5);
    state.qa.deleteResult = "ok";
    await confirmAll(page).click();
    await expect(page.locator("[data-state='no-records']")).toBeVisible();
  });
});

// --- 登入過期與換人 -----------------------------------------------------------------------------------
test.describe("signed out or someone else", () => {
  for (const [label, act] of [
    ["reading the list", async () => undefined],
    ["opening a record", async (page: Page) => openButton(page, 1).click()],
    ["deleting one", async (page: Page) => { await deleteButton(page, 1).click(); await confirmButton(page).click(); }],
    ["deleting all", async (page: Page) => { await deleteAll(page).click(); await page.locator("[data-qa-delete-all-confirm]").click(); }],
  ] as const) {
    test(`401 on ${label} goes to the login page`, async ({ page, apiMock: state }) => {
      // 只讓這一個動作回 401：打開「全部刪除」的視窗會重讀清單，那一次先照常。
      const expire = () => {
        if (label === "reading the list") state.qa.historyResult = "expired";
        else if (label === "opening a record") state.qa.recordResult = "expired";
        else state.qa.deleteResult = "expired";
      };
      if (label === "reading the list") expire();
      else {
        await open(page);
        await expect(rows(page)).toHaveCount(5);
        expire();
      }
      if (label === "reading the list") await page.goto(`${member.baseURL}/qa`);
      await act(page);
      await expect(page).toHaveURL(/\/login\?/);
      expect(new URL(page.url()).searchParams.get("expired")).toBe("true");
    });
  }

  for (const [label, act] of [
    ["one", async (page: Page) => confirmButton(page).click()],
    ["all", async (page: Page) => page.locator("[data-qa-delete-all-confirm]").click()],
  ] as const) {
    test(`deleting ${label} after someone else signed in: nothing of theirs is deleted, and the page becomes theirs`, async ({ page, apiMock: state }) => {
      const other = MEMBERS[1]!;
      state.qa.records[other.member_id] = [qaRecords("many")[7]!];
      await open(page);
      await openButton(page, 0).click();
      await expect(page.locator("[data-qa-source]").nth(4)).toContainText(papers[4]!.title);
      await expect(rows(page)).toHaveCount(5);
      const opened = label === "one" ? deleteButton(page, 1) : deleteAll(page);
      await opened.click();
      if (label === "all") await expect(dialog(page)).toContainText(text("qa:qa.history.allText", { count: 5 }));
      state.member = other;
      await act(page);
      await expect(rows(page)).toHaveCount(1);
      await expect(openButton(page, 0)).toHaveText(many[7]!.question);
      // 送出去的那一次帶的是上一位，後端擋下（409）；換了人之後沒有再送。
      expect(deletes(state)).toHaveLength(1);
      await expect(run(page)).toHaveCount(0);
      await expect(dialog(page)).toHaveCount(0);
      expect(recordsOf(state.qa, other.member_id)).toHaveLength(1);
      expect(recordsOf(state.qa, ME)).toHaveLength(5);
    });
  }

  test("while we check who it is, the last member's records are hidden", async ({ page, apiMock: state }) => {
    await open(page);
    await openButton(page, 1).click();
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    const [hold, letGo] = gate();
    state.member = MEMBERS[1]!;
    state.meGate = hold;
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
    await expect(rows(page)).toHaveCount(0);
    await expect(run(page)).toHaveCount(0);
    await expect(page.locator("[data-state='no-records']")).toHaveCount(0);
    letGo();
    await expect(rows(page)).toHaveCount(5);
  });
});

// --- 手機 ---------------------------------------------------------------------------------------------
test.describe("phone: two tabs", () => {
  test("'records' shows the number and the list without the box; opening one goes back to 'ask'", async ({ page }) => {
    await open(page, PHONE);
    await expect(tab(page, "ask")).toHaveAttribute("aria-pressed", "true");
    await expect(tab(page, "history")).toHaveText(`${text("qa:qa.history.tab")}5`);
    await expect(panel(page)).toHaveCount(0);
    await expect(input(page)).toBeVisible();
    await tab(page, "history").click();
    await expect(page).toHaveURL(/\/qa\?tab=history$/);
    await expect(rows(page)).toHaveCount(5);
    await expect(input(page)).toBeHidden();
    await expect(page.locator("[data-qa-examples]")).toBeHidden();
    await openButton(page, 1).click();
    await expect(page).toHaveURL(`${member.baseURL}/qa`);
    await expect(tab(page, "ask")).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    await expect(question(page)).toBeFocused();
    await expect(input(page)).toBeVisible();
  });

  test("what is in the box and the answer are still there after a look at the records", async ({ page }) => {
    await open(page, PHONE);
    await ask(page, answers.count.question);
    await expect(run(page)).toHaveAttribute("data-qa-route", "count_redirect");
    await input(page).fill("half a question");
    await tab(page, "history").click();
    await expect(rows(page)).toHaveCount(6);
    await tab(page, "ask").click();
    await expect(input(page)).toHaveValue("half a question");
    await expect(run(page)).toHaveAttribute("data-qa-route", "count_redirect");
  });

  test("no records: no number on the tab", async ({ page, apiMock: state }) => {
    state.qa.records[ME] = [];
    await openPhoneHistory(page);
    await expect(page.locator("[data-state='no-records']")).toBeVisible();
    await expect(tab(page, "history")).toHaveText(text("qa:qa.history.tab"));
  });

  test("deleting works on the phone too", async ({ page, apiMock: state }) => {
    state.qa.records[ME] = qaRecords("many");
    await openPhoneHistory(page);
    await deleteButton(page, 0).click();
    await confirmButton(page).click();
    await expect(tab(page, "history")).toHaveText(`${text("qa:qa.history.tab")}46`);
    await deleteAll(page).click();
    await expect(dialog(page)).toContainText(text("qa:qa.history.allText", { count: 46 }));
    await page.locator("[data-qa-delete-all-confirm]").click();
    await expect(page.locator("[data-state='no-records']")).toBeVisible();
  });
});

// --- 版面、可點大小、axe、截圖 ------------------------------------------------------------------------
test("desktop: the records are a column on the right, next to the answer", async ({ page }) => {
  for (const width of [900, 1280]) {
    await open(page, { width, height: 900 });
    await expect(page.locator("[data-qa-tabs]")).toHaveCount(0);
    const aside = (await page.locator("main aside").boundingBox())!;
    const composer = (await page.locator("[data-qa-composer]").boundingBox())!;
    // 字 248px＋內距 32＋髮線 1；靠內容區的右邊，離左欄至少 40px。
    expect(aside.width).toBeCloseTo(281, 0);
    const gutter = width === 900 ? 48 : 96;
    expect(aside.x + aside.width).toBeCloseTo(width - gutter, 0);
    expect(aside.x - (composer.x + composer.width)).toBeGreaterThanOrEqual(39.5);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }
});

test.describe("every state: 44×44 and axe", () => {
  const STATES: [string, (page: Page, state: ApiMockState) => Promise<void>][] = [
    ["many records", async (page) => expect(more(page)).toBeVisible()],
    ["confirming one", async (page) => deleteButton(page, 1).click()],
    ["the delete-all window", async (page) => { await deleteAll(page).click(); await expect(dialog(page)).toBeVisible(); }],
    ["no records", async (page, state) => { state.qa.records[ME] = []; await page.reload(); await expect(page.locator("[data-state='no-records']")).toBeVisible(); }],
    ["not read", async (page, state) => { state.qa.historyResult = "failed"; await page.reload(); await expect(page.locator("[data-state='history-error']")).toBeVisible(); }],
  ];
  for (const [label, prepare] of STATES) {
    for (const viewport of [DESKTOP, PHONE]) {
      test(`${label} at ${viewport.width}px`, async ({ page, apiMock: state }) => {
        state.qa.records[ME] = qaRecords("many");
        await page.emulateMedia({ reducedMotion: "reduce" });
        await open(page, viewport, "/qa?tab=history");
        await expect(rows(page)).toHaveCount(20);
        await prepare(page, state);
        await page.evaluate(() => document.fonts.ready);
        const scope = label === "the delete-all window" ? dialog(page) : page.locator("main");
        const small = await scope.evaluate((root) =>
          [...root.querySelectorAll<HTMLElement>("a[href], button, textarea")]
            .map((element) => ({ element, rect: element.getBoundingClientRect() }))
            .filter(({ rect }) => rect.width > 0 && rect.height > 0 && (rect.width < 43.5 || rect.height < 43.5))
            .map(({ element, rect }) => `${element.outerHTML.slice(0, 80)} ${rect.width}×${rect.height}`),
        );
        expect(small).toEqual([]);
        const { violations } = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).exclude("[data-base-ui-focus-guard]").analyze();
        expect(violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.html).join(" | ").slice(0, 300)}`)).toEqual([]);
      });
    }
  }
});

for (const width of [1440, 1000, 500]) {
  test(`screenshots of the records at ${width}px`, async ({ page, browserName, apiMock: state }) => {
    test.skip(browserName !== "chromium", "screenshots are taken in chromium only");
    state.qa.records[ME] = qaRecords("many");
    await open(page, { width, height: 900 }, "/qa?tab=history");
    await expect(rows(page)).toHaveCount(20);
    if (width >= 900) {
      await openButton(page, 1).click();
      await expect(page.locator("[data-qa-source]").nth(2)).toContainText(papers[10]!.title);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `${SCREENSHOT_DIR}qa-history-${width}.png`, fullPage: true, animations: "disabled" });
    await deleteAll(page).click();
    await expect(dialog(page)).toBeVisible();
    await page.screenshot({ path: `${SCREENSHOT_DIR}qa-history-delete-all-${width}.png`, animations: "disabled" });
  });
}
