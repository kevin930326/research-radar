// 示範站趨勢頁經 9.1 的答案檔跑一次（epic-9e PR 2 TASK「新增的測試」第 2 點）：#235、#236 已經餵進成員版頁面的
// tests/golden/stats/ 情境檔（trend-03、04、05、09、11、14、15、17、18、19、21、v5-pair-share、v5-pair-ranking），
// 在示範站的頁面各跑一次。測試用 page.route 把這一次匯出的 cube.json 換成情境的列與 params、三個檔（manifest、cube.json、
// taxonomy.json）的截至時間換成案例的 as_of（匯出編號與快照編號照舊，loadDemoCoverage 的「同一批匯出」檢查照樣過）。
// 情境檔的期刊（misq、isr、jmis）在範例的 taxonomy.json 裡都有，所以顯示名稱不用換。
// 畫面上的數字直接和答案檔的 expected 比（不是再用 stats 算一次）：series → 放大後表格的篇數、全部論文、占比（各期刊平均）、
// 對照篇數，單一期刊的 series 另外比展開各期刊那一列；growth → 總覽表的成長；years → 表格的年份；later → 晚到的那一行；
// pair_share → 主題交集讀數第三行；pair_ranking → 主題交集清單。年份字裡的「到 M/D」由 expectedModel 算（只用來找位置）。
// ESLint 不准 e2e 字串裡有中文，所以測試標題寫英文。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import type { Page } from "@playwright/test";

import type { CubeResponse, CubeRow, TrendParams } from "../src/generated/model";
import { formatBaselineCount } from "../src/stats/format.ts";
import { demoJournalQuery, demoTopicName, join, openDemoTrend, pairReady, recordApiRequests, serveDemoCube } from "./demo-trend-helpers.ts";
import { expect, test } from "./fixtures.ts";
import { DASH, DEMO, DESKTOP, FOCUS, count, detailColumns, expectedModel, points, readoutText, share1, tr, type Expected } from "./trend-helpers.ts";

/** 情境檔的主題代號換成頁面上的六個重點主題（同 trend-helpers.ts 的 goldenCube 與 trend-pairs.spec.ts）。 */
const RENAME: Record<string, string> = { ai: "ai_data_analytics", scm: "supply_chain", sec: "e_commerce" };
const rename = (key: string) => RENAME[key] ?? key;

interface Subject {
  dim: string;
  key?: string;
  keys?: string[];
}
interface Point {
  year: number;
  total: number;
  count: number;
  share: number | null;
  baseline: number | null;
}
interface GoldenCase {
  name: string;
  as_of: string;
  journals?: string[];
  call: string;
  mode?: "pooled" | "journal_equal";
  subject?: Subject;
  subjects?: Subject[];
  keys?: string[];
  rows?: CubeRow[];
  params?: TrendParams;
  error?: unknown;
  expected: unknown;
}
interface GoldenFile {
  params: TrendParams;
  journals: string[];
  rows: CubeRow[];
  cases: GoldenCase[];
}

function readGolden(file: string): GoldenFile {
  return JSON.parse(readFileSync(fileURLToPath(new URL(`../../tests/golden/stats/${file}`, import.meta.url)), "utf-8")) as GoldenFile;
}

/** 列的主題代號照 RENAME 換；組合列的兩個代號換完重新照字母順序放（同 trend-pairs.spec.ts 的 pairCube）。 */
function renameRow(row: CubeRow): CubeRow {
  if (row.dim === "topic") return { ...row, key_a: rename(row.key_a!) };
  if (row.dim !== "topic_pair") return row;
  const [a, b] = [rename(row.key_a!), rename(row.key_b!)].sort();
  return { ...row, key_a: a!, key_b: b! };
}

/**
 * 一個案例的計數方塊。`topicRows` 時沒有主題列的格子補每個主題一列「篇數＝total」（v5-pair-ranking 只有組合列；
 * 讀數第三行要主題列，同 trend-pairs.spec.ts 的 pairCube 寫法，不影響組合的篇數與排序）。
 */
function caseCube(golden: GoldenFile, entry: GoldenCase, topicRows = false): { body: CubeResponse; journals: string[] } {
  const rows = (entry.rows ?? golden.rows).map(renameRow);
  if (topicRows) {
    const topics = [...new Set(rows.filter((row) => row.dim === "topic_pair").flatMap((row) => [row.key_a!, row.key_b!]))];
    const has = new Set(rows.filter((row) => row.dim === "topic").map((row) => `${row.journal} ${row.year} ${row.key_a}`));
    for (const total of rows.filter((row) => row.dim === "total")) {
      for (const key of topics) if (!has.has(`${total.journal} ${total.year} ${key}`)) rows.push({ ...total, dim: "topic", key_a: key, key_b: null });
    }
  }
  return {
    body: { rows, params: entry.params ?? golden.params, snapshot: { number: 1, as_of: entry.as_of } } as CubeResponse,
    journals: [...new Set(entry.journals ?? golden.journals)],
  };
}

