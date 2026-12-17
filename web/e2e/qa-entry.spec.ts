// 問答頁的網址記現在看的是哪一筆紀錄（`?entry=<編號>`，Kevin 2026-12-16 決定）：重新整理、按「返回」回得到同一題。
// 網址與瀏覽器的儲存空間都不放問題與回答的文字。假資料同 qa-history.spec.ts（5 筆，四種路由都有），答完一題多一筆。
import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

import { gate, KEEP_QA_NOTE, MEMBERS, type ApiMockState } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { MEMBER_CHANNEL } from "../src/routes/member-channel.ts";
import { SITES } from "./pages.ts";
import { QA_FIXTURES, QA_PAGE_SIZE, qaRecords, recordsOf, stepQaStream } from "./qa-mock.ts";

const member = SITES[0]!;
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 500, height: 844 };
const [ME, OTHER] = [MEMBERS[0]!, MEMBERS[1]!];
const { answers, papers } = QA_FIXTURES;
const few = qaRecords("few");
const HISTORY_PATH = "/api/v1/qa/history";
const NOWHERE = "5f1e0000-0000-4000-8000-00000000ffff";
/** 答完一題之後多的那一筆的編號（接在第 5 筆後面）。 */
const NEW_ID = "5f1e0000-0000-4000-8000-000000000006";

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

const run = (page: Page) => page.locator("[data-qa-run]");
const question = (page: Page) => page.locator("[data-qa-question]");
const input = (page: Page) => page.getByRole("textbox", { name: text("qa:qa.box.label") });
const rows = (page: Page) => page.locator("[data-qa-record]");
const row = (page: Page, id: string) => page.locator(`[data-qa-record="${id}"]`);
const openButton = (page: Page, id: string) => row(page, id).locator("[data-qa-record-open]");
const current = (page: Page) => page.locator("[data-qa-record-open][aria-current]");
const examples = (page: Page) => page.locator("[data-qa-examples]");
const note = (page: Page) => page.locator("[data-qa-note]");
const tab = (page: Page, name: "ask" | "history") => page.locator(`[data-qa-tab='${name}']`);
const loading = (page: Page) => run(page).locator("[data-state='loading']");
const error = (page: Page) => run(page).locator("[data-state='error']");
const reload = (page: Page) => error(page).getByRole("button", { name: text("common:states.loadFailed.action") });
const announced = (page: Page) => page.locator("[data-qa-announce]");

const qaUrl = (entry: string) => `${member.baseURL}/qa?entry=${entry}`;
const BLANK = `${member.baseURL}/qa`;
/** 讀單筆紀錄的請求，讀了哪幾筆。 */
const recordReads = (state: ApiMockState) =>
  state.requests.filter((request) => request.method === "GET" && request.path.startsWith(`${HISTORY_PATH}/`)).map((request) => request.path.slice(HISTORY_PATH.length + 1));
const asked = (state: ApiMockState) => state.requests.filter((request) => request.path === "/api/v1/qa").length;
const meReads = (state: ApiMockState) => state.requests.filter((request) => request.path === "/api/v1/me").length;

