// 示範站的趨勢頁（Story 9.6 的示範站那一半；epic-9e PR 2 TASK「新增的測試」第 1、3～7、9 點；第 2 點在
// demo-trend-golden.spec.ts，第 8 點在 build-output.spec.ts）。
// - 兩站數字相同：同一份計數方塊（示範站讀範例匯出的 cube.json；成員版用 apiMock.cubeBody 餵同一份的列與 params，
//   顯示名稱也換成 taxonomy.json 的），兩個分頁的總覽表、放大後的表格、展開各期刊、主題交集的表格與清單、每一年的讀數，
//   逐格文字相同（整頁內文的字也相同）。
// - 篇數連結落在示範站論文清單、網址帶對的條件、清單總篇數等於點的數字；返回與重新整理；導覽列與手機選單；
//   載入中與沒有載入成功；各寬度沒有橫向捲軸與截圖；axe。
// - 示範站的每一條都記下整段操作有沒有發出 /api/ 請求：一個都不能有。
// ESLint 不准 e2e 字串裡有中文，所以測試標題寫英文。WebKit 預設 Tab 不走連結，用 Alt+Tab（tabKey）。
import { fileURLToPath } from "node:url";

import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page, Route } from "@playwright/test";

import type { CubeResponse, CubeRow, DisplayNames } from "../src/generated/model";
import { gate, TREND_CUBE_FIXTURE } from "./api-mock.ts";
import { axeSourceFor } from "./axe-source.ts";
import {
  DEMO_BODY,
  DEMO_CUBE,
  DEMO_EXPORT,
  DEMO_JOURNALS,
  DEMO_MANIFEST,
  DEMO_NAMES,
  DEMO_TAXONOMY,
  DEMO_TREND_URL,
  countRequests,
  demoTopicName,
  openDemoTrend,
  pairReady,
  recordApiRequests,
  serveDemoCube,
} from "./demo-trend-helpers.ts";
import { expect, test } from "./fixtures.ts";
import { demoPaperId } from "./pages.ts";
import { AXE_TAGS, DEMO, DESKTOP, FOCUS, MEMBER, PHONE, expectedModel, readoutText, tableText, tabKey, tr, trendReady, type Expected } from "./trend-helpers.ts";
import trendCubeFile from "./fixtures/trend-cube.json" with { type: "json" };

const SCREENSHOT_DIR = fileURLToPath(new URL("./screenshots/", import.meta.url));

/** trend-cube.json（設計稿的數字）連同它的顯示名稱：兩站數字相同的第二份資料（主題交集有篇數）。 */
const TREND_NAMES = (trendCubeFile as unknown as { displayNames: DisplayNames }).displayNames;

// ── 讀畫面 ───────────────────────────────────────────────

interface Captured {
  /** 整頁內文（[data-page='trend']，不含頁首頁尾）的字。 */
  text: string;
  /** 每一個表格（role=table）每一列每一格的字。 */
  tables: string[][][];
  /** 總覽六張小圖每一張的字。 */
  cards: string[];
  /** 主題交集清單每一列的字。 */
  pairs: string[];
  /** 讀數走過每一年（從第一年開始）的字；沒有主圖時是空的。 */
  readouts: string[];
}

const readout = (page: Page) => page.locator("[data-trend-readout]");

/** 讀數走過每一年：主圖聚焦，左鍵走回第一年，再一年一年往右（每一步等讀數的年份換過去）。 */
async function readoutsByYear(page: Page, model: Expected): Promise<string[]> {
  const chart = page.locator("[data-trend-main-chart]");
  if ((await chart.count()) === 0 || (await readout(page).count()) === 0) return [];
  await chart.focus();
  for (let step = 0; step < model.lastFull; step += 1) await chart.press("ArrowLeft");
  const found: string[] = [];
  for (let index = 0; index < model.years.years.length; index += 1) {
    if (index > 0) await chart.press("ArrowRight");
    await expect(readout(page).locator("> div").first()).toContainText(String(model.years.years[index]));
    found.push(await readoutText(page));
  }
  return found;
}

async function capture(page: Page, model: Expected): Promise<Captured> {
  const root = page.locator("[data-page='trend']");
  const text = await root.innerText();
  const tables: string[][][] = [];
  for (const table of await root.locator("[role=table]").all()) tables.push(await tableText(table));
  const texts = (selector: string) => root.locator(selector).evaluateAll((items) => items.map((item) => (item.textContent ?? "").trim()));
  return { text, tables, cards: await texts("[data-trend-card]"), pairs: await texts("[data-trend-pair-rows] [data-pair]"), readouts: await readoutsByYear(page, model) };
}

async function ready(page: Page, query: string): Promise<void> {
  if (new URLSearchParams(query).get("tab") === "pair") await pairReady(page);
  else await trendReady(page);
}

// ── 兩站數字相同（第 1 點；Story 9.6 最重要的一條） ─────────────────

/** 這兩份資料各看一遍：範例匯出原本的（示範站不換檔）、trend-cube.json（示範站換檔；主題交集有篇數）。 */
const DATASETS = [
  { name: "the example export", body: DEMO_BODY, names: DEMO_NAMES, serve: false },
  { name: "trend-cube.json", body: TREND_CUBE_FIXTURE, names: TREND_NAMES, serve: true },
] as const;

/** 看的狀態：總覽（圖、表格、原始篇數、各期刊平均、選幾本期刊）、放大（圖與讀數、表格、長條、展開各期刊）、主題交集。 */
const STATE_GROUPS: Record<string, string[]> = {
  overview: ["", "view=table", "mode=count", "mode=count&view=table", "weight=equal", "weight=equal&view=table", "journal=misq,isr", "journal=misq,isr&view=table&mode=count"],
  // 放大：前三個主題各一條測試（一條跑 18 個狀態在 firefox 忙的時候會超過 30 秒；不調高逾時，拆開）。
  ...Object.fromEntries(
    FOCUS.slice(0, 3).map((topic) => [
      `zoom ${topic}`,
      [
        `topic=${topic}`,
        `topic=${topic}&topic_view=table`,
        `topic=${topic}&mode=count`,
        `topic=${topic}&mode=count&topic_view=table`,
        `topic=${topic}&by_journal=true`,
        `topic=${topic}&topic_view=table&by_journal=true&weight=equal`,
      ],
    ]),
  ),
  "zoom (the other three, journals picked)": FOCUS.slice(3).flatMap((topic) => [`topic=${topic}&journal=misq,isr,io`, `topic=${topic}&topic_view=table&mode=count`]),
  pair: [
    "tab=pair",
    "tab=pair&view=table",
    "tab=pair&mode=share",
    "tab=pair&mode=share&weight=equal",
    "tab=pair&by_journal=true",
    "tab=pair&view=table&by_journal=true&mode=share",
    "tab=pair&pair=erp,e_commerce",
    "tab=pair&pair=erp,e_commerce&view=table",
    "tab=pair&journal=misq,isr&pair=supply_chain,ai_data_analytics&view=table",
  ],
};

