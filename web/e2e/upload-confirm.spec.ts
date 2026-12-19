// 上傳頁第三段「要你確認的」（Story 6.9；EXPERIENCE.md 畫面 14 第三段、State Patterns「14. 上傳與匯入」、ADR-0013「不加入」
// 決定 B、ADR-0055）。後端是 e2e/upload-mock.ts 的替身，資料全是假的。
// State Patterns 屬 6.9 的列各有一個測試（epics.md Story 6.9 的 AR-69 條件）：手填書目沒填標題、兩張以上手填書目還沒存、
// 按了不加入、這篇已經有 PDF、按換成新的時空間不夠。另外：不加入的三種離開方式（站內換頁、重新整理、從上一頁快取還原）、
// 換人時不用新的人的身分送、表格的連結跳到那一張、可點範圍 44×44。
import type { Page } from "@playwright/test";

import { MEMBERS, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { UPLOAD_FIXTURES, uploadItems } from "./upload-mock.ts";

const member = SITES[0]!;
const DESKTOP = { width: 1280, height: 900 };
const A = MEMBERS[0]!.member_id;
const B = MEMBERS[1]!.member_id;
const done = UPLOAD_FIXTURES.scenarios.done;
const SCAN = done.find((item) => item.status === "needs_confirm")!;
const MANUAL = done.find((item) => item.status === "needs_manual")!;

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

/** 打開上傳頁：清單是這一份，我的狀態的等確認篇數照清單算（後端重算的結果）。 */
async function open(page: Page, apiMock: ApiMockState, items = uploadItems("done")) {
  apiMock.upload.items = items;
  apiMock.qa.status.awaiting_confirmation = items.filter((item) => ["needs_confirm", "needs_manual", "replace_confirm"].includes(item.status)).length;
  await page.setViewportSize(DESKTOP);
  await page.goto(`${member.baseURL}/upload`);
  await expect(page.getByRole("heading", { level: 1, name: text("upload:upload.page.title") })).toBeVisible();
  await expect(section(page)).toBeVisible();
}

const section = (page: Page) => page.locator("[data-upload-confirm]");
const card = (page: Page, itemId: string) => page.locator(`[id="upload-card-${itemId}"]`);
const heading = (page: Page) => section(page).locator("[data-confirm-count]");
const summary = (page: Page) => page.locator("[data-upload-summary] p");
const row = (page: Page, itemId: string) => page.locator("[data-upload-table] > [data-upload-row]").filter({ has: page.locator(`[data-upload-file="${itemId}"]`) });

function decisions(apiMock: ApiMockState, kind: string) {
  return apiMock.upload.decisions.filter((decision) => decision.kind === kind);
}

/** 同步點：從頁面發一個已知的請求、等它出現；在它之前發出的請求都已經記下來（「沒有送」的斷言放在這之後）。 */
async function syncPoint(page: Page) {
  await Promise.all([
    page.waitForRequest((request) => new URL(request.url()).pathname === "/__sync-point"),
    page.evaluate(() => void fetch("/__sync-point").catch(() => undefined)),
  ]);
}

/** 照瀏覽器發出的順序記請求的方法與路徑。 */
function sentInOrder(page: Page): { method: string; path: string }[] {
  const sent: { method: string; path: string }[] = [];
  page.on("request", (request) => sent.push({ method: request.method(), path: new URL(request.url()).pathname }));
  return sent;
}

test.describe("upload page: third section", () => {
  test("each card starts with its filename; the heading counts what is waiting; the sentence under it", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await expect(section(page).getByRole("heading", { level: 2 })).toHaveText(`${text("upload:upload.confirm.heading")}2`);
    await expect(heading(page)).toHaveText("2");
    await expect(section(page)).toContainText(text("upload:upload.confirm.later"));
    await expect(card(page, SCAN.id).locator("[data-confirm-file]")).toHaveText(SCAN.filename);
    await expect(card(page, MANUAL.id).locator("[data-confirm-file]")).toHaveText(MANUAL.filename);
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.confirm.inDatabase"));
    await expect(card(page, SCAN.id).getByRole("link", { name: SCAN.candidate!.title })).toHaveAttribute("href", `/papers/${SCAN.candidate!.id}`);
  });

  test("'this one' adds it in place; the count, the summary and the table follow", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.yes") }).click();
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.row.added"));
    await expect(heading(page)).toHaveText("1");
    await expect(summary(page)).toContainText(fill(text("upload:upload.summary.awaiting"), { count: 1 }));
    await expect(row(page, SCAN.id)).toContainText(SCAN.candidate!.title);
    expect(decisions(apiMock, "confirm")).toEqual([{ kind: "confirm", ids: [SCAN.id], expected: A, body: { paper_id: SCAN.candidate!.id } }]);
    // 焦點到那一張（按的那一顆不見了）。
    await expect(card(page, SCAN.id).locator("[data-confirm-file]")).toBeFocused();
  });

  test("'not it' is sent right away and the card turns into the manual entry in place", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.no") }).click();
    await expect(card(page, SCAN.id).getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeVisible();
    expect(decisions(apiMock, "reject").map((decision) => decision.ids)).toEqual([[SCAN.id]]);
    await expect(card(page, SCAN.id).getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeFocused();
    // 兩張手填書目：「全部儲存（2 篇）」。
    await expect(section(page).locator("[data-confirm=save-all]")).toHaveText(fill(text("upload:upload.confirm.saveAll"), { count: 2 }));
  });

  test("error: manual entry without a title is not saved — 'fill in the title' under it and focus there", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const form = card(page, MANUAL.id);
    await form.getByLabel(text("upload:upload.confirm.authors")).fill("Wang Xiaoming");
    await form.getByRole("button", { name: text("upload:upload.confirm.save"), exact: true }).click();
    await expect(form).toContainText(text("upload:upload.confirm.needTitle"));
    const title = form.getByLabel(text("upload:upload.confirm.title"), { exact: true });
    await expect(title).toBeFocused();
    await expect(title).toHaveAttribute("aria-invalid", "true");
    await syncPoint(page);
    expect(decisions(apiMock, "manual")).toEqual([]);
    // 填了標題就存：送出去的是填的字，存好的那一張多兩個標記。
    await title.fill("  Platform trust and continued use  ");
    await expect(form).not.toContainText(text("upload:upload.confirm.needTitle"));
    await form.getByLabel(text("upload:upload.confirm.year")).fill("20x24");
    await expect(form.getByLabel(text("upload:upload.confirm.year"))).toHaveValue("2024");
    await form.getByRole("button", { name: text("upload:upload.confirm.save"), exact: true }).click();
    await expect(form).toContainText(text("upload:upload.confirm.manual"));
    await expect(form).toContainText(text("upload:upload.confirm.unverified"));
    await expect(form).toContainText(text("upload:upload.row.outOfScope"));
    expect(decisions(apiMock, "manual")).toEqual([
      { kind: "manual", ids: [MANUAL.id], expected: A, body: { title: "Platform trust and continued use", authors: ["Wang Xiaoming"], year: 2024, venue: null, doi: null } },
    ]);
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.confirm.manual"));
  });

  test("two or more manual entries not saved: 'save all (N)' saves the titled ones, the rest say 'fill in the title', focus on the first", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    expect(manual).toHaveLength(4);
    await expect(heading(page)).toHaveText("6");
    const saveAll = section(page).locator("[data-confirm=save-all]");
    await expect(saveAll).toHaveText(fill(text("upload:upload.confirm.saveAll"), { count: 4 }));
    await card(page, manual[1]!.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill("Live commerce");
    await card(page, manual[3]!.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill("ERP adoption");
    // 按了「不加入」的不存。
    await card(page, manual[2]!.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await expect(saveAll).toHaveText(fill(text("upload:upload.confirm.saveAll"), { count: 3 }));
    await saveAll.click();
    await expect.poll(() => decisions(apiMock, "manual").map((decision) => decision.ids[0]).sort()).toEqual([manual[1]!.id, manual[3]!.id].sort());
    await expect(card(page, manual[0]!.id)).toContainText(text("upload:upload.confirm.needTitle"));
    await expect(card(page, manual[0]!.id).getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeFocused();
    await expect(card(page, manual[1]!.id)).toContainText(text("upload:upload.row.added"));
    // 6 篇：存了 2 篇、不加入 1 篇（還沒送也扣）。
    await expect(heading(page)).toHaveText("3");
    // 只剩一張手填書目：沒有「全部儲存」。
    await expect(saveAll).toHaveCount(0);
    expect(decisions(apiMock, "decline")).toEqual([]);
  });

  test("not added: nothing is sent; the card, the table, the summary and the count all take it off; undo brings back what was typed", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const form = card(page, MANUAL.id);
    await form.getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill("half written");
    await form.getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await expect(form).toContainText(text("upload:upload.row.declined"));
    await expect(form.getByRole("button", { name: text("upload:upload.confirm.undo") })).toBeFocused();
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    await expect(heading(page)).toHaveText("1");
    await expect(summary(page)).toContainText(fill(text("upload:upload.summary.awaiting"), { count: 1 }));
    await expect(summary(page)).toContainText(fill(text("upload:upload.summary.declined"), { count: 1 }));
    await syncPoint(page);
    expect(decisions(apiMock, "decline")).toEqual([]);
    await form.getByRole("button", { name: text("upload:upload.confirm.undo") }).click();
    await expect(form.getByLabel(text("upload:upload.confirm.title"), { exact: true })).toHaveValue("half written");
    await expect(heading(page)).toHaveText("2");
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.manual"));
    await syncPoint(page);
    expect(decisions(apiMock, "decline")).toEqual([]);
  });

  test("leaving inside the site sends one normal request as the pressing member, then the count is read again; back, it stays 'not added'", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const sent = sentInOrder(page);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect.poll(() => decisions(apiMock, "decline")).toEqual([{ kind: "decline", ids: [MANUAL.id], expected: A, body: { item_ids: [MANUAL.id] } }]);
    // 送到之後再讀一次等確認篇數（導覽列那一份）。
    await expect
      .poll(() => {
        const declined = sent.findIndex((request) => request.path === "/api/v1/upload-items/decline");
        return declined >= 0 && sent.slice(declined + 1).some((request) => request.method === "GET" && request.path === "/api/v1/me/status");
      })
      .toBe(true);
    expect(apiMock.qa.status.awaiting_confirmation).toBe(1);
    await page.goBack();
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    // 離開再回來：處理完的不列成卡片，那一張不見；不算進等確認篇數。
    await expect(card(page, MANUAL.id)).toHaveCount(0);
    await expect(heading(page)).toHaveText("1");
    expect(decisions(apiMock, "decline")).toHaveLength(1);
  });

  test("pagehide sends the pending 'not added' as the pressing member; after that it cannot be undone", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await syncPoint(page);
    expect(decisions(apiMock, "decline")).toEqual([]);
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })));
    await expect.poll(() => decisions(apiMock, "decline").map((decision) => [decision.ids, decision.expected])).toEqual([[[MANUAL.id], A]]);
    // 進了上一頁快取又回來的樣子：送出了，沒有「復原」。
    await expect(card(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    await expect(card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.undo") })).toHaveCount(0);
  });

  // 真的重新整理時，關頁中送的 keepalive 請求 Playwright 攔不到（替身收不到）：在頁面裡記下 fetch 被怎麼叫（只有測試寫
  // sessionStorage，網站本身不寫），重新整理之後讀出來。
  test("reloading the page fires a keepalive fetch with the pressing member's header (no unload)", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await page.evaluate(() => {
      const send = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const url = input instanceof Request ? input.url : String(input);
        if (url.includes("/upload-items/decline")) {
          const header = new Headers(init?.headers).get("X-Radar-Expected-Member");
          sessionStorage.setItem("e2e-decline", JSON.stringify({ url: new URL(url, location.href).pathname, keepalive: init?.keepalive === true, header, body: init?.body }));
        }
        return send(input, init);
      };
    });
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: text("upload:upload.page.title") })).toBeVisible();
    const sent = JSON.parse((await page.evaluate(() => sessionStorage.getItem("e2e-decline"))) ?? "null") as unknown;
    expect(sent).toEqual({ url: "/api/v1/upload-items/decline", keepalive: true, header: A, body: JSON.stringify({ item_ids: [MANUAL.id] }) });
  });

  test("restored from the back-forward cache (pageshow persisted): the batch is read again", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const sent = sentInOrder(page);
    // Playwright 的瀏覽器不一定用上一頁快取：合成那一個事件（關頁那一半由上面的重新整理測試驗）。
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
    await expect.poll(() => sent.filter((request) => request.method === "GET" && request.path === "/api/v1/upload-items").length).toBe(1);
    await expect.poll(() => sent.filter((request) => request.method === "GET" && request.path === "/api/v1/me/status").length).toBeGreaterThanOrEqual(1);
    // 不是從快取還原的（persisted false）不重讀。
    await syncPoint(page);
    const before = sent.length;
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: false })));
    await syncPoint(page);
    expect(sent.slice(before).filter((request) => request.path === "/api/v1/upload-items")).toEqual([]);
  });

  test("another member: A's pending 'not added' is never sent with B's identity, and B's page never shows A's card", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    // 另一個分頁換成 B 登入：站內換頁時「我是誰」認到 B。
    apiMock.member = MEMBERS[1]!;
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await syncPoint(page);
    await page.reload();
    await syncPoint(page);
    for (const decision of apiMock.upload.decisions) expect(decision.expected, JSON.stringify(decision)).not.toBe(B);
    // 送出去的（離開那一刻快取還是 A）帶 A：伺服器已經是 B，回 409、什麼都沒改。
    expect(apiMock.upload.items.find((item) => item.id === MANUAL.id)!.status).toBe("needs_manual");
  });

  test("this PDF's paper already has one: the paper, current and new; 'keep' is sent right away without undo", async ({ page, apiMock }) => {
    const items = uploadItems("replace");
    const replace = items.find((item) => item.status === "replace_confirm")!;
    await open(page, apiMock, items);
    const box = card(page, replace.id);
    await expect(box.getByRole("link", { name: replace.paper!.title })).toBeVisible();
    await expect(box).toContainText(text("upload:upload.confirm.current"));
    await expect(box).toContainText("social-commerce-preprint.pdf");
    await expect(box).toContainText(fill(text("upload:upload.confirm.version"), { pages: 18, date: "2026-09-03" }));
    await expect(box).toContainText(fill(text("upload:upload.confirm.version"), { pages: 24, date: "2026-11-13" }));
    await expect(box).toContainText(text("upload:upload.confirm.swapNote"));
    await box.getByRole("button", { name: text("upload:upload.confirm.keep") }).click();
    await expect(box).toContainText(text("upload:upload.row.kept"));
    await expect(box.getByRole("button", { name: text("upload:upload.confirm.undo") })).toHaveCount(0);
    expect(decisions(apiMock, "decline").map((decision) => decision.ids)).toEqual([[replace.id]]);
    await expect(heading(page)).toHaveText("0");
  });

  test("'swap' replaces it", async ({ page, apiMock }) => {
    const items = uploadItems("replace");
    const replace = items.find((item) => item.status === "replace_confirm")!;
    await open(page, apiMock, items);
    await card(page, replace.id).getByRole("button", { name: text("upload:upload.confirm.swap") }).click();
    await expect(card(page, replace.id)).toContainText(text("upload:upload.row.replaced"));
    expect(decisions(apiMock, "replace").map((decision) => [decision.ids, decision.expected])).toEqual([[[replace.id], A]]);
  });

  test("error: not enough space when swapping — the numbers from the server, both PDFs untouched, the buttons stay", async ({ page, apiMock }) => {
    const items = uploadItems("replace");
    const replace = items.find((item) => item.status === "replace_confirm")!;
    apiMock.upload.storage = structuredClone(UPLOAD_FIXTURES.storageFull);
    apiMock.upload.replaceResult = "upload_quota_exceeded";
    await open(page, apiMock, items);
    const sent = sentInOrder(page);
    const box = card(page, replace.id);
    await box.getByRole("button", { name: text("upload:upload.confirm.swap") }).click();
    await expect(box).toContainText(fill(text("upload:upload.confirm.noSpace"), { more: 45, left: 40 }));
    await expect(box.getByRole("link", { name: text("upload:upload.limit.toLibrary") })).toHaveAttribute("href", "/library");
    await expect(box.getByRole("button", { name: text("upload:upload.confirm.swap") })).toBeEnabled();
    await expect(box.getByRole("button", { name: text("upload:upload.confirm.keep") })).toBeEnabled();
    // 已用空間重讀了；只送了那一次「換成新的」，沒有送別的決定。
    expect(sent.some((request) => request.path === "/api/v1/me/storage")).toBe(true);
    await syncPoint(page);
    expect(apiMock.upload.decisions.map((decision) => decision.kind)).toEqual(["replace"]);
    expect(apiMock.upload.items.find((item) => item.id === replace.id)!.status).toBe("replace_confirm");
    await expect(heading(page)).toHaveText("1");
  });

  test("the table's 'please confirm' link jumps to its card and puts focus there", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await row(page, MANUAL.id).getByRole("link", { name: text("upload:upload.row.manual") }).click();
    await expect(card(page, MANUAL.id).getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeFocused();
    await expect(card(page, MANUAL.id)).toBeInViewport();
    await row(page, SCAN.id).getByRole("link", { name: text("upload:upload.row.confirm") }).click();
    await expect(card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.yes") })).toBeFocused();
  });

  test("buttons, links and fields in the third section are at least 44×44", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.undo") }).waitFor();
    const small = async () =>
      section(page).evaluate((root) =>
        [...root.querySelectorAll<HTMLElement>("a[href], button, input")]
          .map((element) => ({ element, rect: element.getBoundingClientRect() }))
          .filter(({ rect }) => rect.width > 0 && rect.height > 0)
          .filter(({ rect }) => rect.width < 43.5 || rect.height < 43.5)
          .map(({ element, rect }) => `${element.textContent ?? element.tagName} ${String(rect.width)}×${String(rect.height)}`),
      );
    expect(await small()).toEqual([]);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.undo") }).click();
    expect(await small()).toEqual([]);
  });
});