async function open(page: Page, path = "/qa", viewport = DESKTOP): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}${path}`);
  await expect(page.locator("h1")).toHaveText(text("qa:qa.page.title"));
}

async function ask(page: Page, words: string): Promise<void> {
  await input(page).fill(words);
  await page.locator("[data-qa-send]").click();
}

/** 什麼都沒問過的樣子：例題在、沒有回答、沒有錯誤。 */
async function expectBlank(page: Page): Promise<void> {
  await expect(page).toHaveURL(BLANK);
  await expect(examples(page)).toBeVisible();
  await expect(run(page)).toHaveCount(0);
  await expect(page.locator("main [data-state='error']")).toHaveCount(0);
  await expect(current(page)).toHaveCount(0);
}

/** 等紀錄清單的下一次回應。 */
const listRead = (page: Page, status: number) =>
  page.waitForResponse((response) => new URL(response.url()).pathname === HISTORY_PATH && response.status() === status);

/** 畫面處理完剛剛那件事（下一次畫面）。 */
const painted = (page: Page) => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));

/** 網址與瀏覽器存的東西裡沒有問題的字；儲存空間也沒有編號。 */
async function expectNothingLeaks(page: Page, words: string, id: string): Promise<void> {
  expect(decodeURIComponent(page.url())).not.toContain(words);
  const stored = await page.evaluate(() => JSON.stringify([Object.entries(window.localStorage), Object.entries(window.sessionStorage)]));
  expect(stored).not.toContain(words);
  expect(stored).not.toContain(id);
}

test.beforeEach(({ apiMock: state }) => {
  state.qa.records[ME.member_id] = qaRecords("few");
});

// --- 1 Kevin 遇到的情況 ---------------------------------------------------------------------------------
test("ask, open a source, press 'back': the same question, its answer and its sources are there; the browser's back and forward too", async ({ page, apiMock: state }) => {
  await open(page);
  await ask(page, answers.answer.question);
  await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  const answer = await page.locator("[data-qa-answer]").innerText();
  const sources = page.locator("[data-qa-source]");
  const count = await sources.count();
  expect(count).toBeGreaterThan(1);
  const sameAnswer = async () => {
    await expect(page).toHaveURL(qaUrl(NEW_ID));
    await expect(question(page)).toHaveText(answers.answer.question);
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    expect(await page.locator("[data-qa-answer]").innerText()).toBe(answer);
    await expect(sources).toHaveCount(count);
    await expect(sources.first()).toContainText(papers[0]!.title);
    await expect(current(page)).toHaveText(answers.answer.question);
    await expect(examples(page)).toHaveCount(0);
  };
  await sources.first().getByRole("link").first().click();
  await expect(page.locator("h1")).toHaveText(papers[0]!.title);
  await page.locator("[data-back]").click();
  await sameAnswer();
  await page.goForward();
  await expect(page.locator("h1")).toHaveText(papers[0]!.title);
  await page.goBack();
  await sameAnswer();
  // 只是看，沒有再問一次。
  expect(asked(state)).toBe(1);
  await expectNothingLeaks(page, answers.answer.question, NEW_ID);
});

// --- 2 寫上網址的那一刻畫面不變 -------------------------------------------------------------------------
// slow：Kevin 2026-12-17 選 B 之後，只寫上網址本身不再問「我是誰」。要讓寫網址的那一次換頁真的卡在「我是誰」上，
// 先讓另一個分頁的提示叫這個分頁去問、卡在路上：這時換頁照問（qa-member.ts 的條件 (e)），併進同一個請求，一起卡住。
// 守的是：換頁卡住、超過 0.3 秒的載入中畫面時，回答區也不會閃、焦點與捲動不動（Codex 審查 7：先確認請求真的被卡住）。
for (const slow of [false, true]) {
  test(`writing the address after an answer changes nothing on the screen${slow ? ", also while the page check is slow" : ""}`, async ({ page, apiMock: state }) => {
    if (slow) await page.clock.install();
    await open(page);
    await expect(rows(page)).toHaveCount(5);
    const [hold, letGo] = gate();
    state.qa.historyGate = hold;
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    await expect(page.locator("[data-qa-source]").last()).not.toHaveAttribute("aria-busy", "true");
    await expect(page.locator("main [data-state='loading']")).toHaveCount(0);
    await expect(page).toHaveURL(BLANK);
    // 使用者已經往下捲、焦點在一個出處編號上。
    await page.locator("[data-qa-answer] [data-qa-cite]").first().focus();
    await page.evaluate(() => {
      window.scrollTo(0, 260);
      const area = document.querySelector("[data-qa-run]")!;
      const says = document.querySelector("[data-qa-announce]")!;
      const seen = { area, says, words: says.textContent, focus: document.activeElement, top: window.scrollY, changes: [] as string[] };
      (window as unknown as { __seen: typeof seen }).__seen = seen;
      const note = (label: string) => (records: MutationRecord[]) => seen.changes.push(...records.map((record) => `${label} ${record.type} ${record.attributeName ?? ""}`));
      new MutationObserver(note("answer")).observe(area, { subtree: true, childList: true, attributes: true, characterData: true });
      new MutationObserver(note("announce")).observe(says, { subtree: true, childList: true, characterData: true });
    });
    const before = meReads(state);
    const [holdMe, letMeGo] = gate();
    if (slow) {
      state.meGate = holdMe;
      await page.evaluate((name) => new BroadcastChannel(name).postMessage(null), MEMBER_CHANNEL);
      // 真的卡住了：請求送出了，還沒有回來。
      await expect.poll(() => meReads(state)).toBe(before + 1);
    }
    letGo();
    await expect(page).toHaveURL(qaUrl(NEW_ID));
    await expect(rows(page)).toHaveCount(6);
    const unchanged = async () => {
      await painted(page);
      const after = await page.evaluate(() => {
        const { seen } = { seen: (window as unknown as { __seen: { area: Element; says: Element; words: string; focus: Element; top: number; changes: string[] } }).__seen };
        return {
          changes: seen.changes,
          sameArea: document.querySelector("[data-qa-run]") === seen.area,
          sameWords: document.querySelector("[data-qa-announce]") === seen.says && seen.says.textContent === seen.words,
          sameFocus: document.activeElement === seen.focus && seen.focus.matches("[data-qa-cite]"),
          moved: window.scrollY - seen.top,
          top: seen.top,
        };
      });
      expect(after).toEqual({ changes: [], sameArea: true, sameWords: true, sameFocus: true, moved: 0, top: 260 });
    };
    await unchanged();
    if (slow) {
      // 換頁超過 0.3 秒才會出現載入中的畫面：把時間撥過去再看。
      await page.clock.fastForward(5_000);
      await unchanged();
      letMeGo();
    }
    await expect(current(page)).toHaveText(answers.answer.question);
    await unchanged();
    // 只換網址參數：不再問「我是誰」（Kevin 2026-12-17 選 B；之前寫上網址會再問一次）。slow 只有提示的那一次（換頁併進它）。
    expect(meReads(state)).toBe(before + (slow ? 1 : 0));
    // 回答本來就在頁面裡，沒有為了寫網址換成別的畫面。
    await expectNothingLeaks(page, answers.answer.question, NEW_ID);
    await expectNothingLeaks(page, (await page.locator("[data-qa-answer]").innerText()).slice(0, 12), NEW_ID);
  });
}

test("the same question as before, sent while the list is still being read: the address gets the new record, not the old one", async ({ page, apiMock: state }) => {
  const old = few[3]!;
  expect(old.question).toBe(answers.count.question);
  const [hold, letGo] = gate();
  state.qa.historyGate = hold;
  await open(page);
  await ask(page, old.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  const entries: string[] = [];
  page.on("framenavigated", (frame) => entries.push(new URL(frame.url()).searchParams.get("entry") ?? ""));
  // 先到的是送出之前開始讀的那一份清單，裡面只有舊的那一筆。
  letGo();
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await expect(openButton(page, NEW_ID)).toHaveAttribute("aria-current", "true");
  expect(entries.filter((entry) => entry !== NEW_ID && entry !== "")).toEqual([]);
});

test("'retry' after the stream broke off once it was already saved: the address gets the record of the second try", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  // 第一次：後端存好了，串流沒有送完；清單還沒重讀到就按「重試」。卡住的那一份清單裡已經有第一次的那一筆。
  const records = recordsOf(state.qa, ME.member_id);
  records.unshift({ ...records.find((record) => record.question === answers.count.question)!, id: NEW_ID });
  const [hold, letGo] = gate();
  state.qa.historyGate = hold;
  state.qa.ask = "unavailable";
  await ask(page, answers.count.question);
  await expect(page.locator("[data-qa-run='failed']")).toBeVisible();
  state.qa.ask = "auto";
  await page.locator("[data-qa-retry]").click();
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  letGo();
  await expect(page).toHaveURL(qaUrl(NEW_ID.replace(/6$/, "7")));
});

test("the list cannot be read after the answer: the address waits for the next time it can", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  state.qa.historyResult = "failed";
  const refused = listRead(page, 500);
  await ask(page, few[3]!.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await refused;
  await painted(page);
  await expect(page).toHaveURL(BLANK);
  state.qa.historyResult = "ok";
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(page).toHaveURL(qaUrl(NEW_ID));
});

test("the same question as before, and the list cannot be read after the answer: the old record is not taken for the new one", async ({ page, apiMock: state }) => {
  const [hold, letGo] = gate();
  state.qa.historyGate = hold;
  await open(page);
  await expect.poll(() => state.requests.filter((request) => request.path === HISTORY_PATH).length).toBe(1);
  // 送出時清單還沒讀到；先到的是送出之前的那一份（有舊的同一句），答完之後的那一次讀不到。
  state.qa.historyResult = "failed";
  await ask(page, few[3]!.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  const refused = listRead(page, 500);
  letGo();
  await refused;
  await expect(rows(page)).toHaveCount(5);
  await painted(page);
  await expect(page).toHaveURL(BLANK);
  state.qa.historyResult = "ok";
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(page).toHaveURL(qaUrl(NEW_ID));
});

test("'back' from the last source the first time: the answer is there at once and the page is where it was", async ({ page, apiMock: state }) => {
  await open(page);
  await ask(page, answers.answer.question);
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  const last = page.locator("[data-qa-source]").last();
  await expect(last).not.toHaveAttribute("aria-busy", "true");
  await last.scrollIntoViewIfNeeded();
  const top = await page.evaluate(() => window.scrollY);
  expect(top).toBeGreaterThan(100);
  await last.getByRole("link").first().click();
  await expect(page.locator("[data-back]")).toBeVisible();
  const [hold, letGo] = gate();
  state.qa.recordGate = hold;
  await page.locator("[data-back]").click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect.poll(() => page.evaluate(() => Math.round(window.scrollY))).toBe(Math.round(top));
  letGo();
});

test("leaving for a paper before the new record is known: the way to the paper is not cancelled", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  const [holdList, letListGo] = gate();
  state.qa.historyGate = holdList;
  await ask(page, answers.answer.question);
  await expect(page.locator("[data-qa-source]").first()).toContainText(papers[0]!.title);
  // 換頁卡在「我是誰」：問答頁還在，網址已經是論文頁；清單這時候才讀到。
  const before = meReads(state);
  const [holdMe, letMeGo] = gate();
  state.meGate = holdMe;
  await page.locator("[data-qa-source]").first().getByRole("link").first().click();
  await expect(page).toHaveURL(`${member.baseURL}/papers/${papers[0]!.id}`);
  // 真的卡住了：到別頁照問，請求送出了；問答頁還在。
  await expect.poll(() => meReads(state)).toBe(before + 1);
  await expect(page.locator("h1")).toHaveText(text("qa:qa.page.title"));
  letListGo();
  await expect(rows(page)).toHaveCount(6);
  await painted(page);
  await expect(page).toHaveURL(`${member.baseURL}/papers/${papers[0]!.id}`);
  letMeGo();
  await expect(page.locator("h1")).toHaveText(papers[0]!.title);
  expect(page.url()).toBe(`${member.baseURL}/papers/${papers[0]!.id}`);
});

test("'back' is on its way when the new record becomes known: the step it goes to keeps its own record", async ({ page, apiMock: state }) => {
  await open(page, `/qa?entry=${few[1]!.id}`);
  await expect(question(page)).toHaveText(few[1]!.question);
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await expect(rows(page)).toHaveCount(5);
  const [holdList, letListGo] = gate();
  state.qa.historyGate = holdList;
  await ask(page, answers.answer.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await expect(page).toHaveURL(BLANK);
  // 上一頁卡在「我是誰」，清單這時候才讀到：網址已經是上一步的，不准寫上新的編號。
  // 選 B 之後在問答頁裡上一頁不再問；先讓另一個分頁的提示叫這個分頁去問、卡在路上，上一頁照問（條件 (e)），一起卡住。
  // 這裡確認的是那個請求真的卡住（送出了、沒回來）；換頁途中路由已經把位置換成上一步，畫面看不出上一頁有沒有卡住，
  // 「正在問時換頁會等那個答案」由第 16 組「who is signed in is already being asked」守。
  const before = meReads(state);
  const [holdMe, letMeGo] = gate();
  state.meGate = holdMe;
  await page.evaluate((name) => new BroadcastChannel(name).postMessage(null), MEMBER_CHANNEL);
  await expect.poll(() => meReads(state)).toBe(before + 1);
  await page.evaluate(() => window.history.back());
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  letListGo();
  await expect(rows(page)).toHaveCount(6);
  await painted(page);
  expect(page.url()).toBe(qaUrl(few[1]!.id));
  letMeGo();
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  // 上一頁併進卡住的那一個請求，沒有多送。
  expect(meReads(state)).toBe(before + 1);
});

// --- 3 點開一筆、重新整理 -------------------------------------------------------------------------------
for (const [index, route] of [
  [1, "answer"],
  [2, "not_found"],
  [3, "count_redirect"],
  [4, "research_question"],
] as const) {
  test(`open a record and reload (${route}): the same one, marked in the list, without taking the focus`, async ({ page }) => {
    const entry = few[index]!;
    await open(page);
    await openButton(page, entry.id).click();
    await expect(page).toHaveURL(qaUrl(entry.id));
    await expect(run(page)).toHaveAttribute("data-qa-route", route);
    await page.reload();
    await expect(run(page)).toHaveAttribute("data-qa-route", route);
    await expect(question(page)).toHaveText(entry.question);
    await expect(current(page)).toHaveCount(1);
    await expect(openButton(page, entry.id)).toHaveAttribute("aria-current", "true");
    await expect(page).toHaveURL(qaUrl(entry.id));
    await expect(examples(page)).toHaveCount(0);
    await expect(note(page)).toHaveCount(0);
    await expect(announced(page)).not.toBeEmpty();
    expect(await page.evaluate(() => document.activeElement === document.body)).toBe(true);
    await expectNothingLeaks(page, entry.question, entry.id);
  });
}

test("arriving with a record while it is being read: the placeholder, the question once the list has it, no examples", async ({ page, apiMock: state }) => {
  const entry = few[1]!;
  const [holdList, letListGo] = gate();
  const [holdRecord, letRecordGo] = gate();
  state.qa.historyGate = holdList;
  state.qa.recordGate = holdRecord;
  await open(page, `/qa?entry=${entry.id}`);
  await expect(loading(page)).toBeVisible();
  // 清單還沒讀到：沒有標題，也沒有空的標題。
  await expect(question(page)).toHaveCount(0);
  await expect(examples(page)).toHaveCount(0);
  await expect(note(page)).toHaveCount(0);
  await expect(announced(page)).toBeEmpty();
  letListGo();
  await expect(question(page)).toHaveText(entry.question);
  await expect(loading(page)).toBeVisible();
  await expect(openButton(page, entry.id)).toHaveAttribute("aria-current", "true");
  letRecordGo();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(announced(page)).toHaveText(text("qa:qa.status.done"));
  expect(await page.evaluate(() => document.activeElement === document.body)).toBe(true);
  expect(recordReads(state)).toEqual([entry.id]);
});

test("a record older than the ones in the list opens from the address too", async ({ page, apiMock: state }) => {
  const many = qaRecords("many");
  state.qa.records[ME.member_id] = [...many];
  await open(page, `/qa?entry=${many[30]!.id}`);
  await expect(question(page)).toHaveText(many[30]!.question);
  await expect(rows(page)).toHaveCount(20);
  await expect(current(page)).toHaveCount(0);
  await expect(page).toHaveURL(qaUrl(many[30]!.id));
});

// --- 4 上一頁的步數、上一頁與下一頁 ---------------------------------------------------------------------
test("looking at three records adds no steps: one 'back' returns to the search page", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/search`);
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  for (const entry of [few[1]!, few[2]!, few[3]!]) {
    await openButton(page, entry.id).click();
    await expect(page).toHaveURL(qaUrl(entry.id));
    await expect(question(page)).toHaveText(entry.question);
  }
  await page.goBack();
  await expect(page).toHaveURL(`${member.baseURL}/search`);
});