for (const dataset of DATASETS) {
  for (const [group, queries] of Object.entries(STATE_GROUPS)) {
    test(`same numbers on both sites (${dataset.name}, ${group}): every table cell, the pair list, the readout at every year and the whole page text match the member page fed the same cube`, async ({ page, apiMock }) => {
      // 成員版：同一份列、params 與快照（示範站用 manifest 的快照）；顯示名稱換成同一份。
      const snapshot = dataset.serve ? { number: DEMO_MANIFEST.snapshot.number, as_of: dataset.body.snapshot!.as_of } : DEMO_MANIFEST.snapshot;
      apiMock.cubeBody = { rows: dataset.body.rows, params: dataset.body.params, snapshot } as CubeResponse;
      await page.route("**/api/v1/display-names", (route: Route) => route.fulfill({ json: dataset.names }));
      const demo = await page.context().newPage();
      const api = recordApiRequests(demo);
      if (dataset.serve) await serveDemoCube(demo, { ...dataset.body, snapshot } as CubeResponse, dataset.names);
      const journalsOf = (query: string) => new URLSearchParams(query).get("journal")?.split(",") ?? dataset.names.journals.map((journal) => journal.key);
      let compared = 0;
      for (const query of queries) {
        const params = new URLSearchParams(query);
        const weight = params.get("weight") === "equal" ? "journal_equal" : "pooled";
        const model = expectedModel(apiMock.cubeBody, journalsOf(query), weight);
        for (const target of [page, demo]) {
          await target.setViewportSize(DESKTOP);
          await target.goto(`${target === page ? MEMBER.baseURL : DEMO.baseURL}/trend${query === "" ? "" : `?${query}`}`);
          await ready(target, query);
        }
        const [member, shown] = [await capture(page, model), await capture(demo, model)];
        expect(shown.tables, `${query}: tables`).toEqual(member.tables);
        expect(shown.cards, `${query}: cards`).toEqual(member.cards);
        expect(shown.pairs, `${query}: pair list`).toEqual(member.pairs);
        expect(shown.readouts, `${query}: readouts`).toEqual(member.readouts);
        expect(shown.text, `${query}: page text`).toBe(member.text);
        // 真的比到東西（不是兩邊都空的）：每個狀態至少有表格、小圖、清單或讀數其中一個。
        expect(member.tables.length + member.cards.length + member.pairs.length + member.readouts.length, `${query}: something to compare`).toBeGreaterThan(0);
        compared += 1;
      }
      expect(compared).toBe(queries.length);
      expect(api).toEqual([]);
      await demo.close();
    });
  }
}

// ── 點篇數（第 3 點） ──────────────────────────────────────────

/** 範例匯出原本的資料算出來的畫面（年份、最近一個完整年度）。 */
const DEMO_MODEL = expectedModel(DEMO_BODY, DEMO_JOURNALS);
const LAST_FULL = DEMO_MODEL.years.years[DEMO_MODEL.lastFull]!;

const listRows = (page: Page) => page.locator("[data-paper-row]");

/** 示範站論文清單讀好了（標題上有篇數，或篩到 0 篇的那一條）。 */
async function listReady(page: Page): Promise<void> {
  await expect(page.locator("[data-page='demo-papers']")).toBeVisible();
  await expect(page.locator("[data-result-count]")).toBeVisible();
}

/** 一個篇數連結的字（千分位拿掉）。字裡沒有數字（例如「–」或空的）時丟錯，不當成 0。 */
function linkNumber(text: string): number {
  // 小圖的連結是「4 篇」：只取數字。
  const found = /\d[\d,]*/.exec(text);
  if (found === null) throw new Error(`not a count: ${text}`);
  const value = Number(found[0].replace(/,/g, ""));
  if (!Number.isInteger(value)) throw new Error(`not a count: ${text}`);
  return value;
}

/** 示範站論文清單標題上的篇數：照「{{count}} 篇」的格式整段比，取出中間的數字（不是把所有數字黏起來）。 */
const [COUNT_BEFORE, COUNT_AFTER] = tr("demo.papers.count", { count: "\u0000" }, "demo").split("\u0000") as [string, string];

async function listTotal(page: Page): Promise<number> {
  const text = ((await page.locator("[data-result-count]").textContent()) ?? "").trim();
  const middle = text.startsWith(COUNT_BEFORE) && text.endsWith(COUNT_AFTER) ? text.slice(COUNT_BEFORE.length, text.length - COUNT_AFTER.length) : "";
  expect(middle, `the list count "${text}" is written as the count text`).toMatch(/^\d{1,3}(,\d{3})*$/);
  return Number(middle.replace(/,/g, ""));
}

interface Landing {
  /** 點了之後清單上的篇數與每一列。 */
  total: number;
  rows: { tags: string[]; full: string | null }[];
}

/**
 * 點一個篇數連結：落在示範站 /papers（同一個分頁、不重新載入整頁），網址的條件等於連結的 href，
 * 清單的總篇數等於點的那個數字；回傳每一列的主題標籤與「有完整內容／只有書目」。
 */