/** 案例的兩個代號換成頁面上的組合（照六個主題設定的順序）。 */
function pagePair(keys: readonly string[]): string[] {
  const mapped = keys.map(rename);
  return FOCUS.filter((key) => mapped.includes(key));
}

/** 主題名稱放進中文句子時前後的空白（同 trend-pairs.spec.ts 的 spacedName；名稱用示範站的 taxonomy.json）。 */
function spacedName(key: string): string {
  const name = demoTopicName(key);
  return `${/^[A-Za-z0-9]/.test(name) ? " " : ""}${name}${/[A-Za-z0-9]$/.test(name) ? " " : ""}`;
}

function yearText(model: Expected, index: number): string {
  const year = model.years.years[index]!;
  return index === model.current ? tr("readout.partialYear", { year, date: model.partial }) : String(year);
}

interface YearReadout {
  /** 整段讀數的字。 */
  text: string;
  /** 每一行（[data-trend-readout] 底下每一個 div）的字：第一行年份＋大數字，第二行那一句，第三行占兩個主題的比例。 */
  lines: string[];
}

/** 讀數走過每一年（從第一年開始）的字，連同每一行。 */
async function readoutsByYear(page: Page, model: Expected): Promise<YearReadout[]> {
  const chart = page.locator("[data-trend-main-chart]");
  await chart.focus();
  for (let step = 0; step < model.lastFull; step += 1) await chart.press("ArrowLeft");
  const found: YearReadout[] = [];
  for (let index = 0; index < model.years.years.length; index += 1) {
    if (index > 0) await chart.press("ArrowRight");
    await expect(page.locator("[data-trend-readout] > div").first()).toContainText(String(model.years.years[index]));
    const lines = await page.locator("[data-trend-readout] > div").evaluateAll((items) => items.map((item) => (item.textContent ?? "").trim()));
    found.push({ text: await readoutText(page), lines });
  }
  return found;
}

