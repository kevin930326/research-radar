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
/** 金色（accent-gold）。 */
const GOLD = "rgb(227, 180, 102)";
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
const countLine = (page: Page) => page.locator("[data-library-count]");
const countText = (count: number) => fill(text("library:library.list.count"), { count });
const isFocused = (locator: ReturnType<Page["locator"]>) => locator.evaluate((element) => element === document.activeElement);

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
 * 從現在起頁面發出的上傳寫入（建批次 POST /api/v1/uploads、收檔 PUT /api/v1/uploads/{batch}/items 等，GET 以外的）。
 * 用 request 事件同步收集（照發出的順序到；審查 T6）：替身要先等標頭才記下請求，同步點之後讀替身的紀錄可能還少一筆。
 */
function uploadWrites(page: Page): string[] {
  const writes: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (request.method() !== "GET" && (path === "/api/v1/uploads" || path.startsWith("/api/v1/uploads/"))) writes.push(`${request.method()} ${path}`);
  });
  return writes;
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

/**
 * 同 dropFiles，但每一份要等 `releaseDrop(key)` 之後才讀得到（像很大的資料夾要一層一層打開；審查 T2）。`key` 分開每一次拖放
 * （兩次都先掛著、分別放行；審查 U2）。`failAt`：放行時第幾份讀不到（從 0 算；讀取失敗的那一條路）。
 * 放出去之後的讀取都立刻完成；讀完的那一串都在同一輪的微任務裡跑完，`releaseDrop` 的 evaluate 回來時已經跑完了。
 */
async function dropFilesLater(page: Page, selector: string, names: string[], key = "drop", failAt: number | null = null) {
  await page.locator(selector).evaluate(
    (target, { files, key, failAt }) => {
      let released = false;
      const waiting: (() => void)[] = [];
      const scope = window as unknown as { releaseDrops?: Record<string, () => void> };
      scope.releaseDrops = {
        ...scope.releaseDrops,
        [key]: () => {
          released = true;
          for (const go of waiting.splice(0)) go();
        },
      };
      const transfer = {
        types: ["Files"],
        files: [],
        items: files.map((name, index) => ({
          webkitGetAsEntry: () => ({
            name,
            isFile: true,
            isDirectory: false,
            file: (resolve: (file: File) => void, reject: (error: Error) => void) => {
              const go = () =>
                index === failAt ? reject(new DOMException("unreadable", "NotReadableError")) : resolve(new File(["%PDF-1.7"], name, { type: "application/pdf" }));
              if (released) go();
              else waiting.push(go);
            },
          }),
        })),
      };
      for (const type of ["dragover", "drop"]) {
        const event = new DragEvent(type, { bubbles: true, cancelable: true });
        Object.defineProperty(event, "dataTransfer", { value: transfer });
        target.dispatchEvent(event);
      }
    },
    { files: names, key, failAt },
  );
}

const releaseDrop = (page: Page, key = "drop") =>
  page.evaluate((key) => (window as unknown as { releaseDrops: Record<string, () => void> }).releaseDrops[key]!(), key);

