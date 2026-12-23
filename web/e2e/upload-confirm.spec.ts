// 上傳頁第三段「要你確認的」（Story 6.9；EXPERIENCE.md 畫面 14 第三段、State Patterns「14. 上傳與匯入」、ADR-0013「不加入」
// 決定 B、ADR-0055）。後端是 e2e/upload-mock.ts 的替身，資料全是假的。
// State Patterns 屬 6.9 的列各有一個測試（epics.md Story 6.9 的 AR-69 條件）：手填書目沒填標題、兩張以上手填書目還沒存、
// 按了不加入、這篇已經有 PDF、按換成新的時空間不夠。另外：不加入的三種離開方式（站內換頁、重新整理、從上一頁快取還原）、
// 換人時不用新的人的身分送、表格的連結跳到那一張、可點範圍 44×44。PR 6 第一輪修正補：送出之後伺服器還是要手填書目時再按
// 「不加入」、站內送到之後才重讀篇數（卡住替身的回應）、換人做完後 B 的上傳頁、空間不夠之後「不換」右欄恢復、「全部儲存」
// 其中一筆被拒、候選變了重讀、送出中再按不送第二筆、送失敗後焦點、那一張不見之後焦點到標題。
// epic-6g PR 5 補（最下面一組）：左欄「PDF 裡的標題」、手填書目兩個標記常駐、年份與 DOI 不能用時寫在那一欄下面。
import type { Page } from "@playwright/test";

import { MEMBERS, gate, type ApiMockState } from "./api-mock.ts";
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

/**
 * 從現在起記焦點移到哪裡（每一次 focusin：卡片 ID＋按鈕的 data-confirm、檔名是 file、其他是標籤名）。「焦點沒被拉走」看這份紀錄，
 * 放在看得到結果的畫面狀態之後（焦點在畫面更新的同一次移，見 UploadConfirm 的 layout effect）。一個測試只叫一次。
 */
async function watchFocus(page: Page): Promise<() => Promise<string[]>> {
  await page.evaluate(() => {
    const log: string[] = [];
    (window as unknown as { focusLog: string[] }).focusLog = log;
    document.addEventListener("focusin", (event) => {
      const target = event.target as HTMLElement;
      const name = target.getAttribute("data-confirm") ?? (target.hasAttribute("data-confirm-file") ? "file" : target.tagName.toLowerCase());
      log.push(`${target.closest("[data-confirm-card]")?.id ?? ""}:${name}`);
    });
  });
  return () => page.evaluate(() => (window as unknown as { focusLog: string[] }).focusLog);
}

/** 點第三段標題下那一句（不能拿焦點的地方）：焦點掉到 body。 */
async function clickBlank(page: Page) {
  const box = await section(page).locator("p").first().boundingBox();
  expect(box).not.toBeNull();
  await page.mouse.click(box!.x + 4, box!.y + box!.height / 2);
  await expect.poll(() => page.evaluate(() => document.activeElement === document.body)).toBe(true);
}

/** 照發生的順序記請求與回應（方法、路徑；我的狀態的回應另外記等確認篇數）。 */
function trafficInOrder(page: Page): { kind: "request" | "response"; method: string; path: string; awaiting?: number }[] {
  const log: { kind: "request" | "response"; method: string; path: string; awaiting?: number }[] = [];
  page.on("request", (request) => log.push({ kind: "request", method: request.method(), path: new URL(request.url()).pathname }));
  page.on("response", (response) => {
    const entry: { kind: "response"; method: string; path: string; awaiting?: number } = { kind: "response", method: response.request().method(), path: new URL(response.url()).pathname };
    log.push(entry);
    if (entry.path === "/api/v1/me/status") {
      void response
        .json()
        .then((body: { awaiting_confirmation: number }) => (entry.awaiting = body.awaiting_confirmation))
        .catch(() => undefined);
    }
  });
  return log;
}

