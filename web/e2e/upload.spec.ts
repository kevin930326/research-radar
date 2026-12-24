// 上傳與匯入（Story 6.8；EXPERIENCE.md 畫面 14 第一、二段、State Patterns「14. 上傳與匯入」）與導覽列的金色小圓點、輪詢
// （Interaction Primitives「背景工作」、Kevin 2026-12-19 決定 11、185～187）。後端是 e2e/upload-mock.ts 的替身，資料全是假的。
// State Patterns 這幾列各有一個測試（epics.md Story 6.8 的 AR-69 條件）：空的、上傳中、背景辨認中、單一 PDF 失敗、網路中斷、超過 100 個、
// 儲存空間不夠、對不到論文、全部完成、開始之後、再上傳一批開始之後、處理完才發現空間不夠、失敗那一列按了「刪除」。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import type { Page } from "@playwright/test";

import { MEMBERS, gate, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { DEV_SITE, SITES } from "./pages.ts";
import { UPLOAD_FIXTURES, uploadItems } from "./upload-mock.ts";

const member = SITES[0]!;
const demo = SITES.find((site) => site.name === "demo")!;
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
const MiB = 1024 * 1024;
/** 替身建一批回的 ID（upload-mock.ts）。 */
const BATCH = "00000000-0000-4000-8000-0000000000c1";

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

function pdf(name: string, size = 16) {
  return { name, mimeType: "application/pdf", buffer: Buffer.alloc(size, 0x25) };
}

async function open(page: Page, viewport = DESKTOP) {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/upload`);
  await expect(page.getByRole("heading", { level: 1, name: text("upload:upload.page.title") })).toBeVisible();
}

async function choose(page: Page, files: ReturnType<typeof pdf>[]) {
  await page.locator("[data-upload-form] input[type=file]").setInputFiles(files);
}

const summary = (page: Page) => page.locator("[data-upload-summary]");
const rows = (page: Page) => page.locator("[data-upload-table] > [data-upload-row]");
const start = (page: Page) => page.locator("[data-upload=start]");

/**
 * 「開始」擋著：看起來是不能按的樣子、輔助工具報得出不能用（aria-disabled），按了也不會開始（第一段還在、沒有收起來，沒有開出批次）。
 * 按得下去（不是原生 disabled，焦點與說明還在）：Playwright 會等 aria-disabled 變掉，所以直接按。
 */
async function expectBlocked(page: Page, apiMock: ApiMockState) {
  await expect(start(page)).toHaveAttribute("data-blocked", "true");
  await expect(start(page)).toHaveAttribute("aria-disabled", "true");
  const batches = apiMock.upload.batches.length;
  await start(page).click({ force: true });
  await syncPoint(page);
  expect(apiMock.upload.batches).toHaveLength(batches);
  await expect(page.locator("[data-upload-form]")).toBeVisible();
  await expect(page.locator("[data-upload=again]")).toHaveCount(0);
}

function requests(apiMock: ApiMockState, method: string, path: string) {
  return apiMock.requests.filter((request) => request.method === method && request.path === path);
}

/** 照瀏覽器發出的順序記請求（page.on("request")；api-mock 的記錄要等標頭，順序不一定）。回傳「某個方法與路徑發了幾次」。 */
function countRequests(page: Page): (method: string, path: string) => number {
  const sent: { method: string; path: string }[] = [];
  page.on("request", (request) => sent.push({ method: request.method(), path: new URL(request.url()).pathname }));
  return (method, path) => sent.filter((request) => request.method === method && request.path === path).length;
}

/** 同步點：從頁面發一個已知的請求、等它出現；在它之前發出的請求都已經記下來（「沒有再讀」的斷言放在這之後）。 */
/** 等瀏覽器中止一份收檔的請求（取消、換人、登出）；放行假的收檔之前先等它，假的才認得出是中止的。 */
function putAborted(page: Page) {
  return page.waitForEvent("requestfailed", (request) => request.method() === "PUT" && /\/api\/v1\/uploads\/[^/]+\/items$/.test(new URL(request.url()).pathname));
}

/** 等某個路徑回某個狀態碼的回應整個收到（不只是請求發出）：「被拒絕之後」的斷言、離頁、快轉時鐘放在這之後。 */
function responded(page: Page, path: string, status: number) {
  const response = page.waitForResponse((candidate) => new URL(candidate.url()).pathname === path && candidate.status() === status);
  return async () => {
    await (await response).finished();
    await syncPoint(page);
  };
}

async function syncPoint(page: Page) {
  await Promise.all([
    page.waitForRequest((request) => new URL(request.url()).pathname === "/__sync-point"),
    page.evaluate(() => void fetch("/__sync-point").catch(() => undefined)),
  ]);
}

/**
 * 拖一份 PDF 到選檔區，讀檔（資料夾一層一層打開）停在半路：`window.__releaseDrop()` 才讀完。
 * 合成的拖放事件：dataTransfer 換成只有一個檔案項目的假物件（瀏覽器的真拖放測試裡做不出慢的讀檔）。
 */
async function dropSlowly(page: Page, filename: string) {
  await page.locator("[data-upload=pick]").evaluate((target, name) => {
    const entry = {
      name,
      isFile: true,
      isDirectory: false,
      file: (resolve: (file: File) => void) => {
        (window as unknown as { __releaseDrop: () => void }).__releaseDrop = () => resolve(new File([new Uint8Array(16)], name, { type: "application/pdf" }));
      },
    };
    const event = new DragEvent("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(event, "dataTransfer", { value: { items: [{ webkitGetAsEntry: () => entry }], files: [] } });
    target.dispatchEvent(event);
  }, filename);
  expect(await page.evaluate(() => "__releaseDrop" in window)).toBe(true);
}

async function releaseDrop(page: Page) {
  await page.evaluate(() => (window as unknown as { __releaseDrop: () => void }).__releaseDrop());
  await syncPoint(page);
}

interface AfterDelete {
  /** 「刪除」的按鈕解開的那一次畫完了（它的 effect 還沒跑）。 */
  drawn: boolean;
  /** 重讀到、還沒交給頁面的本文，照路徑分（同一個路徑可能讀不只一次）。 */
  reread: Map<string, (() => void)[]>;
  /** 重讀到的已經放行：後來的讀取不再扣住。 */
  released: boolean;
  /** React 排在後面、還沒跑的工作。 */
  later: (() => void)[];
}

/**
 * 做出慢的機器上才會碰到的順序（那時 CI 的 WebKit 會紅）：刪除送完、按鈕解開的那一次剛畫完、它的 effect 還沒跑，重讀的回應就全部到了。
 * React 用 MessageChannel 叫醒自己跑 effect，重讀的本文用 `Response.text()` 讀：兩個都先收著，由測試照順序放行，不等固定秒數。
 */
async function holdAfterDelete(page: Page) {
  await page.addInitScript(() => {
    const state: AfterDelete = { drawn: false, reread: new Map(), released: false, later: [] };
    Object.assign(window, { __afterDelete: state });
    let deleting = false;
    new MutationObserver((changes) => {
      for (const { target } of changes) {
        if (!(target instanceof HTMLButtonElement) || target.dataset.upload !== "delete") continue;
        if (target.disabled) deleting = true;
        else if (deleting) state.drawn = true;
      }
    }).observe(document, { subtree: true, attributeFilter: ["disabled"] });
    const Native = window.MessageChannel;
    window.MessageChannel = class extends Native {
      constructor() {
        super();
        const port = this.port1;
        Object.defineProperty(port, "onmessage", {
          set: (handler: (event: MessageEvent) => void) => {
            port.addEventListener("message", (event) => {
              if (state.drawn) state.later.push(() => handler.call(port, event));
              else handler.call(port, event);
            });
            port.start();
          },
        });
      }
    };
    const read = Response.prototype.text;
    Response.prototype.text = async function (this: Response) {
      const body = await read.call(this);
      const path = new URL(this.url).pathname;
      if (deleting && !state.released && !path.endsWith("/decline")) {
        await new Promise<void>((resolve) => state.reread.set(path, [...(state.reread.get(path) ?? []), resolve]));
      }
      return body;
    };
  });
}

const afterDelete = (page: Page) => page.evaluateHandle(() => (window as unknown as { __afterDelete: AfterDelete }).__afterDelete);

/** 看得到的按鈕與連結（第一段、第二段、右欄）不到 44×44 的（ADR-0037）。 */
async function smallTargets(page: Page): Promise<string[]> {
  await page.evaluate(() => document.fonts.ready);
  return page.locator("[data-upload-page]").evaluate((root) =>
    [...root.querySelectorAll<HTMLElement>("a[href], button, input")]
      .map((element) => ({ element, rect: element.getBoundingClientRect() }))
      .filter(({ element, rect }) => rect.width > 0 && rect.height > 0 && getComputedStyle(element).visibility !== "hidden")
      .filter(({ rect }) => rect.width < 43.5 || rect.height < 43.5)
      .map(({ element, rect }) => `${element.textContent ?? ""} ${String(rect.width)}×${String(rect.height)}`),
  );
}

test.describe("upload page: first section", () => {
  test("empty: only the first section, the storage rail, nothing selected", async ({ page, apiMock }) => {
    await open(page);
    await expect(page.getByText(text("upload:upload.drop.lead"))).toBeVisible();
    await expect(page.getByText(text("upload:upload.drop.limits"))).toBeVisible();
    await expect(page.getByText(text("upload:upload.form.warning"))).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: text("upload:upload.progress.heading") })).toHaveCount(0);
    await expectBlocked(page, apiMock);
    await expect(page.locator("[data-upload-storage]")).toContainText(fill(text("upload:upload.storage.value"), { used: "212 MB", limit: "1.5 GB" }));
    await expect(page.getByRole("main").getByRole("link", { name: text("upload:upload.page.back"), exact: true })).toHaveAttribute("href", "/library");
    expect(requests(apiMock, "POST", "/api/v1/uploads")).toEqual([]);
  });

  test("phone: 'choose PDF' only, the folder hint, no storage rail", async ({ page }) => {
    await open(page, PHONE);
    await expect(page.getByText(text("upload:upload.drop.pickMobile"), { exact: true })).toBeVisible();
    await expect(page.getByText(text("upload:upload.drop.lead"))).toBeHidden();
    await expect(page.getByText(text("upload:upload.drop.folderHint"))).toBeVisible();
    await expect(page.locator("[data-upload-storage]")).toBeHidden();
  });

  test("choosing shows 'N PDFs selected' with clear; the declaration explanation follows the checkbox", async ({ page, apiMock }) => {
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await expect(page.locator("[data-upload-chosen]")).toHaveText(`${fill(text("upload:upload.chosen.count"), { count: 2 })}${text("upload:upload.chosen.clear")}`);
    await expect(start(page)).not.toHaveAttribute("data-blocked");
    await expect(page.getByText(text("upload:upload.form.share"))).toBeVisible();
    await page.getByText(text("upload:upload.form.declare")).click();
    await expect(page.getByText(text("upload:upload.form.declareOn"))).toBeVisible();
    // 勾了下載聲明就沒有分享的選項（Kevin 2026-11-13 決定）。
    await expect(page.getByText(text("upload:upload.form.share"))).toHaveCount(0);
    await page.locator("[data-upload=clear]").click();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
    await expectBlocked(page, apiMock);
  });

  test("error: more than 100 is stopped before starting", async ({ page, apiMock }) => {
    await open(page);
    await choose(page, Array.from({ length: 101 }, (_, index) => pdf(`f${String(index)}.pdf`)));
    await expect(page.locator("[data-upload-limit]")).toHaveText(fill(text("upload:upload.limit.tooMany"), { count: 101 }));
    await expectBlocked(page, apiMock);
    expect(requests(apiMock, "POST", "/api/v1/uploads")).toEqual([]);
  });

  test("'start' while nothing can be sent: still reachable by keyboard and announced as unavailable, Enter / Space / click do nothing; choosing PDFs takes it off", async ({ page, apiMock, browserName }) => {
    await open(page);
    await expect(start(page)).toHaveAttribute("aria-disabled", "true");
    // 不是原生 disabled：從前一個控制項（分享的勾選框）按 Tab 就到，按 Enter、空白鍵、點下去都沒有事。
    // webkit 的 Tab 預設只走表單元件，Alt+Tab 才走全部（同 a11y-floor.spec.ts）。
    await expect(start(page)).not.toHaveAttribute("disabled");
    await page.locator("[data-upload=share]").focus();
    await page.keyboard.press(browserName === "webkit" ? "Alt+Tab" : "Tab");
    await expect(start(page)).toBeFocused();
    await start(page).press("Enter");
    await start(page).press("Space");
    // 焦點先看再點：WebKit 用滑鼠點按鈕本來就不會把焦點留在按鈕上。
    await expect(start(page)).toBeFocused();
    await start(page).click({ force: true });
    await syncPoint(page);
    expect(requests(apiMock, "POST", "/api/v1/uploads")).toEqual([]);
    await expect(page.locator("[data-upload-limit]")).toHaveCount(0);
    // 超過 100 個也擋；選了可以送的就拿掉，清掉又回來。
    await choose(page, Array.from({ length: 101 }, (_, index) => pdf(`p${String(index)}.pdf`)));
    await expect(start(page)).toHaveAttribute("aria-disabled", "true");
    await choose(page, [pdf("a.pdf")]);
    await expect(start(page)).not.toHaveAttribute("aria-disabled");
    await page.locator("[data-upload=clear]").click();
    await expect(start(page)).toHaveAttribute("aria-disabled", "true");
    await choose(page, [pdf("a.pdf")]);
    // 沒有 force：Playwright 自己等它可以按（還標著停用就會按不下去）。
    await start(page).click();
    await expect.poll(() => apiMock.upload.received).toEqual(["a.pdf"]);
  });

  test("the batch fails after the lock: 'start' is available again and the same PDFs can be sent (not left marked as unavailable)", async ({ page, apiMock }) => {
    const [batchGate, releaseBatch] = gate();
    apiMock.upload.batchGate = batchGate;
    apiMock.upload.batchResult = "failed";
    await open(page);
    await choose(page, [pdf("a.pdf")]);
    await start(page).click();
    await expect(start(page)).toHaveAttribute("aria-disabled", "true");
    await expect.poll(() => apiMock.upload.batches.length).toBe(1);
    releaseBatch();
    await expect(page.locator("[data-upload-limit]")).toHaveText(text("upload:upload.row.sendFailed"));
    await expect(start(page)).not.toHaveAttribute("aria-disabled");
    apiMock.upload.batchGate = null;
    apiMock.upload.batchResult = "ok";
    await start(page).click();
    await expect.poll(() => apiMock.upload.received).toEqual(["a.pdf"]);
  });

  test("error: not enough space comes from the server (409): the sentence with N from the re-read storage, the rest still sent", async ({ page, apiMock }) => {
    // 前端不先擋（/me/storage 沒有收檔用的寬限，PR 5 決定紀錄）：選得再大也能按「開始」，由伺服器每一份各自判斷。
    apiMock.upload.storage = { used_bytes: 1496 * MiB, limit_bytes: 1536 * MiB };
    apiMock.upload.sendByName = { "big.pdf": "upload_quota_exceeded" };
    const count = countRequests(page);
    await open(page);
    await choose(page, [pdf("big.pdf", 41 * MiB), pdf("small.pdf")]);
    await page.getByText(text("upload:upload.form.declare")).click();
    await expect(page.locator("[data-upload-limit]")).toHaveCount(0);
    await expect(start(page)).not.toHaveAttribute("data-blocked");
    const storageReads = count("GET", "/api/v1/me/storage");
    // 伺服器量的時候已用空間又多了一點：N 照重讀的那一份。
    apiMock.upload.storage = { used_bytes: 1500.5 * MiB, limit_bytes: 1536 * MiB };
    await start(page).click();
    const limit = page.locator("[data-upload-limit]");
    await expect(limit).toHaveText(`${fill(text("upload:upload.limit.noSpace"), { mb: 35 })}${text("upload:upload.limit.toLibrary")}`);
    await expect(limit.getByRole("link", { name: text("upload:upload.limit.toLibrary") })).toHaveAttribute("href", "/library");
    expect(count("GET", "/api/v1/me/storage")).toBeGreaterThan(storageReads);
    const big = rows(page).filter({ hasText: "big.pdf" });
    await expect(big).toContainText(text("upload:upload.row.overQuota"));
    await expect(big).not.toContainText(text("upload:upload.row.sendFailed"));
    await expect.poll(() => apiMock.upload.received).toEqual(["small.pdf"]);
    expect(requests(apiMock, "PUT", `/api/v1/uploads/${BATCH}/items`)).toHaveLength(2);
    await expect(page.locator("[data-upload-storage] p").first()).toHaveClass(/text-accent-gold/);
  });

  test("the batch could not be created: the PDFs and the checkboxes stay as the member left them, start again works", async ({ page, apiMock }) => {
    apiMock.upload.batchResult = "failed";
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await page.getByText(text("upload:upload.form.declare")).click();
    await start(page).click();
    await expect(page.locator("[data-upload-limit]")).toHaveText(text("upload:upload.row.sendFailed"));
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 2 }));
    await expect(page.locator("[data-upload=declare]")).toBeChecked();
    await expect(rows(page)).toHaveCount(0);
    apiMock.upload.batchResult = "ok";
    await start(page).click();
    await expect.poll(() => apiMock.upload.received.toSorted()).toEqual(["a.pdf", "b.pdf"]);
    expect(apiMock.upload.batches).toEqual([
      { declared: true, share_out_of_scope: false, file_count: 2 },
      { declared: true, share_out_of_scope: false, file_count: 2 },
    ]);
  });

  test("cancelled while the batch is being created, then the batch fails: starting again does not send the cancelled PDF", async ({ page, apiMock }) => {
    const [batchGate, releaseBatch] = gate();
    apiMock.upload.batchGate = batchGate;
    apiMock.upload.batchResult = "failed";
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await start(page).click();
    await expect.poll(() => apiMock.upload.batches.length).toBe(1);
    await rows(page).filter({ hasText: "a.pdf" }).locator("[data-upload=cancel]").click();
    // 取消的同時從已選的拿掉。
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 1 }));
    releaseBatch();
    await expect(page.locator("[data-upload-limit]")).toHaveText(text("upload:upload.row.sendFailed"));
    apiMock.upload.batchGate = null;
    apiMock.upload.batchResult = "ok";
    await start(page).click();
    await expect.poll(() => apiMock.upload.received).toEqual(["b.pdf"]);
    expect(apiMock.upload.batches).toEqual([
      { declared: false, share_out_of_scope: false, file_count: 2 },
      { declared: false, share_out_of_scope: false, file_count: 1 },
    ]);
  });

  test("while the batch is being created the first section is locked: choosing, clearing and the checkboxes do nothing; success clears it", async ({ page, apiMock }) => {
    const [batchGate, releaseBatch] = gate();
    apiMock.upload.batchGate = batchGate;
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await page.getByText(text("upload:upload.form.declare")).click();
    await start(page).click();
    await expect.poll(() => apiMock.upload.batches.length).toBe(1);
    // 看得出不能操作（同擋著的「開始」）。
    for (const name of ["pick", "clear", "start"]) await expect(page.locator(`[data-upload=${name}]`)).toHaveAttribute("data-blocked", "true");
    await expect(page.locator("[data-upload=declare]").locator("xpath=ancestor::label")).toHaveAttribute("data-blocked", "true");
    // 輔助工具也報得出暫時不能用（aria-disabled 在實際的控制項上）。
    for (const name of ["pick", "clear", "start", "declare"]) await expect(page.locator(`[data-upload=${name}]`)).toHaveAttribute("aria-disabled", "true");
    await choose(page, [pdf("c.pdf")]);
    await page.locator("[data-upload=clear]").click({ force: true });
    await page.getByText(text("upload:upload.form.declare")).click({ force: true });
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 2 }));
    await expect(page.locator("[data-upload=declare]")).toBeChecked();
    releaseBatch();
    await expect(page.locator("[data-upload=again]")).toBeVisible();
    await expect.poll(() => apiMock.upload.received.toSorted()).toEqual(["a.pdf", "b.pdf"]);
    expect(apiMock.upload.batches).toEqual([{ declared: true, share_out_of_scope: false, file_count: 2 }]);
    // 成功才清：再上傳一批時沒有已選的、勾選框沒勾。
    await page.locator("[data-upload=again]").click();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
    await expect(page.locator("[data-upload=declare]")).not.toBeChecked();
  });

  test("the batch fails after the lock: the first section unlocks with the checkboxes as the member left them before starting", async ({ page, apiMock }) => {
    const [batchGate, releaseBatch] = gate();
    apiMock.upload.batchGate = batchGate;
    apiMock.upload.batchResult = "failed";
    await open(page);
    await choose(page, [pdf("a.pdf")]);
    await page.getByText(text("upload:upload.form.share")).click();
    await start(page).click();
    await expect.poll(() => apiMock.upload.batches.length).toBe(1);
    await expect(page.locator("[data-upload=share]")).toHaveAttribute("aria-disabled", "true");
    // aria-disabled 的勾選框（點的是它的字）Playwright 當成不能按：force 直接點。
    await page.getByText(text("upload:upload.form.share")).click({ force: true });
    await expect(page.locator("[data-upload=share]")).toBeChecked();
    releaseBatch();
    await expect(page.locator("[data-upload-limit]")).toHaveText(text("upload:upload.row.sendFailed"));
    await expect(page.locator("[data-upload=clear]")).not.toHaveAttribute("data-blocked");
    for (const name of ["pick", "clear", "start", "share"]) await expect(page.locator(`[data-upload=${name}]`)).not.toHaveAttribute("aria-disabled");
    await expect(page.locator("[data-upload=share]")).toBeChecked();
    await expect(page.locator("[data-upload=declare]")).not.toBeChecked();
    // 解開了：使用者自己可以改。
    await page.getByText(text("upload:upload.form.share")).click();
    await expect(page.locator("[data-upload=share]")).not.toBeChecked();
  });

  test("a drop still being read when 'start' is pressed: the late result changes neither the selection nor what is sent", async ({ page, apiMock }) => {
    const [batchGate, releaseBatch] = gate();
    apiMock.upload.batchGate = batchGate;
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await dropSlowly(page, "late.pdf");
    await start(page).click();
    await expect.poll(() => apiMock.upload.batches.length).toBe(1);
    // 鎖住的時候讀完：丟掉。
    await releaseDrop(page);
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 2 }));
    releaseBatch();
    await expect(page.locator("[data-upload=again]")).toBeVisible();
    await expect.poll(() => apiMock.upload.received.toSorted()).toEqual(["a.pdf", "b.pdf"]);
    expect(apiMock.upload.batches).toEqual([{ declared: false, share_out_of_scope: false, file_count: 2 }]);
    await page.locator("[data-upload=again]").click();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
  });

  test("a drop still being read when the batch fails: the late result does not replace the PDFs left to start again", async ({ page, apiMock }) => {
    const [batchGate, releaseBatch] = gate();
    apiMock.upload.batchGate = batchGate;
    apiMock.upload.batchResult = "failed";
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await dropSlowly(page, "late.pdf");
    await start(page).click();
    await expect.poll(() => apiMock.upload.batches.length).toBe(1);
    releaseBatch();
    await expect(page.locator("[data-upload-limit]")).toHaveText(text("upload:upload.row.sendFailed"));
    await expect(page.locator("[data-upload=clear]")).not.toHaveAttribute("data-blocked");
    // 解開之後才讀完：按「開始」之前那一次拖放已經不是最新的，丟掉。
    await releaseDrop(page);
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 2 }));
    apiMock.upload.batchGate = null;
    apiMock.upload.batchResult = "ok";
    await start(page).click();
    await expect.poll(() => apiMock.upload.received.toSorted()).toEqual(["a.pdf", "b.pdf"]);
  });

  test("the batch carries exactly what the checkboxes say (red line: the declaration is never assumed)", async ({ page, apiMock }) => {
    await open(page);
    await choose(page, [pdf("a.pdf")]);
    await page.getByText(text("upload:upload.form.share")).click();
    await start(page).click();
    await expect(summary(page)).toBeVisible();
    await page.locator("[data-upload=again]").click();
    await choose(page, [pdf("b.pdf")]);
    // 再上傳一批時勾選框回到沒勾（預設不勾）。
    await expect(page.locator("[data-upload=declare]")).not.toBeChecked();
    await page.getByText(text("upload:upload.form.declare")).click();
    await start(page).click();
    await expect.poll(() => apiMock.upload.batches.length).toBe(2);
    expect(apiMock.upload.batches).toEqual([
      { declared: false, share_out_of_scope: true, file_count: 1 },
      { declared: true, share_out_of_scope: false, file_count: 1 },
    ]);
  });

  test("not a PDF is listed as not accepted and never sent", async ({ page, apiMock }) => {
    await open(page);
    await choose(page, [{ name: "note.docx", mimeType: "application/msword", buffer: Buffer.from("x") }, pdf("a.pdf")]);
    await start(page).click();
    await expect(rows(page).filter({ hasText: "note.docx" })).toContainText(text("upload:upload.row.notPdf"));
    await expect.poll(() => apiMock.upload.received).toEqual(["a.pdf"]);
  });

  test("not accepted and cancelled rows are only on this page; 'all N' matches the summary", async ({ page, apiMock }) => {
    let release = () => {};
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    apiMock.upload.sendByName = { "b.pdf": "hold" };
    await open(page);
    await choose(page, [{ name: "note.docx", mimeType: "application/msword", buffer: Buffer.from("x") }, pdf("a.pdf"), pdf("b.pdf")]);
    await start(page).click();
    await expect.poll(() => apiMock.upload.putsStarted).toBe(2);
    const abort = putAborted(page);
    await rows(page).filter({ hasText: "b.pdf" }).locator("[data-upload=cancel]").click();
    await abort;
    release();
    await expect.poll(() => apiMock.upload.putsHandled).toBe(2);
    await expect(rows(page)).toHaveCount(3);
    await page.getByRole("main").getByRole("link", { name: text("upload:upload.page.back"), exact: true }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect(page.locator("[data-upload-page]")).toHaveCount(0);
    await page.goBack();
    await expect(rows(page).filter({ hasText: "a.pdf" })).toBeVisible();
    await expect(rows(page)).toHaveCount(1);
    await expect(page.getByText("note.docx")).toHaveCount(0);
  });

  test("20 PDFs plus one that is not a PDF: 'all 20' is the default (the not-accepted one is not counted)", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    for (let index = 0; index < 8; index += 1) items.push({ ...uploadItems("done")[0]!, id: `00000000-0000-4000-8000-0000000008${String(index).padStart(2, "0")}` });
    apiMock.upload.items = items;
    await open(page);
    await page.locator("[data-upload=again]").click();
    await choose(page, [{ name: "note.docx", mimeType: "application/msword", buffer: Buffer.from("x") }]);
    await start(page).click();
    const toggle = page.getByRole("group", { name: text("upload:upload.filter.label") });
    await expect(toggle.getByRole("button").nth(1)).toHaveText(fill(text("upload:upload.filter.all"), { count: 20 }));
    await expect(summary(page).locator("p")).toContainText(fill(text("upload:upload.summary.total"), { count: 20 }));
    await expect(toggle.getByRole("button").nth(1)).toHaveAttribute("aria-pressed", "true");
    // 「沒加入的」照畫面 14 也列不接受的。
    await expect(toggle.getByRole("button").nth(0)).toHaveText(fill(text("upload:upload.filter.notAdded"), { count: 4 }));
  });
});

test.describe("upload page: progress", () => {
  test("loading while uploading: percent, cancel, 'uploading n/N'; after start the first section folds", async ({ page, apiMock }) => {
    let release = () => {};
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await start(page).click();
    await expect(summary(page)).toHaveText(fill(text("upload:upload.progress.uploading"), { done: 0, total: 2 }));
    await expect(page.locator("[data-upload-form]")).toHaveCount(0);
    await expect(page.locator("[data-upload=again]")).toHaveText(text("upload:upload.form.again"));
    // 每一列的百分比（傳到哪裡看瀏覽器，這裡只看是「N%」）。
    await expect(rows(page).filter({ hasText: "a.pdf" }).getByText(/^\d{1,3}%$/)).toBeVisible();
    await expect.poll(() => apiMock.upload.putsStarted).toBe(2);
    const abort = putAborted(page);
    await rows(page).filter({ hasText: "b.pdf" }).locator("[data-upload=cancel]").click();
    await abort;
    await expect(rows(page).filter({ hasText: "b.pdf" })).toContainText(text("upload:upload.row.cancelled"));
    // 已取消的不算進總結的 PDF 數。
    await expect(summary(page)).toHaveText(fill(text("upload:upload.progress.uploading"), { done: 0, total: 1 }));
    apiMock.upload.send = "ok";
    release();
    await expect(rows(page).filter({ hasText: "a.pdf" })).toContainText(text("upload:upload.row.identifying"));
    // 取消的那一份沒有被記成收下。
    await expect.poll(() => apiMock.upload.putsHandled).toBe(2);
    expect(apiMock.upload.received).toEqual(["a.pdf"]);
    // 「開始之後」：點了「再上傳一批」才展開。
    await page.locator("[data-upload=again]").click();
    await expect(page.locator("[data-upload-form]")).toBeVisible();
  });

  test("loading in the background: 'processing n/N, you can leave'; the list is read again only while something is processing", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
    apiMock.upload.items = uploadItems("processing");
    apiMock.qa.status.processing_uploads = 7;
    const count = countRequests(page);
    await page.clock.install();
    await open(page);
    await expect(summary(page)).toHaveText(fill(text("upload:upload.progress.processing"), { done: 5, total: 12 }));
    await expect(rows(page).filter({ hasText: text("upload:upload.row.identifying") })).toHaveCount(7);
    const reads = () => count("GET", "/api/v1/upload-items");
    const before = reads();
    await page.clock.fastForward(1000);
    await expect.poll(reads).toBeGreaterThan(before);
    // 都有結果了：不再讀。
    apiMock.upload.items = uploadItems("done");
    apiMock.qa.status.processing_uploads = 0;
    await page.clock.fastForward(1000);
    await expect(summary(page)).toContainText(fill(text("upload:upload.summary.total"), { count: 12 }));
    await syncPoint(page);
    const after = reads();
    await page.clock.fastForward(30_000);
    await syncPoint(page);
    expect(reads()).toBe(after);
  });

  test("only 'looked up later' left: the list keeps being read and the row and the summary update by themselves", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
    const items = uploadItems("done");
    const deferred = items.find((item) => item.status === "failed")!;
    Object.assign(deferred, { status: "lookup_deferred", prior_status: "identifying" });
    apiMock.upload.items = items;
    const count = countRequests(page);
    await page.clock.install();
    await open(page);
    await expect(rows(page).filter({ hasText: deferred.filename })).toContainText(text("upload:upload.row.deferred"));
    await expect(summary(page).locator("p")).toContainText(fill(text("upload:upload.summary.deferred"), { count: 1 }));
    const statusReads = count("GET", "/api/v1/me/status");
    Object.assign(deferred, { status: "matched", prior_status: "lookup_deferred", paper: items[0]!.paper });
    await page.clock.fastForward(1000);
    await expect(summary(page).locator("p")).not.toContainText(fill(text("upload:upload.summary.deferred"), { count: 1 }));
    await expect(summary(page).locator("p")).toContainText(fill(text("upload:upload.summary.added"), { count: 9 }));
    await expect(rows(page).filter({ hasText: deferred.filename })).toContainText(text("upload:upload.row.added"));
    // 導覽列的輪詢條件不變（處理中是 0）：我的狀態沒有因為這一頁定時讀。
    await syncPoint(page);
    expect(count("GET", "/api/v1/me/status")).toBe(statusReads);
  });

  test("polling uses client-config's seconds", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 30 };
    apiMock.upload.items = uploadItems("processing");
    const count = countRequests(page);
    await page.clock.install();
    await open(page);
    await expect(summary(page)).toBeVisible();
    await syncPoint(page);
    const before = count("GET", "/api/v1/upload-items");
    // 預設的 5 秒過了兩次：沒有再讀。
    await page.clock.fastForward(11_000);
    await syncPoint(page);
    expect(count("GET", "/api/v1/upload-items")).toBe(before);
    await page.clock.fastForward(20_000);
    await expect.poll(() => count("GET", "/api/v1/upload-items")).toBe(before + 1);
  });

  test("polling got 401 or 409, then the server recovered: coming back to the page is not treated as signed out or swapped", async ({ page, apiMock }) => {
    for (const refusal of ["expired", "memberChanged"] as const) {
      apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
      apiMock.upload.items = uploadItems("processing");
      apiMock.upload.itemsResult = "ok";
      const count = countRequests(page);
      await page.clock.install();
      await open(page);
      await expect(summary(page)).toBeVisible();
      const reads = count("GET", "/api/v1/upload-items");
      apiMock.upload.itemsResult = refusal;
      const refused = responded(page, "/api/v1/upload-items", refusal === "expired" ? 401 : 409);
      await page.clock.fastForward(1000);
      await refused();
      expect(count("GET", "/api/v1/upload-items")).toBe(reads + 1);
      // 拒絕已經進到快取，頁面還在、沒有被當成登出或換人。
      await expect(page).toHaveURL(/\/upload$/);
      await expect(page.locator("[data-upload-page]")).toBeVisible();
      await page.getByRole("main").getByRole("link", { name: text("upload:upload.page.back"), exact: true }).click();
      await expect(page).toHaveURL(/\/library$/);
      await expect(page.locator("[data-upload-page]")).toHaveCount(0);
      apiMock.upload.itemsResult = "ok";
      const me = count("GET", "/api/v1/me");
      await page.goBack();
      await expect(summary(page)).toBeVisible();
      await expect.poll(() => count("GET", "/api/v1/upload-items")).toBe(reads + 2);
      await syncPoint(page);
      await expect(page).toHaveURL(/\/upload$/);
      // 換人流程會多問一次「我是誰」：沒有（回到這一頁時路由本來就問一次）。
      expect(count("GET", "/api/v1/me")).toBeLessThanOrEqual(me + 1);
      expect(count("POST", "/api/v1/auth/logout")).toBe(0);
    }
  });

  test("all done: the summary sentence, 'to my library', the not-added / all switch (all by default up to 20)", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    await open(page);
    const parts = [
      fill(text("upload:upload.summary.total"), { count: 12 }),
      fill(text("upload:upload.summary.added"), { count: 8 }),
      fill(text("upload:upload.summary.outOfScope"), { count: 1 }),
      text("upload:upload.summary.separator"),
      fill(text("upload:upload.summary.duplicate"), { count: 1 }),
      text("upload:upload.summary.separator"),
      fill(text("upload:upload.summary.awaiting"), { count: 2 }),
      text("upload:upload.summary.separator"),
      fill(text("upload:upload.summary.failed"), { count: 1 }),
    ];
    await expect(summary(page).locator("p")).toHaveText(parts.join(""));
    await expect(summary(page).getByRole("link", { name: text("upload:upload.summary.toLibrary") })).toHaveAttribute("href", "/library");
    const toggle = page.getByRole("group", { name: text("upload:upload.filter.label") });
    await expect(toggle.getByRole("button")).toHaveText([fill(text("upload:upload.filter.notAdded"), { count: 3 }), fill(text("upload:upload.filter.all"), { count: 12 })]);
    await expect(toggle.getByRole("button").nth(1)).toHaveAttribute("aria-pressed", "true");
    await expect(rows(page)).toHaveCount(12);
    await toggle.getByRole("button").nth(0).click();
    await expect(rows(page)).toHaveCount(3);
    // 追蹤範圍外的加標記；標題連到論文頁。
    await toggle.getByRole("button").nth(1).click();
    await expect(rows(page).nth(2)).toContainText(text("upload:upload.row.outOfScope"));
    await expect(rows(page).nth(0).getByRole("link")).toHaveAttribute("href", `/papers/${UPLOAD_FIXTURES.scenarios.done[0]!.paper!.id}`);
  });

  test("more than 20 PDFs: the switch starts on 'not added'", async ({ page, apiMock }) => {
    const many = uploadItems("done");
    for (let index = 0; index < 10; index += 1) many.push({ ...uploadItems("done")[0]!, id: `00000000-0000-4000-8000-0000000008${String(index).padStart(2, "0")}` });
    apiMock.upload.items = many;
    await open(page);
    const toggle = page.getByRole("group", { name: text("upload:upload.filter.label") });
    await expect(toggle.getByRole("button").nth(0)).toHaveAttribute("aria-pressed", "true");
    await expect(rows(page)).toHaveCount(3);
  });

  // 點了跳到第三段那一張是 Story 6.9 補（第三段還沒有）；這裡只驗連結的目的地。
  test("no basis: 'not found, fill in the reference' is a link to its card's address in the third section", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    await open(page);
    const manual = UPLOAD_FIXTURES.scenarios.done.find((item) => item.status === "needs_manual")!;
    await expect(page.getByRole("link", { name: text("upload:upload.row.manual") })).toHaveAttribute("href", `#upload-card-${manual.id}`);
    await expect(page.getByRole("link", { name: text("upload:upload.row.confirm") })).toBeVisible();
  });

  test("error: one PDF failed — retry keeps the row in place as identifying; the rest are untouched", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    await open(page);
    const failed = rows(page).filter({ hasText: text("upload:upload.row.failed") });
    await expect(failed.locator("[data-upload=retry]")).toHaveText(text("upload:upload.row.retry"));
    await expect(failed.locator("[data-upload=delete]")).toHaveText(text("upload:upload.row.delete"));
    await page.getByRole("group", { name: text("upload:upload.filter.label") }).getByRole("button").nth(0).click();
    await failed.locator("[data-upload=retry]").click();
    await expect(rows(page).nth(2)).toContainText(text("upload:upload.row.identifying"));
    // 重試的那一列留在「沒加入的」裡，切換不收起來。
    await expect(rows(page)).toHaveCount(3);
    await expect(rows(page).filter({ hasText: text("upload:upload.row.added") })).toHaveCount(0);
  });

  test("a deleted PDF shows 'PDF already deleted, upload again' without retry", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    Object.assign(items[11]!, { status: "expired", prior_status: "failed" });
    apiMock.upload.items = items;
    await open(page);
    await expect(rows(page).nth(11)).toHaveText(`${items[11]!.filename}${text("upload:upload.row.expired")}`);
  });

  // mcp-1225 PR 1（題 6，Kevin 2026-12-23 決定）：短句是長句的開頭，所以整列的字都比，不只看有沒有出現。
  for (const [scenario, key] of [
    ["expiredKept", "kept"],
    ["expiredGone", "keptGone"],
  ] as const) {
    test(`a replace that expired after 7 days (${scenario}): the title and '${key}', still counted as not replaced`, async ({ page, apiMock }) => {
      const scenarios: Record<string, ApiMockState["upload"]["items"]> = UPLOAD_FIXTURES.scenarios;
      apiMock.upload.items = structuredClone(scenarios[scenario]!);
      const [item] = apiMock.upload.items;
      for (const viewport of [DESKTOP, PHONE]) {
        await open(page, viewport);
        await expect(rows(page)).toHaveCount(1);
        await expect(rows(page).first()).toHaveText(`${item!.filename}${item!.paper!.title}${text(`upload:upload.row.${key}`)}`);
        await expect(rows(page).first()).toHaveAttribute("data-upload-row", "kept");
        await expect(summary(page).locator("p")).toContainText(fill(text("upload:upload.summary.kept"), { count: 1 }));
      }
    });
  }

  test("delete on the failed row: it becomes 'not added' and the summary moves one from failed to not added", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    await open(page);
    await rows(page).nth(11).locator("[data-upload=delete]").click();
    await expect(rows(page).nth(11)).toContainText(text("upload:upload.row.declined"));
    await expect(summary(page).locator("p")).not.toContainText(fill(text("upload:upload.summary.failed"), { count: 1 }));
    await expect(summary(page).locator("p")).toContainText(fill(text("upload:upload.summary.declined"), { count: 1 }));
    expect(requests(apiMock, "POST", "/api/v1/upload-items/decline").map((request) => request.body)).toEqual([{ item_ids: [UPLOAD_FIXTURES.scenarios.done[11]!.id] }]);
  });

  test("error: network cut — the message with 'continue uploading'; continuing sends the rest", async ({ page, apiMock }) => {
    apiMock.upload.send = "network";
    await open(page);
    await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
    await start(page).click();
    const alert = page.getByRole("alert").filter({ hasText: fill(text("upload:upload.progress.cut"), { count: 0 }) });
    await expect(alert).toBeVisible();
    apiMock.upload.send = "ok";
    await alert.locator("[data-upload=resume]").click();
    await expect.poll(() => apiMock.upload.received.toSorted()).toEqual(["a.pdf", "b.pdf"]);
    await expect(alert).toHaveCount(0);
  });

  test("upload another batch after starting: new PDFs join the same table at the end, the summary counts all", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    await open(page);
    await page.locator("[data-upload=again]").click();
    await choose(page, [pdf("new.pdf")]);
    await start(page).click();
    await expect(rows(page)).toHaveCount(13);
    await expect(rows(page).nth(12)).toContainText("new.pdf");
    await expect(summary(page)).toHaveText(fill(text("upload:upload.progress.processing"), { done: 12, total: 13 }));
    // 已經出現的切換留著。
    await expect(page.getByRole("group", { name: text("upload:upload.filter.label") })).toBeVisible();
  });

  test("over quota found after identifying: the row with 'to my library' and the summary part", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("overQuota");
    await open(page);
    const row = rows(page).filter({ hasText: text("upload:upload.row.overQuota") });
    await expect(row.getByRole("link", { name: text("upload:upload.limit.toLibrary") })).toHaveAttribute("href", "/library");
    await expect(summary(page).locator("p")).toContainText(fill(text("upload:upload.summary.overQuota"), { count: 1 }));
  });

  test("first read 401 goes to login as expired", async ({ page, apiMock }) => {
    apiMock.upload.itemsResult = "expired";
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/upload`);
    await expect(page).toHaveURL(/\/login\?/);
  });

  test("first read 409 goes through the member-change flow (asks 'who am I' again) and reads again", async ({ page, apiMock }) => {
    apiMock.upload.itemsQueue = ["memberChanged"];
    apiMock.upload.items = uploadItems("done");
    const count = countRequests(page);
    await open(page);
    await expect(summary(page)).toBeVisible();
    expect(count("GET", "/api/v1/upload-items")).toBe(2);
    // 進頁 1 次＋換人流程問一次「我是誰」＋重跑路由的登入檢查 1 次。
    expect(count("GET", "/api/v1/me")).toBe(3);
    await expect(page).toHaveURL(/\/upload$/);
  });

  test("401 while sending: the queue stops and the page goes to login as expired", async ({ page, apiMock }) => {
    apiMock.upload.send = "expired";
    await open(page);
    await choose(page, ["1", "2", "3", "4", "5", "6"].map((name) => pdf(`${name}.pdf`)));
    await start(page).click();
    await expect(page).toHaveURL(/\/login\?/);
    // 同時在傳的 4 份之外，沒有再送。
    expect(requests(apiMock, "PUT", `/api/v1/uploads/${BATCH}/items`).length).toBeLessThanOrEqual(4);
  });

  test("401 while sending after leaving the upload page: the member frame takes it over and goes to login as expired", async ({ page, apiMock }) => {
    let release = () => {};
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    await open(page);
    await choose(page, [pdf("a.pdf")]);
    await start(page).click();
    await expect.poll(() => apiMock.upload.putsStarted).toBe(1);
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect(page.locator("[data-upload-page]")).toHaveCount(0);
    apiMock.upload.send = "expired";
    release();
    await expect(page).toHaveURL(/\/login\?.*expired=true/);
  });

  test("409 while sending after leaving the upload page for the notice page: the member frame runs the member-change flow once", async ({ page, apiMock }) => {
    let release = () => {};
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    const count = countRequests(page);
    await open(page);
    await choose(page, [pdf("a.pdf")]);
    await start(page).click();
    await expect.poll(() => apiMock.upload.putsStarted).toBe(1);
    // 離開到使用須知（頁尾的連結，站內換頁）。
    await page.locator("[data-site-footer]").getByRole("link", { name: text("common:footer.links.notice") }).click();
    await expect(page).toHaveURL(/\/notice$/);
    await expect(page.locator("[data-upload-page]")).toHaveCount(0);
    await syncPoint(page);
    const me = count("GET", "/api/v1/me");
    apiMock.upload.send = "memberChanged";
    const changed = responded(page, `/api/v1/uploads/${BATCH}/items`, 409);
    release();
    await changed();
    // 換人流程問一次「我是誰」＋重跑路由的登入檢查 1 次（同一位：留在原頁）。
    await expect.poll(() => count("GET", "/api/v1/me")).toBe(me + 2);
    await syncPoint(page);
    expect(count("GET", "/api/v1/me")).toBe(me + 2);
    await expect(page).toHaveURL(/\/notice$/);
    expect(count("POST", "/api/v1/auth/logout")).toBe(0);
  });

  test("focus after an action whose button goes away: start → 'upload another batch' → drop zone; clear → drop zone; retry and delete → that row", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    Object.assign(items[10]!, { status: "failed", prior_status: "identifying", paper: null });
    apiMock.upload.items = items;
    await open(page);
    await page.locator("[data-upload=again]").press("Enter");
    await expect(page.locator("[data-upload=pick]")).toBeFocused();
    await choose(page, [pdf("a.pdf")]);
    await page.locator("[data-upload=clear]").press("Enter");
    await expect(page.locator("[data-upload=pick]")).toBeFocused();
    await choose(page, [pdf("a.pdf")]);
    await start(page).press("Enter");
    await expect(page.locator("[data-upload=again]")).toBeFocused();
    const failed = items[11]!;
    await rows(page).filter({ hasText: failed.filename }).locator("[data-upload=retry]").press("Enter");
    await expect(page.locator(`[data-upload-file="${failed.id}"]`)).toBeFocused();
    // 刪除之後那一列還在（變成「沒有加入」）：焦點在那一列的檔名。
    await page.locator(`[data-upload-file="${items[10]!.id}"]`).locator("xpath=..").locator("[data-upload=delete]").press("Enter");
    await expect(rows(page).filter({ has: page.locator(`[data-upload-file="${items[10]!.id}"]`) })).toContainText(text("upload:upload.row.declined"));
    await expect(page.locator(`[data-upload-file="${items[10]!.id}"]`)).toBeFocused();
  });

  test("focus after delete when the row leaves the list: the next row, the previous row when it was the last", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    Object.assign(items[10]!, { status: "failed", prior_status: "identifying", paper: null });
    apiMock.upload.items = items;
    apiMock.upload.declineDrops = true;
    await open(page);
    const file = (index: number) => page.locator(`[data-upload-file="${items[index]!.id}"]`);
    await file(10).locator("xpath=..").locator("[data-upload=delete]").press("Enter");
    await expect(file(10)).toHaveCount(0);
    await expect(file(11)).toBeFocused();
    await file(11).locator("xpath=..").locator("[data-upload=delete]").press("Enter");
    await expect(file(11)).toHaveCount(0);
    await expect(file(9)).toBeFocused();
  });

  test("focus after deleting the only row on 'not added' when it leaves the list: the table heading", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    // 「沒加入的」只剩失敗的那一列（等確認、查不到的改成已加入）。
    for (const index of [7, 8]) Object.assign(items[index]!, { status: "matched", prior_status: null, manual_reason: null, paper: items[0]!.paper });
    apiMock.upload.items = items;
    apiMock.upload.declineDrops = true;
    await open(page);
    const toggle = page.getByRole("group", { name: text("upload:upload.filter.label") });
    await toggle.getByRole("button").nth(0).click();
    await expect(rows(page)).toHaveCount(1);
    const only = page.locator(`[data-upload-file="${items[11]!.id}"]`);
    await only.locator("xpath=..").locator("[data-upload=delete]").press("Enter");
    await expect(only).toHaveCount(0);
    await expect(page.locator("#upload-progress")).toBeFocused();
  });

  test("focus after delete when the list is read again before the effects of the previous render have run: still the next row", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    Object.assign(items[10]!, { status: "failed", prior_status: "identifying", paper: null });
    apiMock.upload.items = items;
    apiMock.upload.declineDrops = true;
    await holdAfterDelete(page);
    await open(page);
    const file = (index: number) => page.locator(`[data-upload-file="${items[index]!.id}"]`);
    await file(10).locator("xpath=..").locator("[data-upload=delete]").press("Enter");
    const state = await afterDelete(page);
    const paths = ["/api/v1/me/status", "/api/v1/me/storage", "/api/v1/upload-items"];
    await expect.poll(() => state.evaluate(({ drawn, reread }, wanted) => [drawn, ...wanted.filter((path) => reread.has(path))], paths)).toEqual([true, ...paths]);
    // 按鈕解開的那一次，effect 真的還扣著；沒有扣到的話，下面就不是要驗的順序。
    await expect.poll(() => state.evaluate(({ later }) => later.length)).toBeGreaterThan(0);
    await expect(file(10)).toHaveCount(1);
    await state.evaluate((held) => {
      held.released = true;
      for (const waiting of held.reread.values()) for (const deliver of waiting) deliver();
    });
    await expect(file(10)).toHaveCount(0);
    await state.evaluate((held) => {
      held.drawn = false;
      for (const run of held.later.splice(0)) run();
    });
    await expect(file(11)).toBeFocused();
  });

  test("focus moves once after an action: drawing again leaves it where the user put it", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    await open(page);
    await page.locator("[data-upload=again]").press("Enter");
    await expect(page.locator("[data-upload=pick]")).toBeFocused();
    const declare = page.locator("[data-upload=declare]");
    await declare.press("Space");
    await expect(declare).toBeChecked();
    // 讓瀏覽器跑過一輪，再畫的那一次的 effect 才一定跑完了。
    await syncPoint(page);
    await expect(declare).toBeFocused();
  });

  test("buttons and links are at least 44×44 while choosing, uploading and when done", async ({ page, apiMock }) => {
    let release = () => {};
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    apiMock.upload.items = uploadItems("done");
    for (const viewport of [DESKTOP, PHONE]) {
      await open(page, viewport);
      expect(await smallTargets(page)).toEqual([]);
      await page.locator("[data-upload=again]").click();
      await choose(page, [pdf("a.pdf"), pdf("b.pdf")]);
      await page.getByText(text("upload:upload.form.declare")).click();
      expect(await smallTargets(page)).toEqual([]);
      await start(page).click();
      await expect(rows(page).filter({ hasText: "a.pdf" }).locator("[data-upload=cancel]")).toBeVisible();
      expect(await smallTargets(page)).toEqual([]);
      await page.getByRole("main").getByRole("link", { name: text("upload:upload.page.back"), exact: true }).click();
    }
    release();
  });

  test("the 409 'not enough space' note: its 'delete PDFs in my library' link is at least 44×44, folded and open", async ({ page, apiMock }) => {
    apiMock.upload.sendByName = { "big.pdf": "upload_quota_exceeded" };
    for (const viewport of [DESKTOP, PHONE]) {
      await open(page, viewport);
      await choose(page, [pdf("big.pdf")]);
      await start(page).click();
      const note = page.locator("[data-upload-limit]");
      await expect(note.getByRole("link", { name: text("upload:upload.limit.toLibrary") })).toBeVisible();
      await expect(page.locator("[data-upload-form]")).toHaveCount(0);
      expect(await smallTargets(page)).toEqual([]);
      await page.locator("[data-upload=again]").click();
      await expect(page.locator("[data-upload-form] [data-upload-limit]").getByRole("link", { name: text("upload:upload.limit.toLibrary") })).toBeVisible();
      expect(await smallTargets(page)).toEqual([]);
    }
  });

  test("another member: B's upload page has none of A's rows, the checkbox is unchecked, and A's held upload is aborted", async ({ page, apiMock }) => {
    let release = () => {};
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    await open(page);
    await choose(page, [pdf("from-a.pdf")]);
    await page.getByText(text("upload:upload.form.declare")).click();
    await start(page).click();
    await expect(rows(page).filter({ hasText: "from-a.pdf" })).toBeVisible();
    await expect.poll(() => apiMock.upload.putsStarted).toBe(1);
    // 另一個分頁換成 B 登入：換頁時「我是誰」認到 B。
    apiMock.member = MEMBERS[1]!;
    const abort = putAborted(page);
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await page.goBack();
    await expect(page.getByRole("heading", { level: 1, name: text("upload:upload.page.title") })).toBeVisible();
    await expect(page.locator("[data-upload-form]")).toBeVisible();
    await expect(rows(page)).toHaveCount(0);
    await expect(page.getByText("from-a.pdf")).toHaveCount(0);
    await expect(page.locator("[data-upload=declare]")).not.toBeChecked();
    await abort;
    apiMock.upload.send = "ok";
    release();
    await expect.poll(() => apiMock.upload.putsHandled).toBe(1);
    expect(apiMock.upload.received).toEqual([]);
  });

  test("an old 409 from a write that comes back after the member change finished does not run the member change again", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    Object.assign(items[10]!, { status: "failed", prior_status: "identifying", paper: null });
    apiMock.upload.items = items;
    const [actionGate, releaseAction] = gate();
    apiMock.upload.actionGate = actionGate;
    const count = countRequests(page);
    await open(page);
    const row = (index: number) => rows(page).filter({ has: page.locator(`[data-upload-file="${items[index]!.id}"]`) });
    // A 按的「重試」卡在伺服器（送到的時候還是 A）。
    await row(11).locator("[data-upload=retry]").click();
    await expect.poll(() => requests(apiMock, "POST", `/api/v1/upload-items/${items[11]!.id}/retry`).length).toBe(1);
    // 另一個分頁換成 B：A 的下一個寫入回 409，第一次換人流程跑完（B 的上傳頁讀到清單）。
    apiMock.member = MEMBERS[1]!;
    const me = count("GET", "/api/v1/me");
    const reads = count("GET", "/api/v1/upload-items");
    await row(10).locator("[data-upload=delete]").click();
    await expect.poll(() => count("GET", "/api/v1/me")).toBe(me + 2);
    await expect.poll(() => count("GET", "/api/v1/upload-items")).toBe(reads + 1);
    await expect(summary(page)).toBeVisible();
    await syncPoint(page);
    const afterSwap = count("GET", "/api/v1/me");
    // 卡住的「重試」現在才回 409：舊回應，不再跑一次換人流程（不再多問「我是誰」）。
    apiMock.upload.actionResult = "memberChanged";
    const old = responded(page, `/api/v1/upload-items/${items[11]!.id}/retry`, 409);
    releaseAction();
    await old();
    expect(count("GET", "/api/v1/me")).toBe(afterSwap);
    await expect(page).toHaveURL(/\/upload$/);
  });

  test("during the member swap (the route still shows the previous member) the upload page neither reads nor writes", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    const count = countRequests(page);
    await open(page);
    await expect(summary(page)).toBeVisible();
    await syncPoint(page);
    const uploadCalls = () => apiMock.requests.filter((request) => request.path.startsWith("/api/v1/upload") || request.path === "/api/v1/me/storage").length;
    const before = uploadCalls();
    // 換成 B；A 的「刪除」回 409，換人流程開始。重跑路由的登入檢查那一次「我是誰」卡住：這段期間路由還是 A、快取已經是 B。
    apiMock.member = MEMBERS[1]!;
    const [first, releaseFirst] = gate();
    apiMock.meGate = first;
    const me = count("GET", "/api/v1/me");
    await rows(page).nth(11).locator("[data-upload=delete]").click();
    await expect.poll(() => count("GET", "/api/v1/me")).toBe(me + 1);
    const [second, releaseSecond] = gate();
    releaseFirst();
    apiMock.meGate = second;
    await expect.poll(() => count("GET", "/api/v1/me")).toBe(me + 2);
    await syncPoint(page);
    // 「刪除」那一次之外，沒有讀清單、已用空間，也沒有寫入。
    expect(uploadCalls()).toBe(before + 1);
    apiMock.meGate = null;
    releaseSecond();
    await expect.poll(uploadCalls).toBeGreaterThan(before + 1);
    await expect(summary(page)).toBeVisible();
    await expect(page).toHaveURL(/\/upload$/);
  });

  /**
   * 換成 B、A 的「刪除」回 409 起換人流程；重跑路由的登入檢查那一次「我是誰」卡住（路由還是 A、快取已經是 B）。
   * 回傳放行那一次的函式。
   */
  async function holdMemberSwap(page: Page, apiMock: ApiMockState, count: (method: string, path: string) => number) {
    apiMock.member = MEMBERS[1]!;
    const [first, releaseFirst] = gate();
    apiMock.meGate = first;
    const me = count("GET", "/api/v1/me");
    await rows(page).filter({ hasText: text("upload:upload.row.failed") }).locator("[data-upload=delete]").click();
    await expect.poll(() => count("GET", "/api/v1/me")).toBe(me + 1);
    const [second, releaseSecond] = gate();
    releaseFirst();
    apiMock.meGate = second;
    await expect.poll(() => count("GET", "/api/v1/me")).toBe(me + 2);
    await syncPoint(page);
    return () => {
      apiMock.meGate = null;
      releaseSecond();
    };
  }

  test("a batch that comes back during the member swap sends no PDF (the shared queue checks the swap before every send)", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    const [batchGate, releaseBatch] = gate();
    apiMock.upload.batchGate = batchGate;
    const count = countRequests(page);
    const puts = () => count("PUT", `/api/v1/uploads/${BATCH}/items`);
    await open(page);
    await expect(summary(page)).toBeVisible();
    await page.locator("[data-upload=again]").click();
    await choose(page, [pdf("a.pdf")]);
    await start(page).click();
    await expect.poll(() => apiMock.upload.batches.length).toBe(1);
    const releaseSwap = await holdMemberSwap(page, apiMock, count);
    // A 的建批現在才成功回來：換人途中，不發收檔。
    const batchBack = responded(page, "/api/v1/uploads", 201);
    releaseBatch();
    await batchBack();
    expect(puts()).toBe(0);
    // 換人流程做完（路由換成 B）：A 的佇列清掉，也不送。
    releaseSwap();
    await expect(page.getByText("a.pdf")).toHaveCount(0);
    await expect(summary(page)).toBeVisible();
    await syncPoint(page);
    expect(puts()).toBe(0);
    expect(apiMock.upload.received).toEqual([]);
  });

  test("cancel during the member swap does not start the next queued PDF", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    let release = () => {};
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    const count = countRequests(page);
    const puts = () => count("PUT", `/api/v1/uploads/${BATCH}/items`);
    await open(page);
    await expect(summary(page)).toBeVisible();
    await page.locator("[data-upload=again]").click();
    await choose(page, ["1", "2", "3", "4", "5"].map((name) => pdf(`${name}.pdf`)));
    await start(page).click();
    await expect.poll(() => apiMock.upload.putsStarted).toBe(4);
    const releaseSwap = await holdMemberSwap(page, apiMock, count);
    // 換人途中取消一份在傳的：空出的名額不補排隊的第 5 份。
    const abort = putAborted(page);
    await rows(page).filter({ hasText: "1.pdf" }).locator("[data-upload=cancel]").click();
    await abort;
    await syncPoint(page);
    expect(puts()).toBe(4);
    releaseSwap();
    await expect(rows(page).filter({ hasText: "2.pdf" })).toHaveCount(0);
    await expect(summary(page)).toBeVisible();
    await syncPoint(page);
    expect(puts()).toBe(4);
    apiMock.upload.send = "ok";
    release();
    await expect.poll(() => apiMock.upload.putsHandled).toBe(4);
    expect(apiMock.upload.received).toEqual([]);
  });

  test("logging out aborts the uploads still going", async ({ page, apiMock }) => {
    let release = () => {};
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = new Promise((resolve) => (release = resolve));
    await open(page);
    await choose(page, [pdf("a.pdf")]);
    await start(page).click();
    await expect(rows(page).filter({ hasText: "a.pdf" })).toBeVisible();
    await expect.poll(() => apiMock.upload.putsStarted).toBe(1);
    const abort = putAborted(page);
    await page.getByRole("button", { name: text("nav:nav.account.trigger") }).click();
    await page.getByRole("menuitem", { name: text("nav:nav.account.logout") }).click();
    await expect(page).toHaveURL(/\/login/);
    await abort;
    apiMock.upload.send = "ok";
    release();
    await expect.poll(() => apiMock.upload.putsHandled).toBe(1);
    expect(apiMock.upload.received).toEqual([]);
  });
});

test.describe("navigation dot and polling", () => {
  test("a finished, unseen upload puts a gold dot on 'my library' (desktop, menu button, full menu); the upload page marks it seen", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    apiMock.qa.status.unseen_uploads = 12;
    apiMock.upload.unseenByBatch = { [UPLOAD_FIXTURES.scenarios.done[0]!.batch_id]: 12 };
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/notice`);
    const library = page.locator("header nav").getByRole("link", { name: /^我的文獻庫/ });
    await expect(library.locator("[data-upload-dot]")).toBeVisible();
    await expect(library).toHaveAccessibleName(`${text("nav:nav.links.library")} ${text("nav:nav.uploads.done")}`);
    await page.setViewportSize(PHONE);
    const menu = page.getByRole("button", { name: text("nav:nav.menu.open") });
    await expect(menu.locator("[data-upload-dot]")).toBeVisible();
    // 「選單」的名稱是 aria-label：「有上傳做完了」掛在說明上。
    await expect(menu).toHaveAccessibleName(text("nav:nav.menu.open"));
    await expect(menu).toHaveAccessibleDescription(text("nav:nav.uploads.done"));
    await menu.click();
    await expect(page.getByRole("dialog").getByRole("link", { name: /^我的文獻庫/ }).locator("[data-upload-dot]")).toBeVisible();
    await page.getByRole("button", { name: text("nav:nav.menu.close") }).click();
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/upload`);
    await expect.poll(() => apiMock.upload.seen).toEqual([UPLOAD_FIXTURES.scenarios.done[0]!.batch_id]);
    await expect(page.locator("[data-upload-dot]")).toHaveCount(0);
    await page.getByRole("main").getByRole("link", { name: text("upload:upload.page.back"), exact: true }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect(page.locator("[data-upload-dot]")).toHaveCount(0);
  });

  test("two batches: only the finished one is marked seen; the other one after it finishes; a failed mark is sent again", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
    const done = uploadItems("done");
    const second = "00000000-0000-4000-8000-0000000000d2";
    const later = uploadItems("processing").map((item, index) => ({ ...item, id: `00000000-0000-4000-8000-0000000009${String(index).padStart(2, "0")}`, batch_id: second }));
    apiMock.upload.items = [...done, ...later];
    apiMock.qa.status.unseen_uploads = 12;
    apiMock.qa.status.processing_uploads = 7;
    apiMock.upload.unseenByBatch = { [done[0]!.batch_id]: 12 };
    apiMock.upload.seenQueue = ["failed"];
    await page.clock.install();
    await open(page);
    // 第一次沒有送成（伺服器錯誤），下一次讀到清單時再送。
    await page.clock.fastForward(1000);
    await expect.poll(() => apiMock.upload.seen).toEqual([done[0]!.batch_id]);
    expect(requests(apiMock, "POST", `/api/v1/uploads/${done[0]!.batch_id}/seen`)).toHaveLength(2);
    expect(requests(apiMock, "POST", `/api/v1/uploads/${second}/seen`)).toHaveLength(0);
    // 第二批做完。
    for (const item of apiMock.upload.items.filter((candidate) => candidate.batch_id === second && candidate.status === "identifying")) {
      Object.assign(item, { status: "matched", prior_status: "identifying", paper: done[0]!.paper });
    }
    apiMock.qa.status.unseen_uploads = 12;
    apiMock.qa.status.processing_uploads = 0;
    apiMock.upload.unseenByBatch = { [second]: 12 };
    await page.clock.fastForward(1000);
    await expect.poll(() => apiMock.upload.seen).toEqual([done[0]!.batch_id, second]);
  });

  test("a cut-off list (total is more than the items) is not used to mark batches seen", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    apiMock.upload.itemsTotal = 250;
    apiMock.qa.status.unseen_uploads = 1;
    await open(page);
    await expect(summary(page)).toBeVisible();
    await syncPoint(page);
    expect(requests(apiMock, "POST", `/api/v1/uploads/${UPLOAD_FIXTURES.scenarios.done[0]!.batch_id}/seen`)).toHaveLength(0);
  });

  test("'seen' only uses the list read after this visit: the list left in the cache by the last visit is not used", async ({ page, apiMock }) => {
    const items = uploadItems("done");
    const batch = items[0]!.batch_id;
    apiMock.upload.items = items;
    const count = countRequests(page);
    await open(page);
    await expect(summary(page)).toBeVisible();
    await page.getByRole("main").getByRole("link", { name: text("upload:upload.page.back"), exact: true }).click();
    await expect(page).toHaveURL(/\/library$/);
    // 離開的期間同一批多了一份還在辨認的，也有做完還沒看的（導覽列換頁時讀到）。
    items.push({ ...items[0]!, id: "00000000-0000-4000-8000-0000000008ff", filename: "later.pdf", status: "identifying", prior_status: "received", paper: null });
    apiMock.qa.status.unseen_uploads = 1;
    const statusReads = count("GET", "/api/v1/me/status");
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.search") }).click();
    await expect.poll(() => count("GET", "/api/v1/me/status")).toBe(statusReads + 1);
    await syncPoint(page);
    await page.goBack();
    await page.goBack();
    await expect(rows(page).filter({ hasText: "later.pdf" })).toBeVisible();
    await syncPoint(page);
    // 快取裡的舊清單說那一批都做完了；這次進頁讀到的說還在辨認：不送。
    expect(requests(apiMock, "POST", `/api/v1/uploads/${batch}/seen`)).toHaveLength(0);
  });

  test("one batch, all done, the first 'seen' fails: it is sent again on the same page without another list read", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    const batch = UPLOAD_FIXTURES.scenarios.done[0]!.batch_id;
    apiMock.qa.status.unseen_uploads = 12;
    apiMock.upload.unseenByBatch = { [batch]: 12 };
    apiMock.upload.seenQueue = ["failed"];
    const count = countRequests(page);
    await page.clock.install();
    const failed = responded(page, `/api/v1/uploads/${batch}/seen`, 500);
    await open(page);
    await failed();
    const listReads = count("GET", "/api/v1/upload-items");
    // 沒有東西在處理：清單不會再讀；隔 5 秒（沒讀 client-config 時的秒數）再送一次。
    await page.clock.fastForward(5000);
    await expect.poll(() => apiMock.upload.seen).toEqual([batch]);
    expect(requests(apiMock, "POST", `/api/v1/uploads/${batch}/seen`)).toHaveLength(2);
    expect(count("GET", "/api/v1/upload-items")).toBe(listReads);
    await expect(page.locator("[data-upload-dot]")).toHaveCount(0);
  });

  test("nothing processing: my status is read once per page change, never on a timer", async ({ page }) => {
    const count = countRequests(page);
    await page.clock.install();
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/notice`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const reads = () => count("GET", "/api/v1/me/status");
    await expect.poll(reads).toBe(1);
    await page.clock.fastForward(60_000);
    await syncPoint(page);
    expect(reads()).toBe(1);
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect.poll(reads).toBe(2);
    await page.clock.fastForward(60_000);
    await syncPoint(page);
    expect(reads()).toBe(2);
  });

  test("on the QA page the navigation never reads my status, even while processing: only the QA page's own read", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
    apiMock.qa.status.processing_uploads = 3;
    const count = countRequests(page);
    await page.clock.install();
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/notice`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect.poll(() => count("GET", "/api/v1/me/status")).toBe(1);
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.qa") }).click();
    await expect(page).toHaveURL(/\/qa/);
    await expect.poll(() => count("GET", "/api/v1/me/status")).toBe(2);
    await page.clock.fastForward(30_000);
    await syncPoint(page);
    expect(count("GET", "/api/v1/me/status")).toBe(2);
    // 換到別頁：導覽列再讀，處理中大於 0 所以接著輪詢。
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.search") }).click();
    await expect.poll(() => count("GET", "/api/v1/me/status")).toBe(3);
  });

  test("polling while processing stops silently on 409 and 401: no member swap, no login page, no extra 'who am I', no logout", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
    apiMock.qa.status.processing_uploads = 1;
    const count = countRequests(page);
    await page.clock.install();
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/notice`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const reads = () => count("GET", "/api/v1/me/status");
    const meReads = () => count("GET", "/api/v1/me");
    await expect.poll(reads).toBe(1);
    const me = meReads();
    // 第二次讀的回應收完才換成 409（不然替身可能拿 409 回第二次讀）。
    const second = responded(page, "/api/v1/me/status", 200);
    await page.clock.fastForward(1000);
    await second();
    expect(reads()).toBe(2);
    apiMock.qa.statusResult = "memberChanged";
    const changed = responded(page, "/api/v1/me/status", 409);
    await page.clock.fastForward(1000);
    await changed();
    expect(reads()).toBe(3);
    await page.clock.fastForward(30_000);
    await syncPoint(page);
    expect(reads()).toBe(3);
    expect(meReads()).toBe(me);
    await expect(page).toHaveURL(/\/notice$/);
    // 401 也一樣。
    apiMock.qa.statusResult = "ok";
    const fourth = responded(page, "/api/v1/me/status", 200);
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.search") }).click();
    await fourth();
    expect(reads()).toBe(4);
    await expect(page).toHaveURL(/\/search/);
    const meAfterSearch = meReads();
    apiMock.qa.statusResult = "expired";
    const expired = responded(page, "/api/v1/me/status", 401);
    await page.clock.fastForward(1000);
    await expired();
    expect(reads()).toBe(5);
    await page.clock.fastForward(30_000);
    await syncPoint(page);
    expect(reads()).toBe(5);
    expect(meReads()).toBe(meAfterSearch);
    expect(count("POST", "/api/v1/auth/logout")).toBe(0);
    await expect(page).toHaveURL(/\/search/);
  });
});

