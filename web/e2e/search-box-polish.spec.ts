// 搜尋框的兩個小修（Kevin 2026-12-04），找論文與系統首頁用同一個搜尋框，兩頁都看：
// - 決定 15 乙：清空鈕滑過時的底色，設計稿那個 32px 的圓有 10% 的底色（search.html 第 48 行 rgba(239,234,224,0.1)，代幣 clear-button-hover）。
// - 決定 17 甲：最多打 500 字（config/retrieval.yaml 的 query_max_length）：打不進第 501 個字，一次貼上更長的字也只留前 500 個字，
//   不會送出一定被拒（422）的查詢。網址帶進來超過 500 字的 q 不受影響，那條在 search-query.spec.ts（被拒時顯示沒有載入成功）。
import type { Page } from "@playwright/test";

import { QUERY_MAX_LENGTH } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const DESKTOP = { width: 1280, height: 900 };

/** 固定文字（expected 的 JSON）；沒有這個鍵就是測試寫錯。 */
function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

const box = (page: Page) => page.getByRole("textbox", { name: text("search:search.box.label") });
const clearButton = (page: Page) => page.getByRole("button", { name: text("search:search.box.clear") });

/** 送出之後的網址：找論文頁，q 是這串字。 */
const searchedFor = (query: string) => (url: URL) => url.pathname === "/search" && url.searchParams.get("q") === query;

test.describe("search box: at most 500 characters (decision 17)", () => {
  for (const path of ["/search", "/"]) {
    test(`${path}: the 501st character cannot be typed`, async ({ page, apiMock }) => {
      const full = "a".repeat(QUERY_MAX_LENGTH);
      await page.setViewportSize(DESKTOP);
      await page.goto(`${member.baseURL}${path}`);
      const input = box(page);
      await expect(input).toHaveAttribute("maxlength", String(QUERY_MAX_LENGTH));
      await input.fill(full);
      await expect(input).toHaveValue(full);
      // 打滿 500 個字之後，在最後面再打一個字：打不進去。
      await input.press("End");
      await page.keyboard.type("b");
      await expect(input).toHaveValue(full);
      // 送出的是這 500 個字，沒有被拒。
      const before = apiMock.requests.length;
      await input.press("Enter");
      await expect(page).toHaveURL(searchedFor(full));
      await expect
        .poll(() => apiMock.requests.slice(before).some((request) => new URL(request.path, member.baseURL).searchParams.get("q") === full))
        .toBe(true);
      // 替身照「標題含這個詞」篩，這串字找不到：等到「找不到相關的論文」出來（載入完了），而且不是錯誤。
      await expect(page.locator("[data-state='none']")).toBeVisible();
      await expect(page.locator("[data-state='error']")).toHaveCount(0);
    });

    test(`${path}: pasting more than 500 characters keeps only the first 500`, async ({ page }) => {
      const full = "c".repeat(QUERY_MAX_LENGTH);
      await page.setViewportSize(DESKTOP);
      await page.goto(`${member.baseURL}${path}`);
      const input = box(page);
      await input.click();
      // 一次插入一整段 502 個字（和貼上一樣走瀏覽器的文字輸入）：只留前 500 個字。
      await page.keyboard.insertText(`${full}de`);
      await expect(input).toHaveValue(full);
      await input.press("Enter");
      await expect(page).toHaveURL(searchedFor(full));
      // 替身照「標題含這個詞」篩，這串字找不到：等到「找不到相關的論文」出來（載入完了），而且不是錯誤。
      await expect(page.locator("[data-state='none']")).toBeVisible();
      await expect(page.locator("[data-state='error']")).toHaveCount(0);
    });
  }
});

test.describe("search box: the clear button's hover circle (decision 15)", () => {
  for (const path of ["/search", "/"]) {
    test(`${path}: hovering the clear button gives its 32px circle the 10% warm white background; leaving takes it away`, async ({ page }) => {
      await page.setViewportSize(DESKTOP);
      await page.goto(`${member.baseURL}${path}`);
      await box(page).fill("trust");
      const button = clearButton(page);
      const circle = button.locator("[data-search-clear-circle]");
      const size = (element: Element) => [element.getBoundingClientRect().width, element.getBoundingClientRect().height];
      const background = () => circle.evaluate((element) => getComputedStyle(element).backgroundColor);
      const iconColor = () => button.evaluate((element) => getComputedStyle(element).color);
      // 按鈕本身 44×44（ADR-0037）、是圓的（焦點框跟著是圓的）；裡面是設計稿 button.qx 那個 32×32 的圓。
      expect(await button.evaluate(size)).toEqual([44, 44]);
      expect(await circle.evaluate(size)).toEqual([32, 32]);
      for (const element of [button, circle]) {
        expect(await element.evaluate((node) => Number.parseFloat(getComputedStyle(node).borderTopLeftRadius))).toBeGreaterThanOrEqual(16);
      }
      expect(await background()).toBe("rgba(0, 0, 0, 0)");
      const restingIcon = await iconColor();
      await button.hover();
      await expect.poll(background).toBe("rgba(239, 234, 224, 0.1)");
      // 圖示照舊變亮（text-secondary → text-primary）。
      await expect.poll(iconColor).toBe("rgb(239, 234, 224)");
      expect(restingIcon).not.toBe("rgb(239, 234, 224)");
      await page.mouse.move(0, 0);
      await expect.poll(background).toBe("rgba(0, 0, 0, 0)");
    });
  }
});
