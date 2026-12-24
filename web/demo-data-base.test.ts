// 示範站的資料檔放在哪個路徑（`VITE_DEMO_DATA_BASE`、ADR-0086）：判斷的規則，以及真的建置出來的程式讀哪裡。
import { fileURLToPath } from "node:url";

import { build, type Rolldown } from "vite";
import { afterEach, describe, expect, it, vi } from "vitest";

import { resolveDemoDataBase } from "./build-target.ts";

const here = (relative: string): string => fileURLToPath(new URL(relative, import.meta.url));

afterEach(() => vi.unstubAllEnvs());

/** 用專案的 vite.config.ts 只建示範站的資料來源（不寫檔），回產出的程式。 */
async function buildDataSource(dataBase: string | undefined): Promise<string> {
  vi.stubEnv("VITE_BUILD_TARGET", "demo");
  vi.stubEnv("VITE_DEMO_DATA_BASE", dataBase);
  const result = (await build({
    root: here("."),
    configFile: here("./vite.config.ts"),
    logLevel: "silent",
    build: {
      write: false,
      rolldownOptions: { input: here("./src/datasource/static/index.ts"), preserveEntrySignatures: "strict" },
    },
  })) as Rolldown.RolldownOutput;
  return result.output.map((file) => (file.type === "chunk" ? file.code : "")).join("\n");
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

describe("the demo build", () => {
  it.each([
    { given: "/data/", reads: "/data/", never: "/preview/" },
    { given: undefined, reads: "/preview/", never: "/data/" },
  ])("reads $reads when the variable is $given", async ({ given, reads, never }) => {
    const code = await buildDataSource(given);

    expect(code).toContain(reads);
    expect(code).not.toContain(never);
  });

  it("fails on any other path", async () => {
    await expect(buildDataSource("/other/")).rejects.toThrow("VITE_DEMO_DATA_BASE");
  });
});