/** 等兩個畫面更新（放行之後該畫的都畫了，再看「沒有發生」）。 */
async function twoFrames(page: Page): Promise<void> {
  await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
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
    // 換篩選時清單先是骨架：等新清單的列到了再比（審查 T5）。
    await expect.poll(() => shownIds(page)).toEqual([SHARED_WITH_PDF, OUT_OF_SCOPE]);
    await expect(page.locator("[data-library-count]")).toHaveText(fill(text("library:library.list.count"), { count: 2 }));

    // 開關和上面那一組同時用；兩個開關各自獨立。
    await toggle(page, "out_of_scope").click();
    await expect(toggle(page, "out_of_scope")).toHaveAttribute("aria-pressed", "true");
    await expect(page).toHaveURL(/added_via=shared_list/);
    await expect(page).toHaveURL(/out_of_scope=true/);
    await expect.poll(() => shownIds(page)).toEqual([OUT_OF_SCOPE]);
    expect(libraryReads(apiMock).at(-1)).toBe("/api/v1/library?added_via=shared_list&out_of_scope=true");

    // 重新整理：篩選從網址回來。
    await page.reload();
    await expect(toggle(page, "out_of_scope")).toHaveAttribute("aria-pressed", "true");
    await expect(via(page, "shared_list")).toHaveAttribute("aria-pressed", "true");
    await expect.poll(() => shownIds(page)).toEqual([OUT_OF_SCOPE]);

    // 寫篇數那一行後面的「清除篩選」：全部回來、網址沒有篩選。
    await page.locator("[data-library-count] + [data-library-clear]").click();
    await expect(page).toHaveURL(/\/library$/);
    await expect(rows(page)).toHaveCount(5);
    await expect(page.locator("[data-library-clear]")).toHaveCount(0);
  });

  test("'uploaded by me' looks at how it was added, 'has my PDF' at the PDF (not the same thing)", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page, DESKTOP, "?added_via=upload");
    await expect.poll(() => shownIds(page)).toEqual([UPLOADED_NO_PDF]);
    await openLibrary(page, DESKTOP, "?has_my_pdf=true");
    await expect.poll(() => shownIds(page)).toEqual([SHARED_WITH_PDF]);
    await expect(toggle(page, "has_my_pdf")).toHaveAttribute("aria-pressed", "true");
    await openLibrary(page, DESKTOP, "?added_via=manual");
    await expect.poll(() => shownIds(page)).toEqual([MANUAL, PLAIN]);
  });

  test("added by myself first, its PDF uploaded later: not under 'uploaded by me', found with 'has my PDF' (Story 6.11)", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    await openLibrary(page);
    await expect(rows(page)).toHaveCount(5);
    await expect(row(page, PLAIN).locator("[data-library-mark]")).toHaveCount(0);
    // PLAIN 是自己加入的（manual）；之後才上傳了它的 PDF。
    apiMock.myPdf.pdfs[PLAIN] = [PDF];
    await openLibrary(page, DESKTOP, "?added_via=upload");
    await expect.poll(() => shownIds(page)).toEqual([UPLOADED_NO_PDF]);
    await openLibrary(page, DESKTOP, "?has_my_pdf=true");
    await expect.poll(() => shownIds(page)).toEqual([SHARED_WITH_PDF, PLAIN]);
    await expect(row(page, PLAIN).locator("[data-library-mark]")).toHaveText([text("library:library.row.hasPdf")]);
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
    // 篩選列畫出來之後（「篩選」按鈕看得到）才看桌機那一排是不是藏著（審查 T5）。
    await expect(page.locator("[data-mobile-filter]")).toBeVisible();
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
    await expect.poll(() => shownIds(page)).toEqual([UPLOADED_NO_PDF]);
  });

  test("clearing the filters moves the focus to where it stays: 'all' on desktop, the filter button on a phone, the first choice in the sheet", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    // 寫篇數那一行後面的「清除篩選」。
    await openLibrary(page, DESKTOP, "?added_via=manual");
    await expect.poll(() => shownIds(page)).toEqual([MANUAL, PLAIN]);
    await page.locator("[data-library-count] + [data-library-clear]").focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/library$/);
    await expect(via(page, "all")).toBeFocused();
    // 篩到 0 篇的「清除篩選」。
    await openLibrary(page, DESKTOP, "?added_via=upload&has_my_pdf=true");
    await page.locator("[data-state='no-match'] [data-library-clear]").focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/library$/);
    await expect(via(page, "all")).toBeFocused();
    // 手機：寫篇數那一行後面的「清除篩選」→「篩選」按鈕。
    await openLibrary(page, PHONE, "?added_via=manual");
    await expect.poll(() => shownIds(page)).toEqual([MANUAL, PLAIN]);
    await page.locator("[data-library-count] + [data-library-clear]").focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/library$/);
    await expect(page.locator("[data-mobile-filter]")).toBeFocused();
    // 手機滿版篩選底部的「清除篩選」→ 面板裡第一個選項（「全部」）。
    await openLibrary(page, PHONE, "?added_via=manual");
    await page.locator("[data-mobile-filter]").click();
    const sheet = page.getByRole("dialog");
    await sheet.locator("[data-sheet-clear]").focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/library$/);
    await expect(sheet.getByRole("radio", { name: text("library:library.filters.all") })).toBeFocused();
    await expect(sheet).toBeVisible();
  });

  test("clearing the filters back to a truly empty library: the focus goes to 'upload or import' (desktop, phone, the sheet)", async ({ page, apiMock }) => {
    libraryOf(apiMock, FIRST).items = [];
    const upload = page.locator("[data-state='empty'] [data-library-upload]");
    const clearToEmpty = async () => {
      await expect(page).toHaveURL(/\/library$/);
      // 等沒有篩選的清單畫完（是真正空的那一種），再看焦點（審查 U4）。
      await expect(page.locator("[data-state='empty']")).toBeVisible();
      await expect(page.locator("[data-library-filters]")).toHaveCount(0);
      await expect(upload).toBeFocused();
    };
    // 桌機：篩到 0 篇的「清除篩選」。
    await openLibrary(page, DESKTOP, "?added_via=manual");
    await page.locator("[data-state='no-match'] [data-library-clear]").focus();
    await page.keyboard.press("Enter");
    await clearToEmpty();
    // 手機：篩到 0 篇的「清除篩選」。
    await openLibrary(page, PHONE, "?added_via=manual");
    await page.locator("[data-state='no-match'] [data-library-clear]").focus();
    await page.keyboard.press("Enter");
    await clearToEmpty();
    // 手機滿版篩選底部的「清除篩選」：面板跟著篩選列不見。
    await openLibrary(page, PHONE, "?added_via=manual");
    await expect(page.locator("[data-state='no-match']")).toBeVisible();
    await page.locator("[data-mobile-filter]").click();
    const sheet = page.getByRole("dialog");
    await sheet.locator("[data-sheet-clear]").focus();
    await page.keyboard.press("Enter");
    await clearToEmpty();
    await expect(sheet).toHaveCount(0);
  });

  test("opening an empty library directly does not move the focus", async ({ page, apiMock }) => {
    libraryOf(apiMock, FIRST).items = [];
    await openLibrary(page);
    await expect(page.locator("[data-state='empty']")).toBeVisible();
    await twoFrames(page);
    expect(await page.evaluate(() => document.activeElement === document.body)).toBe(true);
  });

  test("a paper removed under 'all': going back to a filter read earlier, its count and rows are right (in that filter or not)", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    // 先讀過「我上傳的」「我自己加入的」兩組（各有一份快取）。
    await openLibrary(page, DESKTOP, "?added_via=upload");
    await expect.poll(() => shownIds(page)).toEqual([UPLOADED_NO_PDF]);
    await expect(countLine(page)).toHaveText(countText(1));
    await via(page, "manual").click();
    await expect.poll(() => shownIds(page)).toEqual([MANUAL, PLAIN]);
    await expect(countLine(page)).toHaveText(countText(2));
    // 到「全部」移出 PLAIN（我自己加入的，不在「我上傳的」）。
    await via(page, "all").click();
    await expect(rows(page)).toHaveCount(5);
    await row(page, PLAIN).locator("[data-library='remove']:visible").click();
    await expect(row(page, PLAIN).locator("[data-library='restore']")).toBeVisible();
    await expect(countLine(page)).toHaveText(countText(4));
    // 不在那一組：篇數不跟著扣。
    await via(page, "upload").click();
    await expect.poll(() => shownIds(page)).toEqual([UPLOADED_NO_PDF]);
    await expect(countLine(page)).toHaveText(countText(1));
    // 在那一組：重讀，已經不在。
    await via(page, "manual").click();
    await expect.poll(() => shownIds(page)).toEqual([MANUAL]);
    await expect(countLine(page)).toHaveText(countText(1));
  });

  /** 到「全部」按 PLAIN 的「移出」、回應先卡住，換到「我自己加入的」（那一組也有 PLAIN）、讀完；回傳放行移出與等重讀的方法。 */
  async function removeThenSwitch(page: Page, apiMock: ApiMockState) {
    setUpLibrary(apiMock);
    await openLibrary(page);
    await expect(rows(page)).toHaveCount(5);
    const [changeGate, releaseChange] = gate();
    apiMock.libraryChangeGate = changeGate;
    const sent = page.waitForRequest((request) => request.method() === "DELETE");
    await row(page, PLAIN).locator("[data-library='remove']:visible").click();
    await sent;
    await via(page, "manual").click();
    await expect.poll(() => shownIds(page)).toEqual([MANUAL, PLAIN]);
    await expect(countLine(page)).toHaveText(countText(2));
    const manualReads = () => libraryReads(apiMock).filter((path) => path === "/api/v1/library?added_via=manual").length;
    expect(manualReads()).toBe(1);
    return {
      manualReads,
      /** 放行移出，等移出的回應與「我自己加入的」的重讀回應。 */
      async release() {
        const deleted = page.waitForResponse((response) => response.request().method() === "DELETE");
        const reread = page.waitForResponse((response) => response.request().method() === "GET" && response.url().endsWith("/api/v1/library?added_via=manual"));
        apiMock.libraryChangeGate = null;
        releaseChange();
        await deleted;
        await reread;
        await twoFrames(page);
      },
    };
  }

  test("a remove still on its way when the filter changes: the filter now shown is read again and the paper is gone (count and rows)", async ({ page, apiMock }) => {
    const { release, manualReads } = await removeThenSwitch(page, apiMock);
    await release();
    expect(manualReads()).toBe(2);
    await expect.poll(() => shownIds(page)).toEqual([MANUAL]);
    await expect(countLine(page)).toHaveText(countText(1));
  });

  test("a remove still on its way when the filter changes, the read again fails: the old rows stay, the paper says removed and is not counted; restore counts it again", async ({ page, apiMock }) => {
    const { release, manualReads } = await removeThenSwitch(page, apiMock);
    apiMock.library = "failed";
    await release();
    expect(manualReads()).toBe(2);
    // 重讀失敗：留著舊的列，那一篇寫「已移出」，篇數跟列一致（審查 U1）。
    expect(await shownIds(page)).toEqual([MANUAL, PLAIN]);
    await expect(row(page, PLAIN).locator("[data-library='restore']")).toBeVisible();
    await expect(countLine(page)).toHaveText(countText(1));
    // 在這一組復原：篇數加回來。
    await row(page, PLAIN).locator("[data-library='restore']").click();
    await expect(row(page, PLAIN).locator("[data-library='remove']:visible")).toBeVisible();
    await expect(countLine(page)).toHaveText(countText(2));
  });

  test("after 'load more', a new filter goes back to one page and does not carry on from the other filter's list", async ({ page, apiMock }) => {
    // 一頁 50 篇；假清單 30 篇＋這裡編的 98 篇，一共 128 篇，第雙數篇是「我上傳的」（64 篇，超過一頁）。
    apiMock.clientConfig = { ...LIST_FIXTURES.clientConfig, library_page_size: 50 };
    const extra = Array.from({ length: 98 }, (_, index) => ({
      ...ROWS[0]!,
      row: { ...ROWS[0]!.row, id: `38000000-0000-4000-8000-1${String(index).padStart(11, "0")}`, title: `Fake Library Paper ${index + 1}`, in_my_library: false },
    }));
    apiMock.listRows = [...ROWS, ...extra];
    const ids = apiMock.listRows.map((entry) => entry.row.id);
    const at = (index: number) => new Date(Date.parse("2026-11-01T00:00:00.000Z") - index * 60_000).toISOString();
    libraryOf(apiMock, FIRST).items = ids.map((id, index) => ({ id, addedAt: at(index), via: index % 2 === 0 ? "upload" : "manual" }));
    const uploaded = ids.filter((_, index) => index % 2 === 0);
    expect(uploaded).toHaveLength(64);

    await openLibrary(page);
    await expect(rows(page)).toHaveCount(50);
    await page.locator("[data-load-more]").click();
    await expect(rows(page)).toHaveCount(100);
    await expect(page).toHaveURL(/\/library\?shown=100$/);

    await via(page, "upload").click();
    await expect(page).toHaveURL(/\/library\?added_via=upload$/);
    await expect.poll(() => shownIds(page)).toEqual(uploaded.slice(0, 50));
    await expect(countLine(page)).toHaveText(countText(64));
    await expect(page.locator("[data-shown]")).toHaveText(fill(text("search:search.results.shown"), { shown: 50, total: 64 }));
    expect(libraryReads(apiMock).at(-1)).toBe("/api/v1/library?added_via=upload");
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

  // epic-6g PR 6（題 28，Kevin 2026-12-21 決定）：出處在年份前面。
  test("the venue before the year: outside journals and my own entries by name, tracked journals as before, no name leaves the year only", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    const outside = new Set([MANUAL, OUT_OF_SCOPE, PLAIN]);
    apiMock.listRows = ROWS.map((entry) => (outside.has(entry.row.id) ? { ...entry, row: { ...entry.row, journal: null, in_scope: false } } : entry));
    apiMock.venueNames[OUT_OF_SCOPE] = "Journal of Marketing";
    // 有期刊代號的後端不給名稱；就算給了，畫面也不看它（單元測試 row-meta.test.tsx）。
    await openLibrary(page);
    const year = (id: string) => String(ROWS.find((entry) => entry.row.id === id)!.row.publication_year);
    const meta = (id: string) => row(page, id).locator("h3 + div");
    await expect(meta(MANUAL)).toContainText(new RegExp(`^Test Venue\\s*·\\s*${year(MANUAL)}`));
    await expect(meta(OUT_OF_SCOPE)).toContainText(new RegExp(`^Journal of Marketing\\s*·\\s*${year(OUT_OF_SCOPE)}`));
    await expect(meta(PLAIN)).toContainText(new RegExp(`^${year(PLAIN)}`));
    await expect(page.locator("[data-row-venue]")).toHaveCount(2);
    // 和期刊名稱同一個樣子（閱讀字色 #D5D0C5）。
    await expect(row(page, OUT_OF_SCOPE).locator("[data-row-venue]")).toHaveCSS("color", "rgb(213, 208, 197)");
    // 標記照舊在後面。
    await expect(row(page, MANUAL).locator("[data-library-mark]")).toHaveText([text("library:library.filters.outOfScope"), text("library:library.row.manual")]);
  });

  test("a very long venue, a venue with markup and a right-to-left venue: wrapped, plain text, and the year still comes after it", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    const outside = new Set([OUT_OF_SCOPE, PLAIN]);
    apiMock.listRows = ROWS.map((entry) => (outside.has(entry.row.id) ? { ...entry, row: { ...entry.row, journal: null, in_scope: false } } : entry));
    apiMock.venueNames[OUT_OF_SCOPE] = `${"Proceedings".repeat(20)} <b>x</b>`;
    apiMock.venueNames[PLAIN] = "\u05db\u05ea\u05d1 \u05e2\u05ea";
    await openLibrary(page, PHONE);
    await expect(row(page, OUT_OF_SCOPE).locator("[data-row-venue]")).toHaveText(apiMock.venueNames[OUT_OF_SCOPE]!);
    await expect(row(page, OUT_OF_SCOPE).locator("[data-row-venue] b")).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(PHONE.width);
    await openLibrary(page, DESKTOP);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(DESKTOP.width);
    // 由右到左的名稱：畫出來年份仍在它的右邊。
    const venue = (await row(page, PLAIN).locator("[data-row-venue]").boundingBox())!;
    const year = (await row(page, PLAIN).locator("h3 + div").getByText(String(ROWS.find((entry) => entry.row.id === PLAIN)!.row.publication_year)).last().boundingBox())!;
    expect(year.x).toBeGreaterThanOrEqual(venue.x + venue.width);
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
    // 伺服器擋過的那一列，再按「移出」是收起原因（帶 aria-expanded）。
    await expect(row(page, PLAIN).locator("[data-library='remove']:visible")).toHaveAttribute("aria-expanded", "true");
  });

  test("the server refuses because it is my own entry (library_item_manual_entry): the entry sentence, the row stays", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.myPdf.refuseRemove[PLAIN] = "library_item_manual_entry";
    await openLibrary(page);
    await row(page, PLAIN).locator("[data-library='remove']:visible").click();
    const why = row(page, PLAIN).locator("[data-library-why]");
    await expect(why).toHaveText(text("library:library.why.manualEntry"));
    await expect(why.getByRole("link")).toHaveText(text("library:library.why.manualEntryLink"));
    await expect(why.getByRole("link")).toHaveAttribute("href", `/papers/${PLAIN}`);
    await expect(row(page, PLAIN).locator("[data-library='restore']")).toHaveCount(0);
    await expect(countLine(page)).toHaveText(countText(5));
  });

  test("the reason is read out: the row's status area is there before the press, 'remove' is expanded and points at it, and Tab reaches the link right after", async ({ page, apiMock, browserName }) => {
    setUpLibrary(apiMock);
    await openLibrary(page);
    const target = row(page, SHARED_WITH_PDF);
    const region = target.locator("[data-library-why-region]");
    // 按之前：報讀區已經在（空的）。
    await expect(region).toHaveAttribute("role", "status");
    await expect(region).toBeEmpty();
    const id = await region.getAttribute("id");
    expect(id).not.toBeNull();
    const remove = target.locator("[data-library='remove']:visible");
    await expect(remove).toHaveAttribute("aria-expanded", "false");
    await expect(remove).toHaveAttribute("aria-controls", id!);
    // 可以直接移出的那一列沒有展開狀態。
    await expect(row(page, UPLOADED_NO_PDF).locator("[data-library='remove']:visible")).not.toHaveAttribute("aria-expanded");
    await remove.focus();
    await page.keyboard.press("Enter");
    await expect(region.locator("[data-library-why]")).toHaveText(text("library:library.why.hasPdf"));
    await expect(remove).toHaveAttribute("aria-expanded", "true");
    await expect(remove).toHaveAttribute("aria-describedby", id!);
    await expect(remove).toBeFocused();
    // 按 Tab：同一列的「開啟全文」之後就是原因裡的連結（看的順序：「移出」在上、原因在下），不會先跳到下一列。
    // webkit 的 Tab 預設只走表單元件，Alt+Tab 才走全部（同 a11y-floor.spec.ts）。
    const tab = browserName === "webkit" ? "Alt+Tab" : "Tab";
    const link = region.getByRole("link");
    for (let step = 0; step < 3 && !(await isFocused(link)); step += 1) {
      await page.keyboard.press(tab);
      expect(await target.evaluate((element) => element.contains(document.activeElement))).toBe(true);
    }
    await expect(link).toBeFocused();
    // 收起來之後：報讀區還在、是空的。
    await remove.focus();
    await page.keyboard.press("Enter");
    await expect(remove).toHaveAttribute("aria-expanded", "false");
    await expect(region).toBeEmpty();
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
    await expect.poll(() => shownIds(page)).toEqual([SHARED_WITH_PDF]);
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
    await expect(storage.locator("[data-library-used]")).toHaveCSS("color", GOLD);
    await expect(storage.locator("[data-library-bar]")).toHaveCSS("background-color", GOLD);
    await expect(storage).toContainText(text("library:library.rail.full"));
    await expect(storage.locator("[data-library-with-pdf]")).toBeVisible();
    // 手機：頁面下方那一塊一樣變金色。
    await page.setViewportSize(PHONE);
    const bottom = page.locator("[data-library-storage]:visible");
    await expect(bottom).toHaveAttribute("data-full", "true");
    await expect(bottom.locator("[data-library-bar]")).toHaveCSS("background-color", GOLD);
  });

  test("exactly 90% is not nearly full; one byte more is", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.upload.storage = { used_bytes: 900 * MiB, limit_bytes: 1000 * MiB };
    await openLibrary(page);
    const storage = page.locator("aside [data-library-storage]");
    await expect(storage.locator("[data-library-used]")).toHaveText(fill(text("library:library.rail.used"), { used: 900, usedUnit: "MB", limit: 1000, limitUnit: "MB" }));
    await expect(storage).not.toHaveAttribute("data-full");
    await expect(storage.locator("[data-library-used]")).not.toHaveCSS("color", GOLD);
    await expect(storage.locator("[data-library-bar]")).not.toHaveCSS("background-color", GOLD);
    await expect(storage).not.toContainText(text("library:library.rail.full"));
    // 用量條的長度是 90%。
    const [bar, track] = await Promise.all([storage.locator("[data-library-bar]").boundingBox(), storage.locator("[data-library-bar]").locator("..").boundingBox()]);
    expect(Math.round((bar!.width / track!.width) * 100)).toBe(90);
    apiMock.upload.storage = { used_bytes: 900 * MiB + 1, limit_bytes: 1000 * MiB };
    await openLibrary(page);
    await expect(storage).toHaveAttribute("data-full", "true");
    await expect(storage.locator("[data-library-bar]")).toHaveCSS("background-color", GOLD);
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
    const storageRead = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/v1/me/storage");
    await openLibrary(page);
    await expect(rows(page)).toHaveCount(5);
    // 同步點（審查 T5）：已用空間的回應到了，之後再換一次篩選、等新清單畫好；那時已用空間的結果一定已經畫進畫面。
    await storageRead;
    await via(page, "upload").click();
    await expect.poll(() => shownIds(page)).toEqual([UPLOADED_NO_PDF]);
    await expect(page.locator("[data-library-storage]")).toHaveCount(0);
    await expect(page.locator("aside [data-library-upload]")).toBeVisible();
  });
});

