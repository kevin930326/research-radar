// 「換人途中」全站只有一個判斷（memberSwapInProgress，routes/upload-session.ts；Kevin 2026-12-21 決定、ADR-0055 補記）：
// 快取裡的「我是誰」不是路由的這一位就停讀，暫時沒有也算。首頁、找論文、我的文獻庫、問答頁各兩條：
// 1. 不會誤停：第一次進頁與重新整理都讀得到內容，沒有停在骨架。
// 2. 換人途中快取被清掉、還沒寫回「我是誰」的那一段（問了一次問不到），不再用上一位的身分讀；問到之後換成現在的人。
// 後端是 api-mock.ts 的替身，資料全是假的。
import type { Page } from "@playwright/test";

import { EXPECTED_MEMBER_HEADER, MEMBERS, gate, type ApiMockState } from "./api-mock.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { qaRecords } from "./qa-mock.ts";

const member = SITES[0]!;
const A = MEMBERS[0]!;
const B = MEMBERS[1]!;

interface PausedPage {
  name: string;
  path: string;
  /** 這一頁一打開就讀的成員專屬資料（第 2 條讓它第一次回 409，換人流程從這裡開始）。 */
  read: string;
  /** 讀到成員專屬資料之後才有的東西。 */
  content: (page: Page) => ReturnType<Page["locator"]>;
  prepare?: (state: ApiMockState) => void;
}

const PAGES: PausedPage[] = [
  { name: "home", path: "/", read: "/api/v1/library", content: (page) => page.locator("[data-home-block=library] [data-library-row]") },
  { name: "search", path: "/search?q=trust", read: "/api/v1/papers", content: (page) => page.locator("[data-paper-row]") },
  { name: "my library", path: "/library", read: "/api/v1/library", content: (page) => page.locator("[data-library-row]") },
  {
    name: "qa",
    path: "/qa",
    read: "/api/v1/qa/history",
    content: (page) => page.locator("[data-qa-record]"),
    prepare: (state) => {
      state.qa.records[A.member_id] = qaRecords("few");
      state.qa.records[B.member_id] = qaRecords("few");
    },
  },
];

const loading = (page: Page) => page.locator("main [data-state=loading], main [aria-busy=true]");

/** 同步點：從頁面發一個已知的請求、等它出現；在它之前發出的請求都已經記下來。 */
async function syncPoint(page: Page) {
  await Promise.all([
    page.waitForRequest((request) => new URL(request.url()).pathname === "/__sync-point"),
    page.evaluate(() => void fetch("/__sync-point").catch(() => undefined)),
  ]);
}

for (const entry of PAGES) {
  test(`${entry.name}: the first visit and a reload read the member's data and never stay paused on the skeleton`, async ({ page, apiMock: state }) => {
    entry.prepare?.(state);
    await page.goto(`${member.baseURL}${entry.path}`);
    await expect(entry.content(page).first()).toBeVisible();
    await expect(loading(page)).toHaveCount(0);
    await page.reload();
    await expect(entry.content(page).first()).toBeVisible();
    await expect(loading(page)).toHaveCount(0);
  });

  test(`${entry.name}: during a member swap, while the cache has no 'who am I', nothing is read as the previous member; then the page is the new member's`, async ({ page, apiMock: state }) => {
    entry.prepare?.(state);
    // B 的文獻庫也有論文（換完看得到內容）。
    state.libraries[B.member_id] = structuredClone(state.libraries[A.member_id]!);
    const [held, release] = gate();
    /** 帶預期成員的請求，照發出的順序：「成員 ID 路徑」。 */
    const readers: string[] = [];
    let asked = 0;
    /** 快取清掉之前（這時只有 A）讀了幾次。 */
    let asA = 0;
    page.on("request", (request) => {
      const reader = request.headers()[EXPECTED_MEMBER_HEADER];
      if (reader !== undefined) readers.push(`${reader} ${new URL(request.url()).pathname}`);
    });
    // 進頁之後換成 B 登入：第一次「我是誰」是 A；換人流程那一次問不到（快取清掉、沒有寫回）；重跑路由的那一次卡住。
    await page.route("**/api/v1/me", async (route) => {
      asked += 1;
      if (asked !== 2) return route.fallback();
      state.meGate = held;
      asA = readers.length;
      await route.fulfill({ status: 500, contentType: "application/problem+json", body: JSON.stringify({ type: "about:blank", title: "Internal Server Error", status: 500, code: "internal_error" }) });
    });
    let refused = false;
    await page.route(
      (url) => url.pathname === entry.read,
      async (route) => {
        if (refused) return route.fallback();
        refused = true;
        state.member = B;
        await route.fulfill({ status: 409, contentType: "application/problem+json", body: JSON.stringify({ type: "about:blank", title: "Conflict", status: 409, code: "member_changed" }) });
      },
    );
    await page.goto(`${member.baseURL}${entry.path}`);
    await expect.poll(() => asked).toBe(3);
    // 路由還是 A、快取裡沒有「我是誰」：頁面重新掛上了，但是不讀、不露出 A 的資料。導覽列的小圓點自己讀「我的狀態」不算：
    // 它不看換人判斷，回 409 時安靜地停、不畫東西（Kevin 2026-12-19 決定 11）；問答頁上它不讀，那裡讀的是問答頁自己的。
    await expect(entry.content(page)).toHaveCount(0);
    await syncPoint(page);
    expect(asA).toBeGreaterThan(0);
    const byNavigation = `${A.member_id} /api/v1/me/status`;
    expect(readers.slice(asA).filter((reader) => entry.name === "qa" || reader !== byNavigation)).toEqual([]);
    expect(asked).toBe(3);
    state.meGate = null;
    release();
    await expect(entry.content(page).first()).toBeVisible();
    await expect(loading(page)).toHaveCount(0);
    expect(readers).toContain(`${B.member_id} ${entry.read}`);
  });
}