async function clickCount(page: Page, link: Locator, what: string): Promise<{ search: URLSearchParams; landing: Landing; number: number }> {
  const href = (await link.getAttribute("href"))!;
  const number = linkNumber((await link.textContent()) ?? "");
  // 0 篇不是連結：點得到的篇數一定大於 0。
  expect(number, `${what}: a count link is never 0`).toBeGreaterThan(0);
  expect(href.startsWith("/papers?") || href === "/papers", `${what}: ${href}`).toBe(true);
  await link.click();
  await expect(page).toHaveURL(`${DEMO.baseURL}${href}`);
  await listReady(page);
  const total = await listTotal(page);
  expect(total, `${what}: the list total equals the number clicked (${href})`).toBe(number);
  // 一次 50 篇（manifest 的 paper_list_page_size）；範例匯出沒有一格超過 50。
  await expect(listRows(page)).toHaveCount(Math.min(number, (DEMO_MANIFEST.client_config as { paper_list_page_size: number }).paper_list_page_size));
  const rows = await listRows(page).evaluateAll((items) =>
    items.map((item) => ({
      tags: [...item.querySelectorAll("[data-topic-link]")].map((tag) => (tag.textContent ?? "").trim()),
      full: item.querySelector("[data-full-content]")?.getAttribute("data-full-content") ?? null,
    })),
  );
  return { search: new URL(page.url()).searchParams, landing: { total, rows }, number };
}

test("count links (example export): every count link on the zoomed raw-count table with by journal lands on the demo list with the right journal, year and topic, and the list total is the number clicked; every row of a topic list has the topic tag, biblio-only rows too", async ({ page }) => {
  const api = recordApiRequests(page);
  let biblioOnlyTagged = 0;
  let clicked = 0;
  for (const topic of ["erp", "e_commerce"]) {
    const query = `topic=${topic}&mode=count&topic_view=table&by_journal=true`;
    await openDemoTrend(page, query);
    // 表裡的連結只連到示範站的論文清單（不會有成員版才有的 /search）。
    await expect(page.locator("[data-page='trend'] a[href^='/search']")).toHaveCount(0);
    const links = page.locator("[data-page='trend'] a[href^='/papers']");
    const total = await links.count();
    expect(total, `${topic}: count links`).toBeGreaterThan(4);
    for (let at = 0; at < total; at += 1) {
      const link = links.nth(at);
      // 這一格在哪：展開各期刊那一列的期刊、這一欄的欄名，以及這一格的年份（放大後的表格是那一列的列名，
      // 展開各期刊是那一欄的欄名；寫「2026（到 M/D）」時取前四個字）。
      const place = await link.evaluate((element) => {
        const cell = element.closest("[role=cell]");
        const row = cell?.closest("[role=row]");
        const table = row?.closest("[role=table]");
        const journal = element.closest("[data-journal]")?.getAttribute("data-journal") ?? null;
        if (cell === null || cell === undefined || row === null || row === undefined || table === null || table === undefined) return { journal, column: null, year: null };
        const index = [...row.querySelectorAll("[role=rowheader],[role=cell]")].indexOf(cell);
        const column = table.querySelector("[role=row]")?.querySelectorAll("[role=columnheader]")[index]?.textContent?.trim() ?? null;
        const yearText = journal !== null ? column : (row.querySelector("[role=rowheader]")?.textContent?.trim() ?? null);
        return { journal, column, year: yearText === null ? null : yearText.slice(0, 4) };
      });
      const { journal: journalRow, column, year } = place;
      const what = `${topic} link ${at} (${journalRow ?? column} ${year})`;
      expect(year, `${what}: the cell's year`).toMatch(/^\d{4}$/);
      const { search, landing, number } = await clickCount(page, link, what);
      clicked += 1;
      // 期刊：全部期刊時不帶；展開各期刊那一列只帶那一本。
      expect(search.get("journal"), `${what}: journal`).toBe(journalRow);
      // 那一年：from＝to＝這一格的年份（不是只比在年份範圍內：兩年篇數剛好一樣時連錯年也會過）。
      expect(search.get("from"), `${what}: from`).toBe(year);
      expect(search.get("to"), `${what}: to`).toBe(year);
      expect(DEMO_MODEL.years.years).toContain(Number(search.get("from")));
      // 主題：「全部論文」那一欄不帶主題，其他帶放大的那一個；一個主題沒有 topic_match。
      const allPapers = column === tr("detail.allPapers");
      expect(search.get("topic"), `${what}: topic`).toBe(allPapers ? null : topic);
      expect(search.has("topic_match"), `${what}: topic_match`).toBe(false);
      if (!allPapers) {
        // 每一列都有這個主題的標籤（H6：書目與分類標籤），只有書目的論文也一樣。
        for (const row of landing.rows) {
          expect(row.tags, `${what}: tags`).toContain(demoTopicName(topic));
          if (row.full === "no") biblioOnlyTagged += 1;
        }
      }
      expect(number).toBeGreaterThan(0);
      await page.goBack();
      await trendReady(page);
    }
  }
  expect(clicked).toBeGreaterThan(10);
  expect(biblioOnlyTagged, "biblio-only rows with the topic tag were seen").toBeGreaterThan(0);
  expect(api).toEqual([]);
});

