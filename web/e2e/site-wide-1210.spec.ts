// 全站共用小改（epic-9c PR A；Kevin 2026-12-10 的決定第 1～3 點、2026-12-11 同意的文獻庫篇數最小高度）：
// 1. 資料日期列只留金色小圓點與「資料截至 YYYY-MM-DD」：快照編號「· #N」與它的說明框（按鈕）拿掉。
// 2. 點了會列出論文的篇數有常駐的細底線：平常 1px、主要文字色的 38%；滑過或鍵盤聚焦變成文字本身的顏色；
//    滑過前後底線位置與連結外框不變。0 篇不是連結、沒有底線。
// 3. 資料涵蓋範圍「有摘要不到一半」的小圈、數字、圖例改成次要文字色（不是金色）；名詞說明只剩一列。
// 4. 首頁文獻庫篇數的連結明寫最小高度 44：網頁字型還沒載入（這裡直接擋掉）時可點範圍也至少 44 高；
//    字型載入後最小高度不改變任何東西（畫面不變）。
// 5. 上面這些畫面在內容畫出來之後各跑一次 axe（a11y.spec.ts 是 main 一出現就掃，不保證篇數與表格已經畫好）。
// 顏色一律量算出來的值（getComputedStyle），用 canvas 換成 RGBA 再比，不看 class。
import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";

import { paperPage } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { DEMO_PAPER_PAGES, PAPER_PAGES, SITES, demoPaperId } from "./pages.ts";

const member = SITES[0]!;
const demo = SITES[1]!;
const DESKTOP = { width: 1280, height: 900 };
const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const TAP_TARGET = 44;
/** 次像素的誤差。 */
const EPSILON = 0.5;
/** 底線透明度的容許誤差（TASK：0.01）。 */
const ALPHA_TOLERANCE = 0.01;
/** canvas 換算顏色時每個色版的誤差（半透明的顏色讀回來會有捨入）。 */
const CHANNEL_TOLERANCE = 3;
/** accent-gold（#e3b466）。 */
const GOLD: Rgba = [227, 180, 102, 1];

type Rgba = [number, number, number, number];

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

/** 資料日期列的字：「資料截至 」＋日期，前後沒有別的字。 */
const DATE_BAR_TEXT = new RegExp(`^${text("common:dataDate.bar.asOf").replace("{{date}}", "\\d{4}-\\d{2}-\\d{2}")}$`);

/**
 * 在頁面裡把 CSS 顏色換成 RGBA（0～255、透明度 0～1）：畫一個像素再讀回來，任何寫法（rgb、color-mix、oklab）都一樣。
 * 頁面有 CSP（不准 eval），所以這段直接寫在 evaluate 的函式裡（Playwright 把函式原文送進頁面），不組字串。
 */
async function colorsIn(locator: Locator, properties: string[], deep = false): Promise<Rgba[]> {
  return locator.evaluate(
    (element, [props, all]) => {
      const canvas = document.createElement("canvas");
      canvas.width = 1;
      canvas.height = 1;
      const context = canvas.getContext("2d", { willReadFrequently: true })!;
      const convert = (value: string): [number, number, number, number] => {
        context.clearRect(0, 0, 1, 1);
        context.fillStyle = "rgba(0, 0, 0, 0)";
        context.fillStyle = value;
        context.fillRect(0, 0, 1, 1);
        const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
        return [r!, g!, b!, a! / 255];
      };
      const nodes = all ? [element, ...Array.from(element.querySelectorAll("*"))] : [element];
      return nodes.flatMap((node) => props.map((prop) => convert(getComputedStyle(node).getPropertyValue(prop))));
    },
    [properties, deep] as const,
  );
}

/** 元素某個顏色屬性的計算值（RGBA）。 */
async function colorOf(locator: Locator, property: string): Promise<Rgba> {
  return (await colorsIn(locator, [property]))[0]!;
}

