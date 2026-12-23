// 「換人途中」全站只有一個判斷（memberSwapInProgress，routes/upload-session.ts；Kevin 2026-12-21 決定、ADR-0055 補記）：
// 快取裡的「我是誰」不是路由的這一位就停讀，暫時沒有也算。首頁、找論文、我的文獻庫、問答頁各三條：
// 1. 不會誤停：第一次進頁與重新整理都讀得到內容，沒有停在骨架。
// 2. 換人途中快取被清掉、還沒寫回「我是誰」的那一段（問了一次問不到），不再用上一位的身分讀；問到之後換成現在的人。
// 3. 同一段剛好離線：恢復連線後自己接著問、畫出現在這一位的頁面，不會停在骨架。
// 另外一條：換完之後，現在這一位在問答頁自己打開的紀錄，登出後的登入頁記得回去。
// 後端是 api-mock.ts 的替身，資料全是假的。
import type { Page, Route } from "@playwright/test";

import { EXPECTED_MEMBER_HEADER, MEMBERS, gate, type ApiMockState } from "./api-mock.ts";
import { MEMBER_CHANNEL } from "../src/routes/member-channel.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { qaRecords } from "./qa-mock.ts";

const member = SITES[0]!;
const A = MEMBERS[0]!;
const B = MEMBERS[1]!;

interface PausedPage {
  name: string;
  path: string;
  /** 這一頁一打開就讀的成員專屬資料。 */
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

/** 另一個分頁登出或換人登入時送來的提示（routes/member-broadcast.ts；訊息的內容不看）。 */
const hint = (page: Page) =>
  page.evaluate((name) => {
    const channel = new BroadcastChannel(name);
    channel.postMessage("");
    channel.close();
  }, MEMBER_CHANNEL);

const failed = (route: Route) =>
  route.fulfill({ status: 500, contentType: "application/problem+json", body: JSON.stringify({ type: "about:blank", title: "Internal Server Error", status: 500, code: "internal_error" }) });

/** 用 A 的身分讀的（導覽列小圓點自己讀的「我的狀態」不算，見第 2 條）。 */
const readsAsA = (entry: PausedPage, readers: string[]) =>
  readers.filter((reader) => reader.startsWith(A.member_id) && (entry.name === "qa" || reader !== `${A.member_id} /api/v1/me/status`));

/**
 * A 的內容已經在畫面上，另一個分頁換成 B 登入。「我是誰」依序是：進頁（A）、收到提示問到 B、換人流程再問一次（交給 `onSwap`，
 * 問不到：快取清掉、沒有寫回）、重跑路由。`asA()` 是換人流程問的那一刻、清快取之前，已經送出幾個讀取。
 */
async function swapFromContent(page: Page, state: ApiMockState, entry: PausedPage, onSwap: (route: Route) => Promise<void>) {
  entry.prepare?.(state);
  // B 的文獻庫也有論文（換完看得到內容）。
  state.libraries[B.member_id] = structuredClone(state.libraries[A.member_id]!);
  /** 帶預期成員的請求，照發出的順序：「成員 ID 路徑」。 */
  const readers: string[] = [];
  let asked = 0;
  let asA = 0;
  page.on("request", (request) => {
    const reader = request.headers()[EXPECTED_MEMBER_HEADER];
    if (reader !== undefined) readers.push(`${reader} ${new URL(request.url()).pathname}`);
  });
  await page.route("**/api/v1/me", async (route) => {
    asked += 1;
    if (asked !== 3) return route.fallback();
    asA = readers.length;
    await onSwap(route);
  });
  await page.goto(`${member.baseURL}${entry.path}`);
  await expect(entry.content(page).first()).toBeVisible();
  await expect(loading(page)).toHaveCount(0);
  expect(asked).toBe(1);
  expect(readsAsA(entry, readers)).toContain(`${A.member_id} ${entry.read}`);
  state.member = B;
  await hint(page);
  await expect.poll(() => asA).toBeGreaterThan(0);
  return { readers, asA: () => asA, asked: () => asked };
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
    const [held, release] = gate();
    // 換人流程那一次問不到（快取清掉、沒有寫回）；重跑路由的那一次卡住。
    const { readers, asA, asked } = await swapFromContent(page, state, entry, async (route) => {
      state.meGate = held;
      await failed(route);
    });
    await expect.poll(asked).toBe(4);
    // 路由還是 A、快取裡沒有「我是誰」：頁面重新掛上了，但是不讀，剛剛還在畫面上的 A 的資料也不在了。導覽列的小圓點自己讀
    // 「我的狀態」不算：它不看換人判斷，回 409 時安靜地停、不畫東西（Kevin 2026-12-19 決定 11）；問答頁上它不讀，那裡讀的是
    // 問答頁自己的。
    await expect(entry.content(page)).toHaveCount(0);
    await syncPoint(page);
    expect(readsAsA(entry, readers.slice(asA()))).toEqual([]);
    expect(asked()).toBe(4);
    state.meGate = null;
    release();
    await expect(entry.content(page).first()).toBeVisible();
    await expect(loading(page)).toHaveCount(0);
    expect(readers).toContain(`${B.member_id} ${entry.read}`);
  });

  test(`${entry.name}: offline in the middle of a member swap, before 'who am I' is known: back online the page is drawn for the new member by itself`, async ({ page, apiMock: state }) => {
    const offline = page.getByText(TEXT["common:states.offline.message"]!, { exact: true });
    // 換人流程問「我是誰」的那一次剛好斷線：頁面先知道離線了，那一次才失敗；重跑路由的那一次等連線，還沒有送出去。
    const { readers, asA, asked } = await swapFromContent(page, state, entry, async (route) => {
      await page.context().setOffline(true);
      await expect(offline).toBeVisible();
      await route.abort("internetdisconnected");
    });
    await expect(offline).toBeVisible();
    await expect(entry.content(page)).toHaveCount(0);
    await expect(loading(page).first()).toBeVisible();
    expect(asked()).toBe(3);
    await page.context().setOffline(false);
    // 沒有重新整理、沒有按任何東西：自己接著問，畫出 B 的頁面。
    await expect(entry.content(page).first()).toBeVisible();
    await expect(loading(page)).toHaveCount(0);
    await expect(offline).toHaveCount(0);
    expect(readsAsA(entry, readers.slice(asA()))).toEqual([]);
    expect(readers).toContain(`${B.member_id} ${entry.read}`);
  });
}

