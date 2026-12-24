// 成員版與示範站跑同一批趨勢答案檔（Story 9.1；Kevin 2026-11-14 要求）：每個答案檔的每個案例跑兩次，一次經成員版的
// 資料來源層（模擬 GET /api/v1/cube），一次經示範站的資料來源層（模擬 preview/ 的 manifest、cube.json、taxonomy.json）；
// 兩次的結果都和預期完全相等（深度比對、不容許誤差），彼此也完全相等。案例的 as_of 放在快照的截至時間裡。
import { afterEach, describe, expect, it, vi } from "vitest";

import { runCase, trendScenarios, type TrendScenario } from "../stats/trend-golden";
import { datasource as member } from "./api";
import { loadDemoCoverage, loadDemoManifest } from "./static/preview";
import type { Cube } from "./types";

const EXPORT_ID = "1-1";

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
}

async function viaMember(scenario: TrendScenario, asOf: string): Promise<Cube> {
  const body = { rows: scenario.rows, params: scenario.params, snapshot: { number: 1, as_of: asOf } };
  const fetchMock = vi.fn().mockResolvedValueOnce(json(body));
  vi.stubGlobal("fetch", fetchMock);
  const result = await member.papers!.cube();
  expect(String(fetchMock.mock.calls[0]![0])).toMatch(/\/api\/v1\/cube$/);
  if (result.kind !== "found") throw new Error("member cube not found");
  return result.cube;
}

async function viaDemo(scenario: TrendScenario, asOf: string): Promise<Cube> {
  const snapshot = { number: 1, as_of: asOf };
  const files: Record<string, unknown> = {
    "manifest.json": {
      export_id: EXPORT_ID,
      snapshot,
      client_config: { paper_list_page_size: 50 },
      files: [{ path: `${EXPORT_ID}/cube.json` }, { path: `${EXPORT_ID}/taxonomy.json` }],
      summary: { paper_count: 0, with_abstract_count: 0, full_content_count: 0, new_this_week_count: 0 },
    },
    [`${EXPORT_ID}/cube.json`]: { export_id: EXPORT_ID, snapshot, rows: scenario.rows, params: scenario.params },
    [`${EXPORT_ID}/taxonomy.json`]: { export_id: EXPORT_ID, snapshot, names: { journals: [], topics: [], methods: [] } },
  };
  const fetchImpl = (async (input: RequestInfo | URL) => {
    const path = String(input).replace(/^\/preview\//, "");
    if (!(path in files)) return new Response(null, { status: 404 });
    return json(files[path]);
  }) as typeof fetch;
  const manifest = await loadDemoManifest(fetchImpl);
  return (await loadDemoCoverage(manifest, fetchImpl)).cube;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

const scenarios = trendScenarios();

describe("trend scenarios through both data sources", () => {
  it("has the 23 scenario files", () => {
    expect(scenarios).toHaveLength(23);
  });

  for (const scenario of scenarios) {
    for (const item of scenario.cases) {
      it(`${scenario.file}: ${item.name}`, async () => {
        const memberCube = await viaMember(scenario, item.as_of);
        const demoCube = await viaDemo(scenario, item.as_of);
        const fromMember = runCase(scenario, item, memberCube.rows, memberCube.params, memberCube.snapshot!.as_of);
        const fromDemo = runCase(scenario, item, demoCube.rows, demoCube.params, demoCube.snapshot!.as_of);
        expect(fromMember).toStrictEqual(item.expected);
        expect(fromDemo).toStrictEqual(item.expected);
        expect(fromDemo).toStrictEqual(fromMember);
      });
    }
  }
});