/** 設計代幣（styles.css 的 --color-…）的 RGBA：在 body 放一個暫時的元素量。 */
async function tokenColor(page: Page, token: string): Promise<Rgba> {
  await page.evaluate((name) => {
    const probe = document.createElement("span");
    probe.dataset.tokenProbe = "";
    probe.style.color = `var(${name})`;
    document.body.append(probe);
  }, token);
  const probe = page.locator("[data-token-probe]");
  const colour = await colorOf(probe, "color");
  await probe.evaluate((element) => element.remove());
  return colour;
}

function sameRgb(actual: Rgba, expected: Rgba): boolean {
  return [0, 1, 2].every((index) => Math.abs(actual[index]! - expected[index]!) <= CHANNEL_TOLERANCE);
}

function expectSameColor(actual: Rgba, expected: Rgba, what: string): void {
  expect(sameRgb(actual, expected) && Math.abs(actual[3] - expected[3]) <= ALPHA_TOLERANCE, `${what}: ${actual.join(",")} vs ${expected.join(",")}`).toBe(true);
}

async function axe(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(AXE_TAGS).analyze();
  expect(results.violations.map((violation) => `${violation.id}: ${violation.help} ${violation.nodes.map((node) => node.html).join(" | ")}`)).toEqual([]);
}

// ── 1. 資料日期列 ─────────────────────────────────────────────

/** 資料涵蓋範圍畫好了：三個讀數有數字、表格有格子、名詞說明出現（同 coverage.spec.ts 的寫法）。 */
async function coverageReady(page: Page): Promise<void> {
  await expect(page.locator("[data-reading] [data-reading-number]")).toHaveCount(3);
  await expect(page.locator("table td[data-state]").first()).toBeVisible();
  await expect(page.locator("[data-coverage-terms]")).toBeVisible();
}

/**
 * 有資料日期列的畫面：成員版論文頁、示範站論文頁、找論文、兩站的資料涵蓋範圍、示範站論文清單、系統首頁。
 * `ready`：這一頁的主要內容已經畫好（照各頁既有 spec 的寫法），axe 才掃得到真正的內容，不是骨架。
 */
const DATE_BAR_PAGES: { name: string; base: string; path: string; ready: (page: Page) => Promise<void> }[] = [
  {
    name: "member paper",
    base: member.baseURL,
    path: PAPER_PAGES[0]!,
    // PAPER_PAGES[0] 是 normal 那一篇（同 paper.spec.ts）。
    ready: async (page) => {
      await expect(page.locator("main h1")).toHaveText(paperPage("normal").paper.title);
      await expect(page.locator("main [data-block]").first()).toBeVisible();
    },
  },
  {
    name: "demo paper",
    base: demo.baseURL,
    path: DEMO_PAPER_PAGES[0]!,
    // DEMO_PAPER_PAGES[0] 是範例匯出的 Fake Paper 1（同 demo-paper.spec.ts）。
    ready: async (page) => {
      expect(DEMO_PAPER_PAGES[0]).toBe(`/papers/${demoPaperId(1)}`);
      await expect(page.locator("main h1")).toHaveText(/^Fake Paper 1:/);
    },
  },
  {
    name: "member search",
    base: member.baseURL,
    path: "/search",
    // 沒有條件：列出本週新增的前 3 篇（同 search.spec.ts）。
    ready: async (page) => {
      await expect(page.locator("[data-state='start'] [data-paper-row]")).toHaveCount(3);
    },
  },
  { name: "member coverage", base: member.baseURL, path: "/coverage", ready: coverageReady },
  { name: "demo coverage", base: demo.baseURL, path: "/coverage", ready: coverageReady },
  {
    name: "demo papers",
    base: demo.baseURL,
    path: "/papers",
    ready: async (page) => {
      await expect(page.locator("[data-paper-row]").first()).toBeVisible();
    },
  },
  {
    name: "member home",
    base: member.baseURL,
    path: "/",
    // 資料現況的三個讀數與文獻庫的篇數（同 home.spec.ts）。
    ready: async (page) => {
      await expect(page.locator("[data-home-block='data'] [data-reading-number]")).toHaveCount(3);
      await expect(page.locator("[data-home-block='library'] [data-library-count] a")).toBeVisible();
    },
  },
];