// 問答頁的網址記著正在看哪一筆：換人途中拿掉的只是上一位的編號，換完之後現在這一位自己的不拿。
test("qa: after a member swap on this page, the new member opens a record and another tab signs out: the login page brings that record back", async ({ page, apiMock: state }) => {
  state.qa.records[A.member_id] = qaRecords("few");
  // 和 A 的編號不同，才看得出是誰的。
  const mine = qaRecords("few").map((record, index) => ({ ...record, id: `5f1e0000-0000-4000-8000-0000000000b${String(index)}` }));
  state.qa.records[B.member_id] = mine;
  await page.goto(`${member.baseURL}/qa?entry=${qaRecords("few")[1]!.id}`);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  state.member = B;
  await hint(page);
  await expect(page.locator(`[data-qa-record="${mine[1]!.id}"]`)).toBeVisible();
  // 上一位的編號拿掉了。
  await expect(page).toHaveURL(`${member.baseURL}/qa`);
  await page.locator(`[data-qa-record="${mine[1]!.id}"] [data-qa-record-open]`).click();
  await expect(page).toHaveURL(`${member.baseURL}/qa?entry=${mine[1]!.id}`);
  await expect(page.locator("[data-qa-answer]")).toBeVisible();
  state.member = null;
  await hint(page);
  await expect(page).toHaveURL(/\/login\?/);
  const search = new URL(page.url()).searchParams;
  expect(search.get("next")).toBe(`/qa?entry=${mine[1]!.id}`);
  expect(search.get("expired")).toBe("true");
});
