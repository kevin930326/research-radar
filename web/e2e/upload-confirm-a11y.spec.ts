// 上傳頁第三段「要你確認的」的無障礙底線（ADR-0037；PR 6 第一輪修正 I11）：a11y-floor.spec.ts 打開 /upload 時清單是空的，
// 第三段不會出現，所以這裡另外打開有卡片的四個狀態（全部完成、要換 PDF 嗎、換的時候空間不夠〔按過「換成新的」〕、確認完
// 〔按過「是這一篇」與手填書目的「儲存」〕），1280 與 390 各檢查：
// (1) 看得到的按鈕、連結、輸入框至少 44×44；(2) 用 Tab 走過每個可以聚焦的元素，每一個都是 1px 實線金色外框、外擴 4px；
// (3) axe（WCAG 2.1 A／AA，同 a11y.spec.ts 的標籤）；(4) 論文標題（[data-paper-text]，至少一個）自己有 lang、和內容的語言一致
// （確認完那一張是手填的中文標題）；第五個狀態「年份不能用」是 epic-6g PR 5 加的；另外每個狀態在 720×450（1440 寬放大 200%）沒有橫向捲動。
// 檢查的寫法照 a11y-floor.spec.ts（那個檔不動）；後端是 e2e/upload-mock.ts 的替身，資料全是假的。
import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

import type { ApiMockState } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { UPLOAD_FIXTURES, uploadItems } from "./upload-mock.ts";

const member = SITES[0]!;
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
/** accent-gold（#e3b466）的計算值。 */
const GOLD = "rgb(227, 180, 102)";
/** 44 減掉次像素的誤差。 */
const MIN = 44 - 0.5;
const MAX_TABS = 230;
const INTERACTIVE = "a[href], button, [role=button], summary, input, select, textarea";
/** 手填的中文標題（測試裡不寫死中文：用 code point 組，「平台信任」）。 */
const CHINESE_TITLE = String.fromCodePoint(0x5e73, 0x53f0, 0x4fe1, 0x4efb);

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

const section = (page: Page) => page.locator("[data-upload-confirm]");
const card = (page: Page, itemId: string) => page.locator(`[id="upload-card-${itemId}"]`);

interface State {
  name: string;
  /** 打開之前設好替身、打開之後要按的。回傳畫面上一定看得到的那一張卡片的狀態（data-confirm-card）。 */
  prepare: (page: Page, apiMock: ApiMockState) => Promise<void>;
}

async function open(page: Page, apiMock: ApiMockState, items: ReturnType<typeof uploadItems>) {
  apiMock.upload.items = items;
  apiMock.qa.status.awaiting_confirmation = items.filter((item) => ["needs_confirm", "needs_manual", "replace_confirm"].includes(item.status)).length;
  await page.goto(`${member.baseURL}/upload`);
  await expect(page.getByRole("heading", { level: 1, name: text("upload:upload.page.title") })).toBeVisible();
  await expect(section(page)).toBeVisible();
}

