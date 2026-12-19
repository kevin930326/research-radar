// 我的文獻庫接上上傳（Story 6.11，成員版）：EXPERIENCE.md 畫面 13 的篩選、每列的標記、不能直接移出的原因、右欄
// （「上傳或匯入」、儲存空間、「看有 PDF 的論文」）、清單上方「有 N 篇等你確認」，State Patterns「13. 我的文獻庫」的
// 每一列（空的、篩選後沒有結果、有論文等確認、儲存空間快滿）；系統首頁空文獻庫的上傳區（畫面 11 第 3 點、決定第 182～184 項）；
// 上傳頁沒勾聲明時的說明（畫面 14）；示範站的首頁沒有上傳區、不發 API 請求。
// 資料全是假的：fixtures/paper-list.json 的假清單、替身的文獻庫（state.libraries）、我的 PDF（state.myPdf）、儲存空間（state.upload.storage）。
import type { Page } from "@playwright/test";

import { LIST_FIXTURES, MEMBERS, gate, libraryOf, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { uploadItems } from "./upload-mock.ts";

const member = SITES[0]!;
const demo = SITES.find((site) => site.name === "demo")!;
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
const MiB = 1024 * 1024;
const GiB = 1024 * MiB;
const ROWS = LIST_FIXTURES.rows;
const FIRST = MEMBERS[0]!.member_id;
// 文獻庫的五篇：怎麼加入的、有沒有自己的 PDF、是不是手填書目、在不在追蹤範圍，各種組合都有。
const UPLOADED_NO_PDF = ROWS[0]!.row.id;
const SHARED_WITH_PDF = ROWS[1]!.row.id;
const MANUAL = ROWS[2]!.row.id;
const OUT_OF_SCOPE = ROWS[3]!.row.id;
const PLAIN = ROWS[4]!.row.id;
const PDF = { id: "00000000-0000-4000-8000-0000000000f1", filename: "copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" };

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

/** 文獻庫照上面那五篇擺好（新到舊），第二篇有自己的 PDF、第三篇是手填書目、第四篇在追蹤範圍外。 */
function setUpLibrary(apiMock: ApiMockState) {
  apiMock.listRows = ROWS.map((entry) => (entry.row.id === OUT_OF_SCOPE ? { ...entry, row: { ...entry.row, in_scope: false } } : entry));
  const at = (index: number) => new Date(Date.parse("2026-11-01T00:00:00.000Z") - index * 3_600_000).toISOString();
  libraryOf(apiMock, FIRST).items = [
    { id: UPLOADED_NO_PDF, addedAt: at(0), via: "upload" },
    { id: SHARED_WITH_PDF, addedAt: at(1), via: "shared_list" },
    { id: MANUAL, addedAt: at(2), via: "manual" },
    { id: OUT_OF_SCOPE, addedAt: at(3), via: "shared_list" },
    { id: PLAIN, addedAt: at(4), via: "manual" },
  ];
  apiMock.myPdf.pdfs[SHARED_WITH_PDF] = [PDF];
  apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: null };
}