async function openPairs(page: Page, query: string): Promise<void> {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${DEMO.baseURL}/trend?${join("tab=pair", query)}`);
  await pairReady(page);
}

/** 放大後（或主題交集）表格的列：年份、篇數、全部論文、占比欄（`share` 是哪一欄的名字）、對照篇數。 */
async function expectSeriesTable(page: Page, want: Point[], shareColumn: string, baseline: boolean, what: string): Promise<void> {
  const { rows } = await detailColumns(page);
  expect(rows.length, `${what}: one row a year`).toBe(want.length);
  want.forEach((point, index) => {
    const row = rows[index]!;
    expect(row[tr("detail.year")]!.startsWith(String(point.year)), `${what} ${point.year}: year`).toBe(true);
    expect(row[tr("detail.papers")], `${what} ${point.year}: papers`).toBe(count(point.count));
    expect(row[tr("detail.allPapers")], `${what} ${point.year}: all papers`).toBe(count(point.total));
    expect(row[shareColumn], `${what} ${point.year}: share`).toBe(share1(point.share));
    if (baseline) expect(row[tr("detail.baseline")], `${what} ${point.year}: baseline`).toBe(formatBaselineCount(point.baseline) ?? DASH);
  });
}

const TOPIC_FILES = [
  "trend-03-empty-year-in-group.json",
  "trend-04-group-all-empty.json",
  "trend-05-baseline-all-empty.json",
  "trend-09-current-year-empty.json",
  "trend-11-journal-equal-missing-journal.json",
  "trend-14-baseline-times-total.json",
  "trend-15-topic-pair.json",
  "trend-17-per-journal-empty-cell.json",
  "trend-18-later-papers.json",
  "trend-19-later-papers-unselected.json",
  "trend-21-later-papers-two-years.json",
];

for (const file of TOPIC_FILES) {
  test(`golden ${file} on the demo site: every case the page can show (series, growth, years, later) equals the file's expected values`, async ({ page }) => {
    const golden = readGolden(file);
    const api = recordApiRequests(page);
    let checked = 0;
    // 有組合列的檔（情境 15）：isr 沒有主題列，補上（同 trend-pairs.spec.ts 的 pairCube 說明）。
    const pairRows = golden.rows.some((row) => row.dim === "topic_pair");
    for (const entry of golden.cases) {
      const { body, journals } = caseCube(golden, entry, pairRows);
      // 同一個分頁換下一個案例：先拿掉上一個案例的換檔。
      await page.unrouteAll({ behavior: "wait" });
      await serveDemoCube(page, body);
      const base = demoJournalQuery(journals);
      const equal = entry.mode === "journal_equal";
      const what = `${file} ${entry.name}`;
      if (entry.call === "series" && entry.subject!.dim === "topic") {
        const topic = rename(entry.subject!.key!);
        const want = (entry.expected as { points: Point[] }).points;
        await openDemoTrend(page, join(base, `topic=${topic}&topic_view=table`, equal ? "weight=equal" : ""));
        await expectSeriesTable(page, want, tr(equal ? "detail.equalShare" : "detail.share"), false, what);
        if (!equal) {
          // 原始篇數的表格多「對照篇數」一欄（formatBaselineCount：四捨五入，空年「–」）。
          await openDemoTrend(page, join(base, `topic=${topic}&topic_view=table&mode=count`));
          await expectSeriesTable(page, want, tr("detail.share"), true, `${what} (raw counts)`);
        }
        if (entry.journals !== undefined && entry.journals.length === 1 && golden.journals.length > 1) {
          // 單一期刊的 series：選檔裡全部期刊、展開各期刊，那一本期刊那一列每一格（原始篇數）等於它。
          await openDemoTrend(page, join(demoJournalQuery(golden.journals), `topic=${topic}&topic_view=table&mode=count&by_journal=true`));
          const cells = await page
            .locator(`[data-trend-table='journals'] [data-journal='${entry.journals[0]}'] [role=cell]`)
            .evaluateAll((items) => items.map((item) => (item.textContent ?? "").trim()));
          expect(cells, `${what}: by journal`).toEqual(want.map((point) => (point.total === 0 ? DASH : count(point.count))));
        }
        checked += 1;
      } else if (entry.call === "series" && entry.subject!.dim === "topic_pair") {
        const keys = pagePair(entry.subject!.keys!);
        await openPairs(page, join(base, `pair=${keys.join(",")}&view=table`, equal ? "mode=share&weight=equal" : ""));
        await expectSeriesTable(page, (entry.expected as { points: Point[] }).points, tr(equal ? "detail.equalShare" : "detail.share"), false, what);
        checked += 1;
      } else if (entry.call === "growth") {
        // 總覽表最後一欄是成長（百分點）；組合的成長不在畫面上（清單寫的是篇數），只比主題的。
        const subjects = (entry.expected as { subject: Subject; growth: number | null }[]).filter((item) => item.subject.dim === "topic");
        if (subjects.length === 0) continue;
        await openDemoTrend(page, join(base, "view=table", equal ? "weight=equal" : ""));
        for (const item of subjects) {
          const row = page.locator(`[data-trend-table='overview'] [role=row][data-topic='${rename(item.subject.key!)}']`);
          const cells = (await row.locator("[role=rowheader], [role=cell]").allTextContents()).map((cell) => cell.trim());
          expect(cells.at(-1), `${what}: growth of ${item.subject.key}`).toBe(points(item.growth));
        }
        checked += 1;
      } else if (entry.call === "years") {
        const want = entry.expected as { years: number[] };
        await openDemoTrend(page, join(base, "topic=ai_data_analytics&topic_view=table"));
        const { rows } = await detailColumns(page);
        expect(rows.map((row) => Number(row[tr("detail.year")]!.slice(0, 4))), `${what}: years`).toEqual(want.years);
        checked += 1;
      } else if (entry.call === "later") {
        const want = entry.expected as { count: number; earliestYear: number; latestYear: number } | null;
        await openDemoTrend(page, base);
        const later = page.locator("[data-trend-later]");
        if (want === null) await expect(later, what).toHaveCount(0);
        else await expect(later, what).toHaveText(tr(want.earliestYear === want.latestYear ? "notes.laterOne" : "notes.laterMore", { count: count(want.count), year: want.earliestYear }));
        checked += 1;
      }
    }
    // 每個檔至少比到一個案例（檔裡的案例換了、一個都比不到時這裡會紅）。
    expect(checked, `${file}: cases checked`).toBeGreaterThan(0);
    expect(api).toEqual([]);
  });
}

