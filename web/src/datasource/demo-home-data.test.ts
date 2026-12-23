// 示範站首頁的資料（Story 13.1）：manifest 的「本週新增」、標題檔的識別碼、`home.json`、`galaxy.json`。用 repo 裡的
// 範例匯出（e2e/fixtures/demo-preview，假論文）讀，一次改壞一個地方，確認丟出的例外說的就是那個檔的那一欄。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { loadDemoGalaxy, loadDemoHome, loadDemoManifest, loadDemoPaperIndex } from "./static/preview";

const FIXTURE = fileURLToPath(new URL("../../e2e/fixtures/demo-preview/", import.meta.url));

type Json = Record<string, unknown>;

function readFixture(path: string): Json {
  return JSON.parse(readFileSync(`${FIXTURE}${path}`, "utf8")) as Json;
}

/** 假的 fetch：`/preview/<path>` 回範例檔；`change` 可以在回傳前改掉某個檔的內容。 */
function fixtureFetch(change: (path: string, body: Json) => Json = (_path, body) => body): typeof fetch {
  return ((input: RequestInfo | URL) => {
    const path = String(input).replace(/^\/preview\//, "");
    return Promise.resolve(new Response(JSON.stringify(change(path, readFixture(path))), { status: 200 }));
  }) as typeof fetch;
}

/** 改掉一個檔的內容。 */
const changed = (file: string, change: (body: Json) => Json) => fixtureFetch((path, body) => (path.endsWith(file) ? change(body) : body));

/** 換掉一欄的第一個值。 */
const cell = (field: string, value: unknown) => (body: Json) => ({ ...body, [field]: [value, ...(body[field] as unknown[]).slice(1)] });

async function loadGalaxy(fetchImpl: typeof fetch) {
  const manifest = await loadDemoManifest(fetchImpl);
  return loadDemoGalaxy(manifest, await loadDemoHome(manifest, fetchImpl), fetchImpl);
}

async function loadIndex(fetchImpl: typeof fetch) {
  return loadDemoPaperIndex(await loadDemoManifest(fetchImpl), fetchImpl);
}

describe("demo home data", () => {
  it("reads the number of papers added this week from the manifest", async () => {
    const isNew = readFixture("2-1/papers-index.json").is_new_this_week as boolean[];
    const expected = isNew.filter(Boolean).length;
    expect(expected).toBeGreaterThan(0);
    expect((await loadDemoManifest(fixtureFetch())).summary.newThisWeekCount).toBe(expected);
    const without = changed("manifest.json", (body) => ({ ...body, summary: { ...(body.summary as Json), new_this_week_count: undefined } }));
    await expect(loadDemoManifest(without)).rejects.toThrow("summary.new_this_week_count");
  });

  it("rejects titles whose ids are not the same rows as the index", async () => {
    const swapped = changed("titles.json", (body) => {
      const [first, second, ...rest] = body.id as string[];
      return { ...body, id: [second, first, ...rest] };
    });
    await expect(loadIndex(swapped)).rejects.toThrow("2-1/titles.json: id[0]");
    await expect(loadIndex(changed("titles.json", (body) => ({ ...body, id: undefined })))).rejects.toThrow("2-1/titles.json: id");
    await expect(loadIndex(changed("titles.json", (body) => ({ ...body, id: (body.id as string[]).slice(1) })))).rejects.toThrow("2-1/titles.json: id");
  });

  it("reads every tracked journal in arm order", async () => {
    const home = await loadDemoHome(await loadDemoManifest(fixtureFetch()), fixtureFetch());
    expect(home.exportId).toBe("2-1");
    expect(home.journals.map((journal) => journal.shortName)).toEqual(
      ["MISQ", "DSS", "ISR", "JSIS", "JMIS", "TEM", "I&M", "JAIS", "EJIS", "I&O", "ISJ", "PMJ", "JIT", "DATABASE"],
    );
    expect(home.journals[0]).toEqual({ key: "misq", shortName: "MISQ", name: "MIS Quarterly" });
  });

  it("reads one star per paper, in the same rows as the index", async () => {
    const manifest = await loadDemoManifest(fixtureFetch());
    const home = await loadDemoHome(manifest, fixtureFetch());
    const galaxy = await loadDemoGalaxy(manifest, home, fixtureFetch());
    const { rows } = await loadDemoPaperIndex(manifest, fixtureFetch());
    expect(galaxy.year).toEqual(rows.map((row) => row.year));
    expect(galaxy.hasAbstract).toEqual(rows.map((row) => row.hasAbstract));
    expect(galaxy.journal.map((position) => (position === null ? null : home.journals[position]!.key))).toEqual(rows.map((row) => row.journal));
    expect(galaxy.citedByCount).toEqual(readFixture("2-1/galaxy.json").cited_by_count);
  });

  it("keeps unknown values as null and real counts as they are", async () => {
    // 範例的被引用次數都是 0：第一篇三欄都放空值、第二篇放 57 次。空值不可以變成 0（畫面要分「0 次」和「沒有資料」）。
    const edited = changed("galaxy.json", (body) => {
      const nulls = cell("journal", null)(cell("year", null)(body));
      return { ...nulls, cited_by_count: [null, 57, ...(body.cited_by_count as unknown[]).slice(2)] };
    });
    const galaxy = await loadGalaxy(edited);
    expect([galaxy.journal[0], galaxy.year[0], galaxy.citedByCount[0]]).toEqual([null, null, null]);
    expect(galaxy.citedByCount.slice(1, 3)).toEqual([57, 0]);
  });

  it.each([
    ["a different export", "galaxy.json", (body: Json) => ({ ...body, export_id: "2-2" }), "galaxy.json: export_id"],
    ["a different snapshot", "home.json", (body: Json) => ({ ...body, snapshot: { number: 3, as_of: "2026-11-16T03:00:00Z" } }), "home.json: snapshot"],
    ["a row count other than the manifest's", "galaxy.json", (body: Json) => ({ ...body, year: (body.year as unknown[]).slice(1) }), "galaxy.json: year"],
    ["a journal position outside the list", "galaxy.json", cell("journal", 14), "galaxy.json: journal[0]"],
    ["a negative citation count", "galaxy.json", cell("cited_by_count", -1), "galaxy.json: cited_by_count[0]"],
    ["a flag that is not a boolean", "galaxy.json", cell("has_abstract", 1), "galaxy.json: has_abstract[0]"],
    ["journals out of arm order", "home.json", (body: Json) => ({ ...body, journals: [...(body.journals as Json[])].reverse() }), "home.json: journals[0].arm_order"],
    ["a journal listed twice", "home.json", (body: Json) => ({ ...body, journals: (body.journals as Json[]).map((item) => ({ ...item, key: "misq" })) }), "home.json: journals"],
  ])("rejects %s", async (_name, file, change, message) => {
    await expect(loadGalaxy(changed(file, change))).rejects.toThrow(message);
  });

  it("rejects a journal list from another export, even when it has as many journals", async () => {
    // 下一次匯出（2-2）的期刊一樣多、順序不同：位置都在範圍內，配錯了也看不出來，所以看是哪一次匯出的。
    const manifest = await loadDemoManifest(fixtureFetch());
    const home = await loadDemoHome(manifest, fixtureFetch());
    const later = { ...home, exportId: "2-2", journals: [...home.journals].reverse() };
    await expect(loadDemoGalaxy(manifest, later, fixtureFetch())).rejects.toThrow("2-2/home.json: export_id");
  });

  it("rejects a manifest that does not list the home files", async () => {
    for (const name of ["home.json", "galaxy.json"]) {
      const unlisted = changed("manifest.json", (body) => ({ ...body, files: (body.files as Json[]).filter((file) => file.path !== `2-1/${name}`) }));
      await expect(loadGalaxy(unlisted)).rejects.toThrow(`files: ${name}`);
    }
  });
});