const STATES: State[] = [
  {
    name: "done",
    prepare: async (page, apiMock) => {
      await open(page, apiMock, uploadItems("done"));
      await expect(section(page).locator("[data-confirm-card=candidate]")).toHaveCount(1);
      await expect(section(page).locator("[data-confirm-card=manual]")).toHaveCount(1);
    },
  },
  {
    name: "replace",
    prepare: async (page, apiMock) => {
      await open(page, apiMock, uploadItems("replace"));
      await expect(section(page).locator("[data-confirm-card=replace]")).toHaveCount(1);
    },
  },
  {
    name: "replacenospace",
    prepare: async (page, apiMock) => {
      apiMock.upload.storage = structuredClone(UPLOAD_FIXTURES.storageFull);
      apiMock.upload.replaceResult = "upload_quota_exceeded";
      const items = uploadItems("replace");
      await open(page, apiMock, items);
      const replace = items.find((item) => item.status === "replace_confirm")!;
      await card(page, replace.id).getByRole("button", { name: text("upload:upload.confirm.swap") }).click();
      await expect(card(page, replace.id).getByRole("link", { name: text("upload:upload.limit.toLibrary") })).toBeVisible();
    },
  },
  {
    name: "resolved",
    prepare: async (page, apiMock) => {
      const items = uploadItems("done");
      await open(page, apiMock, items);
      const scan = items.find((item) => item.status === "needs_confirm")!;
      const manual = items.find((item) => item.status === "needs_manual")!;
      await card(page, scan.id).getByRole("button", { name: text("upload:upload.confirm.yes") }).click();
      await expect(card(page, scan.id)).toContainText(text("upload:upload.row.added"));
      // 手填的中文標題：lang 要是 zh 開頭。
      await card(page, manual.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill(CHINESE_TITLE);
      await card(page, manual.id).getByRole("button", { name: text("upload:upload.confirm.save"), exact: true }).click();
      await expect(card(page, manual.id)).toContainText(text("upload:upload.confirm.manual"));
      await expect(section(page).locator("[data-confirm-card=added]")).toHaveCount(2);
    },
  },
  {
    // 年份不能用（epic-6g PR 5）：那一欄標成有錯、下面一句字；候選的左欄是 PDF 讀出來的中文標題（lang 要是 zh 開頭）。
    name: "badyear",
    prepare: async (page, apiMock) => {
      const items = uploadItems("done");
      items.find((item) => item.status === "needs_confirm")!.pdf_title = CHINESE_TITLE;
      await open(page, apiMock, items);
      const manual = items.find((item) => item.status === "needs_manual")!;
      await card(page, manual.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill(CHINESE_TITLE);
      apiMock.upload.decisionProblems[manual.id] = [422, "upload_manual_year_invalid"];
      await card(page, manual.id).getByRole("button", { name: text("upload:upload.confirm.save"), exact: true }).click();
      await expect(card(page, manual.id)).toContainText(text("upload:upload.confirm.badYear"));
      await expect(section(page).locator("[data-confirm-pdf-title]")).toHaveCount(1);
    },
  },
];

/** 論文標題與摘要的 lang 和內容不一致的（同 a11y-floor.spec.ts：有中日韓文字是 zh 開頭，其他剛好是 en）。 */
async function paperLangProblems(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const cjk = /[\u3400-\u9fff\uf900-\ufaff]/;
    return [...document.querySelectorAll<HTMLElement>("[data-paper-text]")].flatMap((element) => {
      const content = (element.textContent ?? "").trim();
      const lang = element.getAttribute("lang") ?? "";
      const ok = cjk.test(content) ? /^zh(?:-|$)/i.test(lang) : lang === "en";
      return ok ? [] : [`${content.slice(0, 30)}: lang="${lang}"`];
    });
  });
}

/** 看得到、小於 44×44 的可操作元素。 */
async function smallTargets(page: Page): Promise<string[]> {
  await page.evaluate(() => document.fonts.ready);
  return page.evaluate(
    ({ selector, min }) =>
      [...document.querySelectorAll<HTMLElement>(selector)]
        .filter((element) => getComputedStyle(element).visibility !== "hidden")
        .map((element) => ({ element, rect: element.getBoundingClientRect() }))
        .filter(({ rect }) => rect.width > 0 && rect.height > 0)
        .filter(({ rect }) => rect.width < min || rect.height < min)
        .map(({ element, rect }) => `${element.outerHTML.slice(0, 80)} ${String(rect.width)}×${String(rect.height)}`),
    { selector: INTERACTIVE, min: MIN },
  );
}