async function openLibrary(page: Page, viewport = DESKTOP, query = "") {
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/library${query}`);
  await expect(page.locator("h1")).toHaveText(text("library:library.page.title"));
}

const rows = (page: Page) => page.locator("[data-library-rows] > li");
const row = (page: Page, id: string) => page.locator(`[data-library-row="${id}"]`);
const via = (page: Page, value: string) => page.locator(`[data-library-via="${value}"]`);
const toggle = (page: Page, key: string) => page.locator(`[data-library-toggle="${key}"]`);
const shownIds = (page: Page) => rows(page).evaluateAll((elements) => elements.map((element) => element.getAttribute("data-library-row")));

function libraryReads(apiMock: ApiMockState): string[] {
  return apiMock.requests.filter((request) => request.method === "GET" && request.path.startsWith("/api/v1/library")).map((request) => request.path);
}

/** 同步點：從頁面發一個已知的請求、等它出現；在它之前發出的請求都已經記下來（「沒有送」的斷言放在這之後）。 */
async function syncPoint(page: Page) {
  await Promise.all([
    page.waitForRequest((request) => new URL(request.url()).pathname === "/__sync-point"),
    page.evaluate(() => void fetch("/__sync-point").catch(() => undefined)),
  ]);
}

/**
 * 在元件上放下幾份 PDF：送 dragover 再送 drop。dataTransfer 換成假物件，每份是一個檔案項目（真的從 Finder 拖進來也是
 * 走項目這條路）。不用瀏覽器造的 DataTransfer：WebKit 對造出來的檔案給項目，但讀項目會失敗（NotFoundError，
 * 背後沒有真的檔案）；chromium 不給項目、改讀 files。做法同 upload.spec.ts 的 dropSlowly。
 */
async function dropFiles(page: Page, selector: string, names: string[]) {
  await page.locator(selector).evaluate((target, files) => {
    const transfer = {
      types: ["Files"],
      files: [],
      items: files.map((name) => ({
        webkitGetAsEntry: () => ({
          name,
          isFile: true,
          isDirectory: false,
          file: (resolve: (file: File) => void) => resolve(new File(["%PDF-1.7"], name, { type: "application/pdf" })),
        }),
      })),
    };
    for (const type of ["dragover", "drop"]) {
      const event = new DragEvent(type, { bubbles: true, cancelable: true });
      Object.defineProperty(event, "dataTransfer", { value: transfer });
      target.dispatchEvent(event);
    }
  }, names);
}

test.describe("my library: filters (Story 6.11)", () => {
  test("one 'how it was added' at a time, two independent switches; each choice goes into the address and the request", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page);
    await expect(rows(page)).toHaveCount(5);
    await expect(page.locator("[data-library-via]")).toHaveText([
      text("library:library.filters.all"),
      text("library:library.filters.upload"),
      text("library:library.filters.shared"),
      text("library:library.filters.manual"),
    ]);
    await expect(via(page, "all")).toHaveAttribute("aria-pressed", "true");
    expect(libraryReads(apiMock)).toEqual(["/api/v1/library"]);

    await via(page, "shared_list").click();
    await expect(page).toHaveURL(/\/library\?added_via=shared_list$/);
    await expect(via(page, "shared_list")).toHaveAttribute("aria-pressed", "true");
    await expect(via(page, "all")).toHaveAttribute("aria-pressed", "false");
    expect(await shownIds(page)).toEqual([SHARED_WITH_PDF, OUT_OF_SCOPE]);
    await expect(page.locator("[data-library-count]")).toHaveText(fill(text("library:library.list.count"), { count: 2 }));

    // 開關和上面那一組同時用；兩個開關各自獨立。
    await toggle(page, "out_of_scope").click();
    await expect(toggle(page, "out_of_scope")).toHaveAttribute("aria-pressed", "true");
    await expect(page).toHaveURL(/added_via=shared_list/);
    await expect(page).toHaveURL(/out_of_scope=true/);
    await expect(rows(page)).toHaveCount(1);
    expect(await shownIds(page)).toEqual([OUT_OF_SCOPE]);
    expect(libraryReads(apiMock).at(-1)).toBe("/api/v1/library?added_via=shared_list&out_of_scope=true");

    // 重新整理：篩選從網址回來。
    await page.reload();
    await expect(toggle(page, "out_of_scope")).toHaveAttribute("aria-pressed", "true");
    await expect(via(page, "shared_list")).toHaveAttribute("aria-pressed", "true");
    expect(await shownIds(page)).toEqual([OUT_OF_SCOPE]);

    // 寫篇數那一行後面的「清除篩選」：全部回來、網址沒有篩選。
    await page.locator("[data-library-count] + [data-library-clear]").click();
    await expect(page).toHaveURL(/\/library$/);
    await expect(rows(page)).toHaveCount(5);
    await expect(page.locator("[data-library-clear]")).toHaveCount(0);
  });

  test("'uploaded by me' looks at how it was added, 'has my PDF' at the PDF (not the same thing)", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page, DESKTOP, "?added_via=upload");
    expect(await shownIds(page)).toEqual([UPLOADED_NO_PDF]);
    await openLibrary(page, DESKTOP, "?has_my_pdf=true");
    expect(await shownIds(page)).toEqual([SHARED_WITH_PDF]);
    await expect(toggle(page, "has_my_pdf")).toHaveAttribute("aria-pressed", "true");
    await openLibrary(page, DESKTOP, "?added_via=manual");
    expect(await shownIds(page)).toEqual([MANUAL, PLAIN]);
  });

  test("filtered to nothing: 'no matching papers' + clear right under the filters; the count line is not shown", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page, DESKTOP, "?added_via=upload&has_my_pdf=true");
    const none = page.locator("[data-state='no-match']");
    await expect(none).toHaveAttribute("role", "status");
    await expect(none).toContainText(text("library:library.filters.noMatch"));
    await expect(page.locator("[data-library-count]")).toHaveCount(0);
    await expect(rows(page)).toHaveCount(0);
    // 篩選列還在、緊接在它下面。
    await expect(page.locator("[data-library-filters]")).toBeVisible();
    const filters = await page.locator("[data-library-filters] > div:visible").first().boundingBox();
    const box = await none.boundingBox();
    expect(box!.y).toBeGreaterThan(filters!.y + filters!.height - 1);
    await none.getByRole("button", { name: text("library:library.filters.clear") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect(rows(page)).toHaveCount(5);
  });

  test("phone: the filters fold into one button with a full-screen sheet; choosing applies at once", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page, PHONE);
    await expect(page.locator("[data-library-via]:visible")).toHaveCount(0);
    await page.locator("[data-mobile-filter]").click();
    const sheet = page.getByRole("dialog");
    // 選了立刻套用（網址跟著換），滿版留著。
    const upload = sheet.getByRole("radio", { name: text("library:library.filters.upload") });
    await upload.click();
    await expect(page).toHaveURL(/added_via=upload/);
    await expect(upload).toBeChecked();
    const hasPdf = sheet.getByRole("checkbox", { name: text("library:library.filters.hasPdf") });
    await hasPdf.click();
    await expect(page).toHaveURL(/has_my_pdf=true/);
    await expect(hasPdf).toBeChecked();
    await hasPdf.click();
    await expect(page).not.toHaveURL(/has_my_pdf/);
    await expect(hasPdf).not.toBeChecked();
    await expect(sheet).toBeVisible();
    await page.keyboard.press("Escape");
    expect(await shownIds(page)).toEqual([UPLOADED_NO_PDF]);
  });
});

test.describe("my library: rows and removing (Story 6.11)", () => {
  test("marks: '● has my PDF', out of scope, user input", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page);
    await expect(row(page, SHARED_WITH_PDF).locator("[data-library-mark]")).toHaveText([text("library:library.row.hasPdf")]);
    await expect(row(page, MANUAL).locator("[data-library-mark]")).toHaveText([text("library:library.row.manual")]);
    await expect(row(page, OUT_OF_SCOPE).locator("[data-library-mark]")).toHaveText([text("library:library.filters.outOfScope")]);
    await expect(row(page, UPLOADED_NO_PDF).locator("[data-library-mark]")).toHaveCount(0);
    await expect(row(page, PLAIN).locator("[data-library-mark]")).toHaveCount(0);
  });

  test("a paper with my PDF or my own entry is not removed: the reason under the row, a second press folds it; nothing is sent", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page);
    const remove = (id: string) => row(page, id).locator("[data-library='remove']:visible");
    await remove(SHARED_WITH_PDF).click();
    const why = row(page, SHARED_WITH_PDF).locator("[data-library-why]");
    await expect(why).toHaveText(text("library:library.why.hasPdf"));
    await expect(why.getByRole("link")).toHaveText(text("library:library.why.hasPdfLink"));
    await expect(why.getByRole("link")).toHaveAttribute("href", `/papers/${SHARED_WITH_PDF}`);
    await remove(MANUAL).click();
    await expect(row(page, MANUAL).locator("[data-library-why]")).toHaveText(text("library:library.why.manualEntry"));
    await expect(row(page, MANUAL).locator("[data-library-why]").getByRole("link")).toHaveText(text("library:library.why.manualEntryLink"));
    await remove(SHARED_WITH_PDF).click();
    await expect(why).toHaveCount(0);
    await syncPoint(page);
    expect(apiMock.requests.filter((request) => request.method === "DELETE")).toEqual([]);
    await expect(rows(page)).toHaveCount(5);
  });

  test("both: PDF first", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.myPdf.pdfs[MANUAL] = [PDF];
    await openLibrary(page);
    await row(page, MANUAL).locator("[data-library='remove']:visible").click();
    await expect(row(page, MANUAL).locator("[data-library-why]")).toHaveText(text("library:library.why.hasPdf"));
  });

  test("the server refuses (for example a PDF was just uploaded in another tab): the same sentence, the row stays", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.myPdf.refuseRemove[PLAIN] = "library_item_has_pdf";
    await openLibrary(page);
    await row(page, PLAIN).locator("[data-library='remove']:visible").click();
    await expect(row(page, PLAIN).locator("[data-library-why]")).toHaveText(text("library:library.why.hasPdf"));
    await expect(row(page, PLAIN).locator("[data-library='restore']")).toHaveCount(0);
    expect(apiMock.requests.filter((request) => request.method === "DELETE")).toHaveLength(1);
    await expect(page.locator("[data-library-count]")).toHaveText(fill(text("library:library.list.count"), { count: 5 }));
  });
});

test.describe("my library: right rail (Story 6.11)", () => {
  test("upload or import, the space used from /me/storage, and 'papers with a PDF' turns on the switch (not 'uploaded by me')", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page);
    const rail = page.locator("aside[data-library-rail]");
    await expect(rail.locator("[data-library-upload]")).toHaveText(text("library:library.rail.upload"));
    await expect(rail.locator("[data-library-upload]")).toHaveAttribute("href", "/upload");
    await expect(rail.locator("[data-library-used]")).toHaveText(fill(text("library:library.rail.used"), { used: 212, usedUnit: "MB", limit: 1.5, limitUnit: "GB" }));
    await expect(rail.locator("[data-library-storage]")).not.toHaveAttribute("data-full");
    await rail.locator("[data-library-with-pdf]").click();
    await expect(page).toHaveURL(/\/library\?has_my_pdf=true$/);
    await expect(via(page, "all")).toHaveAttribute("aria-pressed", "true");
    expect(await shownIds(page)).toEqual([SHARED_WITH_PDF]);
  });

  test("the numbers are the upload page's: same /me/storage, same writing", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.upload.storage = { used_bytes: 1.41 * GiB, limit_bytes: 1.5 * GiB };
    await openLibrary(page);
    await expect(page.locator("aside [data-library-used]")).toHaveText(fill(text("library:library.rail.used"), { used: 1.41, usedUnit: "GB", limit: 1.5, limitUnit: "GB" }));
    await page.goto(`${member.baseURL}/upload`);
    await expect(page.locator("[data-upload-storage]").first()).toContainText("1.41 GB");
    await expect(page.locator("[data-upload-storage]").first()).toContainText("1.5 GB");
  });

  test("nearly full (over 90%): the used line and the bar turn gold, one sentence + 'papers with a PDF'", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.upload.storage = { used_bytes: 1.41 * GiB, limit_bytes: 1.5 * GiB };
    await openLibrary(page);
    const storage = page.locator("aside [data-library-storage]");
    await expect(storage).toHaveAttribute("data-full", "true");
    await expect(storage.locator("[data-library-used]")).toHaveCSS("color", "rgb(227, 180, 102)");
    await expect(storage).toContainText(text("library:library.rail.full"));
    await expect(storage.locator("[data-library-with-pdf]")).toBeVisible();
  });

  test("no PDF yet (nothing used): no 'papers with a PDF' link", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.upload.storage = { used_bytes: 0, limit_bytes: 1.5 * GiB };
    await openLibrary(page);
    await expect(page.locator("aside [data-library-used]")).toHaveText(fill(text("library:library.rail.used"), { used: 0, usedUnit: "MB", limit: 1.5, limitUnit: "GB" }));
    await expect(page.locator("[data-library-with-pdf]")).toHaveCount(0);
  });

  test("phone: no rail; upload or import under the title, storage at the bottom of the page", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page, PHONE);
    await expect(page.locator("aside[data-library-rail]")).toBeHidden();
    const upload = page.locator("[data-library-upload]:visible");
    await expect(upload).toHaveCount(1);
    const title = await page.locator("h1").boundingBox();
    const button = await upload.boundingBox();
    const firstRow = await rows(page).first().boundingBox();
    expect(button!.y).toBeGreaterThan(title!.y + title!.height - 1);
    expect(button!.y).toBeLessThan(firstRow!.y);
    const storage = page.locator("[data-library-storage]:visible");
    await expect(storage).toHaveCount(1);
    const lastRow = await rows(page).last().boundingBox();
    expect((await storage.boundingBox())!.y).toBeGreaterThan(lastRow!.y + lastRow!.height);
  });

  test("the storage read fails: the list still shows, the storage block is left out", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.upload.storageResult = "failed";
    await openLibrary(page);
    await expect(rows(page)).toHaveCount(5);
    await expect(page.locator("[data-library-storage]")).toHaveCount(0);
    await expect(page.locator("aside [data-library-upload]")).toBeVisible();
  });
});

test.describe("my library: papers waiting for you (Story 6.11)", () => {
  test("'N waiting for you to confirm' above the list, linking to the third section of the upload page", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.qa.status.awaiting_confirmation = 2;
    apiMock.upload.items = uploadItems("done");
    await openLibrary(page);
    const awaiting = page.locator("[data-library-awaiting]");
    await expect(awaiting).toHaveText(fill(text("library:library.awaiting.count"), { count: 2 }));
    await expect(awaiting).toHaveAttribute("href", "/upload#upload-confirm");
    await awaiting.click();
    await expect(page).toHaveURL(/\/upload#upload-confirm$/);
    await expect(page.locator("#upload-confirm")).toBeInViewport();
  });

  test("none waiting: no line", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.qa.status.awaiting_confirmation = 0;
    await openLibrary(page);
    await expect(rows(page)).toHaveCount(5);
    await syncPoint(page);
    await expect(page.locator("[data-library-awaiting]")).toHaveCount(0);
  });

  test("a 'not add' pressed on the upload page and not answered yet is not counted (the site's one count)", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    const items = uploadItems("done");
    apiMock.upload.items = items;
    const waiting = items.filter((item) => ["needs_confirm", "needs_manual", "replace_confirm"].includes(item.status));
    expect(waiting.length).toBeGreaterThan(1);
    apiMock.qa.status.awaiting_confirmation = waiting.length;
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/upload`);
    // 「不加入」在要手填書目的那一張卡片上。
    const card = page.locator(`[id="upload-card-${waiting.find((item) => item.status === "needs_manual")!.id}"]`);
    await card.getByRole("button", { name: text("upload:upload.confirm.decline") }).click();
    // 離開上傳頁時才送「不加入」；送出去還沒回來的這段期間，我的文獻庫的篇數已經不算它。
    const [declineGate, release] = gate();
    apiMock.upload.actionGate = declineGate;
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page).toHaveURL(/\/library$/);
    await expect(page.locator("[data-library-awaiting]")).toHaveText(fill(text("library:library.awaiting.count"), { count: waiting.length - 1 }));
    release();
    await expect.poll(() => apiMock.qa.status.awaiting_confirmation).toBe(waiting.length - 1);
  });
});