test("count links (example export): the card, the readout's two links and the overview table land with the exact query; picked journals are carried; 0 is never a link", async ({ page }) => {
  const api = recordApiRequests(page);
  const expectQuery = async (link: Locator, want: Record<string, string>, what: string) => {
    const { search } = await clickCount(page, link, what);
    expect(Object.fromEntries(search), what).toEqual(want);
    await page.goBack();
    await trendReady(page);
  };
  const year = String(LAST_FULL);
  // 小圖第二列（原始篇數）。
  await openDemoTrend(page, "mode=count");
  await expectQuery(page.locator("[data-trend-card='e_commerce'] a"), { from: year, to: year, topic: "e_commerce" }, "card");
  // 範例匯出沒有論文的主題：小圖寫 0 篇，不是連結。
  await expect(page.locator("[data-trend-card='supply_chain'] a")).toHaveCount(0);
  // 讀數：大數字（主題）與全部論文。
  await openDemoTrend(page, "topic=e_commerce&mode=count");
  await expectQuery(page.locator("[data-trend-readout] a").first(), { from: year, to: year, topic: "e_commerce" }, "readout topic");
  await expectQuery(page.locator("[data-trend-readout] a").last(), { from: year, to: year }, "readout total");
  // 占比時讀數的兩個篇數（這個主題的、全部論文的）。
  await openDemoTrend(page, "topic=erp");
  await expect(page.locator("[data-trend-readout] a")).toHaveCount(2);
  await expectQuery(page.locator("[data-trend-readout] a").first(), { from: year, to: year, topic: "erp" }, "readout share: topic count");
  await expectQuery(page.locator("[data-trend-readout] a").last(), { from: year, to: year }, "readout share: total");
  // 總覽表：主題的格子（原始篇數）與全部論文那一列，選了兩本期刊時帶期刊（照全部期刊的順序）。
  await openDemoTrend(page, "journal=misq,isr&mode=count&view=table");
  const overview = page.locator("[data-trend-table='overview']");
  const erp2024 = DEMO_MODEL.years.years.indexOf(2024);
  await expectQuery(overview.locator("[role=row][data-topic='erp'] [role=cell]").nth(erp2024).locator("a"), { journal: "misq,isr", from: "2024", to: "2024", topic: "erp" }, "overview topic cell");
  await expectQuery(overview.locator("[role=row]").last().locator("[role=cell]").nth(erp2024).locator("a"), { journal: "misq,isr", from: "2024", to: "2024" }, "overview total");
  // 0 篇的格子都不是連結（整頁沒有字是「0」或「0 篇」的連結）。
  const zeroTexts = ["0", tr("card.papers", { count: "0" })];
  for (const query of ["mode=count", "mode=count&view=table", "topic=supply_chain&mode=count&topic_view=table&by_journal=true", "topic=erp&topic_view=table"]) {
    await openDemoTrend(page, query);
    const zeros = await page.locator("[data-page='trend'] a").evaluateAll((links, texts) => links.filter((link) => texts.includes((link.textContent ?? "").trim())).length, zeroTexts);
    expect(zeros, query).toBe(0);
  }
  expect(api).toEqual([]);
});

test("pair count links: a cube.json with a pair paper — the link carries both topics, topic_match=all and the year, and lands on a valid demo list (counts are not compared: the example list has no paper with both topics)", async ({ page }) => {
  const api = recordApiRequests(page);
  // 範例匯出的重點主題組合都是 0 篇：加一列 isr 2023 ERP＋電子商務 1 篇（主題列照舊，所以讀數第三行算得出來）。
  const rows: CubeRow[] = [...DEMO_CUBE.rows, { journal: "isr", year: 2023, dim: "topic_pair", key_a: "e_commerce", key_b: "erp", n: 1 }];
  await serveDemoCube(page, { ...DEMO_BODY, rows } as CubeResponse);
  await page.setViewportSize(DESKTOP);
  await page.goto(`${DEMO_TREND_URL}?tab=pair&view=table`);
  await pairReady(page);
  // 清單第一名就是這一組（唯一有篇數的）。
  await expect(page.locator("[data-trend-pair-rows] [data-pair]").first()).toHaveAttribute("data-pair", "erp,e_commerce");
  // 表格「篇數」那一欄 2023 那一列（「全部論文」那一欄是另一個連結）。
  const heads = (await page.locator("[data-trend-table='detail'] [role=row]").first().locator("[role=columnheader]").allTextContents()).map((head) => head.trim());
  const row2023 = page.locator("[data-trend-table='detail'] [role=row]").filter({ has: page.locator("[role=rowheader]", { hasText: "2023" }) });
  const link = row2023.locator("[role=rowheader], [role=cell]").nth(heads.indexOf(tr("detail.papers"))).locator("a");
  await expect(link).toHaveText("1");
  await link.click();
  await expect(page).toHaveURL(/\/papers\?/);
  expect(Object.fromEntries(new URL(page.url()).searchParams)).toEqual({ from: "2023", to: "2023", topic: "erp,e_commerce", topic_match: "all" });
  // 落點是有效的論文清單：標題寫兩個主題與年份，條件照網址（同時符合）；範例清單沒有同時有兩個主題的論文，所以是 0 篇那一條。
  await expect(page.locator("[data-page='demo-papers'] h1")).toContainText(demoTopicName("erp"));
  await expect(page.locator("[data-page='demo-papers'] h1")).toContainText(demoTopicName("e_commerce"));
  await expect(page.locator("[data-page='demo-papers'] h1")).toContainText("2023");
  await expect(page.locator("[data-page='demo-papers']")).toBeVisible();
  await expect(page.getByText(tr("states.notFound.message", {}, "common"), { exact: true })).toHaveCount(0);
  // 清單真的照「同時符合」篩：範例清單 2023 有只有 ERP、只有電子商務的論文，但沒有兩個都有的，所以是 0 篇、0 列
  // （把 all 當成 any 時會列出下面那幾篇）。
  await listReady(page);
  expect(await listTotal(page), "topic_match=all: no example paper has both topics").toBe(0);
  await expect(listRows(page)).toHaveCount(0);
  const pairUrl = page.url();
  // 對照：同一組條件改成符合任一個，清單是 2023 年 ERP 與電子商務的篇數加起來（範例的組合列都是 0 篇，沒有重複算的）。
  const either = DEMO_CUBE.rows
    .filter((row) => row.dim === "topic" && row.year === 2023 && (row.key_a === "erp" || row.key_a === "e_commerce"))
    .reduce((sum, row) => sum + row.n, 0);
  expect(either).toBeGreaterThan(0);
  // 展開各期刊那一格：只帶那一本期刊。
  await page.goBack();
  await pairReady(page);
  await page.goto(`${DEMO_TREND_URL}?tab=pair&by_journal=true&mode=count`);
  await pairReady(page);
  const cell = page.locator("[data-trend-table='journals'] [data-journal='isr'] a").first();
  await expect(cell).toHaveText("1");
  await cell.click();
  await expect(page).toHaveURL(/\/papers\?/);
  expect(Object.fromEntries(new URL(page.url()).searchParams)).toEqual({ journal: "isr", from: "2023", to: "2023", topic: "erp,e_commerce", topic_match: "all" });
  await expect(page.locator("[data-page='demo-papers']")).toBeVisible();
  await listReady(page);
  expect(await listTotal(page), "topic_match=all with isr").toBe(0);
  // 對照（符合任一個）：拿掉 topic_match 的同一個網址。
  const anyUrl = new URL(pairUrl);
  anyUrl.searchParams.delete("topic_match");
  await page.goto(anyUrl.toString());
  await listReady(page);
  expect(await listTotal(page), "the same filters with either topic").toBe(either);
  await expect(listRows(page)).toHaveCount(either);
  expect(api).toEqual([]);
});

