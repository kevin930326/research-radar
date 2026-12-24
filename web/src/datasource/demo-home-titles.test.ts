// 示範站首頁指到星星時的標題（Story 13.4、ADR-0085 決定 8）：標題檔的批次、列數、識別碼任何一個對不上就丟例外
// （畫面當成「標題沒有載入」），絕對不可以把標題配到別顆星上。用 repo 裡的範例匯出（假論文），一次改壞一個地方。
// 另外看 manifest 的年份範圍（首頁的時間軸與「2016 年至今」）。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { loadDemoGalaxy, loadDemoHome, loadDemoManifest, loadDemoPaperIndex, loadDemoTitles } from "./static/preview";

const FIXTURE = fileURLToPath(new URL("../../e2e/fixtures/demo-preview/", import.meta.url));

type Json = Record<string, unknown>;

const readFixture = (path: string) => JSON.parse(readFileSync(`${FIXTURE}${path}`, "utf8")) as Json;

/** 假的 fetch：`/preview/<path>` 回範例檔，檔名是 `file` 的那一個先改過再回。 */
function changed(file = "", change: (body: Json) => Json = (body) => body): typeof fetch {
  return ((input: RequestInfo | URL) => {
    const path = String(input).replace(/^\/preview\//, "");
    const body = readFixture(path);
    return Promise.resolve(new Response(JSON.stringify(path.endsWith(file) && file !== "" ? change(body) : body), { status: 200 }));
  }) as typeof fetch;
}

async function loadTitles(fetchImpl: typeof fetch) {
  return loadDemoTitles(await loadDemoManifest(fetchImpl), fetchImpl);
}

const ids = readFixture("2-1/titles.json").id as string[];

describe("demo home titles", () => {
  it("reads one title per star, in the same rows as the paper index", async () => {
    const manifest = await loadDemoManifest(changed());
    const titles = await loadDemoTitles(manifest, changed());
    const { rows } = await loadDemoPaperIndex(manifest, changed());
    expect(titles.exportId).toBe("2-1");
    expect(titles.id).toEqual(rows.map((row) => row.id));
    expect(titles.title).toEqual(rows.map((row) => row.title));
  });

  it("keeps an empty title empty", async () => {
    const titles = await loadTitles(changed("titles.json", (body) => ({ ...body, titles: ["", ...(body.titles as string[]).slice(1)] })));
    expect(titles.title[0]).toBe("");
    expect(titles.title).toHaveLength(ids.length);
  });

  it.each([
    ["another export", (body: Json) => ({ ...body, export_id: "2-2" }), "titles.json: export_id"],
    ["another snapshot", (body: Json) => ({ ...body, snapshot: { number: 3, as_of: "2026-11-23T03:00:00Z" } }), "titles.json: snapshot"],
    ["one row fewer", (body: Json) => ({ ...body, id: ids.slice(1), titles: (body.titles as string[]).slice(1) }), "titles.json: id"],
    ["one row more", (body: Json) => ({ ...body, id: [...ids, "01a2a4ba-0000-7000-8000-000000000000"], titles: [...(body.titles as string[]), "x"] }), "titles.json: id"],
    ["one title fewer than the ids", (body: Json) => ({ ...body, titles: (body.titles as string[]).slice(1) }), "titles.json: titles"],
    ["an id that is not a UUID", (body: Json) => ({ ...body, id: ["W1", ...ids.slice(1)] }), "titles.json: id[0]"],
    ["an id listed twice", (body: Json) => ({ ...body, id: [ids[1], ...ids.slice(1)] }), "titles.json: id"],
    ["no ids", (body: Json) => ({ ...body, id: undefined }), "titles.json: id"],
    ["a title that is not text", (body: Json) => ({ ...body, titles: [null, ...(body.titles as string[]).slice(1)] }), "titles.json: titles[0]"],
  ])("rejects a title file with %s", async (_name, change, message) => {
    await expect(loadTitles(changed("titles.json", change))).rejects.toThrow(message);
  });

  it("rejects a manifest that does not list the title file", async () => {
    const unlisted = changed("manifest.json", (body) => ({ ...body, files: (body.files as Json[]).filter((file) => file.path !== "2-1/titles.json") }));
    await expect(loadTitles(unlisted)).rejects.toThrow("files: titles.json");
  });
});

describe("year range in the manifest", () => {
  const summary = (values: Json) => changed("manifest.json", (body) => ({ ...body, summary: { ...(body.summary as Json), ...values } }));

  it("reads the first and last publication year", async () => {
    const years = (readFixture("2-1/papers-index.json").year as (number | null)[]).filter((year) => year !== null);
    const { firstYear, lastYear } = (await loadDemoManifest(changed())).summary;
    expect([firstYear, lastYear]).toEqual([Math.min(...years), Math.max(...years)]);
  });

  it.each([
    ["null", null],
    ["missing", undefined],
  ])("has no year range when both are %s", async (_name, value) => {
    const { firstYear, lastYear } = (await loadDemoManifest(summary({ first_year: value, last_year: value }))).summary;
    expect([firstYear, lastYear]).toEqual([null, null]);
  });

  it.each([
    ["starts in year 1", { first_year: 1 }],
    ["starts just before 1900", { first_year: 1899 }],
    ["ends just after 2100", { last_year: 2101 }],
    ["ends in year 99999", { last_year: 99999 }],
  ])("a range that %s counts as none: every page reads the manifest, only the galaxy needs the years", async (_name, values) => {
    const manifest = await loadDemoManifest(summary(values));
    expect([manifest.summary.firstYear, manifest.summary.lastYear]).toEqual([null, null]);
    const home = await loadDemoHome(manifest, changed());
    await expect(loadDemoGalaxy(manifest, home, changed())).rejects.toThrow(/galaxy\.json: year\[\d+\]/);
  });

  it("takes every year from 1900 to 2100", async () => {
    const { firstYear, lastYear } = (await loadDemoManifest(summary({ first_year: 1900, last_year: 2100 }))).summary;
    expect([firstYear, lastYear]).toEqual([1900, 2100]);
  });

  it.each([
    ["a year that is text", { first_year: "2016" }, "summary.first_year"],
    ["only one of the two", { first_year: null }, "summary.last_year"],
    ["the last year before the first", { first_year: 2026, last_year: 2016 }, "summary.last_year"],
    ["year 0", { first_year: 0 }, "summary.first_year"],
  ])("rejects %s", async (_name, values, message) => {
    await expect(loadDemoManifest(summary(values))).rejects.toThrow(message);
  });

  it.each([
    ["before the first year", { first_year: 2023 }],
    ["after the last year", { last_year: 2024 }],
    ["when the manifest has no years", { first_year: null, last_year: null }],
  ])("rejects a star %s: rings and the time axis are drawn from this range", async (_name, values) => {
    const manifest = await loadDemoManifest(summary(values));
    const home = await loadDemoHome(manifest, changed());
    await expect(loadDemoGalaxy(manifest, home, changed())).rejects.toThrow(/galaxy\.json: year\[\d+\]/);
  });
});
