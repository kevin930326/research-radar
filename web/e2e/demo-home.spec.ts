// 示範站首頁第一段（Story 13.4；EXPERIENCE.md 畫面 1 與 State Patterns「1. 示範站首頁」、ADR-0085）：
// 讀 preview/ 的範例匯出（fixtures/demo-preview，自己編的假論文），別的狀態用攔截請求造。
// 預期的數字從範例檔讀；星星在哪裡用首頁自己的計算函式算（計算對不對由 galaxy.test.ts 看），
// 「指到的是哪一篇」則從範例檔的那一列與點開的論文頁兩邊核對。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Page, Route } from "@playwright/test";

import { DEMO_ABOUT_URL } from "../build-target.ts";
import { galaxyFrame, projectStars, type Tier } from "../src/components/galaxy/frame.ts";
import { DIM, buildGalaxy } from "../src/components/galaxy/galaxy.ts";
import { axeSourceFor } from "./axe-source.ts";
import { expect, test } from "./fixtures.ts";
import { AXE_TAGS, DEMO, count, tr } from "./trend-helpers.ts";

const FIXTURE = fileURLToPath(new URL("./fixtures/demo-preview/", import.meta.url));

function json<T>(path: string): T {
  return JSON.parse(readFileSync(`${FIXTURE}${path}`, "utf-8")) as T;
}

interface Manifest {
  export_id: string;
  snapshot: { as_of: string };
  summary: { paper_count: number; with_abstract_count: number; new_this_week_count: number; first_year: number; last_year: number };
}
interface Galaxy {
  export_id: string;
  year: (number | null)[];
  has_abstract: boolean[];
  cited_by_count: (number | null)[];
  journal: (number | null)[];
}
interface Titles {
  export_id: string;
  id: string[];
  titles: string[];
}

const MANIFEST = json<Manifest>("manifest.json");
const EXPORT = MANIFEST.export_id;
const HOME = json<{ journals: { short_name: string; name: string }[] }>(`${EXPORT}/home.json`);
const GALAXY = json<Galaxy>(`${EXPORT}/galaxy.json`);
const TITLES = json<Titles>(`${EXPORT}/titles.json`);
const { summary: SUMMARY } = MANIFEST;
/** 範例匯出的資料日期（台灣時間）。 */
const DATE = "2026-11-16";

const URL_ = `${DEMO.baseURL}/`;
const DESKTOP = { width: 1440, height: 900 };
const TABLET = { width: 1000, height: 900 };
const PHONE = { width: 500, height: 900 };

const demo = (key: string, values: Record<string, string | number> = {}) => tr(`demo.home.${key}`, values, "demo");
const common = (key: string, values: Record<string, string | number> = {}) => tr(key, values, "common");
const papers = (value: number) => demo("papers", { count: count(value) });
const starName = (row: number) => demo("star", { journal: HOME.journals[GALAXY.journal[row]!]!.short_name, year: GALAXY.year[row]! });
const ALT = demo("galaxyAlt", {
  journals: HOME.journals.length,
  papers: count(SUMMARY.paper_count),
  withAbstract: count(SUMMARY.with_abstract_count),
  date: DATE,
});

const file = (name: string) => `${DEMO.baseURL}/preview/${name === "manifest.json" ? name : `${EXPORT}/${name}`}`;
const missing = (route: Route) => route.fulfill({ status: 404, contentType: "application/json", body: "{}" });

/** 換掉一個資料檔的內容。 */
async function serve(page: Page, name: string, body: unknown): Promise<void> {
  await page.route(file(name), (route) => route.fulfill({ json: body }));
}

/** 先扣住一個資料檔；呼叫回傳的函式才放行。 */
async function hold(page: Page, name: string): Promise<() => void> {
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(file(name), async (route) => {
    await held;
    await route.fallback();
  });
  return () => release();
}

/** 這台機器的主要輸入是不是滑鼠：沒有接滑鼠的測試機器也要一樣，所以由測試決定，不看機器。 */
async function primaryInput(page: Page, input: "mouse" | "touch"): Promise<void> {
  await page.addInitScript((hover) => {
    const original = window.matchMedia.bind(window);
    window.matchMedia = (query) => (query === "(hover: hover) and (pointer: fine)" ? original(hover ? "all" : "not all") : original(query));
  }, input === "mouse");
}

/** 瀏覽器不支援畫布。 */
async function withoutCanvas(page: Page): Promise<void> {
  await page.addInitScript(() => {
    HTMLCanvasElement.prototype.getContext = () => null;
  });
}

/**
 * 一開始問得到畫布，之後有一張拿不到（畫布的記憶體用完時會這樣）：`side` 是準備星系用的那張小畫布的邊長，
 * 沒給就是頁面上那一張。頁面有 CSP（不准 eval），所以條件寫成參數，不組字串。
 */
async function losesCanvas(page: Page, side: number | null): Promise<void> {
  await page.addInitScript((lost) => {
    const original = HTMLCanvasElement.prototype.getContext as (this: HTMLCanvasElement, kind: string, options?: unknown) => RenderingContext | null;
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, kind: string, options?: unknown) {
      return (lost === null ? this.isConnected : this.width === lost) ? null : original.call(this, kind, options);
    } as typeof HTMLCanvasElement.prototype.getContext;
  }, side);
}

/** 數頁面上那一張畫布被畫了幾筆（準備用的小畫布不在頁面上，不算）；回傳「到現在幾筆」。 */
async function countDrawing(page: Page): Promise<() => Promise<number>> {
  await page.addInitScript(() => {
    const counter = window as unknown as { __drawn: number };
    counter.__drawn = 0;
    const context = CanvasRenderingContext2D.prototype;
    for (const name of ["fill", "stroke", "fillRect", "clearRect", "drawImage", "putImageData"] as const) {
      const original = context[name] as (...args: unknown[]) => void;
      context[name] = function (this: CanvasRenderingContext2D, ...args: unknown[]) {
        if (this.canvas.isConnected) counter.__drawn += 1;
        original.apply(this, args);
      } as never;
    }
  });
  return () => page.evaluate(() => (window as unknown as { __drawn: number }).__drawn);
}