test("golden v5-pair-share on the demo site: every case that can be put on screen (0–5 and 9) — the readout's third line at every year equals the file's shares, the empty year is written out, case 4 is the zero sentence", async ({ page }) => {
  const golden = readGolden("v5-pair-share.json");
  type Side = { key: string; share: number | null; reason: string | null };
  type Year = { year: number; total: number; pairCount: number; sides: Side[] };
  const api = recordApiRequests(page);
  const cases = golden.cases.flatMap((entry, at) => ("error" in entry ? [] : [at]));
  expect(cases).toEqual([0, 1, 2, 3, 4, 5, 9]);
  for (const at of cases) {
    const entry = golden.cases[at]!;
    const { body, journals } = caseCube(golden, entry);
    await page.unrouteAll({ behavior: "wait" });
    await serveDemoCube(page, body);
    const want = entry.expected as Year[];
    const keys = pagePair(entry.keys!);
    const model = expectedModel(body, journals);
    expect(model.years.years, `case ${at}: years`).toEqual(want.map((year) => year.year));
    const query = join(demoJournalQuery(journals), `pair=${keys.join(",")}`);
    if (want.every((year) => year.pairCount === 0)) {
      await openPairs(page, query);
      await expect(page.locator(`[data-trend-pair='${keys.join(",")}'] [data-trend-pair-zero]`), `case ${at}`).toHaveText(
        tr("pairs.zeroSome", { count: journals.length, from: want[0]!.year, to: want.at(-1)!.year }),
      );
      await expect(page.locator("[data-trend-readout]")).toHaveCount(0);
      continue;
    }
    for (const mode of ["", "mode=share"]) {
      await openPairs(page, join(query, mode));
      const readouts = await readoutsByYear(page, model);
      want.forEach((year, index) => {
        const sides = keys.map((key) => year.sides.find((side) => rename(side.key) === key)!);
        const shown = readouts[index]!;
        if (sides.every((side) => side.reason === "empty_year")) {
          expect(shown.text, `case ${at} ${mode} ${year.year}: empty year`).toBe(`${yearText(model, index)}${tr("readout.emptyYear")}`);
          return;
        }
        const [left, right] = sides.map((side) =>
          side.share === null
            ? tr("readout.pairSideEmpty", { topic: spacedName(rename(side.key)) })
            : tr("readout.pairSide", { topic: spacedName(rename(side.key)), share: share1(side.share) }),
        );
        expect(shown.text.endsWith(tr("readout.pairLine", { first: left!, second: right! })), `case ${at} ${mode} ${year.year}: ${shown.text}`).toBe(true);
        // 第一行是那一年；篇數整段比（不用子字串：預期 0 篇時年份裡的 0 也會對上）。原始篇數時篇數是第一行的大數字
        // （那一年＋篇數＋「篇」）；占比時是第二行「同時有兩個主題 N 篇，全部 M 篇」。
        expect(shown.text.startsWith(yearText(model, index)), `case ${at} ${mode} ${year.year}: year`).toBe(true);
        if (mode === "") {
          expect(shown.lines[0], `case ${at} ${mode} ${year.year}: pair count`).toBe(`${yearText(model, index)}${count(year.pairCount)}${tr("readout.unit")}`);
        } else {
          expect(shown.lines[1], `case ${at} ${mode} ${year.year}: pair count`).toBe(tr("readout.pairShareLine", { count: count(year.pairCount), total: count(year.total) }));
        }
      });
    }
  }
  expect(api).toEqual([]);
});

test("golden v5-pair-ranking on the demo site: for cases A–E the list's non-zero rows and counts are the file's expected entries, the rest are 0 and not links, the head has the file's years", async ({ page }) => {
  const golden = readGolden("v5-pair-ranking.json");
  const api = recordApiRequests(page);
  for (const at of [0, 1, 2, 3, 4]) {
    const entry = golden.cases[at]!;
    const { body, journals } = caseCube(golden, entry, true);
    await page.unrouteAll({ behavior: "wait" });
    await serveDemoCube(page, body);
    const want = entry.expected as { years: number[]; entries: { keys: string[]; count: number }[] };
    await openPairs(page, demoJournalQuery(journals));
    const rows = await page.locator("[data-trend-pair-rows] [data-pair]").evaluateAll((items) =>
      items.map((row) => ({ pair: row.getAttribute("data-pair") ?? "", count: (row.lastElementChild?.textContent ?? "").trim(), link: row.querySelector("a") !== null })),
    );
    expect(rows, entry.name).toHaveLength(15);
    const nonZero = want.entries.filter((item) => item.count > 0);
    expect(rows.slice(0, nonZero.length).map((row) => [row.pair, row.count]), entry.name).toEqual(
      nonZero.map((item) => [pagePair(item.keys).join(","), tr("card.papers", { count: count(item.count) })]),
    );
    expect(rows.slice(nonZero.length).every((row) => row.count === "0" && !row.link), entry.name).toBe(true);
    await expect(page.locator("[data-trend-pair-rows] > div").first()).toHaveText(`${tr("pairs.head")}${tr("pairs.years", { from: want.years[0]!, to: want.years.at(-1)! })}`);
  }
  expect(api).toEqual([]);
});