// 從首頁帶過來的 PDF（6.11 會接上首頁）：真的掛上上傳頁（開發伺服器，StrictMode 下 effect 跑兩次），等 effect 跑完再驗。
// 首頁還沒接線，測試從瀏覽器裡呼叫共用狀態的 carryFiles（開發伺服器的模組網址；和頁面用的是同一份模組），再在站內換到上傳頁。
test.describe("files carried from the home page (dev server: the real page mounted, StrictMode)", () => {
  async function carryAndOpen(page: Page, memberId: string) {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${DEV_SITE.baseURL}/library`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.evaluate(async (carrier) => {
      const path = "/src/routes/upload-session.ts";
      const session = (await import(/* @vite-ignore */ path)) as { carryFiles: (memberId: string, files: File[]) => void };
      session.carryFiles(carrier, [new File(["%PDF-1.7"], "a.pdf", { type: "application/pdf" }), new File(["%PDF-1.7"], "b.pdf", { type: "application/pdf" })]);
      window.history.pushState(null, "", "/upload");
      window.dispatchEvent(new PopStateEvent("popstate"));
    }, memberId);
    await expect(page.getByRole("heading", { level: 1, name: text("upload:upload.page.title") })).toBeVisible();
  }

  test("stop at 'N PDFs selected' with the declaration unchecked; after the effects ran there is still no batch and nothing is left to take", async ({ page, apiMock }) => {
    await carryAndOpen(page, MEMBERS[0]!.member_id);
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 2 }));
    await expect(page.locator("[data-upload=declare]")).not.toBeChecked();
    await expect(start(page)).not.toHaveAttribute("data-blocked");
    await expect.poll(() => requests(apiMock, "GET", "/api/v1/upload-items").length).toBeGreaterThan(0);
    await syncPoint(page);
    expect(requests(apiMock, "POST", "/api/v1/uploads")).toEqual([]);
    expect(requests(apiMock, "PUT", `/api/v1/uploads/${BATCH}/items`)).toEqual([]);
    // 掛上之後拿走了（只拿一次，StrictMode 跑兩次也沒有丟掉畫面上的）。
    const left = await page.evaluate(async (memberId) => {
      const path = "/src/routes/upload-session.ts";
      const session = (await import(/* @vite-ignore */ path)) as { peekCarriedFiles: (memberId: string) => readonly File[] | null };
      return session.peekCarriedFiles(memberId);
    }, MEMBERS[0]!.member_id);
    expect(left).toBeNull();
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 2 }));
  });

  test("files carried by another member are not shown", async ({ page, apiMock }) => {
    await carryAndOpen(page, MEMBERS[1]!.member_id);
    await expect(page.locator("[data-upload-form]")).toBeVisible();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
    await syncPoint(page);
    expect(requests(apiMock, "POST", "/api/v1/uploads")).toEqual([]);
  });
});

test.describe("demo site", () => {
  test("/upload is not a page there and sends no API request", async ({ page }) => {
    const api: string[] = [];
    page.on("request", (request) => {
      if (new URL(request.url()).pathname.startsWith("/api/")) api.push(request.url());
    });
    await page.goto(`${demo.baseURL}/upload`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.locator("[data-upload-page]")).toHaveCount(0);
    await expect(page.locator("[data-upload-dot]")).toHaveCount(0);
    await syncPoint(page);
    expect(api).toEqual([]);
  });

  test("has no upload page, no dot and no upload code", async ({ page }) => {
    await page.goto(`${demo.baseURL}/papers`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.locator("[data-upload-dot]")).toHaveCount(0);
    const assets = fileURLToPath(new URL("../dist-demo/assets/", import.meta.url));
    const code = readdirSync(assets)
      .filter((name) => name.endsWith(".js"))
      .map((name) => readFileSync(`${assets}${name}`, "utf-8"))
      .join("\n");
    const memberAssets = fileURLToPath(new URL("../dist/assets/", import.meta.url));
    const memberCode = readdirSync(memberAssets)
      .filter((name) => name.endsWith(".js"))
      .map((name) => readFileSync(`${memberAssets}${name}`, "utf-8"))
      .join("\n");
    for (const marker of ["data-upload-page", "data-upload-dot", "upload-status"]) {
      expect(memberCode.includes(marker), marker).toBe(true);
      expect(code.includes(marker), marker).toBe(false);
    }
  });
});