test("the nav link on the page itself: what is on the screen stays; 'back' shows the record of that step", async ({ page }) => {
  await open(page, `/qa?entry=${few[1]!.id}`);
  await expect(question(page)).toHaveText(few[1]!.question);
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await expect(question(page)).toHaveText(few[1]!.question);
  await openButton(page, few[3]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[3]!.id));
  await page.goBack();
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect(run(page)).toHaveAttribute("data-qa-route", "answer");
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await page.goForward();
  await expect(question(page)).toHaveText(few[3]!.question);
  await expect(page).toHaveURL(qaUrl(few[3]!.id));
});

test("'back', then the nav link again: a new step keeps what is on the screen", async ({ page }) => {
  const navLink = page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true });
  await open(page, `/qa?entry=${few[1]!.id}`);
  await expect(question(page)).toHaveText(few[1]!.question);
  const steps = () => page.evaluate(() => window.history.state.__TSR_index as number);
  const first = await steps();
  await navLink.click();
  await expect.poll(steps).toBe(first + 1);
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await page.goBack();
  await expect.poll(steps).toBe(first);
  // 這一步的步數和剛剛走過的一樣，可是是新按的連結。
  await navLink.click();
  await expect.poll(steps).toBe(first + 1);
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await expect(question(page)).toHaveText(few[1]!.question);
});

test("reload, then 'forward' to a step with nothing on it: the blank page", async ({ page, apiMock: state }) => {
  await open(page, `/qa?entry=${few[1]!.id}`);
  await expect(question(page)).toHaveText(few[1]!.question);
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  state.qa.ask = "unavailable";
  await ask(page, answers.answer.question);
  await expect(page.locator("[data-qa-run='failed']")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
  await page.goBack();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await page.reload();
  await expect(question(page)).toHaveText(few[1]!.question);
  await page.goForward();
  await expectBlank(page);
});

test("'back' to a blank step from the answer just given: the focus goes to the box instead of getting lost", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: text("nav:nav.account.trigger"), exact: true }).click();
  await page.getByRole("menuitem", { name: text("nav:nav.account.history"), exact: true }).click();
  await expect(page).toHaveURL(`${BLANK}?tab=history`);
  await ask(page, answers.answer.question);
  await expect(page).toHaveURL(`${BLANK}?tab=history&entry=${NEW_ID}`);
  await page.locator("[data-qa-answer] [data-qa-cite]").first().focus();
  await page.evaluate(() => window.history.back());
  await expectBlank(page);
  await expect(input(page)).toBeFocused();
});