for (const { name, base, path, ready } of DATE_BAR_PAGES) {
  test(`${name}: the data date bar is just the as-of date (no snapshot number, no button)`, async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${base}${path}`);
    await ready(page);
    const bars = page.locator("[data-data-date]");
    await expect(bars).toHaveCount(1);
    const bar = bars.first();
    await expect(bar).toBeVisible();
    await expect(bar).toHaveText(DATE_BAR_TEXT);
    await expect(bar).not.toContainText("#");
    await expect(bar.locator("button, [role=button], [data-info-popover-trigger]")).toHaveCount(0);
    await axe(page);
  });
}

// ── 2. 篇數連結的常駐細底線 ────────────────────────────────────

/** 一個篇數連結：平常、滑過、鍵盤聚焦三種樣子。 */
async function expectCountLink(page: Page, browserName: string, link: Locator, what: string): Promise<void> {
  await page.mouse.move(0, 0);
  await expect(link).toBeVisible();
  const primary = await tokenColor(page, "--color-text-primary");
  const style = (property: string) => link.evaluate((element, prop) => getComputedStyle(element).getPropertyValue(prop), property);
  const box = () => link.evaluate((element) => {
    // 相對於外層的位置（滑過前 Playwright 可能先捲動，首頁的左欄還會黏在上方，所以不用視窗座標）。
    const rect = element.getBoundingClientRect();
    const outer = element.parentElement!.getBoundingClientRect();
    return [rect.x - outer.x, rect.y - outer.y, rect.width, rect.height].map((value) => Math.round(value * 10) / 10);
  });

  // 平常：底線、1px、主要文字色的 38%。
  expect(await style("text-decoration-line"), `${what}: underline at rest`).toBe("underline");
  expect(await style("text-decoration-thickness"), `${what}: 1px`).toBe("1px");
  const rest = await colorOf(link, "text-decoration-color");
  expect(sameRgb(rest, primary), `${what}: underline is the primary text colour (${rest.join(",")})`).toBe(true);
  expect(Math.abs(rest[3] - 0.38), `${what}: underline alpha ${rest[3]} is 0.38`).toBeLessThanOrEqual(ALPHA_TOLERANCE);
  const numberColour = await colorOf(link, "color");
  expectSameColor(numberColour, primary, `${what}: the number is the primary text colour`);
  // 顏色的變化照站上的過場（0.2 秒，只變底線顏色）。
  expect(await style("transition-property"), `${what}: transition property`).toBe("text-decoration-color");
  expect(await style("transition-duration"), `${what}: transition duration`).toBe("0.2s");
  const offset = await style("text-underline-offset");
  const before = await box();

  // 滑過：底線變成文字本身的顏色；位置與外框不變。
  await link.hover();
  await expect.poll(async () => (await colorOf(link, "text-decoration-color"))[3], { message: `${what}: underline opaque on hover` }).toBeGreaterThan(1 - ALPHA_TOLERANCE);
  expectSameColor(await colorOf(link, "text-decoration-color"), numberColour, `${what}: hover underline equals the text colour`);
  expect(await style("text-decoration-line")).toBe("underline");
  expect(await style("text-underline-offset"), `${what}: offset does not move on hover`).toBe(offset);
  expect(await box(), `${what}: the box does not change on hover`).toEqual(before);

  // 移開：回到 38%。
  await page.mouse.move(0, 0);
  await expect.poll(async () => (await colorOf(link, "text-decoration-color"))[3], { message: `${what}: back to 0.38` }).toBeLessThan(0.38 + ALPHA_TOLERANCE);

  // 鍵盤聚焦（Tab 走到它）：底線也變成文字本身的顏色。WebKit 的 Tab 預設不走連結，要 Alt+Tab（同 a11y-floor.spec.ts）。
  await page.locator("body").evaluate((body) => {
    (document.activeElement as HTMLElement | null)?.blur();
    body.focus();
  });
  let focused = false;
  for (let step = 0; step < 120 && !focused; step += 1) {
    await page.keyboard.press(browserName === "webkit" ? "Alt+Tab" : "Tab");
    focused = await link.evaluate((element) => element === document.activeElement);
  }
  expect(focused, `${what}: reachable with Tab`).toBe(true);
  expect(await link.evaluate((element) => element.matches(":focus-visible")), `${what}: keyboard focus is focus-visible`).toBe(true);
  await expect.poll(async () => (await colorOf(link, "text-decoration-color"))[3], { message: `${what}: underline opaque on focus` }).toBeGreaterThan(1 - ALPHA_TOLERANCE);
  expectSameColor(await colorOf(link, "text-decoration-color"), numberColour, `${what}: focus underline equals the text colour`);
  expect(await style("text-underline-offset"), `${what}: offset does not move on focus`).toBe(offset);
  expect(await box(), `${what}: the box does not change on focus`).toEqual(before);
}

test("home: the three count links have a resting 1px underline at 38% that turns to the text colour on hover and focus", async ({ page, browserName }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/`);
  const data = page.locator("[data-home-block='data']");
  await expectCountLink(page, browserName, data.locator("[data-reading='withAbstract'] a"), "home with abstract");
  await expectCountLink(page, browserName, data.locator("[data-reading='thisWeek'] a"), "home this week");
  await expectCountLink(page, browserName, page.locator("[data-home-block='library'] [data-library-count] a"), "home library count");
  // 收錄不是連結，沒有底線。
  await expectPlainNumber(data.locator("[data-reading='total']"));
  await axe(page);
});