/**
 * 用鍵盤 Tab 走完一圈：每個走到的元素都要有金色外框，而且看得到、可以聚焦的元素都要走到。按過按鈕之後焦點在頁面中間，
 * Firefox 走到最後一個不會繞回頁首：先在 body 最前面暫放一個 tabindex=-1 的起點、聚焦它（確認聚焦成功），讓三個瀏覽器都
 * 從頁首開始走；離開頁面（網址列）時繼續按，走到已經走過的元素就停（或按滿 MAX_TABS 次），走完拿掉起點。
 */
async function walkFocus(page: Page, browserName: string): Promise<{ expected: string[]; visited: string[]; problems: string[] }> {
  const expected = await page.evaluate((selector) => {
    const elements = [...document.querySelectorAll<HTMLElement>(`${selector}, [tabindex]`)].filter((element) => {
      if (element.matches(":disabled") || element.tabIndex < 0) return false;
      const rect = element.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && getComputedStyle(element).visibility !== "hidden";
    });
    elements.forEach((element, index) => element.setAttribute("data-tabbable", String(index)));
    return elements.map((_, index) => String(index));
  }, INTERACTIVE);
  const key = browserName === "webkit" ? "Alt+Tab" : "Tab";
  // 起點（tabindex=-1：按 Tab 不會停在這裡，也不在上面的預期清單裡）。
  const started = await page.evaluate(() => {
    const start = document.createElement("span");
    start.tabIndex = -1;
    start.setAttribute("data-walk-start", "");
    document.body.prepend(start);
    start.focus({ preventScroll: true });
    return document.activeElement === start;
  });
  expect(started).toBe(true);
  const visited: string[] = [];
  const problems: string[] = [];
  for (let presses = 0; presses < MAX_TABS; presses += 1) {
    await page.keyboard.press(key);
    const focused = await page.evaluate(() => {
      const element = document.activeElement as HTMLElement | null;
      if (element === null || element === document.body) return null;
      const style = getComputedStyle(element);
      return {
        id: element.getAttribute("data-tabbable") ?? element.outerHTML.slice(0, 80),
        focusVisible: element.matches(":focus-visible"),
        outline: `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor}`,
        offset: style.outlineOffset,
      };
    });
    if (focused === null) continue;
    if (visited.includes(focused.id)) break;
    visited.push(focused.id);
    if (!focused.focusVisible || focused.outline !== `solid 1px ${GOLD}` || focused.offset !== "4px") {
      problems.push(`${focused.id}: focus-visible=${String(focused.focusVisible)} outline=${focused.outline} offset=${focused.offset}`);
    }
  }
  await page.evaluate(() => document.querySelector("[data-walk-start]")?.remove());
  return { expected, visited, problems };
}

for (const state of STATES) {
  for (const width of [1280, 390]) {
    test(`upload third section, ${state.name} at ${String(width)}: 44×44, the gold focus ring on every focusable element, no axe violations`, async ({ page, apiMock, browserName }) => {
      await page.setViewportSize({ width, height: 900 });
      await state.prepare(page, apiMock);
      // 第三段真的有東西可以按（不然什麼都沒查也會過）。
      expect(await section(page).locator(INTERACTIVE).count()).toBeGreaterThan(0);
      expect(await smallTargets(page)).toEqual([]);
      await expect(section(page).locator("[data-paper-text='title']").first()).toBeVisible();
      expect(await paperLangProblems(page)).toEqual([]);
      const results = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(TAGS).analyze();
      expect(results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`)).toEqual([]);
      const walk = await walkFocus(page, browserName);
      expect(walk.problems).toEqual([]);
      expect(walk.expected.length).toBeGreaterThan(0);
      expect([...walk.visited].sort()).toEqual([...walk.expected].sort());
    });
  }

  test(`upload third section, ${state.name}: 200% zoom (720×450) has no horizontal scroll`, async ({ page, apiMock }) => {
    await page.setViewportSize({ width: 720, height: 450 });
    await state.prepare(page, apiMock);
    await page.evaluate(() => document.fonts.ready);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(720);
  });
}