test.describe("my library: empty (Story 6.11)", () => {
  test("the rail has only the storage, without 'papers with a PDF'; phone puts it at the bottom", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await openLibrary(page);
    const rail = page.locator("aside[data-library-rail]");
    await expect(rail.locator("[data-library-storage]")).toBeVisible();
    await expect(rail.locator("[data-library-upload]")).toHaveCount(0);
    await expect(page.locator("[data-library-with-pdf]")).toHaveCount(0);
    await expect(page.locator("[data-library-awaiting]")).toHaveCount(0);
    await page.setViewportSize(PHONE);
    await expect(page.locator("[data-library-storage]:visible")).toHaveCount(1);
    await expect(page.locator("[data-state='empty'] [data-library-upload]")).toBeVisible();
  });
});

test.describe("home: the upload zone of an empty library (Story 6.11)", () => {
  test("desktop and phone words; pressing it goes to the upload page", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    // 連結裡只有這個寬度的那一句（跨過 900px 時換字）。
    const drop = page.locator("[data-home-drop]");
    await expect(drop).toHaveText(text("home:home.library.drop"));
    await expect(drop).toHaveAccessibleName(text("home:home.library.drop"));
    await page.setViewportSize({ width: 899, height: 900 });
    await expect(drop).toHaveText(text("home:home.library.dropMobile"));
    await expect(drop).toHaveAccessibleName(text("home:home.library.dropMobile"));
    await drop.click();
    await expect(page).toHaveURL(/\/upload$/);
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
  });

  test("dropping PDFs carries them to the upload page: N selected, declaration unchecked, no batch and no file sent", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    await dropFiles(page, "[data-home-drop]", ["a.pdf", "b.pdf", "c.pdf"]);
    await expect(page).toHaveURL(/\/upload$/);
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 3 }));
    await expect(page.locator("[data-upload=declare]")).not.toBeChecked();
    await expect(page.locator("[data-upload-declare-note]")).toHaveText(text("upload:upload.form.declareOff"));
    await syncPoint(page);
    expect(apiMock.requests.filter((request) => request.method === "POST" && request.path === "/api/v1/uploads")).toEqual([]);
    expect(apiMock.requests.filter((request) => request.method === "PUT" && request.path.startsWith("/api/v1/uploads/"))).toEqual([]);
    // 帶過去的 PDF 不在瀏覽器的儲存空間裡。
    const stored = await page.evaluate(() => [Object.keys(localStorage).length, Object.keys(sessionStorage).length]);
    expect(stored).toEqual([0, 0]);
  });

  test("someone else signed in from another tab before the drop: the upload page is theirs and shows none of the files", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    libraryOf(apiMock, MEMBERS[1]!.member_id).items = [];
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    apiMock.member = MEMBERS[1]!;
    await dropFiles(page, "[data-home-drop]", ["a.pdf", "b.pdf"]);
    await expect(page.locator("[data-upload-form]")).toBeVisible();
    await page.getByRole("button", { name: text("nav:nav.account.trigger") }).click();
    await expect(page.getByRole("menu").getByText(MEMBERS[1]!.display_name, { exact: true })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
    await syncPoint(page);
    expect(apiMock.requests.filter((request) => request.method === "POST" && request.path === "/api/v1/uploads")).toEqual([]);
  });

  test("a library with papers has no upload zone", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page.locator("[data-library-recent]")).toBeVisible();
    await expect(page.locator("[data-home-drop]")).toHaveCount(0);
  });
});