test("member coverage: the this-week count link has the resting underline", async ({ page, browserName }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/coverage`);
  await expect(page.locator("[data-reading] a")).toHaveCount(1);
  await expectCountLink(page, browserName, page.locator("[data-reading='third'] a"), "member coverage this week");
  for (const key of ["total", "withAbstract"]) {
    await expect(page.locator(`[data-reading='${key}'] a`)).toHaveCount(0);
  }
});

test("demo coverage: every count link has the resting underline", async ({ page, browserName }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${demo.baseURL}/coverage`);
  const links = page.locator("[data-reading] a");
  await expect(links).toHaveCount(3);
  for (let index = 0; index < 3; index += 1) {
    await expectCountLink(page, browserName, links.nth(index), `demo coverage link ${index}`);
  }
});

/**
 * 不是連結的數字沒有底線。`text-decoration-line` 不會繼承（外層畫的底線會穿過裡面的字，但裡面的計算值還是 none），
 * 所以從數字一路量到讀數那一列（含放數字的那一格 dd），也確認裡面沒有連結。
 */
async function expectPlainNumber(reading: Locator): Promise<void> {
  await expect(reading.locator("a")).toHaveCount(0);
  const number = reading.locator("[data-reading-number]");
  await expect(number).toBeVisible();
  const lines = await number.evaluate((element) => {
    const found: string[] = [];
    for (let node: Element | null = element; node !== null; node = node.parentElement) {
      found.push(`${node.tagName} ${getComputedStyle(node).textDecorationLine}`);
      if (node.hasAttribute("data-reading")) break;
    }
    return found;
  });
  expect(lines.some((line) => line.startsWith("DD ")), `the number is inside a dd: ${lines.join(" / ")}`).toBe(true);
  expect(lines.filter((line) => !line.endsWith(" none")), "no underline on the number or around it").toEqual([]);
}

