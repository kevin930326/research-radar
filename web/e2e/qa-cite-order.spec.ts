// 問答的出處編號（Epic 6c PR 2，成員版）：畫面上照回答裡第一次出現的順序從 [1] 連號，同一篇論文永遠同一個編號。
// 後端給的編號可能跳號、同一篇給兩個編號；內文、出處清單、無障礙名稱、跳轉、「複製引用」都要是同一套連號。
// 剛問完的回答與從紀錄打開的舊回答都一樣（顯示時才算）。假後端是 qa-mock.ts 的 events 與 records，論文全是假的。
import type { Page } from "@playwright/test";

import type { QaHistoryEntry } from "../src/generated/model";
import { MEMBERS } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { QA_FIXTURES, qaRecords, stepQaStream, type QaEventFixture } from "./qa-mock.ts";

const member = SITES[0]!;
const ME = MEMBERS[0]!.member_id;
const { answers, papers } = QA_FIXTURES;
const PROVENANCE = (answers.answer.events.at(-1)![1] as { provenance: unknown }).provenance;
const DONE = { dropped_citations: 0, grounded: true, provenance: PROVENANCE, no_abstract: [] };
const paperAt = (index: number) => papers[index - 1]!;

function text(key: string, values: Record<string, string | number> = {}): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

const cites = (page: Page) => page.locator("[data-qa-answer] [data-qa-cite]");
const sources = (page: Page) => page.locator("[data-qa-source]");

/**
 * 後端給的出處：跳號（4、7、9、2），第 3 篇在第一次與第三次各給了一個編號（4、9），文字裡還有一個像編號的「[9]」。
 * 第一次出現的順序是第 3 篇、第 1 篇、第 5 篇 → 畫面上是 [1] [2] [1] [3]。
 */
const SEGMENTS = [
  { kind: "text", text: "alpha " },
  { kind: "citation", number: 4, paper_id: paperAt(3).id },
  { kind: "text", text: " beta [9] " },
  { kind: "citation", number: 7, paper_id: paperAt(1).id },
  { kind: "citation", number: 9, paper_id: paperAt(3).id },
  { kind: "text", text: "\ngamma " },
  { kind: "citation", number: 2, paper_id: paperAt(5).id },
  { kind: "text", text: "." },
];
/** 出處清單從上到下（也是「複製引用」的順序）。 */
const LISTED = [paperAt(3), paperAt(1), paperAt(5)];
/** 內文裡每一個編號：看到的數字與它指的那一篇。 */
const SHOWN = [
  [1, paperAt(3)],
  [2, paperAt(1)],
  [1, paperAt(3)],
  [3, paperAt(5)],
] as const;

const EVENTS: QaEventFixture[] = [
  ["status", { code: "searching" }],
  ["status", { code: "composing" }],
  ["route", { route: "answer", topic_key: null }],
  ...SEGMENTS.map((segment): QaEventFixture => [segment.kind, segment]),
  ["done", DONE],
];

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

/** 內文、清單、無障礙名稱、錨點、跳轉、「複製引用」都是同一套連號。 */
async function expectInOrder(page: Page, clipboard: () => Promise<string[]>): Promise<void> {
  await expect(cites(page)).toHaveText(SHOWN.map(([number]) => `\u2060[${number}]\u2060`));
  for (const [index, [number]] of SHOWN.entries()) {
    const cite = cites(page).nth(index);
    await expect(cite).toHaveAttribute("data-qa-cite", String(number));
    await expect(cite).toHaveAttribute("href", `#qa-source-${number}`);
    await expect(cite).toHaveAccessibleName(text("qa:qa.answer.cite", { number }));
  }
  // 文字裡的「[9]」仍然只是字。
  await expect(page.locator("[data-qa-answer]")).toContainText("beta [9]");
  await expect(page.getByRole("link", { name: text("qa:qa.answer.cite", { number: 9 }), exact: true })).toHaveCount(0);

  await expect(sources(page)).toHaveCount(LISTED.length);
  for (const [index, paper] of LISTED.entries()) {
    const row = sources(page).nth(index);
    await expect(row).toHaveAttribute("data-qa-source", paper.id);
    await expect(row).toHaveAttribute("id", `qa-source-${index + 1}`);
    await expect(row).toContainText(`[${index + 1}]`);
    await expect(row).toContainText(paper.title);
  }

  // 點每一個編號都跳到清單裡同一個編號的那一列。
  for (const [index, [number, paper]] of SHOWN.entries()) {
    await cites(page).nth(index).click();
    const row = sources(page).nth(number - 1);
    await expect(row).toBeFocused();
    await expect(row).toHaveAttribute("data-qa-source", paper.id);
  }

  await page.locator("[data-qa-copy]").click();
  await expect(page.locator("[data-qa-copy]")).toHaveText(text("qa:qa.answer.copied"));
  const [copied] = await clipboard();
  const lines = copied!.split("\n");
  expect(lines).toHaveLength(LISTED.length);
  for (const [index, paper] of LISTED.entries()) expect(lines[index]).toContain(paper.title);
}

