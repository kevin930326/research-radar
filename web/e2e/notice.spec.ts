// (2) 使用須知（畫面 17）：四段（第 1 段 Story 5.5、第 2 段 Story 6.11），文字和 EXPERIENCE.md 逐字相同，h1 只有一個，
// 第 4 段最後一行的「資料涵蓋範圍」是連結（Story 3.15）。
import { ABSENT, TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const CAVEATS = ["rare", "supported", "evidenceMap", "trendLag"] as const;

test("member: / is the home page", async ({ page }) => {
  await page.goto(`${member.baseURL}/`);
  await expect(page).toHaveURL(`${member.baseURL}/`);
  await expect(page.locator("h1")).toHaveText(TEXT["home:home.page.title"]);
});

test("member: notice shows all four paragraphs, word for word", async ({ page }) => {
  await page.goto(`${member.baseURL}/notice`);

  const headings = page.locator("h1");
  await expect(headings).toHaveCount(1);
  await expect(headings).toHaveText(TEXT["notice:notice.page.title"]);

  const sections = page.locator("main section");
  await expect(sections).toHaveCount(4);
  await expect(sections.locator("h2")).toHaveText([
    TEXT["notice:notice.qa.heading"],
    TEXT["notice:notice.upload.heading"],
    TEXT["notice:notice.limits.heading"],
    TEXT["notice:notice.numbers.heading"],
  ]);
  // 第 1 段：設計稿的六行；第四行中間的「我的問答紀錄」是連結，到問答頁、手機直接在「紀錄」分頁。
  const qa = sections.nth(0).locator("p");
  await expect(qa).toHaveText([
    TEXT["notice:notice.qa.private"],
    TEXT["notice:notice.qa.admin"],
    TEXT["notice:notice.qa.anthropic"],
    TEXT["notice:notice.qa.delete"],
    TEXT["notice:notice.qa.backup"],
    TEXT["notice:notice.qa.evaluation"],
  ]);
  await expect(sections.nth(0).locator("a")).toHaveCount(1);
  await expect(qa.nth(3).locator("a")).toHaveText(TEXT["nav:nav.account.history"]);
  await expect(qa.nth(3).locator("a")).toHaveAttribute("href", "/qa?tab=history");
  // 第 2 段：設計稿的三句各一行，沒有連結。
  await expect(sections.nth(1).locator("p")).toHaveText([
    TEXT["notice:notice.upload.kept"],
    TEXT["notice:notice.upload.identifyOnly"],
    TEXT["notice:notice.upload.noDownload"],
  ]);
  await expect(sections.nth(1).locator("a")).toHaveCount(0);
  await expect(sections.nth(2).locator("p")).toHaveText([
    TEXT["notice:notice.limits.noQuestions"],
    TEXT["notice:notice.limits.noPasteable"],
    TEXT["notice:notice.limits.screeningOnly"],
  ]);

  const numbers = sections.nth(3).locator("p");
  await expect(numbers).toHaveText([
    ...CAVEATS.flatMap((key) => [
      TEXT[`caveat:caveat.${key}.warning`],
      TEXT[`caveat:caveat.${key}.explanation`],
    ]),
    TEXT["notice:notice.numbers.coverage"],
  ]);

  // 第 4 段最後一行的「資料涵蓋範圍」是連結（Story 3.15），整行本身不在連結裡；這一頁只有它和第 1 段那一個連結。
  const lastLine = numbers.last();
  await expect(lastLine.locator("a")).toHaveCount(1);
  await expect(lastLine.locator("a")).toHaveAttribute("href", "/coverage");
  expect(await lastLine.evaluate((element) => element.closest("a") === null)).toBe(true);
  await expect(page.locator("main a")).toHaveCount(2);

  // 不能出現在畫面上的字（`absent`）：第 2 段做出來之後清單是空的（Story 6.11；空陣列的型別是 never[]，這裡寫明是字串）。
  const bodyText = (await page.locator("body").innerText()).replace(/\s+/g, "");
  for (const text of ABSENT as readonly string[]) {
    expect(bodyText).not.toContain(text.replace(/\s+/g, ""));
  }
  // 導覽列在 3.5 接上（內容由 nav.spec.ts 檢查）；全站頁尾在 3.15 接上（內容由 footer.spec.ts 檢查）。
  await expect(page.locator("header")).toHaveCount(1);
  await expect(page.locator("footer")).toHaveCount(1);
});

test("member: page language is Traditional Chinese", async ({ page }) => {
  await page.goto(`${member.baseURL}/notice`);
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-Hant");
});