/** 右欄的已用空間是不是金色（設計稿「空間不夠」的樣子）。 */
const storageGold = (page: Page) => page.locator("[data-upload-storage] p").first();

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
    // 每一張是一組，名稱是檔名（幾張卡片的欄位都叫「標題」，報讀器分得出是哪一份）。
    await expect(page.getByRole("group", { name: SCAN.filename, exact: true })).toHaveAttribute("id", `upload-card-${SCAN.id}`);
    await expect(page.getByRole("group", { name: MANUAL.filename, exact: true }).getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeVisible();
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
    await form.getByLabel(text("upload:upload.confirm.authors")).fill("Author A");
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
      { kind: "manual", ids: [MANUAL.id], expected: A, body: { title: "Platform trust and continued use", authors: ["Author A"], year: 2024, venue: null, doi: null } },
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
    await syncPoint(page);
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

  test("leaving inside the site sends one normal request as the pressing member; the count is read again only after it comes back; back, it stays 'not added'", async ({ page, apiMock }) => {
    await open(page, apiMock);
    // 替身先卡住「不加入」的回應。
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    const log = trafficInOrder(page);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect.poll(() => decisions(apiMock, "decline")).toEqual([{ kind: "decline", ids: [MANUAL.id], expected: A, body: { item_ids: [MANUAL.id] } }]);
    // 換頁時導覽列那一次讀取回來了（還是 2 篇：伺服器還沒處理）。
    await expect.poll(() => log.filter((entry) => entry.kind === "response" && entry.path === "/api/v1/me/status").map((entry) => entry.awaiting)).toContain(2);
    await syncPoint(page);
    expect(log.filter((entry) => entry.kind === "response" && entry.path === "/api/v1/me/status").map((entry) => entry.awaiting)).not.toContain(1);
    release();
    // 放行之後：「不加入」的回應回來，接著才再讀一次我的狀態，讀到 1 篇。
    const readsAfterAnswer = () => {
      const answered = log.findIndex((entry) => entry.kind === "response" && entry.path === "/api/v1/upload-items/decline");
      if (answered < 0) return null;
      const after = log.slice(answered + 1);
      return {
        requested: after.some((entry) => entry.kind === "request" && entry.method === "GET" && entry.path === "/api/v1/me/status"),
        read: after.filter((entry) => entry.kind === "response" && entry.path === "/api/v1/me/status").map((entry) => entry.awaiting),
      };
    };
    await expect.poll(readsAfterAnswer).toEqual({ requested: true, read: [1] });
    expect(apiMock.qa.status.awaiting_confirmation).toBe(1);
    await page.goBack();
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    // 離開再回來：處理完的不列成卡片，那一張不見；不算進等確認篇數。
    await expect(card(page, MANUAL.id)).toHaveCount(0);
    await expect(heading(page)).toHaveText("1");
    expect(decisions(apiMock, "decline")).toHaveLength(1);
  });

  test("while that request is still out, coming back to the upload page still counts it off and offers no undo", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const traffic = trafficInOrder(page);
    const declineAnswered = () => traffic.some((entry) => entry.kind === "response" && entry.path === "/api/v1/upload-items/decline");
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect.poll(() => decisions(apiMock, "decline")).toHaveLength(1);
    await page.goBack();
    // 伺服器還是 2 篇（還沒處理）：送的期間照樣扣掉，那一列是「沒有加入」，不能復原（已經在送）。先確認替身收到了那一筆、
    // 還卡著沒回（PR 6 第三輪修正 K4），斷言畫面之後再確認一次還卡著。
    await expect.poll(() => decisions(apiMock, "decline").length).toBe(1);
    expect(declineAnswered()).toBe(false);
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    await expect(heading(page)).toHaveText("1");
    expect(declineAnswered()).toBe(false);
    expect(apiMock.qa.status.awaiting_confirmation).toBe(2);
    await expect(section(page).getByRole("button", { name: text("upload:upload.confirm.undo") })).toHaveCount(0);
    // 放行的同時，別的分頁把另一張（候選比對那一張）處理掉：伺服器處理完是 0 篇。重讀之前畫面是 1（2 扣掉在送的），重讀之後
    // 才會是 0，看得出畫面用的是重讀的數字。
    const other = apiMock.upload.items.find((item) => item.id === SCAN.id)!;
    Object.assign(other, { status: "matched", prior_status: "needs_confirm", paper: other.candidate, candidate: null });
    apiMock.qa.status.awaiting_confirmation -= 1;
    release();
    await expect.poll(() => apiMock.qa.status.awaiting_confirmation).toBe(0);
    await expect(heading(page)).toHaveText("0");
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    await syncPoint(page);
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

  test("sent on pagehide, but the read after coming back still asks for it: 'not added' works again, undo works, leaving sends it", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    // 關頁時送的那一次沒有送成（伺服器錯誤）：伺服器上還是要手填書目。
    apiMock.upload.actionResult = "failed";
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })));
    await expect.poll(() => decisions(apiMock, "decline")).toHaveLength(1);
    await expect(card(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    // 從上一頁快取還原：重讀之後是手填書目。
    apiMock.upload.actionResult = "ok";
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
    const form = card(page, MANUAL.id);
    await expect(form.getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeVisible();
    await expect(heading(page)).toHaveText("2");
    // 再按「不加入」：有反應（「沒有加入」＋「復原」），復原也可以。
    await form.getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await expect(form).toContainText(text("upload:upload.row.declined"));
    await expect(form.getByRole("button", { name: text("upload:upload.confirm.undo") })).toBeFocused();
    await expect(heading(page)).toHaveText("1");
    await form.getByRole("button", { name: text("upload:upload.confirm.undo") }).click();
    await expect(form.getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeVisible();
    await form.getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await expect(form.getByRole("button", { name: text("upload:upload.confirm.undo") })).toBeVisible();
    await syncPoint(page);
    expect(decisions(apiMock, "decline")).toHaveLength(1);
    // 離開這一頁：送出去，伺服器改成不加入。
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect.poll(() => decisions(apiMock, "decline").map((decision) => [decision.ids, decision.expected])).toEqual([
      [[MANUAL.id], A],
      [[MANUAL.id], A],
    ]);
    await expect.poll(() => apiMock.upload.items.find((item) => item.id === MANUAL.id)!.status).toBe("declined");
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

  test("another member: after the swap B's upload page shows none of A's cards or 'not added', and A's pending 'not added' is never sent as A or as B", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    await expect(card(page, MANUAL.id)).toContainText(text("upload:upload.row.declined"));
    // 另一個分頁換成 B 登入：站內換頁時「我是誰」認到 B，換人做完。B 自己的清單是另一份（沒有 A 的項目）。
    apiMock.member = MEMBERS[1]!;
    const aItems = apiMock.upload.items;
    // B 的清單：另一份，檔名與候選標題都換成 B 自己的（A 的檔名、候選標題在 B 的頁面上一個都不該出現）。
    apiMock.upload.items = uploadItems("many").map((item, index) => ({
      ...item,
      filename: `member-b-${String(index)}.pdf`,
      candidate: item.candidate === null ? null : { ...item.candidate, title: `Member B candidate ${String(index)}` },
    }));
    apiMock.qa.status.awaiting_confirmation = 6;
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    // B 打開上傳頁：登入的是 B；看得到 B 自己的卡片，看不到 A 清單上任何一項（ID、檔名、候選卡的標題）與「沒有加入」。
    await page.goBack();
    await expect(page).toHaveURL(/\/upload$/);
    await page.getByRole("button", { name: text("nav:nav.account.trigger") }).click();
    await expect(page.getByRole("menu").getByText(MEMBERS[1]!.display_name, { exact: true })).toBeVisible();
    await expect(page.getByRole("menu")).not.toContainText(MEMBERS[0]!.display_name);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("menu")).toHaveCount(0);
    await expect(heading(page)).toHaveText("6");
    await expect(section(page).locator("[data-confirm-card]")).toHaveCount(6);
    expect(aItems.length).toBeGreaterThan(0);
    for (const item of aItems) {
      await expect(card(page, item.id)).toHaveCount(0);
      await expect(page.locator(`[data-upload-file="${item.id}"]`)).toHaveCount(0);
      await expect(page.locator("main")).not.toContainText(item.filename);
      if (item.candidate !== null) await expect(page.locator("main")).not.toContainText(item.candidate.title);
    }
    await expect(page.getByText(text("upload:upload.row.declined"), { exact: true })).toHaveCount(0);
    // B 再離開一次：同步點之後沒有任何「不加入」送出；再重新整理一次，還是沒有。
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await syncPoint(page);
    expect(decisions(apiMock, "decline")).toEqual([]);
    await page.reload();
    await expect(page).toHaveURL(/\/library$/);
    await syncPoint(page);
    expect(decisions(apiMock, "decline")).toEqual([]);
    // B 沒有按任何東西：沒有任何一筆用 B 的身分送出。
    expect(apiMock.upload.decisions.filter((decision) => decision.expected === B)).toEqual([]);
    expect(aItems.find((item) => item.id === MANUAL.id)!.status).toBe("needs_manual");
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
    // 按之前伺服器的已用空間變了（例如別的分頁刪了 PDF）：寫出來的「你剩 N MB」是重讀之後的 50，不是畫面上原本的 40。
    await expect(page.locator("[data-upload-storage]")).toBeVisible();
    apiMock.upload.storage = { used_bytes: UPLOAD_FIXTURES.storageFull.limit_bytes - 50 * 1024 * 1024, limit_bytes: UPLOAD_FIXTURES.storageFull.limit_bytes };
    await box.getByRole("button", { name: text("upload:upload.confirm.swap") }).click();
    await expect(box).toContainText(fill(text("upload:upload.confirm.noSpace"), { more: 45, left: 50 }));
    await expect(storageGold(page)).toHaveClass(/text-accent-gold/);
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

  test("not enough space, then 'keep': the card says it was kept and the storage on the right is no longer gold", async ({ page, apiMock }) => {
    const items = uploadItems("replace");
    const replace = items.find((item) => item.status === "replace_confirm")!;
    apiMock.upload.storage = structuredClone(UPLOAD_FIXTURES.storageFull);
    apiMock.upload.replaceResult = "upload_quota_exceeded";
    await open(page, apiMock, items);
    const box = card(page, replace.id);
    await expect(storageGold(page)).not.toHaveClass(/text-accent-gold/);
    await box.getByRole("button", { name: text("upload:upload.confirm.swap") }).click();
    await expect(box).toContainText(fill(text("upload:upload.confirm.noSpace"), { more: 45, left: 40 }));
    await expect(storageGold(page)).toHaveClass(/text-accent-gold/);
    await box.getByRole("button", { name: text("upload:upload.confirm.keep") }).click();
    await expect(box).toContainText(text("upload:upload.row.kept"));
    await expect(box).not.toContainText(fill(text("upload:upload.confirm.noSpace"), { more: 45, left: 40 }));
    await expect(storageGold(page)).not.toHaveClass(/text-accent-gold/);
  });

  test("'save all': one of them refused by the server stays to be saved again; the saved one is not sent again", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    expect(manual.length).toBeGreaterThanOrEqual(2);
    for (const entry of manual) await card(page, entry.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill(`Title ${entry.filename}`);
    apiMock.upload.decisionProblems[manual[1]!.id] = [500, "internal_error"];
    await section(page).locator("[data-confirm=save-all]").click();
    await expect.poll(() => decisions(apiMock, "manual").length).toBe(manual.length);
    const refused = card(page, manual[1]!.id);
    await expect(refused).toContainText(text("upload:upload.row.sendFailed"));
    await expect(refused.getByLabel(text("upload:upload.confirm.title"), { exact: true })).toHaveValue(`Title ${manual[1]!.filename}`);
    for (const entry of manual.filter((_, index) => index !== 1)) await expect(card(page, entry.id)).toContainText(text("upload:upload.row.added"));
    // 只剩一張：沒有「全部儲存」；焦點到那一張的「儲存」（要再按的是它）。
    await expect(section(page).locator("[data-confirm=save-all]")).toHaveCount(0);
    await expect(refused.getByRole("button", { name: text("upload:upload.confirm.save"), exact: true })).toBeFocused();
    await refused.getByRole("button", { name: text("upload:upload.confirm.save"), exact: true }).click();
    await expect(refused).toContainText(text("upload:upload.row.added"));
    await syncPoint(page);
    const sentFor = decisions(apiMock, "manual").map((decision) => decision.ids[0]);
    expect(sentFor.filter((id) => id === manual[1]!.id)).toHaveLength(2);
    for (const entry of manual.filter((_, index) => index !== 1)) expect(sentFor.filter((id) => id === entry.id)).toHaveLength(1);
  });

  test("'this one' when the server picked another candidate (409 upload_candidate_changed): the list is read again and the card says it did not go through", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await expect(card(page, SCAN.id).getByRole("link", { name: SCAN.candidate!.title })).toBeVisible();
    apiMock.upload.decisionProblems[SCAN.id] = [409, "upload_candidate_changed"];
    // 伺服器那邊換了候選：重讀之後是另一篇。
    const changed = { ...SCAN.candidate!, id: "00000000-0000-4000-8000-0000000009c7", title: "Another candidate the server picked" };
    apiMock.upload.items.find((item) => item.id === SCAN.id)!.candidate = changed;
    const sent = sentInOrder(page);
    const yes = card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.yes") });
    await yes.click();
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.row.sendFailed"));
    await expect(card(page, SCAN.id).getByRole("link", { name: changed.title })).toHaveAttribute("href", `/papers/${changed.id}`);
    await expect(card(page, SCAN.id).getByRole("link", { name: SCAN.candidate!.title })).toHaveCount(0);
    await expect.poll(() => {
      const at = sent.findIndex((request) => request.path === `/api/v1/upload-items/${SCAN.id}/confirm-candidate`);
      return at >= 0 && sent.slice(at + 1).some((request) => request.method === "GET" && request.path === "/api/v1/upload-items");
    }).toBe(true);
    // 沒有送成：焦點回到按的那一顆，可以再按。
    await expect(yes).toBeFocused();
    await yes.click();
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.row.added"));
    expect(decisions(apiMock, "confirm").map((decision) => decision.body)).toEqual([{ paper_id: SCAN.candidate!.id }, { paper_id: changed.id }]);
  });

  test("while one card's request is out, pressing it again or its other button sends nothing more", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    const box = card(page, SCAN.id);
    const yes = box.getByRole("button", { name: text("upload:upload.confirm.yes") });
    // 用鍵盤按：WebKit 用滑鼠點按鈕本來就不會把焦點放到按鈕上。
    await yes.focus();
    await yes.press("Enter");
    await expect.poll(() => decisions(apiMock, "confirm")).toHaveLength(1);
    // 送出中：按鈕標成不能按（aria-disabled），焦點留在按的那一顆；再按同一顆、按另一顆都不送。
    await expect(yes).toHaveAttribute("aria-disabled", "true");
    await expect(yes).toBeFocused();
    await yes.press("Enter");
    // 另一顆用真的滑鼠點（照座標點；aria-disabled 的按鈕 Playwright 的 click() 會一直等它變成能按，所以用 page.mouse）。
    const other = await box.getByRole("button", { name: text("upload:upload.confirm.no") }).boundingBox();
    expect(other).not.toBeNull();
    await page.mouse.click(other!.x + other!.width / 2, other!.y + other!.height / 2);
    await syncPoint(page);
    expect(apiMock.upload.decisions.map((decision) => decision.kind)).toEqual(["confirm"]);
    release();
    await expect(box).toContainText(text("upload:upload.row.added"));
    await syncPoint(page);
    expect(apiMock.upload.decisions.map((decision) => decision.kind)).toEqual(["confirm"]);
  });

  test("a send that fails keeps focus on the button that was pressed (not the top of the page)", async ({ page, apiMock }) => {
    await open(page, apiMock);
    apiMock.upload.decisionResult = "failed";
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    const no = card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.no") });
    await no.focus();
    await no.press("Enter");
    // 送出中：焦點還在那一顆（不是原生 disabled，焦點不會掉到頁面最上面）。
    await expect.poll(() => decisions(apiMock, "reject")).toHaveLength(1);
    await expect(no).toHaveAttribute("aria-disabled", "true");
    await expect(no).toBeFocused();
    release();
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.row.sendFailed"));
    await expect(no).toBeFocused();
    await expect(no).not.toHaveAttribute("aria-disabled");
  });

  test("a send that fails after the user moved focus to another card leaves focus where the user put it", async ({ page, apiMock }) => {
    await open(page, apiMock);
    apiMock.upload.decisionResult = "failed";
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    const no = card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.no") });
    await no.focus();
    await no.press("Enter");
    await expect.poll(() => decisions(apiMock, "reject")).toHaveLength(1);
    // 送出中：使用者移到另一張的標題欄。
    const elsewhere = card(page, MANUAL.id).getByLabel(text("upload:upload.confirm.title"), { exact: true });
    await elsewhere.focus();
    const moves = await watchFocus(page);
    release();
    // 回來了：寫著沒有送出成功、按鈕解除送出中（焦點的判斷在同一次畫面更新做完）。
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.row.sendFailed"));
    await expect(no).not.toHaveAttribute("aria-disabled");
    await expect(elsewhere).toBeFocused();
    expect(await moves()).toEqual([]);
  });

  test("a send that fails after the user clicked a blank spot (focus on the page, the button still there) does not pull focus back", async ({ page, apiMock }) => {
    await open(page, apiMock);
    apiMock.upload.decisionResult = "failed";
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    const no = card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.no") });
    // 用滑鼠點：按下去焦點就在那一顆（WebKit 也是，UploadConfirm 的 SmButton 會放）。
    await no.click();
    await expect(no).toBeFocused();
    await expect.poll(() => decisions(apiMock, "reject")).toHaveLength(1);
    // 送出中：使用者移到另一張的標題欄，再點空白處（焦點在 body，按的那一顆還在）。
    await card(page, MANUAL.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).focus();
    await clickBlank(page);
    const moves = await watchFocus(page);
    release();
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.row.sendFailed"));
    await expect(no).not.toHaveAttribute("aria-disabled");
    expect(await page.evaluate(() => document.activeElement === document.body)).toBe(true);
    expect(await moves()).toEqual([]);
  });

  test("'not it' sent, then the user moved to another card: when it comes back (the button is gone) focus stays where the user put it", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    const no = card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.no") });
    await no.focus();
    await no.press("Enter");
    await expect.poll(() => decisions(apiMock, "reject")).toHaveLength(1);
    const elsewhere = card(page, MANUAL.id).getByLabel(text("upload:upload.confirm.title"), { exact: true });
    await elsewhere.focus();
    const moves = await watchFocus(page);
    release();
    // 回來了：那一張換成手填書目（「不是」不見了），它的「儲存」解除送出中。
    await expect(card(page, SCAN.id).getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeVisible();
    await expect(card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.save"), exact: true })).not.toHaveAttribute("aria-disabled");
    await expect(elsewhere).toBeFocused();
    expect(await moves()).toEqual([]);
  });

  test("'save all' ends with one refused after the user moved focus out of the section: focus stays where the user put it", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    expect(manual.length).toBeGreaterThanOrEqual(3);
    for (const entry of manual) await card(page, entry.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill(`Title ${entry.filename}`);
    // 最後一張卡在這裡（其餘照常回來），放行之後伺服器拒絕。
    const last = manual.at(-1)!;
    const [held, release] = gate();
    await page.route(`**/api/v1/upload-items/${last.id}/manual-entry`, async (route) => {
      await held;
      await route.fallback();
    });
    apiMock.upload.decisionProblems[last.id] = [500, "internal_error"];
    const saveAll = section(page).locator("[data-confirm=save-all]");
    await saveAll.focus();
    await saveAll.press("Enter");
    for (const entry of manual.slice(0, -1)) await expect(card(page, entry.id)).toContainText(text("upload:upload.row.added"));
    const elsewhere = page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") });
    await elsewhere.focus();
    const moves = await watchFocus(page);
    release();
    await expect(card(page, last.id)).toContainText(text("upload:upload.row.sendFailed"));
    await expect(card(page, last.id).getByRole("button", { name: text("upload:upload.confirm.save"), exact: true })).not.toHaveAttribute("aria-disabled");
    await expect(elsewhere).toBeFocused();
    expect(await moves()).toEqual([]);
  });

  test("'save all' pressed again while the first round is still out: nothing more is sent and focus stays on it", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    expect(manual.length).toBeGreaterThanOrEqual(2);
    for (const entry of manual) await card(page, entry.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill(`Title ${entry.filename}`);
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    const saveAll = section(page).locator("[data-confirm=save-all]");
    await saveAll.focus();
    await saveAll.press("Enter");
    await expect.poll(() => decisions(apiMock, "manual").length).toBe(manual.length);
    const moves = await watchFocus(page);
    await saveAll.press("Enter");
    await syncPoint(page);
    // 第二下：還在送的那幾張略過，沒有送。
    expect(decisions(apiMock, "manual")).toHaveLength(manual.length);
    release();
    for (const entry of manual) await expect(card(page, entry.id)).toContainText(text("upload:upload.row.added"));
    await expect(card(page, manual[0]!.id).locator("[data-confirm-file]")).toBeFocused();
    // 也不算送失敗：從第二下到全部回來，焦點只移過一次（全部回來之後到第一張的檔名），沒有被拉到哪一張的「儲存」；
    // 沒有任何一張寫「沒有送出成功」。
    expect(await moves()).toEqual([`upload-card-${manual[0]!.id}:file`]);
    await expect(section(page)).not.toContainText(text("upload:upload.row.sendFailed"));
    await syncPoint(page);
    expect(decisions(apiMock, "manual")).toHaveLength(manual.length);
  });

  test("'save all' pressed when one card has just come back and the others are still out: that one is sent again, the others are skipped, nothing is counted as failed", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    expect(manual.length).toBeGreaterThanOrEqual(2);
    for (const entry of manual) await card(page, entry.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill(`Title ${entry.filename}`);
    const first = manual[0]!;
    // 第一張第一次被伺服器拒絕、馬上回來；其餘卡在這裡。
    apiMock.upload.decisionProblems[first.id] = [500, "internal_error"];
    const [held, release] = gate();
    const arrived: string[] = [];
    await page.route("**/api/v1/upload-items/*/manual-entry", async (route) => {
      const id = new URL(route.request().url()).pathname.split("/")[4]!;
      arrived.push(id);
      if (id !== first.id) await held;
      await route.fallback();
    });
    // 第一張的回應讀完之後、畫面還沒更新之前（還畫著送出中）再按一次「全部儲存」：只排微任務，瀏覽器不會先畫。
    await page.evaluate((id) => {
      const text = Response.prototype.text;
      const state = window as unknown as { pressedWhileShownBusy?: boolean };
      Response.prototype.text = function (this: Response) {
        const read = text.call(this);
        if (state.pressedWhileShownBusy !== undefined || !this.url.endsWith(`/upload-items/${id}/manual-entry`)) return read;
        state.pressedWhileShownBusy = false;
        return read.then((body) => {
          let chain = Promise.resolve();
          for (let step = 0; step < 200; step += 1) chain = chain.then(() => undefined);
          void chain.then(() => {
            state.pressedWhileShownBusy = document.querySelector(`[id="upload-card-${id}"] [data-confirm=save]`)?.getAttribute("aria-disabled") === "true";
            document.querySelector<HTMLElement>("[data-confirm=save-all]")?.click();
          });
          return body;
        });
      };
    }, first.id);
    const saveAll = section(page).locator("[data-confirm=save-all]");
    await saveAll.focus();
    await saveAll.press("Enter");
    // 第二下：第一張再送一次（存好了），還在送的那幾張略過。
    await expect(card(page, first.id)).toContainText(text("upload:upload.row.added"));
    expect(await page.evaluate(() => (window as unknown as { pressedWhileShownBusy?: boolean }).pressedWhileShownBusy)).toBe(true);
    await syncPoint(page);
    expect(arrived.filter((id) => id === first.id)).toHaveLength(2);
    for (const entry of manual.slice(1)) expect(arrived.filter((id) => id === entry.id)).toHaveLength(1);
    await expect(card(page, first.id).locator("[data-confirm-file]")).toBeFocused();
    release();
    for (const entry of manual) await expect(card(page, entry.id)).toContainText(text("upload:upload.row.added"));
    await expect(section(page)).not.toContainText(text("upload:upload.row.sendFailed"));
    await syncPoint(page);
    expect(arrived).toHaveLength(manual.length + 1);
  });

  test("not enough space but the server gave no versions to compare: no sentence on the card, but the storage on the right still turns gold", async ({ page, apiMock }) => {
    const items = uploadItems("replace");
    const replace = items.find((item) => item.status === "replace_confirm")!;
    replace.replace = null;
    apiMock.upload.storage = structuredClone(UPLOAD_FIXTURES.storageFull);
    apiMock.upload.replaceResult = "upload_quota_exceeded";
    await open(page, apiMock, items);
    const traffic = trafficInOrder(page);
    const box = card(page, replace.id);
    const swap = box.getByRole("button", { name: text("upload:upload.confirm.swap") });
    await expect(storageGold(page)).not.toHaveClass(/text-accent-gold/);
    await swap.click();
    // 伺服器說空間不夠：等已用空間重讀回來、「換成新的」解除送出中（PR 6 第三輪修正 K3）。
    await expect.poll(() => {
      const at = traffic.findIndex((entry) => entry.kind === "response" && entry.path === `/api/v1/upload-items/${replace.id}/confirm-replace`);
      return at >= 0 && traffic.slice(at + 1).some((entry) => entry.kind === "response" && entry.path === "/api/v1/me/storage");
    }).toBe(true);
    await expect(swap).not.toHaveAttribute("aria-disabled");
    // 右欄照樣變金色（伺服器說過空間不夠）；卡片沒有數字可寫，那一句不寫（沒有原句可用）。按鈕還在。
    await expect(storageGold(page)).toHaveClass(/text-accent-gold/);
    const boxText = await box.evaluate((element) => element.textContent);
    expect(boxText).not.toContain(text("upload:upload.confirm.noSpace").split("{{")[0]!);
    expect(boxText).not.toContain(text("upload:upload.limit.toLibrary"));
    await expect(swap).toBeVisible();
    await expect(box.getByRole("button", { name: text("upload:upload.confirm.keep") })).toBeVisible();
  });

  test("the card is gone after the server's state changed (another tab): focus goes to the section heading", async ({ page, apiMock }) => {
    await open(page, apiMock);
    // 另一個分頁先處理掉：伺服器上那一項已經不是等確認（替身回 409 upload_item_status_changed），重讀之後那一張不畫。
    Object.assign(apiMock.upload.items.find((item) => item.id === SCAN.id)!, { status: "identifying", prior_status: "needs_confirm" });
    await card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.yes") }).click();
    await expect(card(page, SCAN.id)).toHaveCount(0);
    await expect(section(page).getByRole("heading", { level: 2 })).toBeFocused();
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

test.describe("the PDF's own title beside the candidate (the list's pdf_title)", () => {
  test("shows the title read from the PDF on the left, the database paper on the right", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const left = card(page, SCAN.id).locator("[data-confirm-pdf-title]");
    await expect(left).toContainText(text("upload:upload.confirm.inPdf"));
    expect(SCAN.pdf_title).not.toBe(SCAN.candidate!.title);
    const title = left.locator("[data-paper-text=title]");
    await expect(title).toHaveText(SCAN.pdf_title!);
    await expect(title).toHaveAttribute("lang", "en");
    await expect(card(page, SCAN.id).getByRole("link", { name: SCAN.candidate!.title, exact: true })).toBeVisible();
    // 桌機並排：PDF 的在左邊。
    const [a, b] = [await left.boundingBox(), await card(page, SCAN.id).getByRole("link", { name: SCAN.candidate!.title, exact: true }).boundingBox()];
    expect(a!.x + a!.width).toBeLessThanOrEqual(b!.x);
  });

  test("it is only text: markup in the PDF's title is shown as typed and makes no element; a long word wraps on a phone", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    const markup = `<img src=x onerror="document.title='run'"><a href="/library">x</a>${"W".repeat(300)}`;
    items.find((item) => item.id === SCAN.id)!.pdf_title = markup;
    await open(page, apiMock, items);
    const left = card(page, SCAN.id).locator("[data-confirm-pdf-title]");
    await expect(left.locator("[data-paper-text=title]")).toHaveText(markup);
    await expect(left.locator("img, a")).toHaveCount(0);
    await expect(page).not.toHaveTitle("run");
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  });

  for (const [name, value] of [["null", null], ["empty", ""], ["not sent by the server", undefined]] as const) {
    test(`${name}: no left column, the database paper alone as before`, async ({ page, apiMock }) => {
      const items = uploadItems("done");
      const scan = items.find((item) => item.id === SCAN.id)!;
      if (value === undefined) delete scan.pdf_title;
      else scan.pdf_title = value;
      await open(page, apiMock, items);
      await expect(card(page, SCAN.id).getByRole("link", { name: SCAN.candidate!.title, exact: true })).toBeVisible();
      await expect(card(page, SCAN.id).locator("[data-confirm-pdf-title]")).toHaveCount(0);
      await expect(card(page, SCAN.id)).not.toContainText(text("upload:upload.confirm.inPdf"));
    });
  }
});

test.describe("the two marks of a manual entry stay (the list's is_manual_entry)", () => {
  const marks = [text("upload:upload.confirm.manual"), text("upload:upload.confirm.unverified")];
  const saveAs = async (page: Page, title: string) => {
    await card(page, MANUAL.id).getByLabel(text("upload:upload.confirm.title"), { exact: true }).fill(title);
    await card(page, MANUAL.id).getByRole("button", { name: text("upload:upload.confirm.save"), exact: true }).click();
  };

  test("saved here, then the page is loaded again: the table row still has both; other rows have none", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await saveAs(page, "Platform trust");
    for (const mark of marks) await expect(row(page, MANUAL.id)).toContainText(mark);
    await page.reload();
    await expect(row(page, MANUAL.id)).toContainText("Platform trust");
    for (const mark of marks) await expect(row(page, MANUAL.id)).toContainText(mark);
    for (const mark of marks) await expect(page.locator("[data-upload-table]").getByText(mark, { exact: true })).toHaveCount(1);
  });

  test("saved in another tab: the card and the row both get them from the list", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await expect(card(page, MANUAL.id).getByLabel(text("upload:upload.confirm.title"), { exact: true })).toBeVisible();
    // 另一個分頁先存了；這一頁按「儲存」回 409，重讀清單。
    const item = apiMock.upload.items.find((entry) => entry.id === MANUAL.id)!;
    Object.assign(item, { status: "matched", prior_status: "needs_manual", is_manual_entry: true, paper: { ...SCAN.candidate!, id: "00000000-0000-4000-8000-000000000999", title: "Saved elsewhere", journal: null } });
    await saveAs(page, "Platform trust");
    await expect(card(page, MANUAL.id)).toContainText(text("upload:upload.row.added"));
    for (const mark of marks) {
      await expect(card(page, MANUAL.id)).toContainText(mark);
      await expect(row(page, MANUAL.id)).toContainText(mark);
    }
  });

  test("the moment it is saved: the card and the row turn into 'added' with both marks already there", async ({ page, apiMock }) => {
    await open(page, apiMock);
    // 記下這一張、這一列第一次畫成「已加入」時的字（之後才補上標記的話，這裡就少了）。
    await page.evaluate(
      ([id, added]) => {
        const seen: Record<string, string> = {};
        (window as unknown as { __firstAdded: Record<string, string> }).__firstAdded = seen;
        new MutationObserver(() => {
          const file = document.querySelector(`[data-upload-table] [data-upload-file="${id!}"]`);
          for (const [name, element] of [["card", document.getElementById(`upload-card-${id!}`)], ["row", file?.closest("[data-upload-row]")]] as const) {
            if (seen[name] === undefined && element?.textContent.includes(added!)) seen[name] = element.textContent;
          }
        }).observe(document.body, { childList: true, subtree: true, characterData: true });
      },
      [MANUAL.id, text("upload:upload.row.added")],
    );
    await saveAs(page, "Platform trust");
    await expect(card(page, MANUAL.id)).toContainText(text("upload:upload.row.added"));
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.added"));
    const first = await page.evaluate(() => (window as unknown as { __firstAdded: Record<string, string> }).__firstAdded);
    for (const mark of marks) {
      expect(first.card).toContain(mark);
      expect(first.row).toContain(mark);
    }
  });

  test("saved here, then the entry is deleted in another tab: the list says it is not a manual entry, so both marks go away", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await saveAs(page, "Platform trust");
    for (const mark of marks) await expect(row(page, MANUAL.id)).toContainText(mark);
    Object.assign(apiMock.upload.items.find((entry) => entry.id === MANUAL.id)!, { paper: null, is_manual_entry: false });
    // 在這一頁處理另一張，清單就重讀了。
    await card(page, SCAN.id).getByRole("button", { name: text("upload:upload.confirm.yes"), exact: true }).click();
    await expect(card(page, SCAN.id)).toContainText(text("upload:upload.row.added"));
    await expect(row(page, MANUAL.id)).toContainText(text("upload:upload.row.added"));
    for (const mark of marks) {
      await expect(row(page, MANUAL.id)).not.toContainText(mark);
      await expect(card(page, MANUAL.id)).not.toContainText(mark);
    }
  });

  test("just saved, and the list does not have the field at all (an older answer): the card and the row still show both", async ({ page, apiMock }) => {
    apiMock.upload.manualFlag = false;
    await open(page, apiMock);
    await saveAs(page, "Platform trust");
    await expect(card(page, MANUAL.id)).toContainText(text("upload:upload.row.added"));
    for (const mark of marks) {
      await expect(card(page, MANUAL.id)).toContainText(mark);
      await expect(row(page, MANUAL.id)).toContainText(mark);
    }
  });
});

