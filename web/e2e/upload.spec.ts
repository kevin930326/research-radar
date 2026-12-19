// 上傳與匯入（Story 6.8；EXPERIENCE.md 畫面 14 第一、二段、State Patterns「14. 上傳與匯入」）與導覽列的金色小圓點、輪詢
// （Interaction Primitives「背景工作」、Kevin 2026-12-19 決定 11、185～187）。後端是 e2e/upload-mock.ts 的替身，資料全是假的。
// State Patterns 這幾列各有一個測試（epics.md Story 6.8 的 AR-69 條件）：空的、上傳中、背景辨認中、單一 PDF 失敗、網路中斷、超過 100 個、
// 儲存空間不夠、對不到論文、全部完成、開始之後、再上傳一批開始之後、處理完才發現空間不夠、失敗那一列按了「刪除」。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import type { Page } from "@playwright/test";

import type { ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { UPLOAD_FIXTURES, uploadItems } from "./upload-mock.ts";

const member = SITES[0]!;
const demo = SITES.find((site) => site.name === "demo")!;
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
const MiB = 1024 * 1024;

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

/** 「開始」擋著：看起來是不能按的樣子，按了也不會開始（第一段還在、沒有收起來；按得下去是因為站內連結檢查會點每個按鈕）。 */
async function expectBlocked(page: Page) {
  await expect(start(page)).toHaveAttribute("data-blocked", "true");
  await start(page).click();
  await expect(page.locator("[data-upload-form]")).toBeVisible();
  await expect(page.locator("[data-upload=again]")).toHaveCount(0);
}

function requests(apiMock: ApiMockState, method: string, path: string) {
  return apiMock.requests.filter((request) => request.method === method && request.path === path);
}

test.describe("upload page: first section", () => {
  test("empty: only the first section, the storage rail, nothing selected", async ({ page, apiMock }) => {
    await open(page);
    await expect(page.getByText(text("upload:upload.drop.lead"))).toBeVisible();
    await expect(page.getByText(text("upload:upload.drop.limits"))).toBeVisible();
    await expect(page.getByText(text("upload:upload.form.warning"))).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: text("upload:upload.progress.heading") })).toHaveCount(0);
    await expectBlocked(page);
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

  test("choosing shows 'N PDFs selected' with clear; the declaration explanation follows the checkbox", async ({ page }) => {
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
    await expectBlocked(page);
  });

  test("error: more than 100 is stopped before starting", async ({ page, apiMock }) => {
    await open(page);
    await choose(page, Array.from({ length: 101 }, (_, index) => pdf(`f${String(index)}.pdf`)));
    await expect(page.locator("[data-upload-limit]")).toHaveText(fill(text("upload:upload.limit.tooMany"), { count: 101 }));
    await expectBlocked(page);
    expect(requests(apiMock, "POST", "/api/v1/uploads")).toEqual([]);
  });

  test("error: not enough space, only when the download declaration is checked", async ({ page, apiMock }) => {
    apiMock.upload.storage = { used_bytes: 1496 * MiB, limit_bytes: 1536 * MiB };
    await open(page);
    await choose(page, [pdf("a.pdf", 41 * MiB)]);
    await expect(page.locator("[data-upload-limit]")).toHaveCount(0);
    await page.getByText(text("upload:upload.form.declare")).click();
    const limit = page.locator("[data-upload-limit]");
    await expect(limit).toHaveText(`${fill(text("upload:upload.limit.noSpace"), { mb: 40 })}${text("upload:upload.limit.toLibrary")}`);
    await expect(limit.getByRole("link", { name: text("upload:upload.limit.toLibrary") })).toHaveAttribute("href", "/library");
    await expectBlocked(page);
    expect(requests(apiMock, "POST", "/api/v1/uploads")).toEqual([]);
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
    await expect(rows(page).nth(0)).toContainText(text("upload:upload.row.notPdf"));
    await expect.poll(() => apiMock.upload.received).toEqual(["a.pdf"]);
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
    await rows(page).nth(1).locator("[data-upload=cancel]").click();
    await expect(rows(page).nth(1)).toContainText(text("upload:upload.row.cancelled"));
    // 已取消的不算進總結的 PDF 數。
    await expect(summary(page)).toHaveText(fill(text("upload:upload.progress.uploading"), { done: 0, total: 1 }));
    apiMock.upload.send = "ok";
    release();
    await expect(rows(page).nth(0)).toContainText(text("upload:upload.row.identifying"));
    // 「開始之後」：點了「再上傳一批」才展開。
    await page.locator("[data-upload=again]").click();
    await expect(page.locator("[data-upload-form]")).toBeVisible();
  });

  test("loading in the background: 'processing n/N, you can leave'; the list is read again only while something is processing", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
    apiMock.upload.items = uploadItems("processing");
    apiMock.qa.status.processing_uploads = 7;
    await page.clock.install();
    await open(page);
    await expect(summary(page)).toHaveText(fill(text("upload:upload.progress.processing"), { done: 5, total: 12 }));
    await expect(rows(page).filter({ hasText: text("upload:upload.row.identifying") })).toHaveCount(7);
    const reads = () => requests(apiMock, "GET", "/api/v1/upload-items").length;
    const before = reads();
    await page.clock.fastForward(1000);
    await expect.poll(reads).toBeGreaterThan(before);
    // 都有結果了：不再讀。
    apiMock.upload.items = uploadItems("done");
    apiMock.qa.status.processing_uploads = 0;
    await page.clock.fastForward(1000);
    await expect(summary(page)).toContainText(fill(text("upload:upload.summary.total"), { count: 12 }));
    const after = reads();
    await page.clock.fastForward(30_000);
    expect(reads()).toBe(after);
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

  test("no basis: 'not found, fill in the reference' links to its card in the third section", async ({ page, apiMock }) => {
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
});

test.describe("navigation dot and polling", () => {
  test("a finished, unseen upload puts a gold dot on 'my library' (desktop, menu button, full menu); the upload page marks it seen", async ({ page, apiMock }) => {
    apiMock.upload.items = uploadItems("done");
    apiMock.qa.status.unseen_uploads = 1;
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/notice`);
    const library = page.locator("header nav").getByRole("link", { name: /^我的文獻庫/ });
    await expect(library.locator("[data-upload-dot]")).toBeVisible();
    await expect(library).toHaveAccessibleName(`${text("nav:nav.links.library")} ${text("nav:nav.uploads.done")}`);
    await page.setViewportSize(PHONE);
    const menu = page.getByRole("button", { name: text("nav:nav.menu.open") });
    await expect(menu.locator("[data-upload-dot]")).toBeVisible();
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

  test("nothing processing: my status is read once per page change, never on a timer", async ({ page, apiMock }) => {
    await page.clock.install();
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/notice`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const reads = () => requests(apiMock, "GET", "/api/v1/me/status").length;
    await expect.poll(reads).toBe(1);
    await page.clock.fastForward(60_000);
    expect(reads()).toBe(1);
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect.poll(reads).toBe(2);
    await page.clock.fastForward(60_000);
    expect(reads()).toBe(2);
  });

  test("polling while processing stops silently on 409 and 401: no member swap, no login page, no extra 'who am I'", async ({ page, apiMock }) => {
    apiMock.clientConfig = { ...apiMock.clientConfig, upload_status_poll_seconds: 1 };
    apiMock.qa.status.processing_uploads = 1;
    await page.clock.install();
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/notice`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const reads = () => requests(apiMock, "GET", "/api/v1/me/status").length;
    const meReads = () => requests(apiMock, "GET", "/api/v1/me").length;
    await expect.poll(reads).toBe(1);
    const me = meReads();
    await page.clock.fastForward(1000);
    await expect.poll(reads).toBe(2);
    apiMock.qa.statusResult = "memberChanged";
    await page.clock.fastForward(1000);
    await expect.poll(reads).toBe(3);
    await page.clock.fastForward(30_000);
    expect(reads()).toBe(3);
    expect(meReads()).toBe(me);
    await expect(page).toHaveURL(/\/notice$/);
    // 401 也一樣。
    apiMock.qa.statusResult = "ok";
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.search") }).click();
    await expect.poll(reads).toBe(4);
    apiMock.qa.statusResult = "expired";
    await page.clock.fastForward(1000);
    await expect.poll(reads).toBe(5);
    await page.clock.fastForward(30_000);
    expect(reads()).toBe(5);
    await expect(page).toHaveURL(/\/search/);
  });
});

test.describe("demo site", () => {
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