test("'forward' to a step where the question failed: the blank page, and that step stays clean", async ({ page, apiMock: state }) => {
  await open(page, `/qa?entry=${few[1]!.id}`);
  await expect(question(page)).toHaveText(few[1]!.question);
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  state.qa.ask = "unavailable";
  await ask(page, answers.count.question);
  await expect(page.locator("[data-qa-run='failed']")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
  await page.goBack();
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  // 沒有完成的那一句放回輸入框。
  await expect(input(page)).toHaveValue(answers.count.question);
  await page.goForward();
  await expectBlank(page);
});

test("phone: 'back' from a record opened in the records tab to the page as it was before: blank", async ({ page }) => {
  await open(page, "/qa", PHONE);
  await page.getByRole("button", { name: text("nav:nav.menu.open"), exact: true }).click();
  await page.getByRole("dialog").getByRole("link", { name: text("nav:nav.account.history"), exact: true }).click();
  await openButton(page, few[1]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(BLANK);
  await expect(examples(page)).toBeVisible();
  await expect(run(page)).toHaveCount(0);
  await page.goForward();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await expect(question(page)).toHaveText(few[1]!.question);
});

test("'back' to another record: the focus goes to its question instead of getting lost", async ({ page }) => {
  await open(page, `/qa?entry=${few[1]!.id}`);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await openButton(page, few[3]!.id).click();
  await expect(question(page)).toHaveText(few[3]!.question);
  await expect(question(page)).toBeFocused();
  await page.goBack();
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect(question(page)).toBeFocused();
});

// --- 5 送出新的一題 -------------------------------------------------------------------------------------
test("a new question: the old record leaves the address at once, the new one is there after the answer", async ({ page }) => {
  const stream = await stepQaStream(page);
  await open(page, `/qa?entry=${few[3]!.id}`);
  await expect(question(page)).toHaveText(few[3]!.question);
  await ask(page, answers.answer.question);
  await stream.release(5);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
  await stream.release();
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await expect(question(page)).toHaveText(answers.answer.question);
});

test("'organize the existing work' from a record: the same", async ({ page, apiMock: state }) => {
  const [hold, letGo] = gate();
  await open(page, `/qa?entry=${few[4]!.id}`);
  state.qa.askGate = hold;
  await page.locator("[data-qa-organize]").click();
  await expect(page.locator("[data-qa-status]")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
  letGo();
  await expect(page).toHaveURL(qaUrl(NEW_ID));
});

test("a question that fails is not in the address, reloading is a blank page; 'retry' puts the new one there", async ({ page, apiMock: state }) => {
  await open(page, `/qa?entry=${few[3]!.id}`);
  await expect(question(page)).toHaveText(few[3]!.question);
  state.qa.ask = "unavailable";
  await ask(page, answers.answer.question);
  await expect(page.locator("[data-qa-run='failed']")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
  state.qa.ask = "auto";
  await page.locator("[data-qa-retry]").click();
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  state.qa.ask = "unavailable";
  await ask(page, answers.count.question);
  await expect(page.locator("[data-qa-run='failed']")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
  await page.reload();
  await expectBlank(page);
});

test("the same words asked again in another tab: the address keeps the one on the screen", async ({ page, apiMock: state }) => {
  await open(page);
  await ask(page, answers.count.question);
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  const records = recordsOf(state.qa, ME.member_id);
  records.unshift({ ...records[0]!, id: NEW_ID.replace(/6$/, "7") });
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(rows(page)).toHaveCount(7);
  await painted(page);
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await expect(openButton(page, NEW_ID)).toHaveAttribute("aria-current", "true");
});

// 另一個分頁在這一題答完、清單重讀之前也問了同一句（同一個範圍、或別的範圍）：清單裡有兩筆沒見過的同一句，認不出是哪一筆。
// 網址不寫編號（不會寫成另一筆的），那一筆的快取也不寫進這一題的回答；畫面照舊是這一題的回答（Codex 審查 6）。
for (const [label, otherScope] of [["the same scope", "tracked"], ["another scope", "lab"]] as const) {
  test(`the same words asked in another tab before the list is read again (${label}): the address does not get the other record`, async ({ page, apiMock: state }) => {
    const other = NEW_ID.replace(/6$/, "7");
    const [hold, letGo] = gate();
    state.qa.historyGate = hold;
    await open(page);
    await expect.poll(() => state.requests.filter((request) => request.path === HISTORY_PATH).length).toBe(1);
    await ask(page, answers.answer.question);
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    // 這一題存好了；答完之後的重讀排在送出之前那一次（卡住）的後面，還沒發出。另一個分頁這時存好的同一句排在最前面。
    const records = recordsOf(state.qa, ME.member_id);
    expect(records[0]!.id).toBe(NEW_ID);
    records.unshift({ ...records[0]!, id: other, scope: otherScope });
    const entries: string[] = [];
    page.on("framenavigated", (frame) => entries.push(new URL(frame.url()).searchParams.get("entry") ?? ""));
    letGo();
    await expect(rows(page)).toHaveCount(7);
    await painted(page);
    await expect(page).toHaveURL(BLANK);
    expect(entries.filter((entry) => entry !== "")).toEqual([]);
    await expect(current(page)).toHaveCount(0);
    await expect(question(page)).toHaveText(answers.answer.question);
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    // 點開另一筆：快取裡沒有這一題的回答，要等讀到（讀取卡住時是「打開中」，不是馬上畫出這一題的回答）。
    const [holdRecord, letRecordGo] = gate();
    state.qa.recordGate = holdRecord;
    await openButton(page, other).click();
    await expect(page).toHaveURL(qaUrl(other));
    await expect(run(page)).toHaveAttribute("data-qa-run", "opening");
    await expect.poll(() => recordReads(state)).toEqual([other]);
    letRecordGo();
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  });
}

// 送出之前發出的清單被後端拖到這一題存好之後才讀：回應裡已經有剛問的這一筆，它被算成送出時已經有的。答完之後重讀到了卻認不出，
// 就不再認：之後清單多出一筆沒見過的同一句（另一個分頁又問一次，或「再載入」出現舊的同一句），網址自始至終不帶編號，
// 那一筆的快取也不寫進這一題的回答（Opus 確認審查 2）。
for (const how of ["another tab asks it again", "'more' shows an old one"] as const) {
  test(`the list sent before the question is read only after it was saved (${how}): the address never gets a record`, async ({ page, apiMock: state }) => {
    const more = how === "'more' shows an old one";
    const words = answers.answer.question;
    if (more) {
      // 47 筆；第 2 頁的一筆改成同一句（第 1 頁最前面那一筆本來就是同一句）。
      const many = qaRecords("many");
      many[QA_PAGE_SIZE + 5] = { ...many[QA_PAGE_SIZE + 5]!, question: words };
      state.qa.records[ME.member_id] = many;
    }
    const records = recordsOf(state.qa, ME.member_id);
    const idOf = (number: number) => `${NEW_ID.slice(0, -12)}${String(number).padStart(12, "0")}`;
    const mine = idOf(records.length + 1);
    const target = more ? records[QA_PAGE_SIZE + 5]!.id : idOf(records.length + 2);
    // 打開頁面時的那一次清單：記下請求之前先卡住，放行之後假後端才照當時的紀錄回（這一題已經存好了）。
    const [hold, letGo] = gate();
    const [arrived, arrive] = gate();
    let held = false;
    await page.route(
      (url) => url.pathname === HISTORY_PATH,
      async (route) => {
        if (held) return route.fallback();
        held = true;
        arrive();
        await hold;
        return route.fallback();
      },
    );
    let finished = 0;
    page.on("requestfinished", (request) => {
      if (new URL(request.url()).pathname === HISTORY_PATH) finished += 1;
    });
    const lists = () => state.requests.filter((request) => request.method === "GET" && request.path === HISTORY_PATH).length;
    await open(page);
    await arrived;
    const entries: string[] = [];
    page.on("framenavigated", (frame) => entries.push(new URL(frame.url()).searchParams.get("entry") ?? ""));
    await ask(page, words);
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
    expect(records[0]!.id).toBe(mine);
    expect(lists()).toBe(0);
    letGo();
    // 送出之前的那一次（已經有這一筆）先到，接著是答完之後的重讀。
    await expect.poll(lists).toBe(2);
    await expect.poll(() => finished).toBe(2);
    await painted(page);
    await expect(rows(page)).toHaveCount(more ? QA_PAGE_SIZE : 6);
    await expect(page).toHaveURL(BLANK);
    if (more) {
      await page.locator("[data-qa-more]").click();
      await expect(rows(page)).toHaveCount(QA_PAGE_SIZE * 2);
      expect(lists()).toBe(3);
    } else {
      records.unshift({ ...records[0]!, id: target });
      await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
      await expect(rows(page)).toHaveCount(7);
      expect(lists()).toBe(3);
    }
    await expect(row(page, target)).toHaveCount(1);
    await painted(page);
    await expect(page).toHaveURL(BLANK);
    expect(entries.filter((entry) => entry !== "")).toEqual([]);
    await expect(current(page)).toHaveCount(0);
    await expect(question(page)).toHaveText(words);
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    // 點開那一筆：快取裡沒有這一題的回答，要等讀到（讀取卡住時是「打開中」）。
    const [holdRecord, letRecordGo] = gate();
    state.qa.recordGate = holdRecord;
    await openButton(page, target).click();
    await expect(page).toHaveURL(qaUrl(target));
    await expect(run(page)).toHaveAttribute("data-qa-run", "opening");
    await expect.poll(() => recordReads(state)).toEqual([target]);
    letRecordGo();
    await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  });
}

// 問的途中按「再載入」：第 2 頁的舊同一句不是送出時清單裡有的，但比送出時已經有的最新一筆舊，不算候選；網址照樣寫上這一題（Opus 確認審查 2 的低 2）。
test("'more' while the answer is on its way: the old same words on the next page are not taken, the address gets the new record", async ({ page, apiMock: state }) => {
  const words = answers.answer.question;
  const many = qaRecords("many");
  many[QA_PAGE_SIZE + 5] = { ...many[QA_PAGE_SIZE + 5]!, question: words };
  state.qa.records[ME.member_id] = many;
  const mine = `${NEW_ID.slice(0, -12)}${String(many.length + 1).padStart(12, "0")}`;
  await open(page);
  await expect(rows(page)).toHaveCount(QA_PAGE_SIZE);
  const [holdAnswer, letAnswer] = gate();
  state.qa.askGate = holdAnswer;
  await ask(page, words);
  await page.locator("[data-qa-more]").click();
  await expect(rows(page)).toHaveCount(QA_PAGE_SIZE * 2);
  await expect(row(page, many[QA_PAGE_SIZE + 5]!.id)).toHaveCount(1);
  letAnswer();
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await expect(page).toHaveURL(qaUrl(mine));
  await expect(openButton(page, mine)).toHaveAttribute("aria-current", "true");
});

// 答完之後的重讀被刪除停掉（查詢退回讀之前的那一份，看起來也是讀到了）：那一份是舊的，不能當成「重讀到了卻沒有」。
// 刪除之後的那一次讀到，網址照樣寫上這一題。
test("another record is deleted while the list is read again after the answer: the address gets the new record once the list is read", async ({ page, apiMock: state }) => {
  const lists = () => state.requests.filter((request) => request.method === "GET" && request.path === HISTORY_PATH).length;
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  expect(lists()).toBe(1);
  const [hold, letGo] = gate();
  state.qa.historyGate = hold;
  await ask(page, answers.count.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await expect.poll(lists).toBe(2);
  await row(page, few[2]!.id).locator("[data-qa-record-delete]").click();
  await page.locator("[data-qa-record-confirm]").click();
  await expect(rows(page)).toHaveCount(4);
  // 刪好之後的那一次重讀也卡著。
  await expect.poll(lists).toBe(3);
  await painted(page);
  await expect(page).toHaveURL(BLANK);
  letGo();
  await expect(rows(page)).toHaveCount(5);
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await expect(openButton(page, NEW_ID)).toHaveAttribute("aria-current", "true");
});

// --- 6 被擋下 -------------------------------------------------------------------------------------------
for (const [label, prepare, notice] of [
  ["used up today", (state: ApiMockState) => void (state.qa.ask = "limit"), "[data-state='limited']"],
  ["used up this month, known only after sending", (state: ApiMockState) => void (state.qa.events = answers.retrieval.events), "[data-state='month']"],
  ["an empty library", (state: ApiMockState) => void (state.libraryIds = []), "[data-state='library-empty']"],
] as const) {
  test(`stopped (${label}): the record that was on the screen leaves the address`, async ({ page, apiMock: state }) => {
    await open(page, `/qa?entry=${few[3]!.id}`);
    await expect(question(page)).toHaveText(few[3]!.question);
    prepare(state);
    if (label === "an empty library") await page.getByRole("button", { name: text("search:search.scope.personal"), exact: true }).click();
    await ask(page, "Trust");
    await expect(page.locator(notice)).toBeVisible();
    await expect(run(page)).toHaveCount(0);
    await expect(page).toHaveURL(BLANK);
    await page.reload();
    await expect(page.locator("h1")).toBeVisible();
    await expect(rows(page)).toHaveCount(5);
    await expect(run(page)).toHaveCount(0);
  });
}

test("already used up this month: sending from a record looks for papers, and the record leaves the address", async ({ page, apiMock: state }) => {
  state.qa.status = { ...state.qa.status, qa_retrieval_only: true };
  await open(page, `/qa?entry=${few[3]!.id}`);
  await expect(question(page)).toHaveText(few[3]!.question);
  await ask(page, "Trust");
  await expect(page.locator("[data-qa-found]")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
  expect(asked(state)).toBe(0);
});

// --- 7 讀不到：沒有這一筆 -------------------------------------------------------------------------------
for (const [label, id] of [
  ["nobody's", NOWHERE],
  ["someone else's", "5f1e0000-0000-4000-8000-0000000000aa"],
] as const) {
  test(`an address with ${label} record: the blank page, no error, the list is read again`, async ({ page, apiMock: state }) => {
    if (id !== NOWHERE) state.qa.records[OTHER.member_id] = [{ ...few[1]!, id }];
    const [hold, letGo] = gate();
    state.qa.recordGate = hold;
    await open(page, `/qa?entry=${id}`);
    await expect(loading(page)).toBeVisible();
    await expect(rows(page)).toHaveCount(5);
    // 錯誤連閃一下都不行。
    await page.evaluate(() => {
      const seen: string[] = [];
      (window as unknown as { __errors: string[] }).__errors = seen;
      new MutationObserver(() => {
        if (document.querySelector("main [data-state='error']") !== null) seen.push("error");
      }).observe(document.querySelector("main")!, { subtree: true, childList: true });
    });
    const before = state.requests.filter((request) => request.path === HISTORY_PATH).length;
    letGo();
    await expectBlank(page);
    await expect(note(page)).toBeVisible();
    expect(await page.evaluate(() => (window as unknown as { __errors: string[] }).__errors)).toEqual([]);
    expect(recordReads(state)).toEqual([id]);
    await expect.poll(() => state.requests.filter((request) => request.path === HISTORY_PATH).length).toBeGreaterThan(before);
  });
}

test("a record opened on the page that is gone: says it did not load as before, and leaves the address", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  const [hold, letGo] = gate();
  state.qa.recordGate = hold;
  recordsOf(state.qa, ME.member_id).splice(1, 1);
  await openButton(page, few[1]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  letGo();
  await expect(error(page)).toContainText(text("common:states.loadFailed.message"));
  await expect(page).toHaveURL(BLANK);
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect(examples(page)).toHaveCount(0);
  await page.reload();
  await expectBlank(page);
});

// --- 8 讀不到：連線或伺服器 -----------------------------------------------------------------------------
for (const [label, listed] of [
  ["the list is there", true],
  ["the list cannot be read either", false],
] as const) {
  test(`the server fails while ${label}: says so, the address stays, 'reload' reads the same record`, async ({ page, apiMock: state }) => {
    const entry = few[1]!;
    state.qa.recordResult = "failed";
    if (!listed) state.qa.historyResult = "failed";
    await open(page, `/qa?entry=${entry.id}`);
    await expect(error(page)).toContainText(text("common:states.loadFailed.message"));
    await expect(page).toHaveURL(qaUrl(entry.id));
    await expect(examples(page)).toHaveCount(0);
    // 還沒有問題的字：只放訊息條，沒有空的標題。
    if (listed) await expect(question(page)).toHaveText(entry.question);
    else await expect(question(page)).toHaveCount(0);
    // 再失敗一次，焦點也不會掉。
    await reload(page).click();
    await expect.poll(() => recordReads(state).length).toBe(2);
    await expect(error(page)).toBeVisible();
    await expect(listed ? question(page) : run(page)).toBeFocused();
    state.qa.recordResult = "ok";
    await reload(page).click();
    await expect(page.locator("[data-qa-answer]")).toBeVisible();
    await expect(question(page)).toHaveText(entry.question);
    await expect(question(page)).toBeFocused();
    await expect(page).toHaveURL(qaUrl(entry.id));
    expect(new Set(recordReads(state))).toEqual(new Set([entry.id]));
  });
}

test("'reload' finds the record gone: the blank page, with the focus in the box", async ({ page, apiMock: state }) => {
  const entry = few[1]!;
  state.qa.recordResult = "failed";
  await open(page, `/qa?entry=${entry.id}`);
  await expect(error(page)).toBeVisible();
  state.qa.recordResult = "ok";
  state.qa.records[ME.member_id] = qaRecords("few").filter((record) => record.id !== entry.id);
  await reload(page).press("Enter");
  await expectBlank(page);
  await expect(input(page)).toBeFocused();
});

test("the connection drops while a record is being read: the same", async ({ page }) => {
  const entry = few[2]!;
  await page.route(`**${HISTORY_PATH}/*`, (route) => route.abort("connectionreset"));
  await open(page, `/qa?entry=${entry.id}`);
  await expect(error(page)).toBeVisible();
  await expect(page).toHaveURL(qaUrl(entry.id));
  await page.unroute(`**${HISTORY_PATH}/*`);
  await reload(page).click();
  await expect(run(page)).toHaveAttribute("data-qa-route", "not_found");
  await expect(page).toHaveURL(qaUrl(entry.id));
});

// --- 9 手打的網址 ---------------------------------------------------------------------------------------
test("a hand-written address: anything that is not a plain UUID is dropped and never sent", async ({ page, apiMock: state }) => {
  const upper = few[1]!.id.toUpperCase();
  for (const value of ["", "nonsense", "12345", "true", upper, few[1]!.id.replaceAll("-", ""), `${few[1]!.id}0`, `${few[1]!.id}%0A`, "a".repeat(3000), "%3Cscript%3Ealert(1)%3C%2Fscript%3E", `{%22a%22:1}`, `${few[1]!.id}&entry=${few[2]!.id}`]) {
    await open(page, `/qa?entry=${value}`);
    await expect(rows(page)).toHaveCount(5);
    await expectBlank(page);
  }
  expect(recordReads(state)).toEqual([]);
});

test("a hand-written address with a sentence and a record: the sentence is taken, the record is not", async ({ page, apiMock: state }) => {
  await open(page, `/qa?entry=${few[1]!.id}&q=Trust&scope=lab`);
  await expect(input(page)).toHaveValue("Trust");
  await expect(page.getByRole("button", { name: text("search:search.scope.lab"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expectBlank(page);
  expect(recordReads(state)).toEqual([]);
  expect(asked(state)).toBe(0);
});

test("a carried sentence is taken without touching the other parts of the address", async ({ page }) => {
  await open(page, "/qa?tab=history&q=hello", PHONE);
  await expect(page).toHaveURL(`${BLANK}?tab=history`);
  await expect(tab(page, "history")).toHaveAttribute("aria-pressed", "true");
  await tab(page, "ask").click();
  await expect(input(page)).toHaveValue("hello");
});

test("the first-time note stays closed on the next blank page after a record was on the screen", async ({ page }) => {
  await open(page);
  await page.evaluate((key) => window.sessionStorage.setItem(key, "1"), KEEP_QA_NOTE);
  await page.reload();
  await note(page).getByRole("button", { name: text("qa:qa.note.close") }).click();
  await openButton(page, few[1]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await page.reload();
  await expect(question(page)).toHaveText(few[1]!.question);
  await page.goto(BLANK);
  await expectBlank(page);
  await expect(note(page)).toHaveCount(0);
});

// --- 10 手機 --------------------------------------------------------------------------------------------
test("phone: opens on 'ask' with the record; the other tab and back keep both the address and the answer", async ({ page }) => {
  const entry = few[1]!;
  await open(page, `/qa?entry=${entry.id}`, PHONE);
  await expect(tab(page, "ask")).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await tab(page, "history").click();
  await expect(rows(page)).toHaveCount(5);
  await expect(openButton(page, entry.id)).toHaveAttribute("aria-current", "true");
  const both = (url: URL) => url.pathname === "/qa" && [...url.searchParams].sort().join() === [["entry", entry.id], ["tab", "history"]].join();
  await expect(page).toHaveURL(both);
  await page.reload();
  await expect(tab(page, "history")).toHaveAttribute("aria-pressed", "true");
  await expect(rows(page)).toHaveCount(5);
  await expect(page).toHaveURL(both);
  await tab(page, "ask").click();
  await expect(page).toHaveURL(qaUrl(entry.id));
  await expect(question(page)).toHaveText(entry.question);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
});

test("phone: switching the tab writes only its own part: the record is never missing in between", async ({ page }) => {
  const entry = few[1]!;
  await page.addInitScript(() => {
    const written: string[] = [];
    (window as unknown as { written: string[] }).written = written;
    const replace = window.history.replaceState.bind(window.history);
    window.history.replaceState = (state, unused, url) => {
      written.push(String(url));
      replace(state, unused, url);
    };
  });
  await open(page, `/qa?entry=${entry.id}`, PHONE);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await page.evaluate(() => void ((window as unknown as { written: string[] }).written.length = 0));
  await tab(page, "history").click();
  await expect(rows(page)).toHaveCount(5);
  await tab(page, "ask").click();
  await expect(page).toHaveURL(qaUrl(entry.id));
  const written = await page.evaluate(() => (window as unknown as { written: string[] }).written);
  expect(written.length).toBeGreaterThan(1);
  expect(written.filter((url) => !url.includes(entry.id))).toEqual([]);
});

test("phone: opening another record from the list changes both parts of the address", async ({ page }) => {
  await open(page, `/qa?tab=history&entry=${few[1]!.id}`, PHONE);
  await openButton(page, few[3]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[3]!.id));
  await expect(question(page)).toHaveText(few[3]!.question);
  await expect(question(page)).toBeFocused();
});

test("phone: 'my records' in the menu switches the tab and the answer is still there", async ({ page }) => {
  await open(page, `/qa?entry=${few[1]!.id}`, PHONE);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await page.getByRole("button", { name: text("nav:nav.menu.open"), exact: true }).click();
  await page.getByRole("dialog").getByRole("link", { name: text("nav:nav.account.history"), exact: true }).click();
  await expect(rows(page)).toHaveCount(5);
  await expect(openButton(page, few[1]!.id)).toHaveAttribute("aria-current", "true");
  await tab(page, "ask").click();
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
});

// --- 11 刪除 --------------------------------------------------------------------------------------------
test("deleting: another record leaves the address alone; the one on the screen takes it away", async ({ page }) => {
  const entry = few[1]!;
  await open(page, `/qa?entry=${entry.id}`);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  for (const [id, left] of [[few[3]!.id, 4], [entry.id, 3]] as const) {
    await row(page, id).locator("[data-qa-record-delete]").click();
    await page.locator("[data-qa-record-confirm]").click();
    await expect(rows(page)).toHaveCount(left);
    if (id !== entry.id) {
      await expect(page).toHaveURL(qaUrl(entry.id));
      await expect(question(page)).toHaveText(entry.question);
    }
  }
  await expectBlank(page);
});

test("deleting the question just answered, or everything: the address is clean", async ({ page }) => {
  await open(page);
  await ask(page, answers.count.question);
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await row(page, NEW_ID).locator("[data-qa-record-delete]").click();
  await page.locator("[data-qa-record-confirm]").click();
  await expect(rows(page)).toHaveCount(5);
  await expectBlank(page);
  await openButton(page, few[2]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[2]!.id));
  await page.locator("[data-qa-delete-all]").click();
  await page.locator("[data-qa-delete-all-confirm]:not([aria-disabled])").click();
  await expect(page.locator("[data-state='no-records']")).toBeVisible();
  await expectBlank(page);
});

test("a question that finishes while everything is being deleted: its record is gone too, so the address is clean", async ({ page, apiMock: state }) => {
  const [holdAnswer, letAnswer] = gate();
  const [holdDelete, letDelete] = gate();
  state.qa.askGate = holdAnswer;
  state.qa.deleteGate = holdDelete;
  await open(page);
  await ask(page, answers.answer.question);
  await page.locator("[data-qa-delete-all]").click();
  await page.locator("[data-qa-delete-all-confirm]:not([aria-disabled])").click();
  letAnswer();
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  letDelete();
  await expect(page.locator("[data-state='no-records']")).toBeVisible();
  await expect(page).toHaveURL(BLANK);
});

// --- 12 換人、登入過期 ----------------------------------------------------------------------------------
test("someone else signs in while a record is on the screen: their page, a clean address, nothing of that record, and it is not asked for", async ({ page, apiMock: state }) => {
  const entry = { ...few[1]!, question: "a question only the first member asked" };
  state.qa.records[ME.member_id]![1] = entry;
  state.qa.records[OTHER.member_id] = [{ ...qaRecords("many")[7]! }];
  await open(page);
  await openButton(page, entry.id).click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page).toHaveURL(qaUrl(entry.id));
  const reads = recordReads(state).length;
  state.member = OTHER;
  const refused = page.waitForResponse((response) => response.status() === 409);
  await ask(page, "question after the switch");
  await refused;
  await expect(rows(page)).toHaveCount(1);
  await expectBlank(page);
  await expect(page.locator("main")).not.toContainText(entry.question);
  await expect(page.locator("main")).not.toContainText(papers[0]!.title);
  await expect(input(page)).toHaveValue("");
  expect(recordReads(state).length).toBe(reads);
});

test("someone else signs in, seen when coming back to the window: the record on the screen and its number go", async ({ page, apiMock: state }) => {
  const entry = few[1]!;
  state.qa.records[OTHER.member_id] = [{ ...qaRecords("many")[7]! }];
  await open(page, `/qa?entry=${entry.id}`);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  state.member = OTHER;
  state.qa.recordResult = "failed";
  // 那一位讀上一位的紀錄會失敗（不是 404）：沒有去讀，網址也照樣乾淨。
  const asOther: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes(`${HISTORY_PATH}/${entry.id}`) && request.headers()["x-radar-expected-member"] === OTHER.member_id) asOther.push(request.url());
  });
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(rows(page)).toHaveCount(1);
  await expectBlank(page);
  expect(asOther).toEqual([]);
});

test("the sign-in expires while a record is on the screen: 'next' is that record, and it is there again afterwards", async ({ page, apiMock: state }) => {
  const entry = few[1]!;
  await open(page);
  await openButton(page, entry.id).click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page).toHaveURL(qaUrl(entry.id));
  state.qa.statusResult = "expired";
  state.member = null;
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(page).toHaveURL(/\/login\?/);
  expect(page.url()).toContain(`next=${encodeURIComponent(`/qa?entry=${entry.id}`)}`);
  expect(decodeURIComponent(decodeURIComponent(page.url()))).not.toContain(entry.question);
  state.qa.statusResult = "ok";
  state.member = ME;
  const next = new URL(new URL(page.url()).searchParams.get("next")!, member.baseURL).href;
  await page.goto(next);
  await expect(question(page)).toHaveText(entry.question);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  // 登入回來的是另一位：那不是他的紀錄，空白頁、網址乾淨。
  state.member = OTHER;
  state.qa.records[OTHER.member_id] = [{ ...qaRecords("many")[7]! }];
  await page.goto("about:blank");
  await page.goto(next);
  await expect(rows(page)).toHaveCount(1);
  await expectBlank(page);
});

test("a record that is gone, on two steps of the same page: 'back' is clean too, and coming back to the window does not ask for it again", async ({ page, apiMock: state }) => {
  const entry = few[1]!;
  await open(page, `/qa?entry=${entry.id}`);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  await expect(page).toHaveURL(qaUrl(entry.id));
  // 同一個瀏覽器換成另一位：這一步乾淨了，上一步還記著上一位的編號。
  state.member = OTHER;
  state.qa.records[OTHER.member_id] = [{ ...qaRecords("many")[7]! }];
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(rows(page)).toHaveCount(1);
  await expectBlank(page);
  await page.goBack();
  await expectBlank(page);
  const reads = recordReads(state).length;
  const status = page.waitForResponse((response) => response.url().endsWith("/api/v1/me/status"));
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await status;
  await painted(page);
  expect(recordReads(state).length).toBe(reads);
});

test("a record already known to be gone: 'back' to the step that has it is clean", async ({ page, apiMock: state }) => {
  const entry = few[1]!;
  await open(page, `/qa?entry=${entry.id}`);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true }).click();
  await expect(page).toHaveURL(qaUrl(entry.id));
  state.qa.records[ME.member_id] = qaRecords("few").filter((record) => record.id !== entry.id);
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(rows(page)).toHaveCount(4);
  await expect(page).toHaveURL(BLANK);
  await page.goBack();
  await expectBlank(page);
});

for (const held of [true, false]) {
  test(`the sign-in expires when a question is sent from a record${held ? "" : ", answered at once"}: 'next' is not the record that was there before`, async ({ page, apiMock: state }) => {
    await open(page);
    await openButton(page, few[3]!.id).click();
    await expect(page).toHaveURL(qaUrl(few[3]!.id));
    const [hold, letGo] = gate();
    if (held) state.qa.askGate = hold;
    state.qa.ask = "expired";
    await ask(page, answers.answer.question);
    if (held) await expect(page).toHaveURL(BLANK);
    letGo();
    await expect(page).toHaveURL(/\/login\?/);
    expect(new URL(page.url()).searchParams.get("next")).toBe("/qa");
    expect(page.url()).not.toContain(encodeURIComponent(answers.answer.question));
  });
}

// --- 13 看紀錄時另一題在背景答完 ------------------------------------------------------------------------
test("a question answered in the background while a record is on the screen: the address keeps the record", async ({ page }) => {
  const stream = await stepQaStream(page);
  await open(page);
  await ask(page, answers.answer.question);
  await stream.release(5);
  await openButton(page, few[3]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[3]!.id));
  await stream.release();
  await expect(rows(page)).toHaveCount(6);
  await painted(page);
  await expect(page).toHaveURL(qaUrl(few[3]!.id));
  await expect(question(page)).toHaveText(few[3]!.question);
  await expect(openButton(page, few[3]!.id)).toHaveAttribute("aria-current", "true");
  expect(await stream.aborted()).toBe(0);
});

// --- 16 只換網址參數時不再問「我是誰」（Kevin 2026-12-17 選 B） -------------------------------------------
// 條件都成立才沿用（routes/qa-member.ts）：這次換頁之前在問答頁、目的地也是問答頁、網址有變、快取裡的成員和外框登記的是同一位、
// 沒有正在問的「我是誰」、外框登記之後沒有清過快取（世代號沒變）。
// 其他情況照問：數 `/api/v1/me` 的請求次數。

/** 問答頁送出一題時，後端說換了人（409 member_changed）一次；之後照常。登入的人沒變：用來走「換人後重新確認」那一段。 */
const refuseOnceAsSwitched = (page: Page) =>
  page.route(
    "**/api/v1/qa",
    (route) => route.fulfill({ status: 409, contentType: "application/problem+json", body: JSON.stringify({ type: "about:blank", title: "Conflict", status: 409, code: "member_changed" }) }),
    { times: 1 },
  );

/** 切回視窗時讀「我的狀態」，後端說換了人一次；之後照常。 */
const statusSwitchedOnce = (page: Page) =>
  page.route(
    "**/api/v1/me/status",
    (route) => route.fulfill({ status: 409, contentType: "application/problem+json", body: JSON.stringify({ type: "about:blank", title: "Conflict", status: 409, code: "member_changed" }) }),
    { times: 1 },
  );

const navLink = (page: Page) => page.locator("header").getByRole("link", { name: text("nav:nav.links.qa"), exact: true });

test("only the address changes on the questions page: who is signed in is not asked again", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  const before = meReads(state);
  // 之後的「我是誰」一律失敗：多問一次就會整頁換成「載入失敗」，最後一步才多問也看得出來（不只靠數請求）。
  state.meFails = true;
  await openButton(page, few[1]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  await expect(question(page)).toHaveText(few[1]!.question);
  await openButton(page, few[3]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[3]!.id));
  await expect(question(page)).toHaveText(few[3]!.question);
  // 從紀錄送出新的一題：編號拿掉、答完寫上新的。
  await ask(page, answers.answer.question);
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await expect(current(page)).toHaveText(answers.answer.question);
  // 手機的分頁也只是改網址。
  await page.setViewportSize(PHONE);
  await tab(page, "history").click();
  await expect(page).toHaveURL(`${member.baseURL}/qa?entry=${NEW_ID}&tab=history`);
  await tab(page, "ask").click();
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await painted(page);
  await expect(page.locator("h1")).toHaveText(text("qa:qa.page.title"));
  await expect(question(page)).toHaveText(answers.answer.question);
  await expect(page.getByText(text("common:states.loadFailed.message"))).toHaveCount(0);
  expect(meReads(state)).toBe(before);
});

test("who is signed in fails right when a new question is sent from a record: the question goes on and its words stay", async ({ page, apiMock: state }) => {
  await open(page);
  await openButton(page, few[1]!.id).click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  const before = meReads(state);
  state.meFails = true;
  await ask(page, answers.answer.question);
  await expect(run(page)).toHaveAttribute("data-qa-run", "done");
  await expect(question(page)).toHaveText(answers.answer.question);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page).toHaveURL(qaUrl(NEW_ID));
  await expect(page.locator("h1")).toHaveText(text("qa:qa.page.title"));
  await expect(page.getByText(text("common:states.loadFailed.message"))).toHaveCount(0);
  expect(asked(state)).toBe(1);
  expect(meReads(state)).toBe(before);
});