test.describe("the year or the DOI is refused by the server (422)", () => {
  const FIELDS = [
    { name: "year", other: "doi", code: "upload_manual_year_invalid", sentence: text("upload:upload.confirm.badYear"), bad: "1700", good: "2024" },
    { name: "doi", other: "year", code: "upload_manual_doi_invalid", sentence: text("upload:upload.confirm.badDoi"), bad: "abc", good: "10.1234/abc" },
  ] as const;
  const input = (page: Page, itemId: string, name: string) => card(page, itemId).locator(`[data-confirm-field=${name}]`);
  const saveButton = (page: Page, itemId: string) => card(page, itemId).getByRole("button", { name: text("upload:upload.confirm.save"), exact: true });
  const GENERIC = text("upload:upload.row.sendFailed");

  for (const field of FIELDS) {
    test(`${field.name}: the sentence is under that field only, focus goes there, no general sentence; changing it takes it off`, async ({ page, apiMock }) => {
      await open(page, apiMock);
      const form = card(page, MANUAL.id);
      await input(page, MANUAL.id, "title").fill("Platform trust");
      await input(page, MANUAL.id, field.name).fill(field.bad);
      apiMock.upload.decisionProblems[MANUAL.id] = [422, field.code];
      await saveButton(page, MANUAL.id).click();
      const wrong = input(page, MANUAL.id, field.name);
      await expect(wrong).toBeFocused();
      await expect(wrong).toHaveAttribute("aria-invalid", "true");
      await expect(wrong).toHaveAccessibleDescription(field.sentence);
      await expect(form.getByText(field.sentence, { exact: true })).toHaveCount(1);
      await expect(wrong).toHaveValue(field.bad);
      for (const other of [field.other, "title", "authors", "venue"]) await expect(input(page, MANUAL.id, other)).not.toHaveAttribute("aria-invalid");
      await expect(form).not.toContainText(FIELDS.find((entry) => entry.name === field.other)!.sentence);
      await expect(page.getByText(GENERIC, { exact: true })).toHaveCount(0);
      // 改別的欄不拿掉；改那一欄就拿掉。
      await input(page, MANUAL.id, "venue").fill("Somewhere");
      await expect(wrong).toHaveAttribute("aria-invalid", "true");
      await wrong.fill(field.good);
      await expect(wrong).not.toHaveAttribute("aria-invalid");
      await expect(form).not.toContainText(field.sentence);
      await saveButton(page, MANUAL.id).click();
      await expect(form).toContainText(text("upload:upload.row.added"));
      expect(decisions(apiMock, "manual")).toHaveLength(2);
    });

    test(`${field.name}: saving again takes the sentence off while it is out; the same answer puts it back`, async ({ page, apiMock }) => {
      await open(page, apiMock);
      const form = card(page, MANUAL.id);
      await input(page, MANUAL.id, "title").fill("Platform trust");
      await input(page, MANUAL.id, field.name).fill(field.bad);
      apiMock.upload.decisionProblems[MANUAL.id] = [422, field.code];
      await saveButton(page, MANUAL.id).click();
      await expect(form).toContainText(field.sentence);
      const [held, release] = gate();
      apiMock.upload.actionGate = held;
      apiMock.upload.decisionProblems[MANUAL.id] = [422, field.code];
      await saveButton(page, MANUAL.id).click();
      await expect.poll(() => decisions(apiMock, "manual").length).toBe(2);
      await expect(form).not.toContainText(field.sentence);
      await expect(input(page, MANUAL.id, field.name)).not.toHaveAttribute("aria-invalid");
      release();
      await expect(form).toContainText(field.sentence);
      await expect(input(page, MANUAL.id, field.name)).toBeFocused();
      await expect(page.getByText(GENERIC, { exact: true })).toHaveCount(0);
    });
  }

  test("both wrong: the server names the year first; with the year corrected it names the DOI, and only that one is marked", async ({ page, apiMock }) => {
    const [year, doi] = FIELDS;
    const sent = () => decisions(apiMock, "manual").map((decision) => { const { year: y, doi: d } = decision.body as { year: number; doi: string }; return [y, d]; });
    await open(page, apiMock);
    await input(page, MANUAL.id, "title").fill("Platform trust");
    for (const field of FIELDS) await input(page, MANUAL.id, field.name).fill(field.bad);
    apiMock.upload.decisionProblems[MANUAL.id] = [422, year.code];
    await saveButton(page, MANUAL.id).click();
    await expect(input(page, MANUAL.id, "year")).toHaveAttribute("aria-invalid", "true");
    await expect(input(page, MANUAL.id, "doi")).not.toHaveAttribute("aria-invalid");
    await input(page, MANUAL.id, "year").fill(year.good);
    apiMock.upload.decisionProblems[MANUAL.id] = [422, doi.code];
    await saveButton(page, MANUAL.id).click();
    await expect(input(page, MANUAL.id, "doi")).toHaveAttribute("aria-invalid", "true");
    await expect(input(page, MANUAL.id, "doi")).toBeFocused();
    await expect(input(page, MANUAL.id, "year")).not.toHaveAttribute("aria-invalid");
    await expect(card(page, MANUAL.id)).not.toContainText(year.sentence);
    expect(sent()).toEqual([[Number(year.bad), doi.bad], [Number(year.good), doi.bad]]);
  });

  test("year: typing something the field does not take leaves the value as it is, so the sentence stays; a real change takes it off", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const year = input(page, MANUAL.id, "year");
    await input(page, MANUAL.id, "title").fill("Platform trust");
    await year.fill("1700");
    apiMock.upload.decisionProblems[MANUAL.id] = [422, FIELDS[0].code];
    await saveButton(page, MANUAL.id).click();
    await expect(year).toBeFocused();
    await year.press("End");
    // 第五個數字、英文字：都被濾掉。
    for (const key of ["5", "a"]) {
      await year.press(key);
      await expect(year).toHaveValue("1700");
      await expect(year).toHaveAttribute("aria-invalid", "true");
      await expect(year).toHaveAccessibleDescription(FIELDS[0].sentence);
    }
    await year.press("Backspace");
    await expect(year).toHaveValue("170");
    await expect(year).not.toHaveAttribute("aria-invalid");
    await expect(card(page, MANUAL.id)).not.toContainText(FIELDS[0].sentence);
  });

  for (const field of FIELDS) {
    test(`${field.name}: focus moved to the field, the sentence is not announced twice; focus already elsewhere, it is announced and focus stays`, async ({ page, apiMock }) => {
      await open(page, apiMock);
      const alert = card(page, MANUAL.id).getByRole("alert");
      await input(page, MANUAL.id, "title").fill("Platform trust");
      await input(page, MANUAL.id, field.name).fill(field.bad);
      apiMock.upload.decisionProblems[MANUAL.id] = [422, field.code];
      await saveButton(page, MANUAL.id).click();
      await expect(input(page, MANUAL.id, field.name)).toBeFocused();
      await expect(card(page, MANUAL.id)).toContainText(field.sentence);
      await expect(alert).toHaveCount(0);
      // 再送一次，回來之前焦點先移到別欄。
      const [held, release] = gate();
      apiMock.upload.actionGate = held;
      apiMock.upload.decisionProblems[MANUAL.id] = [422, field.code];
      await saveButton(page, MANUAL.id).click();
      await expect.poll(() => decisions(apiMock, "manual").length).toBe(2);
      await input(page, MANUAL.id, "venue").focus();
      release();
      await expect(alert).toHaveText(field.sentence);
      await expect(alert).toHaveCount(1);
      await expect(input(page, MANUAL.id, field.name)).toHaveAccessibleDescription(field.sentence);
      await expect(input(page, MANUAL.id, "venue")).toBeFocused();
    });
  }

  for (const [status, code] of [[422, "request_invalid"], [422, "upload_manual_title_invalid"], [500, "internal_error"]] as const) {
    test(`other refusals (${String(status)} ${code}) keep the general sentence, no field is marked, focus back on 'save'`, async ({ page, apiMock }) => {
      await open(page, apiMock);
      await input(page, MANUAL.id, "title").fill("Platform trust");
      apiMock.upload.decisionProblems[MANUAL.id] = [status, code];
      await saveButton(page, MANUAL.id).click();
      await expect(card(page, MANUAL.id)).toContainText(GENERIC);
      await expect(card(page, MANUAL.id).locator("[aria-invalid=true]")).toHaveCount(0);
      await expect(saveButton(page, MANUAL.id)).toBeFocused();
    });
  }

  test("a general failure after a field error: the field's sentence is gone, only the general one is left", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await input(page, MANUAL.id, "title").fill("Platform trust");
    apiMock.upload.decisionProblems[MANUAL.id] = [422, FIELDS[0].code];
    await saveButton(page, MANUAL.id).click();
    await expect(card(page, MANUAL.id)).toContainText(FIELDS[0].sentence);
    apiMock.upload.decisionProblems[MANUAL.id] = [500, "internal_error"];
    await saveButton(page, MANUAL.id).click();
    await expect(card(page, MANUAL.id)).toContainText(GENERIC);
    await expect(card(page, MANUAL.id)).not.toContainText(FIELDS[0].sentence);
    // 反過來：再被說年份不能用，通用的那一句拿掉。
    apiMock.upload.decisionProblems[MANUAL.id] = [422, FIELDS[0].code];
    await saveButton(page, MANUAL.id).click();
    await expect(card(page, MANUAL.id)).toContainText(FIELDS[0].sentence);
    await expect(card(page, MANUAL.id)).not.toContainText(GENERIC);
  });

  test("the field was changed while the save was out: the answer is about the old text, so the field is not marked and the general sentence shows", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await input(page, MANUAL.id, "title").fill("Platform trust");
    await input(page, MANUAL.id, "year").fill("1700");
    const [held, release] = gate();
    apiMock.upload.actionGate = held;
    apiMock.upload.decisionProblems[MANUAL.id] = [422, FIELDS[0].code];
    await saveButton(page, MANUAL.id).click();
    await expect.poll(() => decisions(apiMock, "manual").length).toBe(1);
    await input(page, MANUAL.id, "year").fill("2024");
    release();
    await expect(card(page, MANUAL.id)).toContainText(GENERIC);
    await expect(input(page, MANUAL.id, "year")).not.toHaveAttribute("aria-invalid");
    await expect(card(page, MANUAL.id)).not.toContainText(FIELDS[0].sentence);
  });

  test("'save all' with one year refused: its sentence is under its own field and focus goes to that field", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    for (const entry of manual) await input(page, entry.id, "title").fill(`Title ${entry.id}`);
    apiMock.upload.decisionProblems[manual[1]!.id] = [422, FIELDS[0].code];
    await section(page).locator("[data-confirm=save-all]").click();
    await expect(input(page, manual[1]!.id, "year")).toBeFocused();
    await expect(section(page).getByText(FIELDS[0].sentence, { exact: true })).toHaveCount(1);
    await expect(card(page, manual[1]!.id)).toContainText(FIELDS[0].sentence);
    await expect(page.getByText(GENERIC, { exact: true })).toHaveCount(0);
    for (const entry of manual.filter((_, index) => index !== 1)) await expect(card(page, entry.id)).toContainText(text("upload:upload.row.added"));
  });

  test("'save all' with two refused: focus goes to the first one, the other one's sentence is announced", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    for (const entry of manual) await input(page, entry.id, "title").fill(`Title ${entry.id}`);
    apiMock.upload.decisionProblems[manual[1]!.id] = [422, FIELDS[0].code];
    apiMock.upload.decisionProblems[manual[2]!.id] = [422, FIELDS[1].code];
    await section(page).locator("[data-confirm=save-all]").click();
    await expect(input(page, manual[1]!.id, "year")).toBeFocused();
    await expect(card(page, manual[2]!.id).getByRole("alert")).toHaveText(FIELDS[1].sentence);
    await expect(card(page, manual[1]!.id)).toContainText(FIELDS[0].sentence);
    await expect(card(page, manual[1]!.id).getByRole("alert")).toHaveCount(0);
  });

  test("'save all' with one title missing and one year refused: focus stays on the missing title, the year's sentence is announced", async ({ page, apiMock }) => {
    await open(page, apiMock, uploadItems("many"));
    const manual = UPLOAD_FIXTURES.scenarios.many.filter((item) => item.status === "needs_manual");
    for (const entry of manual.slice(1)) await input(page, entry.id, "title").fill(`Title ${entry.id}`);
    apiMock.upload.decisionProblems[manual[1]!.id] = [422, FIELDS[0].code];
    await section(page).locator("[data-confirm=save-all]").click();
    await expect(card(page, manual[1]!.id).getByRole("alert")).toHaveText(FIELDS[0].sentence);
    await expect(input(page, manual[0]!.id, "title")).toBeFocused();
  });
});