// ── 返回（第 4 點） ───────────────────────────────────────────

test("back: zoom a topic, switch to raw counts, click the readout count, go back — the same view; a reload keeps it; back to the overview keeps the journals and raw counts; switching adds no history entries", async ({ page }) => {
  const api = recordApiRequests(page);
  await page.setViewportSize(DESKTOP);
  await page.goto(`${DEMO.baseURL}/coverage`);
  await page.goto(`${DEMO_TREND_URL}?journal=misq,isr`);
  await trendReady(page);
  await page.locator("[data-trend-card='e_commerce'] button").click();
  await trendReady(page);
  await page.locator("[data-trend-filters]").getByRole("button", { name: tr("mode.count"), exact: true }).click();
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "bars");
  const before = page.url();
  expect(Object.fromEntries(new URL(before).searchParams)).toEqual({ journal: "misq,isr", topic: "e_commerce", mode: "count" });
  const shown = await readoutText(page);
  await page.locator("[data-trend-readout] a").first().click();
  await expect(page).toHaveURL(/\/papers\?/);
  await listReady(page);
  await page.goBack();
  await expect(page).toHaveURL(before);
  await trendReady(page);
  await expect(page.locator("[data-trend-focus='e_commerce']")).toBeVisible();
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "bars");
  await expect(page.locator("[data-trend-filters]").getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  expect(await readoutText(page)).toBe(shown);
  // 重新整理：網址與樣子不變。
  await page.reload();
  await trendReady(page);
  expect(page.url()).toBe(before);
  await expect(page.locator("[data-trend-main-chart] svg")).toHaveAttribute("data-trend-chart", "bars");
  expect(await readoutText(page)).toBe(shown);
  // 「返回總覽」（data-trend-back）：回到總覽，期刊與原始篇數留著，放大的主題拿掉。
  await page.locator("[data-trend-back]").click();
  await expect.poll(() => Object.fromEntries(new URL(page.url()).searchParams)).toEqual({ journal: "misq,isr", mode: "count" });
  await trendReady(page);
  await expect(page.locator("[data-trend-focus]")).toHaveCount(0);
  await expect(page.locator("[data-trend-filters]").getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("[data-trend-card='e_commerce'] a")).toBeVisible();
  // 放大、換原始篇數、返回總覽都是換掉這一筆紀錄：再按返回回到資料涵蓋範圍。
  await page.goBack();
  await expect(page).toHaveURL(`${DEMO.baseURL}/coverage`);
  expect(api).toEqual([]);
});

// ── 導覽列與手機選單（第 5 點） ──────────────────────────────────

const MENU = tr("nav.menu.open", {}, "nav");
const CLOSE_MENU = tr("nav.menu.close", {}, "nav");
const TREND_LINK = tr("demo.header.trend", {}, "demo");
const PAPERS_LINK = tr("demo.header.papers", {}, "demo");
const SPLIT = 900;

/** 資料涵蓋範圍與趨勢頁共用的三個檔（同一份快取）。 */
const PREVIEW_FILES = ["manifest.json", `${DEMO_EXPORT}/cube.json`, `${DEMO_EXPORT}/taxonomy.json`];

/** 桌機導覽列的連結（品牌不算）：字、網址、是不是目前頁。 */
async function desktopLinks(page: Page): Promise<{ text: string; href: string | null; current: string | null; status: string | null }[]> {
  return page.locator("header nav a").evaluateAll((links) =>
    links.map((link) => ({
      text: (link.textContent ?? "").trim(),
      href: link.getAttribute("href"),
      current: link.getAttribute("aria-current"),
      status: link.getAttribute("data-status"),
    })),
  );
}

test("nav (desktop): trend comes before papers; the current page is marked on /trend and /papers (with filters too), not on a paper page or the coverage page; from the coverage page the trend link reuses the same cache", async ({ page }) => {
  const api = recordApiRequests(page);
  const counters = PREVIEW_FILES.map((file) => countRequests(page, file));
  await page.setViewportSize(DESKTOP);
  for (const [path, current] of [
    ["/trend", TREND_LINK],
    ["/trend?tab=pair&mode=share", TREND_LINK],
    ["/papers", PAPERS_LINK],
    ["/papers?topic=erp&from=2024&to=2024", PAPERS_LINK],
    [`/papers/${demoPaperId(1)}`, null],
    ["/coverage", null],
  ] as const) {
    await page.goto(`${DEMO.baseURL}${path}`);
    await expect(page.locator("header nav a")).toHaveCount(2);
    await expect(page.locator("header nav a").first()).toBeVisible();
    const links = await desktopLinks(page);
    expect(links.map((link) => [link.text, link.href]), path).toEqual([
      [TREND_LINK, "/trend"],
      [PAPERS_LINK, "/papers"],
    ]);
    // 目前頁：aria-current 與看得到的樣子（data-status=active 畫最亮字色＋金色底線）同一個。
    expect(links.filter((link) => link.current === "page").map((link) => link.text), path).toEqual(current === null ? [] : [current]);
    expect(links.filter((link) => link.status === "active").map((link) => link.text), path).toEqual(current === null ? [] : [current]);
  }
  // 桌機看不到「選單」按鈕。
  await expect(page.getByRole("button", { name: MENU })).toBeHidden();
  // 點「趨勢」到趨勢頁（站內換頁，不重新載入）：和資料涵蓋範圍同一份快取，manifest、cube.json、taxonomy.json 都不再讀一次。
  await expect(page.locator("[data-page='coverage']")).toHaveAttribute("data-state", "ready");
  const reads = () => counters.map((read) => read());
  const before = reads();
  expect(before.every((seen) => seen > 0), `the coverage page read ${PREVIEW_FILES.join(", ")}`).toBe(true);
  await page.locator("header nav").getByRole("link", { name: TREND_LINK, exact: true }).click();
  await expect(page).toHaveURL(DEMO_TREND_URL);
  await trendReady(page);
  expect(reads(), `${PREVIEW_FILES.join(", ")} are not read again`).toEqual(before);
  expect(api).toEqual([]);
});

