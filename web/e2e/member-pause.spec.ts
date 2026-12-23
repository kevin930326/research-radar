// 「換人途中」全站只有一個判斷（memberSwapInProgress，routes/upload-session.ts；Kevin 2026-12-21 決定、ADR-0055 補記）：
// 快取裡的「我是誰」不是路由的這一位就停讀，暫時沒有也算。首頁、找論文、我的文獻庫、問答頁各三條：
// 1. 不會誤停：第一次進頁與重新整理都讀得到內容，沒有停在骨架。
// 2. 換人途中快取被清掉、還沒寫回「我是誰」的那一段（問了一次問不到），不再用上一位的身分讀；問到之後換成現在的人。
// 3. 同一段剛好離線：恢復連線後自己接著問、畫出現在這一位的頁面，不會停在骨架。
// 第 2、3 條的 A、B 用完全不同的書目與紀錄，換完之後驗的是「B 的在、A 的不在」；換人期間沒帶成員標頭的成員專屬讀取也算多讀。
// 另外一條：換完之後，現在這一位在問答頁自己打開的紀錄，登出後的登入頁記得回去。
// 後端是 api-mock.ts 的替身，資料全是假的。
import type { Locator, Page, Route } from "@playwright/test";

import { EXPECTED_MEMBER_HEADER, MEMBERS, gate, libraryOf, type ApiMockState } from "./api-mock.ts";
import { MEMBER_CHANNEL } from "../src/routes/member-channel.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { qaRecords } from "./qa-mock.ts";

const member = SITES[0]!;
const A = MEMBERS[0]!;
const B = MEMBERS[1]!;

/** 各自的文獻庫，沒有一篇相同。四篇的標題都有 trust：找論文兩個人查到的清單一樣，差在哪幾列標「已在文獻庫」。 */
const PAPERS = {
  [A.member_id]: ["38000000-0000-4000-8000-000000000001", "00000000-0000-4000-9000-000000000008"],
  [B.member_id]: ["00000000-0000-4000-9000-000000000011", "00000000-0000-4000-9000-000000000018"],
};

/** 各自的問答紀錄，編號不同（問題一樣，看編號認是誰的）。 */
const RECORDS = {
  [A.member_id]: qaRecords("few"),
  [B.member_id]: qaRecords("few").map((record, index) => ({ ...record, id: `5f1e0000-0000-4000-8000-0000000000b${String(index)}` })),
};

function giveOwnData(state: ApiMockState) {
  for (const { member_id: id } of [A, B]) {
    libraryOf(state, id).items = PAPERS[id]!.map((paper, index) => ({ id: paper, addedAt: `2026-11-0${String(9 - index)}T00:00:00.000Z` }));
    state.qa.records[id] = structuredClone(RECORDS[id]!);
  }
}

const anyOf = (page: Page, ids: string[], selector: (id: string) => string) => page.locator(ids.map(selector).join(", "));

interface PausedPage {
  name: string;
  path: string;
  /** 這一頁一打開就讀的成員專屬資料。 */
  read: string;
  /** 讀到成員專屬資料之後才有的東西。 */
  content: (page: Page) => Locator;
  /** 只有這一位才會有的東西（giveOwnData）。 */
  own: (page: Page, memberId: string) => Locator;
}