test("a 0 count is not a link and has no underline (home and member coverage)", async ({ page, apiMock }) => {
  apiMock.listRows = apiMock.listRows.map((entry) => ({ ...entry, this_week: false }));
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/`);
  const thisWeek = page.locator("[data-home-block='data'] [data-reading='thisWeek']");
  await expect(thisWeek.locator("[data-reading-number]")).toHaveText("0");
  await expectPlainNumber(thisWeek);
  await page.goto(`${member.baseURL}/coverage`);
  const third = page.locator("[data-reading='third']");
  await expect(third.locator("[data-reading-number]")).toHaveText("0");
  await expectPlainNumber(third);
});

// ── 3、4. 資料涵蓋範圍：不到一半改灰、名詞說明一列 ──────────────

/** 一格前面那個小記號（CellMark）的樣子：邊框寬度、邊框顏色、底色。 */
async function markOf(cell: Locator): Promise<{ border: string; ring: Rgba; fill: Rgba }> {
  const mark = cell.locator("span[aria-hidden]");
  await expect(mark).toHaveCount(1);
  const [ring, fill] = await colorsIn(mark, ["border-top-color", "background-color"]);
  return { border: await mark.evaluate((element) => getComputedStyle(element).borderTopWidth), ring: ring!, fill: fill! };
}

// 示範站的範例匯出（fixtures/demo-preview）沒有不到一半的格子：示範站只驗圖例與一般、沒有論文兩種格子（不到一半的格子由成員版驗）。
// 沒有論文的格子兩站都有指定的一格：成員版 io 2026（fixtures/cube.json 沒有這一列，同 coverage.spec.ts）；
// 示範站 2016 年每一本都是空格（同 coverage.spec.ts「no grounds」），用 misq 2016。
for (const { name, base, hasLow, empty } of [
  { name: "member", base: member.baseURL, hasLow: true, empty: { journal: "io", year: 2026 } },
  { name: "demo", base: demo.baseURL, hasLow: false, empty: { journal: "misq", year: 2016 } },
]) {
  test(`${name} coverage: "under half" cells and legend are the secondary text colour, never gold; three kinds of cell differ in colour and mark`, async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${base}/coverage`);
    const low = page.locator("td[data-state='low']");
    const okCell = page.locator("td[data-state='ok']").first();
    const emptyCell = page.locator(`tr[data-journal='${empty.journal}'] td[data-year='${empty.year}']`);
    await expect(okCell).toBeVisible();
    await expect(emptyCell).toHaveAttribute("data-state", "empty");
    await expect(emptyCell).toHaveText("—");
    if (hasLow) await expect(low.first()).toBeVisible();
    else await expect(low).toHaveCount(0);
    const secondary = await tokenColor(page, "--color-text-secondary");
    const reading = await tokenColor(page, "--color-text-reading");
    const lowCount = await low.count();
    for (let index = 0; index < lowCount; index += 1) {
      const cell = low.nth(index);
      const mark = await markOf(cell);
      expectSameColor(await colorOf(cell, "color"), secondary, `low cell ${index} number`);
      expectSameColor(mark.ring, secondary, `low cell ${index} ring`);
      expect(mark.border, `low cell ${index}: the ring is a 1px border`).toBe("1px");
      expect(mark.fill[3], `low cell ${index}: the ring is hollow`).toBe(0);
      // 格子裡沒有任何金色（字、邊框、背景）。
      const colours = await colorsIn(
        cell,
        ["color", "border-top-color", "border-right-color", "border-bottom-color", "border-left-color", "background-color"],
        true,
      );
      expect(colours.some((colour) => colour[3] > 0 && sameRgb(colour, GOLD)), `low cell ${index} has no gold`).toBe(false);
    }
    // 三種格子的記號：一般是實心點（閱讀文字色、沒有邊框）；不到一半是 1px 空心圈（上面逐格驗過）；沒有論文沒有圈也沒有點。
    const okMark = await markOf(okCell);
    expect(okMark.border, "ok cell: a solid dot, no border").toBe("0px");
    expectSameColor(okMark.fill, reading, "ok cell: the dot is the reading text colour");
    const emptyMark = await markOf(emptyCell);
    expect(emptyMark.border, "empty cell: no ring").toBe("0px");
    expect(emptyMark.fill[3], "empty cell: no dot").toBe(0);
    // 三種格子的字色互不相同：一般（閱讀文字色）、不到一半（次要文字色）、沒有論文（第三層文字色）。
    const ok = await colorOf(okCell, "color");
    const lowColour = hasLow ? await colorOf(low.first(), "color") : secondary;
    expectSameColor(ok, reading, "ok cell");
    expect(sameRgb(ok, lowColour), "ok and low differ").toBe(false);
    const emptyColour = await colorOf(emptyCell, "color");
    expectSameColor(emptyColour, await tokenColor(page, "--color-text-tertiary"), "empty cell");
    expect(sameRgb(emptyColour, lowColour), "empty and low differ").toBe(false);
    expect(sameRgb(emptyColour, ok), "empty and ok differ").toBe(false);
    // 圖例的「未滿 N%」：小圈與字都是次要文字色。
    const legendLow = page.locator("[data-coverage-legend] > span").nth(1);
    const legendRing = legendLow.locator("span[aria-hidden]");
    expectSameColor(await colorOf(legendRing, "border-top-color"), secondary, "legend ring");
    expect((await colorOf(legendRing, "background-color"))[3], "the legend ring is hollow").toBe(0);
    expectSameColor(await colorOf(legendLow.locator("span:not([aria-hidden])"), "color"), secondary, "legend words");
    await axe(page);
  });

  test(`${name} coverage: the terms list has just one row (outside the tracked range)`, async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${base}/coverage`);
    const terms = page.locator("[data-coverage-terms]");
    await expect(terms).toBeVisible();
    await expect(terms.locator(":scope > div")).toHaveCount(1);
    await expect(terms.locator("dt")).toHaveText([text("coverage:coverage.terms.outside")]);
    await expect(terms.locator("dd")).toHaveText([text("coverage:coverage.terms.outsideText")]);
    await expect(page.locator("#coverage-terms-title")).toHaveText(text("coverage:coverage.terms.title"));
  });
}

// ── 5. 文獻庫篇數的最小高度 ───────────────────────────────────

test("home library count: at least 44px tall even when the web fonts never load", async ({ page }) => {
  let blocked = 0;
  await page.route(/\.woff2?(\?.*)?$/, (route) => {
    blocked += 1;
    return route.abort();
  });
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/`);
  const link = page.locator("[data-home-block='library'] [data-library-count] a");
  await expect(link).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  // 真的擋到了：字型請求被擋掉至少一個；DM Mono 的字型宣告存在（名稱對得上），而且一個都沒有載入，量的是後備字型的高度。
  expect(blocked, "web font requests were blocked").toBeGreaterThan(0);
  const faces = await page.evaluate(() =>
    Array.from(document.fonts)
      .filter((face) => face.family.includes("DM Mono"))
      .map((face) => face.status),
  );
  expect(faces.length, "DM Mono font faces exist").toBeGreaterThan(0);
  expect(faces.filter((status) => status === "loaded"), `DM Mono is not loaded (${faces.join(", ")})`).toEqual([]);
  const height = () => link.evaluate((element) => element.getBoundingClientRect().height);
  const withMin = await height();
  expect(withMin, `tap height ${withMin}`).toBeGreaterThanOrEqual(TAP_TARGET - EPSILON);
  // 前提：後備字型下拿掉最小高度就不到 44（否則這條測試驗不到最小高度）。
  await link.evaluate((element) => {
    (element as HTMLElement).style.minHeight = "0px";
  });
  const withoutMin = await height();
  expect(withoutMin, `without the min height the fallback font is only ${withoutMin}px`).toBeLessThan(TAP_TARGET - EPSILON);
});

test("home library count: with the web fonts loaded, the min height changes nothing", async ({ page }) => {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/`);
  const link = page.locator("[data-home-block='library'] [data-library-count] a");
  await expect(link).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  const measure = () =>
    link.evaluate((element) => {
      const round = (value: number) => Math.round(value * 10) / 10;
      const rect = element.getBoundingClientRect();
      const words = element.querySelector("span")!.getBoundingClientRect();
      const row = element.closest("[data-library-count]")!.parentElement!.getBoundingClientRect();
      return { link: [rect.x, rect.y, rect.width, rect.height].map(round), words: [words.x, words.y].map(round), row: round(row.height) };
    });
  const withMin = await measure();
  expect(withMin.link[3], "min height is in effect").toBeGreaterThanOrEqual(TAP_TARGET - EPSILON);
  await link.evaluate((element) => {
    (element as HTMLElement).style.minHeight = "0px";
  });
  // 拿掉最小高度之後一模一樣：字型載入後本來就是 44，最小高度只在後備字型時撐高。
  expect(await measure()).toEqual(withMin);
});