const home = (page: Page) => page.locator("[data-demo-home]");
const marker = (page: Page) => page.locator("[data-star-marker]");
const info = (page: Page) => page.locator("[data-star-info]");
const title = (page: Page) => info(page).locator("[data-paper-text='title']");
const readout = (page: Page, id: "total" | "abstracts" | "new") => page.locator(`[data-readout='${id}']`);

async function open(page: Page, viewport: { width: number; height: number }, sky: "ready" | "failed" | "image" | "loading" = "ready"): Promise<void> {
  await page.setViewportSize(viewport);
  await page.goto(URL_);
  await expect(home(page)).toHaveAttribute("data-sky", sky);
  // 資料到了不代表畫好了：頁面大小要等瀏覽器回報（晚一個畫格），量到了才有底色的光暈、時間軸與星星。資料走快取時會比它早到。
  await expect(home(page)).toHaveAttribute("style", /radial-gradient/);
}

/** 每一篇論文的星星在頁面上的位置（照現在的頁面大小算）；換過星系檔的測試給它自己的那一份。 */
async function starPositions(page: Page, galaxy: Galaxy = GALAXY): Promise<{ row: number; x: number; y: number }[]> {
  const size = await page.evaluate(() => {
    const box = document.querySelector("[data-demo-home]")!.getBoundingClientRect();
    const slot = document.querySelector("[data-galaxy-slot]")!.getBoundingClientRect();
    return { width: box.width, height: box.height, slotCenter: slot.top - box.top + slot.height / 2 };
  });
  const tier: Tier = size.width >= 1200 ? "desktop" : size.width >= 900 ? "tablet" : size.width >= 768 ? "stacked" : "phone";
  const stars = buildGalaxy(
    { year: galaxy.year, hasAbstract: galaxy.has_abstract, citedByCount: galaxy.cited_by_count, journal: galaxy.journal },
    HOME.journals.length,
    { first: SUMMARY.first_year, last: SUMMARY.last_year },
    Number(DATE.slice(0, 4)),
  );
  const { x, y } = projectStars(stars, galaxyFrame(tier, size), DIM);
  return stars.map(({ row }, at) => ({ row, x: x[at]!, y: y[at]! }));
}

/** 挑幾顆可以指的星：在視窗裡、上面沒有連結或文字區、旁邊 6px 內沒有別的星。 */
async function pickStars(page: Page, wanted: (row: number) => boolean = () => true, galaxy?: Galaxy): Promise<{ row: number; x: number; y: number }[]> {
  const all = await starPositions(page, galaxy);
  const free = await page.evaluate(
    (points) =>
      points.map(({ x, y }) => {
        const under = document.elementFromPoint(x, y);
        return under !== null && under.closest("a, button, header, [data-readouts]") === null;
      }),
    all,
  );
  const picked = all.filter(
    (star, at) => free[at]! && wanted(star.row) && all.every((other) => other === star || Math.hypot(other.x - star.x, other.y - star.y) > 6),
  );
  expect(picked.length).toBeGreaterThan(0);
  return picked;
}

/** 指到一顆星並等標記出來；回傳它在資料裡是第幾列。 */
async function pointAtStar(page: Page, wanted?: (row: number) => boolean): Promise<{ row: number; x: number; y: number }> {
  const star = (await pickStars(page, wanted))[0]!;
  await page.mouse.move(star.x, star.y);
  await expect(marker(page)).toHaveText(starName(star.row));
  return star;
}

/** 沒有橫向捲軸，而且字都在視窗裡（頁面外框會裁掉超出去的東西，只看捲軸看不出字被切掉）。 */
async function expectNoSidewaysScroll(page: Page): Promise<void> {
  const { widths, cut } = await page.evaluate(() => {
    const width = document.documentElement.clientWidth;
    const texts = [...document.querySelectorAll<HTMLElement>("[data-home-frame] *")].filter((element) => {
      const own = [...element.childNodes].some((node) => node.nodeType === Node.TEXT_NODE && (node.textContent ?? "").trim() !== "");
      const { clipPath, visibility } = getComputedStyle(element);
      return own && visibility !== "hidden" && clipPath === "none" && element.getClientRects().length > 0;
    });
    const outside = texts.filter((element) => {
      const { left, right } = element.getBoundingClientRect();
      return left < 0 || right > width;
    });
    return { widths: [document.documentElement.scrollWidth, width], cut: outside.map((element) => element.textContent) };
  });
  expect(widths[0]).toBeLessThanOrEqual(widths[1]!);
  expect(cut).toEqual([]);
}

/** 不管資料有沒有來都在的東西：標題、金色那一行、英文、故事、兩個連結。 */
async function expectHero(page: Page): Promise<void> {
  await expect(page.locator("main h1")).toHaveText(demo("title"));
  const hero = page.locator("[data-hero]");
  for (const key of ["promiseLead", "promiseRest", "english", "storyLead", "storyRest"]) {
    await expect(hero.getByText(demo(key), { exact: true })).toBeVisible();
  }
  await expect(page.locator("[data-explore]")).toHaveText(demo("explore"));
  await expect(page.locator("[data-explore]")).toHaveAttribute("href", "/trend");
  await expect(page.locator("[data-list-link]")).toHaveAttribute("href", "/papers");
}

