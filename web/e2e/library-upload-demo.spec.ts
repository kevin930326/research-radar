// 示範站沒有 Story 6.11 的成員功能（審查 T14）：經過示範站外框（routes/demo.tsx）的實際頁面——論文清單 /papers、論文頁——
// 沒有首頁的上傳區、我的文獻庫的篩選與右欄、「上傳或匯入」，也不發任何 API 請求。示範站的 /（「找不到這一頁」，不經過示範站外框）
// 在 library-upload.spec.ts 測。示範站既有的測試不動，這一份是另外加的。
import { DEMO_PAPER_PAGES, SITES } from "./pages.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";

const demo = SITES.find((site) => site.name === "demo")!;
const MEMBER_ONLY = [
  "[data-home-drop]",
  "[data-library-filters]",
  "[data-library-via]",
  "[data-library-toggle]",
  "[data-library-rail]",
  "[data-library-storage]",
  "[data-library-upload]",
  "[data-library-awaiting]",
  "[data-upload-entry]",
].join(", ");

test("demo pages through the demo frame: no upload zone, library filters, rail or 'upload or import'; no API request", async ({ page }) => {
  const api: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) api.push(request.url());
  });
  const uploadOrImport = TEXT["library:library.rail.upload"]!;
  const dropText = TEXT["home:home.library.drop"]!;

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(`${demo.baseURL}/papers`);
  // 清單讀到了（示範站讀 preview/ 的靜態檔）。
  await expect(page.locator("[data-paper-rows] > li").first()).toBeVisible();
  await expect(page.locator(MEMBER_ONLY)).toHaveCount(0);
  await expect(page.locator("main")).not.toContainText(uploadOrImport);
  await expect(page.locator("main")).not.toContainText(dropText);

  await page.goto(`${demo.baseURL}${DEMO_PAPER_PAGES[0]!}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.locator(MEMBER_ONLY)).toHaveCount(0);
  await expect(page.locator("main")).not.toContainText(uploadOrImport);

  // 手機寬度也一樣。
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`${demo.baseURL}/papers`);
  await expect(page.locator("[data-paper-rows] > li").first()).toBeVisible();
  await expect(page.locator(MEMBER_ONLY)).toHaveCount(0);

  // 同步點：從頁面發一個已知的請求、等它出現；在它之前發出的請求都已經記下來。
  await Promise.all([
    page.waitForRequest((request) => new URL(request.url()).pathname === "/__sync-point"),
    page.evaluate(() => void fetch("/__sync-point").catch(() => undefined)),
  ]);
  expect(api).toEqual([]);
});
