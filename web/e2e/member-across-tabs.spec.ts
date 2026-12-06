// 同一個瀏覽器的另一個分頁登出或換人登入之後，這個分頁不用任何操作就跟上（完整審查 09-H1；routes/member-broadcast.ts；
// ADR-0055 的 2026-12-06 補記）。真的開兩個分頁（同一個瀏覽器 context，共用 cookie 與 BroadcastChannel）；
// 兩頁裝同一份替身狀態（api-mock.ts），替身的「現在登入的人」就是兩頁共用的 cookie。
// 1. 分頁二登出 → 分頁一到登入頁、顯示登入過期、畫面上沒有甲的論文。
// 2. 分頁二換成乙登入 → 分頁一變成乙的文獻庫、沒有甲的列。
// 3. 分頁二用同一位重新登入 → 分頁一「已移出＋復原」那一列還在、沒有多讀一次清單。
// 4. 訊息不帶資料：分頁一另外開一個同名頻道接訊息，內容沒有成員 ID、姓名。
import type { Page, Request } from "@playwright/test";

import { MEMBER_CHANNEL } from "../src/routes/member-channel.ts";
import { LIST_FIXTURES, MEMBERS, gate, installApiMock, libraryOf, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const DESKTOP = { width: 1280, height: 900 };
const A = MEMBERS[0]!;
const B = MEMBERS[1]!;
const LOGIN = TEXT["login:login.button.idle"]!;
const ACCOUNT = TEXT["nav:nav.account.trigger"]!;
const LOGOUT = TEXT["nav:nav.account.logout"]!;
const LIBRARY_TITLE = TEXT["library:library.page.title"]!;

const row = (page: Page, id: string) => page.locator(`[data-library-row="${id}"]`);
const libraryRows = (page: Page) => page.locator("[data-library-row]");

async function openLibrary(page: Page): Promise<void> {
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/library`);
  await expect(page.locator("h1")).toHaveText(LIBRARY_TITLE);
}

/** 第二個分頁：同一個 context（同一份 cookie、同一個瀏覽器的 BroadcastChannel），裝同一份替身狀態。 */
async function secondTab(page: Page, state: ApiMockState): Promise<Page> {
  const other = await page.context().newPage();
  await installApiMock(other, state);
  await other.setViewportSize(DESKTOP);
  return other;
}

/** 在這個分頁用 `who` 登入（測試用的 ?member=）。 */
async function signIn(page: Page, who: { member_id: string }): Promise<void> {
  await page.goto(`${member.baseURL}/login?member=${who.member_id}`);
  await page.getByRole("button", { name: LOGIN }).click();
  await expect(page).toHaveURL(`${member.baseURL}/`);
}

/** 在這個分頁從帳號選單登出。 */
async function logOut(page: Page): Promise<void> {
  await page.goto(`${member.baseURL}/notice`);
  await page.getByRole("button", { name: ACCOUNT }).click();
  await page.getByRole("menuitem", { name: LOGOUT }).click();
  await expect(page).toHaveURL(`${member.baseURL}/login`);
}

test.describe("another tab of the same browser signs out or switches member (09-H1)", () => {
  test("tab two signs out: tab one goes to the login page saying the sign-in expired, with none of A's papers", async ({ page, apiMock: state }) => {
    const mine = state.libraryIds;
    await openLibrary(page);
    await expect(row(page, mine[0]!)).toBeVisible();
    const other = await secondTab(page, state);
    await logOut(other);
    // 分頁一沒有任何操作（沒有切回視窗、沒有換頁）。
    await expect(page).toHaveURL(/\/login\?/);
    const url = new URL(page.url());
    expect(url.pathname).toBe("/login");
    expect(url.searchParams.get("next")).toBe("/library");
    expect(url.searchParams.get("expired")).toBe("true");
    await expect(page.locator("[data-login-note='expired']")).toBeVisible();
    await expect(libraryRows(page)).toHaveCount(0);
    for (const id of mine) {
      const title = LIST_FIXTURES.rows.find((entry) => entry.row.id === id)!.row.title;
      await expect(page.getByText(title, { exact: true })).toHaveCount(0);
    }
    // 送出的那一個分頁自己照登出的流程走：登入頁、不是「登入過期」。
    expect(new URL(other.url()).search).toBe("");
    await expect(other.locator("[data-login-note]")).toHaveCount(0);
  });

  test("tab two signs in as B: tab one becomes B's library, with none of A's rows", async ({ page, apiMock: state }) => {
    const mine = state.libraryIds;
    const bOnly = LIST_FIXTURES.rows.map((entry) => entry.row.id).find((id) => !mine.includes(id))!;
    libraryOf(state, B.member_id).items = [{ id: bOnly, addedAt: "2026-11-01T00:00:00.000Z" }];
    await openLibrary(page);
    await expect(row(page, mine[0]!)).toBeVisible();
    const other = await secondTab(page, state);
    await signIn(other, B);
    await expect(row(page, bOnly)).toBeVisible();
    await expect(libraryRows(page)).toHaveCount(1);
    for (const id of mine) await expect(row(page, id)).toHaveCount(0);
    await expect(page).toHaveURL(`${member.baseURL}/library`);
    await page.getByRole("button", { name: ACCOUNT }).click();
    await expect(page.getByRole("menu")).toContainText(B.display_name);
  });

  test("tab two signs in again as the same member: tab one keeps its 'removed' + undo row and does not read the list again", async ({ page, apiMock: state }) => {
    const [first] = state.libraryIds;
    await openLibrary(page);
    await row(page, first!).getByRole("checkbox").check();
    await row(page, first!).locator("[data-library='remove']:visible").click();
    const gone = row(page, first!).locator("[data-library-gone]");
    const restore = row(page, first!).locator("[data-library='restore']");
    await expect(gone).toBeVisible();
    await expect(restore).toBeVisible();
    // 只記分頁一自己送的清單讀取（兩個分頁共用替身的 requests）。
    const listReads: string[] = [];
    // 分頁一「復原送出」與「我是誰回來」的先後（瀏覽器發生的順序，不靠時間）。
    const order: string[] = [];
    page.on("request", (request: Request) => {
      const path = new URL(request.url()).pathname;
      if (request.method() === "GET" && path === "/api/v1/library") listReads.push(path);
      if (request.method() === "POST" && path === `/api/v1/library/${first}/restore`) order.push("restore sent");
    });
    page.on("response", (response) => {
      if (new URL(response.url()).pathname === "/api/v1/me") order.push("me answered");
    });
    // 攔住分頁一的「我是誰」：放行之前確認一直在路上（Codex 審查中：不靠「等一個畫面」判斷確認做完了沒）。
    const [hold, release] = gate();
    await page.route(
      (address) => address.pathname === "/api/v1/me",
      async (route) => {
        await hold;
        await route.fallback();
      },
    );
    const other = await secondTab(page, state);
    const asked = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/v1/me");
    await signIn(other, A);
    // 分頁一收到提示、問了「我是誰」（答案還攔著）。這時按「復原」：先等確認的結果，還沒送（D1）；那一列還在。
    await asked;
    const restored = page.waitForResponse(
      (response) => response.request().method() === "POST" && new URL(response.url()).pathname === `/api/v1/library/${first}/restore`,
    );
    await restore.click();
    await expect(gone).toBeVisible();
    // 放行：還是同一位，復原才送出、成功（誤判成換人時復原不會送、這一頁會整頁重新掛上）。到這一刻清單一次都沒有重讀。
    release();
    expect((await restored).status()).toBe(200);
    // 復原是在「我是誰」回來之後才送的（沒等確認就送時，復原排在前面）。
    expect(order).toEqual(["me answered", "restore sent"]);
    expect(listReads).toEqual([]);
    await expect(gone).toHaveCount(0);
    await expect(row(page, first!)).toBeVisible();
    await expect(page).toHaveURL(`${member.baseURL}/library`);
  });

  test("the hint carries no data: a listener on the same channel in tab one gets no member ID or name", async ({ page, apiMock: state }) => {
    await openLibrary(page);
    await page.evaluate((name) => {
      const channel = new BroadcastChannel(name);
      const box = window as unknown as { hints: unknown[] };
      box.hints = [];
      channel.onmessage = (event: MessageEvent) => box.hints.push(event.data);
    }, MEMBER_CHANNEL);
    const hints = () => page.evaluate(() => (window as unknown as { hints: unknown[] }).hints);
    const other = await secondTab(page, state);
    await signIn(other, B);
    await expect.poll(async () => (await hints()).length).toBe(1);
    await logOut(other);
    await expect.poll(async () => (await hints()).length).toBe(2);
    const received = await hints();
    expect(received).toEqual([null, null]);
    const text = JSON.stringify(received);
    for (const someone of [A, B]) {
      expect(text).not.toContain(someone.member_id);
      expect(text).not.toContain(someone.display_name);
    }
  });
});