async function expectReadouts(page: Page): Promise<void> {
  await expect(readout(page, "total")).toHaveText(
    demo("total") + papers(SUMMARY.paper_count).replace(" ", "") + demo("journalsSince", { journals: HOME.journals.length, year: SUMMARY.first_year }),
  );
  await expect(readout(page, "abstracts")).toHaveText(
    demo("abstracts") +
      papers(SUMMARY.with_abstract_count).replace(" ", "") +
      demo("share", { percent: `${Math.round((SUMMARY.with_abstract_count / SUMMARY.paper_count) * 100)}%` }),
  );
  await expect(readout(page, "new")).toHaveText(demo("newThisWeek") + papers(SUMMARY.new_this_week_count).replace(" ", "") + common("footer.update.frequency"));
}

test.beforeEach(async ({ page }) => {
  await primaryInput(page, "mouse");
});

// ── 五種狀態 × 三種寬度 ─────────────────────────────────────────────────────────

const STATES = ["normal", "titles loading", "titles failed", "galaxy failed", "no canvas"] as const;

for (const viewport of [DESKTOP, TABLET, PHONE]) {
  for (const state of STATES) {
    test(`${state} at ${viewport.width}px: the text, the numbers and the sky are what that state shows`, async ({ page }) => {
      if (state === "titles loading") await hold(page, "titles.json");
      if (state === "titles failed") await page.route(file("titles.json"), missing);
      if (state === "galaxy failed") await page.route(file("galaxy.json"), missing);
      if (state === "no canvas") await withoutCanvas(page);
      await open(page, viewport, state === "galaxy failed" ? "failed" : state === "no canvas" ? "image" : "ready");

      await expectHero(page);
      await expectReadouts(page);
      await expect(page.locator("[data-data-date]")).toHaveText(common("dataDate.bar.asOf", { date: DATE }));
      await expect(page.locator("[data-home-footer]")).toHaveText(common("footer.source.text") + demo("footer"));

      // 圖例的位置：正常時是圖例，星系沒有載入時換成那一句。
      const legend = page.locator("[data-legend]");
      if (state === "galaxy failed") {
        await expect(legend).toHaveText(demo("galaxyFailed"));
      } else {
        await expect(legend).toHaveText(demo("legend") + demo("withAbstract") + demo("withoutAbstract") + demo("size"));
      }
      // 掃描線與時間軸：確定星系沒有載入時也照樣在。
      await expect(page.locator("[data-galaxy-scan]")).toHaveCount(1);
      await expect(page.locator("[data-galaxy-axis]")).toHaveCount(1);

      // 星系的文字說明：畫布的在畫面外、靜態圖的是 alt，剛好一份；沒有載入時沒有。
      const image = page.getByRole("img", { name: ALT, exact: true });
      const hidden = page.locator("main p.sr-only");
      if (state === "no canvas") {
        await expect(page.locator("[data-galaxy-canvas]")).toHaveCount(0);
        await expect(image).toHaveCount(1);
        await expect.poll(() => image.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBeGreaterThan(1000);
        await expect(hidden).toHaveCount(0);
      } else {
        await expect(image).toHaveCount(0);
        await expect(hidden).toHaveText(state === "galaxy failed" ? [] : [ALT]);
      }

      // 星星的資訊區：900 以上、而且有星星可以指的時候才有。
      const canPoint = viewport.width >= 900 && state !== "galaxy failed" && state !== "no canvas";
      await expect(info(page)).toBeVisible({ visible: canPoint });
      if (canPoint) await expect(info(page)).toHaveText(demo(state === "titles failed" ? "titlesFailed" : "hint"));
      await expectNoSidewaysScroll(page);
    });
  }
}

test("the stars are drawn on the canvas once the data is there", async ({ page }) => {
  const release = await hold(page, "galaxy.json");
  await open(page, DESKTOP, "loading");
  // 每一篇論文的星星那一點（3×3 個畫布像素）畫得多不透明，取最淡的那一篇。
  // 資料到之前只有顆粒（最多 14）與零星的背景小星；沒有摘要的暗點畫出來大約 50。
  // 星系的右緣超出頁面，照設計稿裁掉；只看頁面裡的。
  const stars = (await starPositions(page)).filter(({ x }) => x < DESKTOP.width - 2);
  expect(stars.length).toBeGreaterThan(SUMMARY.paper_count / 2);
  const faintest = () =>
    page.locator("[data-galaxy-canvas]").evaluate((canvas: HTMLCanvasElement, points) => {
      const scale = canvas.width / canvas.clientWidth;
      const context = canvas.getContext("2d")!;
      return Math.min(...points.map(({ x, y }) => {
        const { data } = context.getImageData(Math.round(x * scale) - 1, Math.round(y * scale) - 1, 3, 3);
        return Math.max(...data.filter((_, at) => at % 4 === 3));
      }));
    }, stars);
  await expect.poll(faintest).toBeGreaterThan(0);
  expect(await faintest()).toBeLessThanOrEqual(14);
  await expect(page.locator("[data-galaxy-scan]")).toHaveCount(0);
  await expect(page.locator("[data-galaxy-axis]")).toHaveCount(0);

  release();
  await expect(home(page)).toHaveAttribute("data-sky", "ready");
  await expect.poll(faintest).toBeGreaterThan(30);
});

for (const { what, side } of [
  { what: "the one on the page", side: null },
  { what: "the one for the grain, before any data", side: 128 },
  { what: "the one for the haze, once the stars are there", side: 420 },
]) {
  test(`a canvas that cannot be had later (${what}): the static image, and the rest of the page as usual`, async ({ page }) => {
    await losesCanvas(page, side);
    await open(page, DESKTOP, "image");
    await expectHero(page);
    await expectReadouts(page);
    const image = page.getByRole("img", { name: ALT, exact: true });
    await expect.poll(() => image.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBeGreaterThan(1000);
    await expect(page.locator("[data-galaxy-canvas]")).toHaveCount(0);
    await expect(info(page)).toBeHidden();
  });
}

for (const viewport of [DESKTOP, { width: 1920, height: 1000 }, PHONE]) {
  test(`without a canvas at ${viewport.width}px the image is read after the title, sits where the galaxy would be, and stays behind the text`, async ({ page }) => {
    await withoutCanvas(page);
    await open(page, viewport, "image");
    await page.evaluate(() => document.fonts.ready);
    const image = page.locator("main").getByRole("img", { name: ALT, exact: true });
    await expect(image).toHaveCount(1);
    expect(await image.evaluate((element) => document.querySelector("main h1")!.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING)).not.toBe(0);

    const measured = await image.evaluate((element) => {
      const center = (box: DOMRect) => ({ x: box.left + box.width / 2, y: box.top + box.height / 2 });
      const page = document.querySelector("[data-demo-home]")!.getBoundingClientRect();
      const slot = document.querySelector("[data-galaxy-slot]")!.getBoundingClientRect();
      return {
        image: { ...center(element.getBoundingClientRect()), width: element.getBoundingClientRect().width },
        axis: center(document.querySelector("[data-galaxy-axis]")!.getBoundingClientRect()),
        page: { width: page.width, height: page.height, slotCenter: slot.top - page.top + slot.height / 2 },
      };
    });
    const { cx, cy, radius } = galaxyFrame(viewport.width >= 1200 ? "desktop" : "phone", measured.page);
    // 差不到半個像素：WebKit 算出來的位置會多 0.1 左右的零頭。
    expect(measured.image.x).toBeCloseTo(cx, 0);
    expect(measured.image.y).toBeCloseTo(cy, 0);
    expect(measured.image.width).toBeCloseTo(radius * 2.7, 0);
    expect(measured.axis.x).toBeCloseTo(cx, 0);
    expect(measured.axis.y).toBeCloseTo(cy, 0);
    // 圖墊在最下面：時間軸與文字都疊在它上面。elementsFromPoint 只看得到收得到滑鼠的東西，先讓它們都收得到。
    const above = await image.evaluate((element: HTMLElement, { x, y }) => {
      const axis = document.querySelector<HTMLElement>("[data-galaxy-axis]")!;
      const layers = [element, axis];
      for (const layer of layers) layer.style.pointerEvents = "auto";
      const stack = document.elementsFromPoint(x, y);
      for (const layer of layers) layer.style.pointerEvents = "";
      return { axis: stack.indexOf(axis) < stack.indexOf(element), last: stack[stack.indexOf(element) + 1]?.hasAttribute("data-demo-home") };
    }, measured.axis);
    expect(above).toEqual({ axis: true, last: true });
  });
}

// ── 資料還沒來、讀不到 ──────────────────────────────────────────────────────────

test("the title and the links are there before any data, and do not move when it arrives", async ({ page }) => {
  const release = await hold(page, "manifest.json");
  await open(page, DESKTOP, "loading");
  await expectHero(page);
  await expect(page.locator("[data-data-date]")).toBeHidden();
  await expect(page.locator("[data-readouts]")).toHaveAttribute("data-state", "loading");
  for (const id of ["total", "abstracts", "new"] as const) await expect(readout(page, id).locator("[data-count]")).toHaveText("0");
  await expect(readout(page, "new").getByRole("link")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  const places = () =>
    page.locator("main h1, [data-explore], [data-readouts], [data-count], [data-home-footer]").evaluateAll((elements) =>
      elements.map((element) => {
        const { left, top } = element.getBoundingClientRect();
        return [Math.round(left), Math.round(top)];
      }),
    );
  const before = await places();

  release();
  await expect(home(page)).toHaveAttribute("data-sky", "ready");
  await expectReadouts(page);
  expect(await places()).toEqual(before);
});

test("without the manifest the page keeps its title and links, says so, and reload brings the rest", async ({ page }) => {
  await page.route(file("manifest.json"), missing);
  await page.setViewportSize(DESKTOP);
  await page.goto(URL_);
  const failed = page.getByText(common("states.loadFailed.message"), { exact: true });
  await expect(failed).toBeVisible();
  await expectHero(page);
  await expect(page.locator("[data-readouts]")).toHaveCount(0);
  await expect(page.locator("[data-legend]")).toHaveCount(0);
  await expect(page.locator("[data-galaxy-scan]")).toHaveCount(0);
  await expect(page.locator("[data-data-date]")).toBeHidden();

  await page.unroute(file("manifest.json"));
  await page.getByRole("button", { name: common("states.loadFailed.action"), exact: true }).click();
  await expect(home(page)).toHaveAttribute("data-sky", "ready");
  await expect(failed).toHaveCount(0);
  await expectReadouts(page);
});

for (const years of [{ first_year: 1 }, { last_year: 99999 }]) {
  test(`a manifest with ${JSON.stringify(years)}: no galaxy instead of thousands of rings, and the numbers and other pages stay`, async ({ page }) => {
    await serve(page, "manifest.json", { ...MANIFEST, summary: { ...SUMMARY, ...years } });
    await open(page, DESKTOP, "failed");
    await expect(page.locator("[data-legend]")).toHaveText(demo("galaxyFailed"));
    await expect(page.locator("[data-galaxy-axis]")).toHaveCount(0);
    await expectHero(page);
    await expect(readout(page, "total")).toContainText(count(SUMMARY.paper_count));
    // 別頁也讀同一份 manifest：從讀數點進論文清單，照樣讀得到。
    await readout(page, "total").getByRole("link").click();
    await expect(page).toHaveURL(`${DEMO.baseURL}/papers`);
    await expect(page.getByText(common("states.loadFailed.message"), { exact: true })).toHaveCount(0);
    await expect(page.locator("main h1")).toBeVisible();
    await expect(page.locator(`main a[href^="/papers/"]`).first()).toBeVisible();
  });
}

test("without the journals the sky is the failed one and the numbers stay", async ({ page }) => {
  await page.route(file("home.json"), missing);
  await open(page, DESKTOP, "failed");
  await expect(page.locator("[data-legend]")).toHaveText(demo("galaxyFailed"));
  await expect(readout(page, "total")).toContainText(count(SUMMARY.paper_count));
  await expect(readout(page, "total")).toContainText(demo("since", { year: SUMMARY.first_year }));
});

// ── 讀數 ────────────────────────────────────────────────────────────────────────

for (const { id, search, total } of [
  { id: "total", search: "", total: SUMMARY.paper_count },
  { id: "abstracts", search: "?abstract=true", total: SUMMARY.with_abstract_count },
  { id: "new", search: "?this_week=true", total: SUMMARY.new_this_week_count },
] as const) {
  test(`the ${id} number opens the paper list with exactly that many papers`, async ({ page }) => {
    await open(page, DESKTOP);
    const link = readout(page, id).getByRole("link");
    // 連結的名稱連小標一起唸：報讀器列出連結時才分得出三個數字。
    await expect(link).toHaveAccessibleName(`${demo(id === "new" ? "newThisWeek" : id)} ${papers(total)}`);
    await link.click();
    await expect(page).toHaveURL(`${DEMO.baseURL}/papers${search}`);
    await expect(page.getByText(tr("demo.papers.count", { count: total }, "demo"), { exact: true }).first()).toBeVisible();
  });
}

test("no new papers this week: the number is 0 and not a link", async ({ page }) => {
  await serve(page, "manifest.json", { ...MANIFEST, summary: { ...SUMMARY, new_this_week_count: 0 } });
  await open(page, DESKTOP);
  await expect(readout(page, "new").locator("[data-count]")).toHaveText("0");
  await expect(readout(page, "new").getByRole("link")).toHaveCount(0);
  await expect(readout(page, "total").getByRole("link")).toHaveCount(1);
  await expect(readout(page, "abstracts").getByRole("link")).toHaveCount(1);
});

test("the years on the axis and in the numbers follow the data", async ({ page }) => {
  const years = page.locator("[data-galaxy-axis] span");
  await open(page, DESKTOP);
  await expect(years).toHaveText(["2022", "2023", "2025"]);

  await serve(page, "manifest.json", { ...MANIFEST, summary: { ...SUMMARY, first_year: 2016, last_year: 2026 } });
  await open(page, DESKTOP);
  await expect(years).toHaveText(["2016", "2021", "2026"]);
  await expect(readout(page, "total")).toContainText(demo("journalsSince", { journals: HOME.journals.length, year: 2016 }));
});

// ── 指星星 ──────────────────────────────────────────────────────────────────────

for (const viewport of [DESKTOP, TABLET]) {
  test(`pointing at a star at ${viewport.width}px names its paper, and clicking opens that same paper`, async ({ page }) => {
    await open(page, viewport);
    const { row } = await pointAtStar(page, (at) => GALAXY.has_abstract[at]!);
    const journal = HOME.journals[GALAXY.journal[row]!]!.name;
    await expect(title(page)).toHaveText(TITLES.titles[row]!);
    await expect(title(page)).toHaveAttribute("lang", "en");
    await expect(info(page)).toContainText(demo("pointed"));
    await expect(info(page)).toContainText(`${journal}${GALAXY.year[row]}${demo("withAbstract")}`);
    await expect(home(page)).toHaveCSS("cursor", "pointer");

    await page.mouse.down();
    await page.mouse.up();
    await expect(page).toHaveURL(`${DEMO.baseURL}/papers/${TITLES.id[row]}`);
    await expect(page.locator("main h1")).toHaveText(TITLES.titles[row]!);
    await expect(page.locator("main")).toContainText(journal);
  });
}

test("every star that can be pointed at shows the title of its own row", async ({ page }) => {
  await open(page, DESKTOP);
  const stars = await pickStars(page);
  expect(stars.length).toBeGreaterThan(10);
  for (const { row, x, y } of stars) {
    await page.mouse.move(x, y);
    await expect(title(page)).toHaveText(TITLES.titles[row]!);
    await expect(marker(page)).toHaveText(starName(row));
  }
});

test("papers without a year or a journal have no star, and the other stars keep their own titles", async ({ page }) => {
  const galaxy: Galaxy = {
    ...GALAXY,
    year: GALAXY.year.map((year, row) => (row % 5 === 0 ? null : year)),
    journal: GALAXY.journal.map((journal, row) => (row % 7 === 1 ? null : journal)),
  };
  await serve(page, "galaxy.json", galaxy);
  await open(page, DESKTOP);
  const stars = await pickStars(page, undefined, galaxy);
  expect(stars.length).toBeGreaterThan(10);
  for (const { row, x, y } of stars) {
    expect(row % 5 === 0 || row % 7 === 1).toBe(false);
    await page.mouse.move(x, y);
    await expect(title(page)).toHaveText(TITLES.titles[row]!);
    await expect(marker(page)).toHaveText(starName(row));
  }
  const last = stars.at(-1)!;
  await page.mouse.down();
  await page.mouse.up();
  await expect(page).toHaveURL(`${DEMO.baseURL}/papers/${TITLES.id[last.row]}`);
  await expect(page.locator("main h1")).toHaveText(TITLES.titles[last.row]!);
});

test("no star at all: nothing asks to point at one, and the numbers stay", async ({ page }) => {
  await serve(page, "galaxy.json", { ...GALAXY, year: GALAXY.year.map(() => null) });
  await open(page, DESKTOP);
  await expectReadouts(page);
  await expect(page.locator("[data-galaxy-axis]")).toHaveCount(1);
  await expect(info(page)).toBeHidden();
});

test("a paper without an abstract says so, and citations are shown only when they are known", async ({ page }) => {
  const cited = GALAXY.year.map((_, row) => (row % 2 === 0 ? 1234 : null));
  await serve(page, "galaxy.json", { ...GALAXY, cited_by_count: cited });
  await open(page, DESKTOP);
  // 被引用次數換了，星星的位置不變（位置只看年份、期刊與第幾列）。
  const known = await pointAtStar(page, (at) => at % 2 === 0);
  const perYear = 1234 / Math.max(1, Number(DATE.slice(0, 4)) - GALAXY.year[known.row]!);
  await expect(info(page)).toContainText(demo("cited", { citations: "1,234", perYear: count(Math.round(perYear)) }));

  // 不知道被引用幾次時整段不放，不是寫 0 次：「你指到的這一篇」後面直接是標題。
  const unknown = await pointAtStar(page, (at) => at % 2 === 1 && GALAXY.has_abstract[at]!);
  await expect(info(page)).toHaveText(
    demo("pointed") + TITLES.titles[unknown.row] + HOME.journals[GALAXY.journal[unknown.row]!]!.name + GALAXY.year[unknown.row] + demo("withAbstract"),
  );

  const without = await pointAtStar(page, (at) => !GALAXY.has_abstract[at]!);
  await expect(info(page)).toContainText(`${GALAXY.year[without.row]}${demo("withoutAbstract")}`);
});

test("the star is let go when the mouse leaves it, reaches a link, or leaves the page", async ({ page }) => {
  await open(page, DESKTOP);
  const hint = info(page).getByText(demo("hint"), { exact: true });

  await pointAtStar(page);
  await page.locator("main h1").hover();
  await expect(marker(page)).toHaveCount(0);
  await expect(hint).toBeVisible();
  await expect(home(page)).not.toHaveCSS("cursor", "pointer");

  await pointAtStar(page);
  await page.locator("[data-explore]").hover();
  await expect(marker(page)).toHaveCount(0);

  await pointAtStar(page);
  await home(page).dispatchEvent("pointerout", { pointerType: "mouse", relatedTarget: null });
  await expect(marker(page)).toHaveCount(0);
});

test("selecting text and letting go next to a star stays on the page; a plain click there still opens the paper", async ({ page }) => {
  await open(page, DESKTOP);
  await page.evaluate(() => document.fonts.ready);
  const star = await pointAtStar(page);
  await expect(title(page)).toBeVisible();
  const heading = (await page.locator("main h1").boundingBox())!;
  await page.mouse.move(heading.x + 4, heading.y + heading.height / 2);
  await page.mouse.down();
  await page.mouse.move(star.x, star.y, { steps: 5 });
  await expect(marker(page)).toHaveText(starName(star.row));
  expect(await page.evaluate(() => window.getSelection()!.toString())).toContain(demo("title"));
  await page.mouse.up();
  // 還在首頁：移開再回來，同一顆照樣指得到（換了頁就沒有星星了）。
  await page.mouse.move(heading.x, heading.y);
  await expect(marker(page)).toHaveCount(0);
  await expect(page).toHaveURL(URL_);

  // 剛才選的字還選著；在星星上點一下就開，不用點兩次（Safari 在點擊之後才清掉之前選的）。
  await page.mouse.move(star.x, star.y);
  await expect(marker(page)).toHaveText(starName(star.row));
  await page.mouse.down();
  await page.mouse.up();
  await expect(page).toHaveURL(`${DEMO.baseURL}/papers/${TITLES.id[star.row]}`);
});

test("pointing at stars does not draw the big canvas again; changing the window size does", async ({ page }) => {
  const drawn = await countDrawing(page);
  await open(page, DESKTOP);
  // 字型載入後頁面大小可能會變一次，先等它。
  await page.evaluate(() => document.fonts.ready);
  const stars = (await pickStars(page)).slice(0, 8);
  expect(stars.length).toBeGreaterThan(5);
  const pointAtAll = async () => {
    for (const { row, x, y } of stars) {
      await page.mouse.move(x, y);
      await expect(marker(page)).toHaveText(starName(row));
      await expect(title(page)).toHaveText(TITLES.titles[row]!);
    }
  };
  // 第一輪之後星星與標題都到了、該畫的都畫了；再指一輪，一筆都不能多。
  await pointAtAll();
  const before = await drawn();
  expect(before).toBeGreaterThan(300);
  await pointAtAll();
  expect(await drawn()).toBe(before);

  await page.setViewportSize(TABLET);
  await expect.poll(drawn).toBeGreaterThan(before);
});

test("stars can still be pointed at after the window changes size", async ({ page }) => {
  await open(page, DESKTOP);
  await pointAtStar(page);
  await page.setViewportSize(TABLET);
  await expect(home(page)).toHaveJSProperty("clientWidth", TABLET.width);
  // 畫布跟著新的大小重畫（一個 CSS 像素對一或兩個畫布像素）。
  await expect
    .poll(() => page.locator("[data-galaxy-canvas]").evaluate((canvas: HTMLCanvasElement) => canvas.width / Math.min(2, window.devicePixelRatio)))
    .toBe(TABLET.width);
  const { row } = await pointAtStar(page);
  await expect(title(page)).toHaveText(TITLES.titles[row]!);
});

test("in a window taller than the page the galaxy follows its own block when something above it grows", async ({ page, context }) => {
  // 上下排、視窗比內容高：上面多一條離線提示時頁面高度不變，只有星系那一塊往下移。
  await open(page, { width: 800, height: 1400 });
  await page.evaluate(() => document.fonts.ready);
  const measure = () =>
    page.evaluate(() => {
      const middle = (selector: string) => {
        const { top, height } = document.querySelector(selector)!.getBoundingClientRect();
        return top + height / 2;
      };
      return { slot: middle("[data-galaxy-slot]"), axis: middle("[data-galaxy-axis]"), page: document.querySelector("[data-demo-home]")!.clientHeight };
    });
  const apart = async () => {
    const { slot, axis } = await measure();
    return Math.abs(slot - axis);
  };
  await expect.poll(apart).toBeLessThan(0.5);
  const before = await measure();

  await context.setOffline(true);
  await expect(page.getByText(common("states.offline.message"), { exact: true })).toBeVisible();
  const after = await measure();
  expect(after.page).toBe(before.page);
  expect(after.slot).toBeGreaterThan(before.slot + 20);
  await expect.poll(apart).toBeLessThan(0.5);
});

for (const width of [899, 500]) {
  test(`at ${width}px stars cannot be pointed at and the titles are not even read`, async ({ page }) => {
    const read: string[] = [];
    page.on("request", (request) => read.push(request.url()));
    // 視窗高一點，星系整塊都在畫面裡。
    await open(page, { width, height: 1400 });
    for (const { x, y } of (await pickStars(page)).slice(0, 3)) {
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.up();
      await expect(marker(page)).toHaveCount(0);
    }
    await expect(info(page)).toBeHidden();
    await expect(page).toHaveURL(URL_);
    expect(read).toContain(file("galaxy.json"));
    expect(read).not.toContain(file("titles.json"));
  });
}

test("a wide touch screen cannot point at stars either", async ({ page }) => {
  await primaryInput(page, "touch");
  await open(page, DESKTOP);
  for (const { x, y } of (await pickStars(page)).slice(0, 3)) {
    await page.mouse.move(x, y);
    await expect(marker(page)).toHaveCount(0);
  }
  await expect(info(page)).toBeHidden();
});

test.describe("a screen with both a mouse and touch", () => {
  test.use({ hasTouch: true });

  test("a tap never opens a paper, also not the one the mouse was on", async ({ page }) => {
    await open(page, DESKTOP);
    const star = await pointAtStar(page);
    await expect(title(page)).toBeVisible();
    await page.touchscreen.tap(star.x, star.y);
    await expect(marker(page)).toHaveCount(0);
    // 同一顆用滑鼠還是點得開：剛才沒有開不是因為點不到。
    await expect(page).toHaveURL(URL_);
    await page.mouse.move(star.x + 40, star.y);
    await page.mouse.move(star.x, star.y);
    await expect(title(page)).toBeVisible();
    await page.mouse.down();
    await page.mouse.up();
    await expect(page).toHaveURL(`${DEMO.baseURL}/papers/${TITLES.id[star.row]}`);
  });
});

// ── 標題和星系對不上 ────────────────────────────────────────────────────────────

test("titles still loading: the star shows its journal and year, then its title", async ({ page }) => {
  const release = await hold(page, "titles.json");
  await open(page, DESKTOP);
  const { row } = await pointAtStar(page);
  await expect(info(page).getByText(demo("titleLoading"), { exact: true })).toBeVisible();
  await expect(info(page)).toContainText(`${HOME.journals[GALAXY.journal[row]!]!.name}${GALAXY.year[row]}`);
  await expect(title(page)).toHaveCount(0);
  await expect(home(page)).not.toHaveCSS("cursor", "pointer");
  release();
  await expect(title(page)).toHaveText(TITLES.titles[row]!);
});

const dropLast = <T,>(values: T[]) => values.slice(0, -1);
for (const { why, body } of [
  { why: "they belong to another export", body: { ...TITLES, export_id: "1-1" } },
  { why: "one paper is missing", body: { ...TITLES, id: dropLast(TITLES.id), titles: dropLast(TITLES.titles) } },
  { why: "there is one title too few for the papers", body: { ...TITLES, titles: dropLast(TITLES.titles) } },
  { why: "one of the ids is not a paper id", body: { ...TITLES, id: TITLES.id.map((id, row) => (row === 7 ? "7" : id)) } },
  { why: "two papers have the same id", body: { ...TITLES, id: TITLES.id.map((id, row) => (row === 7 ? TITLES.id[8] : id)) } },
]) {
  test(`titles are not shown and stars do not open when ${why}`, async ({ page }) => {
    await serve(page, "titles.json", body);
    await open(page, DESKTOP);
    await expect(info(page)).toHaveText(demo("titlesFailed"));
    const [first, second] = await pickStars(page);
    await page.mouse.move(first!.x, first!.y);
    await expect(marker(page)).toHaveText(starName(first!.row));
    await expect(info(page)).toContainText(`${HOME.journals[GALAXY.journal[first!.row]!]!.name}${GALAXY.year[first!.row]}`);
    await expect(title(page)).toHaveCount(0);
    await expect(home(page)).not.toHaveCSS("cursor", "pointer");
    await page.mouse.down();
    await page.mouse.up();
    // 點完還在首頁：下一顆照樣指得到。
    await page.mouse.move(second!.x, second!.y);
    await expect(marker(page)).toHaveText(starName(second!.row));
    await expect(page).toHaveURL(URL_);
  });
}

// 匯出時規定每個標題至少一個字，所以正式的資料不會有這種論文。這裡只看首頁：顯示那一句、連到那一篇的網址
// （點過去的論文頁讀的是有標題的範例檔，看不出沒有標題時的樣子）。
test("a paper without a title says so on the home page and leads to its own address", async ({ page }) => {
  await serve(page, "titles.json", { ...TITLES, titles: TITLES.titles.map(() => "") });
  await open(page, DESKTOP);
  const { row } = await pointAtStar(page);
  await expect(title(page)).toHaveText(demo("titleEmpty"));
  await expect(title(page)).toHaveAttribute("lang", /^zh/);
  await page.mouse.down();
  await page.mouse.up();
  await expect(page).toHaveURL(`${DEMO.baseURL}/papers/${TITLES.id[row]}`);
});

// ── 鍵盤、連結、版面 ────────────────────────────────────────────────────────────

test("the keyboard goes through the links in reading order", async ({ page, browserName }) => {
  await open(page, DESKTOP);
  // Safari 預設 Tab 不會走到連結，要用 Option+Tab。
  const key = browserName === "webkit" ? "Alt+Tab" : "Tab";
  const order = [
    page.locator("header a[href='/']"),
    page.getByRole("link", { name: demo("about"), exact: true }),
    page.locator("[data-explore]"),
    page.locator("[data-list-link]"),
    readout(page, "total").getByRole("link"),
    readout(page, "abstracts").getByRole("link"),
    readout(page, "new").getByRole("link"),
  ];
  for (const link of order) {
    await page.keyboard.press(key);
    await expect(link).toBeFocused();
  }
  await expect(page.locator("a[href], button")).toHaveCount(order.length);
});

for (const viewport of [DESKTOP, TABLET, PHONE, { width: 320, height: 800 }]) {
  test(`the list link at ${viewport.width}px appears next to the button only while it has the focus, and moves nothing`, async ({ page }) => {
    await open(page, viewport);
    await page.evaluate(() => document.fonts.ready);
    const link = page.locator("[data-list-link]");
    const places = () =>
      page.locator("main h1, [data-explore], [data-readouts], [data-home-footer]").evaluateAll((elements) =>
        elements.map((element) => {
          const { left, top, width, height } = element.getBoundingClientRect();
          return [left, top, width, height];
        }),
      );
    const before = await places();
    await expect(link).toHaveCSS("clip-path", "inset(50%)");

    await link.focus();
    await expect(link).toHaveCSS("clip-path", "none");
    await expect(link).toHaveText(demo("list"));
    const box = (await link.boundingBox())!;
    const button = (await page.locator("[data-explore]").boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(43.5);
    expect(box.x).toBeGreaterThan(button.x + button.width);
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
    expect(Math.abs(box.y + box.height / 2 - (button.y + button.height / 2))).toBeLessThanOrEqual(1);
    expect(await places()).toEqual(before);

    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(`${DEMO.baseURL}/papers`);
  });
}

test("the about link opens the README section in a new tab", async ({ page }) => {
  await open(page, DESKTOP);
  const about = page.getByRole("link", { name: demo("about"), exact: true });
  await expect(about).toHaveAttribute("href", DEMO_ABOUT_URL);
  await expect(about).toHaveAttribute("target", "_blank");
  await expect(about).toHaveAttribute("rel", "noopener noreferrer");
  await expect(about).toHaveAccessibleDescription(common("links.external.newTab"));
});

for (const width of [1728, 1920]) {
  test(`at ${width}px the 1440 composition sits in the middle and the sky fills the window`, async ({ page }) => {
    await open(page, { width, height: 1000 });
    const left = (width - 1440) / 2;
    const box = async (selector: string) => (await page.locator(selector).boundingBox())!;
    expect(await box("[data-home-frame]")).toMatchObject({ x: left, width: 1440 });
    expect((await box("main h1")).x).toBe(left + 96);
    expect(await box("[data-readouts]")).toMatchObject({ x: left + 96, width: 1248 });
    // 星系的中心在 1440 框裡的 79%，和 1440 寬時同一個位置；時間軸那個框以它為中心。
    const axis = await box("[data-galaxy-axis]");
    expect(axis.x + axis.width / 2).toBeCloseTo(left + 1440 * 0.79, 0);
    expect(axis.width).toBeCloseTo((1440 * 0.355 * 76.8) / 35.5, 0);
    expect(await box("[data-galaxy-canvas]")).toMatchObject({ x: 0, y: 0, width });
    await expectNoSidewaysScroll(page);
  });
}

for (const viewport of [{ width: 720, height: 450 }, { width: 320, height: 800 }]) {
  test(`nothing scrolls sideways at ${viewport.width}px, also while the list link has the focus`, async ({ page }) => {
    await open(page, viewport);
    await expectNoSidewaysScroll(page);
    await page.locator("[data-list-link]").focus();
    await expectNoSidewaysScroll(page);
  });
}

test("the home page reads only its own four files, never the member API", async ({ page }) => {
  const read: string[] = [];
  page.on("request", (request) => {
    if (["fetch", "xhr"].includes(request.resourceType()) || request.url().includes("/api/")) read.push(request.url());
  });
  await open(page, DESKTOP);
  await pointAtStar(page);
  await expect(title(page)).toBeVisible();
  expect(read.toSorted()).toEqual(["galaxy.json", "home.json", "manifest.json", "titles.json"].map(file).toSorted());
});

test("no axe violations with a star pointed at, with the list link focused, and when things failed", async ({ page }) => {
  const scan = async () => {
    const { violations } = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(AXE_TAGS).analyze();
    return violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.html).join(" | ")}`);
  };
  await open(page, DESKTOP);
  await pointAtStar(page);
  await expect(title(page)).toBeVisible();
  await page.locator("[data-list-link]").focus();
  expect(await scan()).toEqual([]);

  await page.route(file("galaxy.json"), missing);
  await open(page, DESKTOP, "failed");
  expect(await scan()).toEqual([]);

  await page.route(file("manifest.json"), missing);
  await page.goto(URL_);
  await expect(page.getByText(common("states.loadFailed.message"), { exact: true })).toBeVisible();
  expect(await scan()).toEqual([]);
});