/** 打開手機選單，回傳選單（Dialog）。 */
async function openMenu(page: Page): Promise<Locator> {
  await page.getByRole("button", { name: MENU }).click();
  const dialog = page.getByRole("dialog", { name: MENU });
  await expect(dialog).toBeVisible();
  return dialog;
}

/**
 * 選單裡現在有焦點的那一個：品牌寫 "brand"、選單本身寫 "menu"，其他用名字（aria-label）或字。
 * 焦點還在 Base UI 的焦點守衛上（選單外面）時等它回到選單裡；一直回不來就逾時紅。
 */
async function focusedInMenu(dialog: Locator): Promise<string> {
  const read = () =>
    dialog.evaluate((element) => {
      const active = document.activeElement;
      if (active === null || !element.contains(active)) return null;
      if (active === element) return "menu";
      if (active.hasAttribute("data-brand")) return "brand";
      return active.getAttribute("aria-label") ?? (active.textContent ?? "").trim();
    });
  await expect.poll(read, "focus is inside the menu").not.toBeNull();
  return (await read())!;
}

for (const size of [PHONE, { width: 500, height: 900 }, { width: SPLIT - 1, height: 900 }]) {
  test(`phone menu at ${size.width}px: the 44×44 menu button at the right edge opens the full-screen menu with only the two nav links in desktop order; close and Esc shut it and focus returns; focus stays inside; the page is hidden while open`, async ({ page, browserName }) => {
    const api = recordApiRequests(page);
    await openDemoTrend(page, "", size);
    await expect(page.locator("header nav")).toBeHidden();
    const button = page.getByRole("button", { name: MENU });
    const box = (await button.boundingBox())!;
    expect([Math.round(box.width), Math.round(box.height)]).toEqual([44, 44]);
    // 右邊 -10（papers-demo.html 手機版）：按鈕右緣在頁面左右留白往外 10px 的地方。
    const gutter = size.width >= 768 ? 48 : 20;
    expect(Math.round(box.x + box.width)).toBe(size.width - gutter + 10);

    const dialog = await openMenu(page);
    await expect(page.locator("main")).toBeHidden();
    const links = await dialog.locator("nav a").evaluateAll((items) => items.map((item) => [(item.textContent ?? "").trim(), item.getAttribute("href"), item.getAttribute("aria-current")]));
    expect(links).toEqual([
      [TREND_LINK, "/trend", "page"],
      [PAPERS_LINK, "/papers", null],
    ]);
    // 沒有帳號那一塊（決定 3）：選單裡只有品牌、兩個導覽連結與「關閉選單」。
    await expect(dialog.getByRole("link")).toHaveCount(3);
    await expect(dialog.getByRole("button")).toHaveCount(1);
    await expect(dialog.getByRole("button", { name: CLOSE_MENU })).toBeVisible();
    const close = (await dialog.getByRole("button", { name: CLOSE_MENU }).boundingBox())!;
    expect([Math.round(close.x), Math.round(close.y), Math.round(close.width), Math.round(close.height)]).toEqual([Math.round(box.x), Math.round(box.y), 44, 44]);
    // 焦點留在選單裡，而且每一個都走得到：記下 Tab 實際走過的元素（品牌、「關閉選單」、「趨勢」、「論文」照畫面順序），
    // 走兩圈（走到最後一個再按，Base UI 的焦點守衛把焦點送回第一個）；Shift+Tab 反過來走兩圈。
    const cycle = ["brand", CLOSE_MENU, TREND_LINK, PAPERS_LINK];
    const start = cycle.indexOf(await focusedInMenu(dialog));
    const forward: string[] = [];
    for (let step = 0; step < cycle.length * 2; step += 1) {
      await page.keyboard.press(tabKey(browserName));
      forward.push(await focusedInMenu(dialog));
    }
    expect(forward, "Tab walks every item in order and wraps").toEqual([...cycle, ...cycle, ...cycle].slice(start + 1, start + 1 + cycle.length * 2));
    const backward: string[] = [];
    for (let step = 0; step < cycle.length * 2; step += 1) {
      await page.keyboard.press(tabKey(browserName, true));
      backward.push(await focusedInMenu(dialog));
    }
    const last = cycle.indexOf(forward.at(-1)!);
    expect(backward, "Shift+Tab walks back in reverse and wraps").toEqual(Array.from({ length: cycle.length * 2 }, (_, at) => cycle[(((last - 1 - at) % cycle.length) + cycle.length) % cycle.length]));
    // 「關閉選單」關上、焦點回「選單」按鈕、頁面回來。
    await dialog.getByRole("button", { name: CLOSE_MENU }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.locator("main")).toBeVisible();
    await expect(button).toBeFocused();
    // Esc 也一樣。
    await openMenu(page);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(button).toBeFocused();
    await expect(page.locator("main")).toBeVisible();
    expect(api).toEqual([]);
  });
}