test("asked: a switch is confirmed for the same member (router.invalidate, the same address)", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  const before = meReads(state);
  await refuseOnceAsSwitched(page);
  await ask(page, answers.answer.question);
  // 換人的確認問一次，重跑路由（網址沒變）再問一次。
  await expect.poll(() => meReads(state)).toBe(before + 2);
  await expectBlank(page);
  await expect(rows(page)).toHaveCount(5);
  await painted(page);
  expect(meReads(state)).toBe(before + 2);
});

test("asked: a switch is confirmed for the same member while a record is on the screen (the record leaves the address first)", async ({ page, apiMock: state }) => {
  await open(page);
  await openButton(page, few[1]!.id).click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  const before = meReads(state);
  await statusSwitchedOnce(page);
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(page).toHaveURL(BLANK);
  await expect(rows(page)).toHaveCount(5);
  await expectBlank(page);
  // 換人的確認問一次；清過快取（世代號變了），之後拿掉編號與重跑路由要再問，兩次併成路上同一個請求。
  // 只看「網址有沒有變」時，拿掉編號那一次和重跑路由都被當成只換網址參數，只有換人確認那一次。
  await expect.poll(() => meReads(state)).toBe(before + 2);
  await painted(page);
  expect(meReads(state)).toBe(before + 2);
  // 外框用確認過的成員重新登記之後，只換網址參數又不問了。
  await openButton(page, few[2]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[2]!.id));
  await expect(question(page)).toHaveText(few[2]!.question);
  await painted(page);
  expect(meReads(state)).toBe(before + 2);
});