const PAGES: PausedPage[] = [
  {
    name: "home",
    path: "/",
    read: "/api/v1/library",
    content: (page) => page.locator("[data-home-block=library] [data-library-row]"),
    own: (page, memberId) => anyOf(page, PAPERS[memberId]!, (id) => `[data-home-block=library] [data-library-row="${id}"]`),
  },
  {
    name: "search",
    path: "/search?q=trust",
    read: "/api/v1/papers",
    content: (page) => page.locator("[data-paper-row]"),
    own: (page, memberId) => anyOf(page, PAPERS[memberId]!, (id) => `[data-paper-row="${id}"] [data-library=added]`),
  },
  {
    name: "my library",
    path: "/library",
    read: "/api/v1/library",
    content: (page) => page.locator("[data-library-row]"),
    own: (page, memberId) => anyOf(page, PAPERS[memberId]!, (id) => `[data-library-row="${id}"]`),
  },
  {
    name: "qa",
    path: "/qa",
    read: "/api/v1/qa/history",
    content: (page) => page.locator("[data-qa-record]"),
    own: (page, memberId) => anyOf(page, RECORDS[memberId]!.map((record) => record.id), (id) => `[data-qa-record="${id}"]`),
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

const MEMBER_PATHS = /^\/api\/v1\/(me\/|library|papers|qa|upload|pdf-files\/|manual-entries\/)/;
/** 是不是成員專屬的讀取（要帶預期成員的）。「本週新增」的篇數（只有 this_week 一個參數）每個人都一樣，本來就不帶，不算。 */
const memberOnly = (url: URL) => MEMBER_PATHS.test(url.pathname) && !(url.pathname === "/api/v1/papers" && url.search === "?this_week=true");
const NOBODY = "no-member-header";

/** 不是用 B 的身分讀的：用 A 的，或沒帶標頭（導覽列小圓點用 A 的身分讀的「我的狀態」不算，見第 2 條）。 */
const readsNotAsB = (entry: PausedPage, readers: string[]) =>
  readers.filter((reader) => !reader.startsWith(B.member_id) && (entry.name === "qa" || reader !== `${A.member_id} /api/v1/me/status`));

/** 畫面上是 `shown` 的東西，另一位的一件都沒有。 */
async function expectOnly(page: Page, entry: PausedPage, shown: string, other: string) {
  await expect(entry.own(page, shown).first()).toBeVisible();
  await expect(entry.own(page, other)).toHaveCount(0);
}

/**
 * A 的內容已經在畫面上，另一個分頁換成 B 登入。「我是誰」依序是：進頁（A）、收到提示問到 B、換人流程再問一次（交給 `onSwap`，
 * 問不到：快取清掉、沒有寫回）、重跑路由。`asA()` 是換人流程問的那一刻、清快取之前，已經送出幾個讀取。
 */
async function swapFromContent(page: Page, state: ApiMockState, entry: PausedPage, onSwap: (route: Route) => Promise<void>) {
  giveOwnData(state);
  /** 帶預期成員的請求，和沒帶的成員專屬請求，照發出的順序：「成員 ID 路徑」。 */
  const readers: string[] = [];
  let asked = 0;
  let asA = 0;
  page.on("request", (request) => {
    const reader = request.headers()[EXPECTED_MEMBER_HEADER];
    const url = new URL(request.url());
    if (reader !== undefined || memberOnly(url)) readers.push(`${reader ?? NOBODY} ${url.pathname}`);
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
  await expectOnly(page, entry, A.member_id, B.member_id);
  expect(asked).toBe(1);
  expect(readsNotAsB(entry, readers)).toContain(`${A.member_id} ${entry.read}`);
  state.member = B;
  await hint(page);
  await expect.poll(() => asA).toBeGreaterThan(0);
  return { readers, asA: () => asA, asked: () => asked };
}

for (const entry of PAGES) {
  test(`${entry.name}: the first visit and a reload read the member's data and never stay paused on the skeleton`, async ({ page, apiMock: state }) => {
    giveOwnData(state);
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
    expect(readsNotAsB(entry, readers.slice(asA()))).toEqual([]);
    expect(asked()).toBe(4);
    state.meGate = null;
    release();
    await expect(entry.content(page).first()).toBeVisible();
    await expect(loading(page)).toHaveCount(0);
    await expectOnly(page, entry, B.member_id, A.member_id);
    expect(readsNotAsB(entry, readers.slice(asA()))).toEqual([]);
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
    await expectOnly(page, entry, B.member_id, A.member_id);
    expect(readsNotAsB(entry, readers.slice(asA()))).toEqual([]);
    expect(readers).toContain(`${B.member_id} ${entry.read}`);
  });
}

// 問答頁的網址記著正在看哪一筆：換人途中拿掉的只是上一位的編號，換完之後現在這一位自己的不拿。
test("qa: after a member swap on this page, the new member opens a record and another tab signs out: the login page brings that record back", async ({ page, apiMock: state }) => {
  giveOwnData(state);
  const mine = RECORDS[B.member_id]!;
  await page.goto(`${member.baseURL}/qa?entry=${RECORDS[A.member_id]![1]!.id}`);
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