test("an answer with skipped and repeated numbers is numbered 1, 2, 3 in order of first appearance", async ({ page, apiMock: state }) => {
  const clipboard = await recordClipboard(page);
  state.qa.events = EVENTS;
  await page.goto(`${member.baseURL}/qa`);
  await expect(page.locator("[data-qa-remaining]")).toBeVisible();
  await page.getByRole("textbox", { name: text("qa:qa.box.label") }).fill("a question");
  await page.locator("[data-qa-send]").click();
  await expect(page.locator("[data-qa-run]")).toHaveAttribute("data-qa-run", "done");
  await expectInOrder(page, clipboard);
});

test("while the answer streams in, the numbers and the list are already 1, 2, 3 and never change", async ({ page, apiMock: state }) => {
  const stream = await stepQaStream(page);
  state.qa.events = EVENTS;
  await page.goto(`${member.baseURL}/qa`);
  await expect(page.locator("[data-qa-remaining]")).toBeVisible();
  await page.getByRole("textbox", { name: text("qa:qa.box.label") }).fill("a question");
  await page.locator("[data-qa-send]").click();
  /** 這時候畫面上該有的內文編號（看到的數字、data-qa-cite、錨點）與清單（由上往下）。 */
  const expectShown = async (shown: readonly (readonly [number, (typeof papers)[number]])[], listed: readonly (typeof papers)[number][]) => {
    await expect(cites(page)).toHaveText(shown.map(([number]) => `\u2060[${number}]\u2060`));
    for (const [index, [number]] of shown.entries()) {
      await expect(cites(page).nth(index)).toHaveAttribute("data-qa-cite", String(number));
      await expect(cites(page).nth(index)).toHaveAttribute("href", `#qa-source-${number}`);
    }
    await expect(sources(page)).toHaveCount(listed.length);
    for (const [index, paper] of listed.entries()) {
      await expect(sources(page).nth(index)).toHaveAttribute("data-qa-source", paper.id);
      await expect(sources(page).nth(index)).toHaveAttribute("id", `qa-source-${index + 1}`);
      await expect(sources(page).nth(index)).toContainText(`[${index + 1}]`);
    }
  };
  // 兩行狀態、route、第一段字與第一個出處（後端編號 4）。
  await stream.release(5);
  await expect(page.locator("[data-qa-run]")).toHaveAttribute("data-qa-run", "asking");
  await expectShown(SHOWN.slice(0, 1), LISTED.slice(0, 1));
  // 「beta [9]」與第 1 篇（後端編號 7）。
  await stream.release(2);
  await expect(page.locator("[data-qa-answer]")).toContainText("beta [9]");
  await expectShown(SHOWN.slice(0, 2), LISTED.slice(0, 2));
  // 第 3 篇又出現一次（後端換成編號 9）：還是 [1]，清單不多一列。
  await stream.release(1);
  await expectShown(SHOWN.slice(0, 3), LISTED.slice(0, 2));
  // 換行、第 5 篇（後端編號 2，比前面的都小）：排在最後，前面的不動。
  await stream.release(2);
  await expectShown(SHOWN, LISTED);
  await stream.release();
  await expect(page.locator("[data-qa-run]")).toHaveAttribute("data-qa-run", "done");
  await expectShown(SHOWN, LISTED);
});

test("an old record with skipped numbers opens numbered 1, 2, 3 as well", async ({ page, apiMock: state }) => {
  const clipboard = await recordClipboard(page);
  const [first] = qaRecords("few");
  state.qa.records[ME] = [{ ...first!, answer: { ...first!.answer, segments: SEGMENTS } } as QaHistoryEntry];
  await page.goto(`${member.baseURL}/qa`);
  await page.locator("[data-qa-record-open]").first().click();
  await expect(page.locator("[data-qa-run]")).toHaveAttribute("data-qa-route", "answer");
  await expectInOrder(page, clipboard);
});