test("asked: who is signed in is already being asked (a hint from another tab): the record waits for that answer", async ({ page, apiMock: state }) => {
  await open(page);
  await expect(rows(page)).toHaveCount(5);
  const before = meReads(state);
  const [hold, letGo] = gate();
  state.meGate = hold;
  // 同一個瀏覽器的另一個分頁說「身分可能變了」：這個分頁重新問「我是誰」，卡在路上。
  await page.evaluate((name) => new BroadcastChannel(name).postMessage(null), MEMBER_CHANNEL);
  await expect.poll(() => meReads(state)).toBe(before + 1);
  await openButton(page, few[1]!.id).click();
  // 那個答案問不到：點開的那一筆用的是同一個答案（併進路上那一個請求，沒有多送），所以和之前每次都問時一樣是「載入失敗」。
  // 不等它、直接沿用的話，這一筆照常打開。
  state.meFails = true;
  letGo();
  await expect(page.getByText(text("common:states.loadFailed.message"))).toBeVisible();
  await painted(page);
  expect(meReads(state)).toBe(before + 1);
});

// 下面兩條（第一次載入、重新整理）：頁面是新載入的，外框還沒有登記，怎麼寫都會問。它們守的不是外框登記，而是「沒有上一個
// 已解析的位置也當成在問答頁、沿用快取」這種改壞（改壞表 M8：快取是空的，頁面壞掉），與「只問一次」的次數。
test("asked: arriving at the questions page with a record (the first page loaded)", async ({ page, apiMock: state }) => {
  await open(page, `/qa?entry=${few[1]!.id}`);
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect.poll(() => meReads(state)).toBe(1);
  await painted(page);
  expect(meReads(state)).toBe(1);
});

