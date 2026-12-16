// 示範站的建置結果沒有問答（Story 5.4；TASK 第 15 組）：路由、讀寫的路徑、畫面上的記號都沒有。畫面上的字兩站共用同一份
// i18n，不能當記號。每個記號先確認成員版真的有，才證明「示範站沒有」不是因為記號寫錯（同 build-output.spec.ts）。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const WEB_ROOT = fileURLToPath(new URL("../", import.meta.url));
const MARKS = [
  // 路由（`/qa` 前後是引號，不會對到別的字）。
  /["'`]\/qa["'`]/,
  /["'`]\/?me\/status["'`?]|\/me\/status/,
  // 讀串流、說明關掉的記號。
  /text\/event-stream/,
  /research-radar:qa-note-closed/,
  // 畫面的記號。
  /data-qa-composer/,
  /data-qa-answer/,
  /data-qa-no-abstract/,
];

function jsText(outDir: string): string {
  const assets = `${WEB_ROOT}${outDir}/assets/`;
  return readdirSync(assets)
    .filter((name) => name.endsWith(".js"))
    .map((name) => readFileSync(`${assets}${name}`, "utf-8"))
    .join("\n");
}

test("demo build has no question answering", ({ browserName }) => {
  test.skip(browserName !== "chromium", "build output is checked once");
  const member = jsText("dist");
  const demo = jsText("dist-demo");
  for (const mark of MARKS) {
    // 比對結果用 true／false，失敗時不印出整包程式。
    expect(mark.test(member), `member build has ${mark}`).toBe(true);
    expect(mark.test(demo), `demo build has ${mark}`).toBe(false);
  }
});

test("/qa on the demo site is the not found page and sends nothing", async ({ page }) => {
  const demo = SITES.find((site) => site.name === "demo")!;
  const api: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) api.push(request.url());
  });
  await page.goto(`${demo.baseURL}/qa`);
  await expect(page.locator("main h1")).toHaveText(TEXT["common:states.notFound.message"]!);
  await expect(page.locator("textarea")).toHaveCount(0);
  expect(api).toEqual([]);
});