test("phone menu: both links work — trend from the papers list, trend again on the trend page (the current page), then papers; each closes the menu, the current page is marked in the menu", async ({ page }) => {
  const api = recordApiRequests(page);
  await page.setViewportSize(PHONE);
  await page.goto(`${DEMO.baseURL}/papers`);
  await listReady(page);
  let dialog = await openMenu(page);
  await expect(dialog.getByRole("link", { name: PAPERS_LINK, exact: true })).toHaveAttribute("aria-current", "page");
  await expect(dialog.getByRole("link", { name: TREND_LINK, exact: true })).not.toHaveAttribute("aria-current", "page");
  await dialog.getByRole("link", { name: TREND_LINK, exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page).toHaveURL(DEMO_TREND_URL);
  await trendReady(page);
  await expect(page.locator("main")).toBeVisible();
  // 點目前這一頁的連結（在 /trend 點「趨勢」）：網址不變，選單一樣關上、頁面看得到。
  dialog = await openMenu(page);
  await dialog.getByRole("link", { name: TREND_LINK, exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page).toHaveURL(DEMO_TREND_URL);
  await expect(page.locator("main")).toBeVisible();
  await trendReady(page);
  dialog = await openMenu(page);
  await expect(dialog.getByRole("link", { name: TREND_LINK, exact: true })).toHaveAttribute("aria-current", "page");
  await expect(dialog.getByRole("link", { name: PAPERS_LINK, exact: true })).not.toHaveAttribute("aria-current", "page");
  await dialog.getByRole("link", { name: PAPERS_LINK, exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page).toHaveURL(`${DEMO.baseURL}/papers`);
  await listReady(page);
  expect(api).toEqual([]);
});

for (const [path, focused] of [
  ["/trend", TREND_LINK],
  ["/papers", PAPERS_LINK],
  ["/coverage", TREND_LINK],
] as const) {
  test(`phone menu across the 900px breakpoint on ${path}: 899 → 900 closes it, the page comes back, focus goes to the desktop nav (${path === "/coverage" ? "no current page: the first link" : "the current page link"}); back to 899 it stays closed`, async ({ page }) => {
    const api = recordApiRequests(page);
    await page.setViewportSize({ width: SPLIT - 1, height: 900 });
    await page.goto(`${DEMO.baseURL}${path}`);
    await expect(page.locator("main")).toBeVisible();
    await openMenu(page);
    await page.setViewportSize({ width: SPLIT, height: 900 });
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.locator("main")).toBeVisible();
    await expect(page.locator("header nav").getByRole("link", { name: focused, exact: true })).toBeFocused();
    await page.setViewportSize({ width: SPLIT - 1, height: 900 });
    await expect(page.getByRole("button", { name: MENU })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.locator("main")).toBeVisible();
    expect(api).toEqual([]);
  });
}

// ── 載入中與沒有載入成功（第 6 點） ───────────────────────────────

test("loading: the skeleton (status, loading) with the filter bar until cube.json arrives, then the page", async ({ page }) => {
  const [wait, release] = gate();
  await page.route(`**/preview/${DEMO_EXPORT}/cube.json`, async (route: Route) => {
    await wait;
    await route.continue();
  });
  const api = recordApiRequests(page);
  await page.setViewportSize(DESKTOP);
  await page.goto(DEMO_TREND_URL);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "loading");
  await expect(page.getByRole("status", { name: tr("state.loading") })).toBeVisible();
  await expect(page.locator("[data-trend-filters]")).toBeVisible();
  await expect(page.locator("[data-trend-card]")).toHaveCount(0);
  release();
  await trendReady(page);
  expect(api).toEqual([]);
});

const BROKEN: { file: string; how: string; fulfill: (route: Route) => Promise<void> }[] = [
  { file: "manifest.json", how: "not found", fulfill: (route) => route.fulfill({ status: 404, body: "" }) },
  { file: "manifest.json", how: "the wrong shape", fulfill: (route) => route.fulfill({ json: { ...DEMO_MANIFEST, snapshot: "nope" } }) },
  { file: `${DEMO_EXPORT}/cube.json`, how: "a server error", fulfill: (route) => route.fulfill({ status: 500, body: "" }) },
  { file: `${DEMO_EXPORT}/cube.json`, how: "the wrong shape", fulfill: (route) => route.fulfill({ json: { ...DEMO_CUBE, rows: "nope" } }) },
  { file: `${DEMO_EXPORT}/cube.json`, how: "another export", fulfill: (route) => route.fulfill({ json: { ...DEMO_CUBE, export_id: "9-9" } }) },
  { file: `${DEMO_EXPORT}/taxonomy.json`, how: "a server error", fulfill: (route) => route.fulfill({ status: 500, body: "" }) },
  { file: `${DEMO_EXPORT}/taxonomy.json`, how: "the wrong shape", fulfill: (route) => route.fulfill({ json: { ...DEMO_TAXONOMY, names: "nope" } }) },
  // 三個檔都讀到、形狀也對（資料來源層的檢查照樣過），但計數壞掉：misq 2024 的 ERP 比那一年全部論文多，
  // stats 丟 RangeError，頁面當成沒有載入成功；「重新整理」要重讀 cube.json（同成員版：按了一定有作用）。
  {
    file: `${DEMO_EXPORT}/cube.json`,
    how: "read but with counts the stats refuse (a topic above its total)",
    fulfill: (route) =>
      route.fulfill({
        json: { ...DEMO_CUBE, rows: DEMO_CUBE.rows.map((row) => (row.journal === "misq" && row.year === 2024 && row.dim === "topic" && row.key_a === "erp" ? { ...row, n: 99 } : row)) },
      }),
  },
];

for (const broken of BROKEN) {
  test(`error: ${broken.file} is ${broken.how} — "load failed" with the retry button, the filter bar stays; the retry reads it again and the page shows`, async ({ page }) => {
    let fail = true;
    await page.route(`**/preview/${broken.file}`, async (route: Route) => {
      if (fail) await broken.fulfill(route);
      else await route.continue();
    });
    const reads = countRequests(page, broken.file);
    const api = recordApiRequests(page);
    await page.setViewportSize(DESKTOP);
    await page.goto(`${DEMO_TREND_URL}?topic=erp&mode=count`);
    await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "error");
    await expect(page.getByRole("alert").filter({ hasText: tr("states.loadFailed.message", {}, "common") })).toBeVisible();
    await expect(page.locator("[data-trend-filters]")).toBeVisible();
    await expect(page.getByRole("button", { name: tr("mode.count"), exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator("svg[data-trend-chart], [data-trend-notes]")).toHaveCount(0);
    // 導覽列照常（示範站沒有登入過期這一種）。
    await expect(page.locator("header [data-brand]")).toBeVisible();
    const before = reads();
    expect(before).toBeGreaterThan(0);
    fail = false;
    await page.getByRole("button", { name: tr("states.loadFailed.action", {}, "common") }).click();
    await trendReady(page);
    expect(reads(), "the retry read the file again").toBeGreaterThan(before);
    await expect(page.locator("[data-trend-focus='erp']")).toBeVisible();
    expect(api).toEqual([]);
  });
}

// ── 各寬度沒有橫向捲軸與截圖（第 7 點） ─────────────────────────────

const WIDE_STATES = ["", "view=table", "topic=erp&mode=count&by_journal=true", "topic=erp&topic_view=table&weight=equal&by_journal=true", "tab=pair", "tab=pair&view=table&by_journal=true&mode=share"];

for (const width of [320, 390, 500, 768, 899, 900, 1000, 1231, 1232, 1280, 1440]) {
  test(`no horizontal page scroll at ${width}px (example export and trend-cube.json: overview chart and table, zoomed with by journal, the pair tab; the phone menu open below 900)`, async ({ page }) => {
    const api = recordApiRequests(page);
    for (const served of [false, true]) {
      if (served) await serveDemoCube(page, { ...TREND_CUBE_FIXTURE, snapshot: { number: 2, as_of: TREND_CUBE_FIXTURE.snapshot!.as_of } } as CubeResponse, TREND_NAMES);
      for (const query of WIDE_STATES) {
        await page.setViewportSize({ width, height: 900 });
        await page.goto(`${DEMO_TREND_URL}${query === "" ? "" : `?${query}`}`);
        await ready(page, query);
        expect(await page.evaluate(() => document.documentElement.scrollWidth), `${width}px ${served ? "trend-cube" : "example"} ${query}`).toBe(width);
      }
    }
    if (width < SPLIT) {
      const dialog = await openMenu(page);
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${width}px menu open`).toBe(width);
      // 滿版選單自己是一個固定定位、會捲動的框：選單裡面也不能橫向捲動（文件本身量不到）。
      const box = await dialog.evaluate((element) => ({ scroll: element.scrollWidth, client: element.clientWidth }));
      expect(box.scroll, `${width}px menu open: the menu itself`).toBeLessThanOrEqual(box.client);
    }
    expect(api).toEqual([]);
  });
}

// 截圖（Story 9.3、9.4「截圖寬度沿用既有的」：1440、1000、500）：等資料讀完與字型載完才截。截圖只在 chromium 存檔
// （存進 repo 的是 chromium 的樣子，同 trend.spec.ts）；其他引擎照樣打開同一個狀態、查沒有橫向捲動，不跳過。
for (const width of [1440, 1000, 500]) {
  test(`demo trend screenshots at ${width}px: the two tabs, the papers list reached from a count (the new header)${width < SPLIT ? ", the phone menu open" : ""}`, async ({ page, browserName }) => {
    const api = recordApiRequests(page);
    const shot = async (name: string) => {
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), name).toBe(true);
      await page.evaluate(() => document.fonts.ready);
      if (browserName === "chromium") await page.screenshot({ path: `${SCREENSHOT_DIR}demo-trend-${name}-${width}.png`, fullPage: true });
    };
    await openDemoTrend(page, "", { width, height: 900 });
    await shot("overview");
    await page.goto(`${DEMO_TREND_URL}?tab=pair`);
    await pairReady(page);
    await shot("pairs");
    await openDemoTrend(page, "topic=e_commerce&mode=count", { width, height: 900 });
    await page.locator("[data-trend-readout] a").first().click();
    await listReady(page);
    await expect(listRows(page).first()).toBeVisible();
    await shot("papers");
    if (width < SPLIT) {
      await openDemoTrend(page, "", { width, height: 900 });
      await openMenu(page);
      await expect(page.getByRole("dialog")).not.toHaveAttribute("data-starting-style");
      await shot("menu");
    }
    expect(api).toEqual([]);
  });
}

// ── axe（第 9 點） ─────────────────────────────────────────────

async function axe(page: Page): Promise<string[]> {
  // 等過場（淡入、顏色漸變）都結束：axe 量對比時不能量到半透明的樣子（同 trend-interaction.spec.ts）。
  await page.waitForFunction(() => document.getAnimations().every((animation) => animation.playState !== "running"));
  const results = await new AxeBuilder({ page, axeSource: axeSourceFor(page) }).withTags(AXE_TAGS).exclude("[data-base-ui-focus-guard]").analyze();
  return results.violations.map((violation) => `${violation.id}: ${violation.help} ${violation.nodes.map((node) => node.html.slice(0, 120)).join(" | ")}`);
}

for (const [name, query, size, served, menu] of [
  ["overview", "", DESKTOP, false, false],
  ["overview table", "view=table", DESKTOP, false, false],
  ["zoomed", "topic=erp", DESKTOP, false, false],
  ["zoomed table with by journal", "topic=erp&topic_view=table&by_journal=true", DESKTOP, false, false],
  ["pair tab (example export: no pair paper)", "tab=pair", DESKTOP, false, false],
  ["pair tab (trend-cube.json)", "tab=pair", DESKTOP, true, false],
  ["pair tab table with by journal (trend-cube.json)", "tab=pair&view=table&by_journal=true", DESKTOP, true, false],
  ["phone overview", "", PHONE, false, false],
  ["phone zoomed", "topic=e_commerce&mode=count", PHONE, false, false],
  ["phone menu open", "", PHONE, false, true],
  ["phone menu open on the pair tab", "tab=pair", { width: 500, height: 900 }, true, true],
] as const) {
  test(`axe (demo trend): ${name}`, async ({ page }) => {
    const api = recordApiRequests(page);
    if (served) await serveDemoCube(page, { ...TREND_CUBE_FIXTURE, snapshot: { number: 2, as_of: TREND_CUBE_FIXTURE.snapshot!.as_of } } as CubeResponse, TREND_NAMES);
    await page.setViewportSize(size);
    await page.goto(`${DEMO_TREND_URL}${query === "" ? "" : `?${query}`}`);
    await ready(page, query);
    if (menu) {
      await openMenu(page);
      await expect(page.getByRole("dialog")).not.toHaveAttribute("data-starting-style");
    }
    expect(await axe(page)).toEqual([]);
    expect(api).toEqual([]);
  });
}

test("axe (demo trend): loading and error", async ({ page }) => {
  const api = recordApiRequests(page);
  const [wait, release] = gate();
  let fail = false;
  await page.route(`**/preview/${DEMO_EXPORT}/cube.json`, async (route: Route) => {
    if (fail) return route.fulfill({ status: 500, body: "" });
    await wait;
    return route.continue();
  });
  try {
    await page.setViewportSize(DESKTOP);
    await page.goto(DEMO_TREND_URL);
    await expect(page.getByRole("status", { name: tr("state.loading") })).toBeVisible();
    expect(await axe(page)).toEqual([]);
  } finally {
    release();
  }
  fail = true;
  await page.goto(`${DEMO.baseURL}/coverage`);
  await page.goto(DEMO_TREND_URL);
  await expect(page.locator("[data-page='trend']")).toHaveAttribute("data-state", "error");
  expect(await axe(page)).toEqual([]);
  expect(api).toEqual([]);
});