test("asked: coming to the questions page from another page", async ({ page, apiMock: state }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/search`);
  await expect(navLink(page)).toBeVisible();
  const before = meReads(state);
  // 滑鼠先移到連結上、再點：分開數，才知道是哪一個動作問的（成員版沒有開預先載入，移上去不問）。
  await navLink(page).hover();
  await painted(page);
  expect(meReads(state)).toBe(before);
  await navLink(page).click();
  // 問答頁畫出來（路由完成）時，換頁的那一次「我是誰」已經問完、記下了。
  await expect(rows(page)).toHaveCount(5);
  expect(meReads(state)).toBe(before + 1);
  await painted(page);
  expect(meReads(state)).toBe(before + 1);
});

test("asked: leaving the questions page for a paper", async ({ page, apiMock: state }) => {
  await open(page);
  await openButton(page, few[1]!.id).click();
  await expect(page.locator("[data-qa-source]").first()).toBeVisible();
  const before = meReads(state);
  await page.locator("[data-qa-source]").first().getByRole("link").first().click();
  await expect(page.locator("h1")).not.toHaveText(text("qa:qa.page.title"));
  await expect.poll(() => meReads(state)).toBe(before + 1);
  await painted(page);
  expect(meReads(state)).toBe(before + 1);
});

test("asked: reloading a record", async ({ page, apiMock: state }) => {
  await open(page);
  await openButton(page, few[1]!.id).click();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  const before = meReads(state);
  await page.reload();
  await expect(question(page)).toHaveText(few[1]!.question);
  await expect.poll(() => meReads(state)).toBe(before + 1);
  await painted(page);
  expect(meReads(state)).toBe(before + 1);
});

test("asked: the cache was cleared because the check failed; the record leaves the address and the page comes back", async ({ page }) => {
  await open(page);
  await openButton(page, few[1]!.id).click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  await expect(page).toHaveURL(qaUrl(few[1]!.id));
  const sent: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/v1/me") sent.push(request.url());
  });
  // 換人的確認時「我是誰」問不到一次：快取清掉，同一位不換。之後的每一次換頁都要再問。
  await page.route("**/api/v1/me", (route) => route.fulfill({ status: 500, contentType: "application/problem+json", body: JSON.stringify({ type: "about:blank", title: "Internal Server Error", status: 500, code: "internal_error" }) }), { times: 1 });
  await statusSwitchedOnce(page);
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(page).toHaveURL(BLANK);
  await expect(rows(page)).toHaveCount(5);
  await expectBlank(page);
  // 換人的確認問一次（問不到）；快取清掉、世代號變了，拿掉編號與重跑路由再問，兩次併成路上同一個請求。
  await expect.poll(() => sent.length).toBe(2);
  await painted(page);
  expect(sent.length).toBe(2);
});

test("asked: the cache already has someone else; their page and a clean address", async ({ page, apiMock: state }) => {
  state.qa.records[OTHER.member_id] = [{ ...qaRecords("many")[7]! }];
  await open(page);
  await openButton(page, few[1]!.id).click();
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  const before = meReads(state);
  state.member = OTHER;
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await expect(rows(page)).toHaveCount(1);
  // 網址乾淨：expectBlank 裡有 toHaveURL(BLANK)。
  await expectBlank(page);
  // 實際的順序：換人的確認問一次（快取換成另一位）；換人途中問答頁不讀、不拿掉編號；重跑路由（網址沒變）再問一次；
  // 路由換成另一位之後問答頁重新掛上、拿掉編號，這時外框已經登記了另一位與新的世代號，不再問。共 2 次。
  // 「快取裡已經是另一位、外框還是上一位」只出現在換人途中，那一段的換頁都會因為世代號照問：條件 (d) 主要由單元測試守。
  await expect.poll(() => meReads(state)).toBe(before + 2);
  await painted(page);
  expect(meReads(state)).toBe(before + 2);
  await page.getByRole("button", { name: text("nav:nav.account.trigger"), exact: true }).click();
  await expect(page.getByRole("menu")).toContainText(OTHER.display_name);
});

// --- 15 可點大小與 axe ----------------------------------------------------------------------------------
test.describe("arriving with a record: 44×44 and axe", () => {
  const STATES: [string, (state: ApiMockState) => void, (page: Page) => Promise<void>][] = [
    ["read", () => undefined, async (page) => expect(page.locator("[data-qa-answer]")).toBeVisible()],
    ["being read", (state) => { state.qa.recordGate = gate()[0]; state.qa.historyGate = gate()[0]; }, async (page) => expect(loading(page)).toBeVisible()],
    ["not read", (state) => { state.qa.recordResult = "failed"; state.qa.historyResult = "failed"; }, async (page) => expect(error(page)).toBeVisible()],
  ];
  for (const [label, prepare, ready] of STATES) {
    for (const viewport of [DESKTOP, PHONE]) {
      test(`${label} at ${viewport.width}px`, async ({ page, apiMock: state }) => {
        prepare(state);
        await page.emulateMedia({ reducedMotion: "reduce" });
        await open(page, `/qa?entry=${few[1]!.id}`, viewport);
        await ready(page);
        await page.evaluate(() => document.fonts.ready);
        const small = await page.locator("main").evaluate((root) =>
          [...root.querySelectorAll<HTMLElement>("a[href], button, textarea")]
            .map((element) => ({ element, rect: element.getBoundingClientRect() }))
            .filter(({ rect }) => rect.width > 0 && rect.height > 0 && (rect.width < 43.5 || rect.height < 43.5))
            .map(({ element, rect }) => `${element.outerHTML.slice(0, 80)} ${rect.width}×${rect.height}`),
        );
        expect(small).toEqual([]);
        const { violations } = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "best-practice"]).analyze();
        expect(violations.filter((violation) => violation.id === "empty-heading" || violation.tags.some((tag) => tag.startsWith("wcag"))).map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.html).join(" | ").slice(0, 300)}`)).toEqual([]);
      });
    }
  }
});
