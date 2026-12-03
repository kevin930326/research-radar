// 搜尋框清空鈕滑過時的底色（Kevin 2026-12-04 決定 15 乙）：設計稿那個 32px 的圓有 10% 的底色
// （search.html 第 48 行 rgba(239,234,224,0.1)，代幣 clear-button-hover）。找論文與系統首頁用同一個搜尋框，兩頁都看。
import type { Page } from "@playwright/test";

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