test.describe("search and ask: an empty library links to the upload page (Story 6.11)", () => {
  test("search: 'upload or import' goes to the upload page", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search?scope=personal`);
    await page.locator("[data-state='library-empty'] [data-upload-entry]").click();
    await expect(page).toHaveURL(/\/upload$/);
  });
});

test.describe("upload page: the note under the declaration (Story 6.11 carry-over)", () => {
  test("unchecked says it is treated as shared and deleted after identifying; checked says it is kept", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/upload`);
    const note = page.locator("[data-upload-declare-note]");
    await expect(note).toHaveText(text("upload:upload.form.declareOff"));
    await page.locator("[data-upload=declare]").check();
    await expect(note).toHaveText(text("upload:upload.form.declareOn"));
  });
});

test.describe("demo site (Story 6.11)", () => {
  test("the home page has no upload zone and sends no API request", async ({ page }) => {
    const api: string[] = [];
    page.on("request", (request) => {
      if (new URL(request.url()).pathname.startsWith("/api/")) api.push(request.url());
    });
    await page.goto(`${demo.baseURL}/`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.locator("[data-home-drop]")).toHaveCount(0);
    await expect(page.locator("body")).not.toContainText(text("home:home.library.drop"));
    await syncPoint(page);
    expect(api).toEqual([]);
  });
});
