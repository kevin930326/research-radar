// 示範站的資料檔放在哪個路徑（`VITE_DEMO_DATA_BASE`、ADR-0086）：判斷的規則、vite.config.ts 把哪個值交給程式，
// 以及程式真的照那個值去讀。不真的建置（慢）；建置出來的檔由冒煙測試看（deploy/demo-smoke.sh）。
import { fileURLToPath } from "node:url";

import { loadConfigFromFile } from "vite";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type BuildTarget, resolveDemoDataBase } from "./build-target.ts";
import { loadDemoManifest } from "./src/datasource/static/preview.ts";

const CONFIG = fileURLToPath(new URL("./vite.config.ts", import.meta.url));

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

/** 用專案的 vite.config.ts 建置時，`__DEMO_DATA_BASE__` 會被換成哪一段程式碼。 */
async function definedDataBase(target: BuildTarget, dataBase: string | undefined): Promise<unknown> {
  vi.stubEnv("VITE_BUILD_TARGET", target);
  vi.stubEnv("VITE_DEMO_DATA_BASE", dataBase);
  const loaded = await loadConfigFromFile({ command: "build", mode: "production" }, CONFIG, undefined, "silent");
  return loaded?.config.define?.__DEMO_DATA_BASE__;
}

describe("resolveDemoDataBase", () => {
  it.each(["/preview/", "/data/"])("accepts %s", (base) => {
    expect(resolveDemoDataBase(base)).toBe(base);
  });

  it.each([undefined, ""])("uses /preview/ when it is %j", (raw) => {
    expect(resolveDemoDataBase(raw)).toBe("/preview/");
  });

  it.each(["/data", "data/", "/Data/", "/data/ ", "/", "/other/", "//cdn.example/data/", "https://cdn.example/data/"])(
    "rejects %j",
    (raw) => {
      expect(() => resolveDemoDataBase(raw)).toThrow("VITE_DEMO_DATA_BASE");
    },
  );
});

describe("the build config", () => {
  it.each([
    { given: "/data/", reads: "/data/" },
    { given: undefined, reads: "/preview/" },
  ])("makes the demo build read $reads when the variable is $given", async ({ given, reads }) => {
    expect(await definedDataBase("demo", given)).toBe(JSON.stringify(reads));
  });

  it("fails the demo build on any other path", async () => {
    await expect(definedDataBase("demo", "/other/")).rejects.toThrow("VITE_DEMO_DATA_BASE");
  });

  it.each(["/data/", "/other/", undefined])("ignores the variable in the member build: %j", async (given) => {
    expect(await definedDataBase("member", given)).toBe('"/preview/"');
  });
});

describe("the demo data source", () => {
  it.each(["/data/", "/preview/"])("reads from %s and names that path when it fails", async (base) => {
    vi.stubGlobal("__DEMO_DATA_BASE__", base);
    const fetchImpl = vi.fn<typeof fetch>(async () => new Response(null, { status: 503 }));

    await expect(loadDemoManifest(fetchImpl)).rejects.toThrow(`GET ${base}manifest.json: HTTP 503`);
    expect(fetchImpl).toHaveBeenCalledWith(`${base}manifest.json`, expect.anything());
  });
});