test.describe("my library: papers waiting for you (Story 6.11)", () => {
  test("'N waiting for you to confirm' above the list, linking to the third section of the upload page", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.qa.status.awaiting_confirmation = 2;
    apiMock.upload.items = uploadItems("done");
    // 視窗矮一點：第三段的標題一開始在第一個畫面以外，要捲才看得到（審查 T15）。
    const viewport = { width: 1280, height: 600 };
    await openLibrary(page, viewport);
    const awaiting = page.locator("[data-library-awaiting]");
    await expect(awaiting).toHaveText(fill(text("library:library.awaiting.count"), { count: 2 }));
    await expect(awaiting).toHaveAttribute("href", "/upload#upload-confirm");
    await awaiting.click();
    const heading = page.locator("#upload-confirm");
    await expect(heading).toBeInViewport();
    expect(await heading.evaluate((element) => element.getBoundingClientRect().top + window.scrollY)).toBeGreaterThan(viewport.height);
    expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
    // 焦點跟著到第三段的標題。
    await expect(heading).toBeFocused();
    // 只捲這一次：網址的片段捲完就拿掉（審查 T16）。
    await expect(page).toHaveURL(/\/upload$/);
  });

  // epic-6g PR 6（題 35，Kevin 2026-12-21 決定）：文獻庫是空的時也放。
  test("an empty library: the same line above 'no papers yet' (desktop and phone); clearing the filters still puts the focus on 'upload or import'", async ({ page, apiMock }) => {
    libraryOf(apiMock, FIRST).items = [];
    apiMock.qa.status.awaiting_confirmation = 2;
    apiMock.upload.items = uploadItems("done");
    const awaiting = page.locator("[data-library-awaiting]");
    for (const viewport of [DESKTOP, PHONE]) {
      await openLibrary(page, viewport);
      const empty = page.locator("[data-state='empty']");
      await expect(empty).toBeVisible();
      await expect(awaiting).toHaveText(fill(text("library:library.awaiting.count"), { count: 2 }));
      const message = empty.getByText(text("library:library.empty.message"), { exact: true });
      expect((await awaiting.boundingBox())!.y).toBeLessThan((await message.boundingBox())!.y);
      await expect(page.locator("[data-library-filters]")).toHaveCount(0);
    }
    await openLibrary(page, DESKTOP, "?added_via=manual");
    await page.locator("[data-state='no-match'] [data-library-clear]").focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("[data-state='empty'] [data-library-upload]")).toBeFocused();
    await awaiting.click();
    await expect(page.locator("#upload-confirm")).toBeFocused();
  });

  test("none waiting: no line", async ({ page, apiMock }) => {
    setUpLibrary(apiMock);
    apiMock.qa.status.awaiting_confirmation = 0;
    // 同步點（審查 T5）：等確認篇數和導覽列的小圓點來自同一份我的狀態；小圓點畫出來時，那一份已經讀到了。
    apiMock.qa.status.unseen_uploads = 1;
    await openLibrary(page);
    await expect(rows(page)).toHaveCount(5);
    await expect(page.locator("[data-upload-dot]").first()).toBeVisible();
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
    await expect(page.locator("[data-upload-form]")).toBeVisible();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
  });

  test("dropping PDFs carries them to the upload page: N selected, declaration unchecked, no batch and no file sent", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    const writes = uploadWrites(page);
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    await dropFiles(page, "[data-home-drop]", ["a.pdf", "b.pdf", "c.pdf"]);
    await expect(page).toHaveURL(/\/upload$/);
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 3 }));
    await expect(page.locator("[data-upload=declare]")).not.toBeChecked();
    await expect(page.locator("[data-upload-declare-note]")).toHaveText(text("upload:upload.form.declareOff"));
    await syncPoint(page);
    expect(writes).toEqual([]);
    // 帶過去的 PDF 不在瀏覽器的儲存空間裡。
    const stored = await page.evaluate(() => [Object.keys(localStorage).length, Object.keys(sessionStorage).length]);
    expect(stored).toEqual([0, 0]);
  });

  test("someone else signed in from another tab before the drop: the upload page is theirs and shows none of the files", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    libraryOf(apiMock, MEMBERS[1]!.member_id).items = [];
    const writes = uploadWrites(page);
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
    expect(writes).toEqual([]);
  });

  test("leaving the home page before the dropped files are read: no page change, nothing carried to the upload page", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    await dropFilesLater(page, "[data-home-drop]", ["a.pdf", "b.pdf"]);
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page.locator("[data-state='empty']")).toBeVisible();
    await releaseDrop(page);
    await expect(page).toHaveURL(/\/library$/);
    // 在站內走到上傳頁（不重新載入，記憶體裡帶過去的還在的話會出現）：沒有「已選」。
    await page.locator("[data-state='empty'] [data-library-upload]").click();
    await expect(page.locator("[data-upload-form]")).toBeVisible();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
  });

  test("two drops: only the last one counts, the earlier one read later is dropped", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    // 兩次都還在讀；首頁還在的時候先放行第一次（只靠「離開首頁」擋不住這一次；審查 U2）。
    await dropFilesLater(page, "[data-home-drop]", ["a.pdf", "b.pdf", "c.pdf"], "first");
    await dropFilesLater(page, "[data-home-drop]", ["d.pdf"], "second");
    await releaseDrop(page, "first");
    await twoFrames(page);
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    // 再放行第二次：只帶這一份。
    await releaseDrop(page, "second");
    await expect(page).toHaveURL(/\/upload$/);
    await expect(page.locator("[data-upload-chosen]")).toContainText(fill(text("upload:upload.chosen.count"), { count: 1 }));
    // 離開上傳頁、在站內再回來，沒有「已選」（先拖的那一次沒有留在記憶體裡）。
    await page.locator("header nav").getByRole("link", { name: text("nav:nav.links.library") }).click();
    await expect(page.locator("[data-state='empty']")).toBeVisible();
    await page.locator("[data-state='empty'] [data-library-upload]").click();
    await expect(page.locator("[data-upload-form]")).toBeVisible();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
  });

  test("a dropped file that cannot be read: nothing is carried and the page does not change", async ({ page, apiMock }) => {
    apiMock.libraryIds = [];
    const writes = uploadWrites(page);
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    // 第二份讀不到（第一份讀得到，也不帶）。
    await dropFilesLater(page, "[data-home-drop]", ["a.pdf", "b.pdf"], "drop", 1);
    await releaseDrop(page);
    await twoFrames(page);
    await expect(page).toHaveURL(`${member.baseURL}/`);
    await expect(page.locator("[data-home-drop]")).toBeVisible();
    // 在站內走到上傳頁：沒有「已選」。
    await page.locator("[data-home-drop]").click();
    await expect(page.locator("[data-upload-form]")).toBeVisible();
    await expect(page.locator("[data-upload-chosen]")).toHaveCount(0);
    await syncPoint(page);
    expect(writes).toEqual([]);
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
