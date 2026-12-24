// 示範站的品牌連到首頁（Story 13.4），不是「目前頁」的標示（epic-9f PR 2；main 的 epic-9e 審查留下的 D2）：
// 整頁看得到的連結裡，帶 aria-current="page" 的剛好一個，而且是導覽連結。桌機看導覽列，手機看打開的選單。
// 品牌仍是站內連結：點了不重新載入整頁，手機選單會關上。
// 成員版的品牌不受影響（home.spec.ts 有測）。
// ESLint 不准 e2e 字串裡有中文，所以測試標題寫英文。
import { expect, test } from "./fixtures.ts";
import { DEMO, DESKTOP, PHONE, tr } from "./trend-helpers.ts";

const MENU = tr("nav.menu.open", {}, "nav");
const PAGES = [
  { path: "/papers", link: tr("demo.header.papers", {}, "demo") },
  { path: "/trend", link: tr("demo.header.trend", {}, "demo") },
] as const;

for (const { path, link } of PAGES) {
  for (const [where, size] of [
    ["nav bar", DESKTOP],
    ["open phone menu", PHONE],
  ] as const) {
    test(`demo ${path}, ${where}: the nav link is the only visible link marked as the current page, the brand is not`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.goto(`${DEMO.baseURL}${path}`);
      let container = page.locator("header");
      if (size === PHONE) {
        await page.getByRole("button", { name: MENU }).click();
        container = page.getByRole("dialog", { name: MENU });
      }
      const brand = container.locator("a[data-brand]");
      await expect(brand).toBeVisible();
      await expect(brand).toHaveAttribute("href", "/");
      await expect(container.getByRole("link", { name: link, exact: true })).toHaveAttribute("aria-current", "page");

      const current = page.locator("a[aria-current='page']").filter({ visible: true });
      await expect(current).toHaveCount(1);
      await expect(current).toHaveText(link);
      // 手機選單打開時導覽列的品牌還在後面：兩個品牌都不能帶。
      await expect(page.locator("a[data-brand][aria-current]")).toHaveCount(0);
    });
  }
}

for (const [where, size] of [
  ["nav bar", DESKTOP],
  ["open phone menu", PHONE],
] as const) {
  test(`demo brand, ${where}: from /trend it goes to the home page without loading the page again, and the phone menu closes`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.goto(`${DEMO.baseURL}/trend`);
    let container = page.locator("header");
    if (size === PHONE) {
      await page.getByRole("button", { name: MENU }).click();
      container = page.getByRole("dialog", { name: MENU });
    }
    // 整頁重新載入的話這個標記會不見。
    await page.evaluate(() => document.documentElement.setAttribute("data-same-document", ""));
    await container.locator("a[data-brand]").click();
    await expect(page).toHaveURL(`${DEMO.baseURL}/`);
    await expect(page.locator("main h1")).toHaveText(tr("demo.home.title", {}, "demo"));
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(page.locator("html")).toHaveAttribute("data-same-document", "");
    // 從首頁再站內換到論文清單：品牌一樣不標成目前頁（先等導覽連結標好，畫面才真的更新完；手機時它看不到但在）。
    await page.locator("[data-readout='total']").getByRole("link").click();
    await expect(page.locator("header nav a", { hasText: PAGES[0].link })).toHaveAttribute("aria-current", "page");
    await expect(page.locator("header a[data-brand]")).not.toHaveAttribute("aria-current");
  });
}
