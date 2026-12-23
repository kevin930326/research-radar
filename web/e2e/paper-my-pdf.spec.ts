// 論文頁的「我的 PDF」、手填書目、「找不到這份 PDF」頁、登入後回到 PDF（Story 6.10；EXPERIENCE.md 畫面 8 輔助欄、
// State Patterns「8. 論文頁」；設計稿 paper-my-pdf.html、upload.html「找不到這份 PDF」）。後端是 api-mock.ts 的替身
// （我的 PDF 在 my-pdf-mock.ts、收檔在 upload-mock.ts），資料全是假的；測試用的 PDF 在這裡產生，不放進 repo。
// State Patterns「8. 論文頁」我的 PDF 的每一列各有一個測試（AR-69）：不是 PDF／超過 50 MB、上傳中、沒有上傳成功、空間不夠、
// 對不上時「換一個 PDF」、開啟 PDF 打不開（找不到這份 PDF 頁）、有 PDF 時按移出、手填書目時按移出。
// 第一輪修正另外加：再確認刪除鎖定按下去時的那一份（P1）、伺服器上留著的項目在重試／取消時「不加入」（P2、P3）、刪書目之後
// 文獻庫與論文頁都反映（P8）、每個樣子的可點範圍 44×44（P11）、焦點（P12、P14）、「已刪除 PDF」的報讀區一直都在（P13）、
// 「是另一篇」的兩顆按鈕指到那兩句（P16）、辨認中…、換一個 PDF 沒有復原。
// 第二輪修正另外加：再確認的那一份消失又出現不會自己回到再確認（Q1）、重讀之後才送出（Q2）、讀那一批一直失敗也不放棄（Q3）、
// 焦點被使用者移出這一塊之後不被拉回（Q7）、報讀區是同一個節點（Q8）。「上傳」的處理函式越過畫面的擋也不建立批次（Q4）改在
// 單元測試 src/routes/paper-my-pdf.test.ts 直接叫處理函式（第三輪修正 R2）。
// 第三輪修正另外加：焦點移到這一塊外面、同一次更新裡原本的按鈕停用，也不被拉回（R3）；焦點的負向斷言等這一塊的焦點判斷
// 做完（data-my-pdf-focus-checked 跟上 data-my-pdf-view）才看（R4）。
import { writeFileSync } from "node:fs";

import type { Locator, Page } from "@playwright/test";

import { LIST_FIXTURES, MEMBERS, gate, libraryOf, paperId, paperPage, type ApiMockState } from "./api-mock.ts";
import { TEXT } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";
import { UPLOAD_FIXTURES } from "./upload-mock.ts";

const member = SITES[0]!;
const demo = SITES[1]!;
const A = MEMBERS[0]!.member_id;
const DESKTOP = { width: 1280, height: 900 };
const PHONE = { width: 390, height: 844 };
const NORMAL = paperId("normal");
const IN_LIBRARY = paperId("no-abstract");
const MANUAL = paperId("not-applicable");
const PDF_ID = "00000000-0000-4000-8000-0000000006aa";
const OTHER_PDF_ID = "00000000-0000-4000-8000-0000000006bb";
const MIB = 1024 * 1024;

function text(key: string): string {
  const value = TEXT[key];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
}

function fill(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
}

/** 測試用的 PDF：開頭是 %PDF-，大小照給的（在記憶體裡產生，不放進 repo）。 */
function pdfFile(name: string, size = 64) {
  const head = Buffer.from("%PDF-1.4\n");
  const buffer = Buffer.alloc(Math.max(size, head.length), 0x20);
  head.copy(buffer);
  return { name, mimeType: "application/pdf", buffer };
}

const block = (page: Page): Locator => page.locator("[data-my-pdf-block='rail']");
const action = (page: Page, name: string): Locator => block(page).locator(`[data-my-pdf-action='${name}']`);
const state = (page: Page, name: string): Locator => block(page).locator(`[data-my-pdf-state='${name}']`);

async function open(page: Page, apiMock: ApiMockState, id = NORMAL, viewport = DESKTOP) {
  // 等辨認時一秒讀一次（client-config），測試不用等預設的 5 秒。
  apiMock.clientConfig = { ...LIST_FIXTURES.clientConfig, upload_status_poll_seconds: 1 } as ApiMockState["clientConfig"];
  await page.setViewportSize(viewport);
  await page.goto(`${member.baseURL}/papers/${id}`);
  await expect(page.locator("main h1")).toBeVisible();
}

async function toForm(page: Page) {
  await action(page, "replace").click();
  await expect(state(page, "form")).toBeVisible();
}

async function pick(page: Page, file: ReturnType<typeof pdfFile>) {
  await block(page).locator("[data-my-pdf='file']").setInputFiles(file);
}

function inLibrary(apiMock: ApiMockState, id: string) {
  libraryOf(apiMock, A).items.unshift({ id, addedAt: "2026-11-09T00:00:00.000Z" });
}

function contentPath(id: string) {
  return `/api/v1/pdf-files/${id}/content`;
}

test.describe("my PDF on the paper page", () => {
  test("no PDF yet: the block comes after cite, in the rail and on the phone; the four paper fixtures carry no PDF (F19)", async ({ page, apiMock }) => {
    await open(page, apiMock);
    const labels = await page.locator("aside h2").allTextContents();
    expect(labels).toEqual([text("paper:paper.fullText.heading"), text("paper:paper.library.heading"), text("paper:paper.cite.heading"), text("paper:paper.myPdf.heading")]);
    await expect(state(page, "none")).toContainText(text("paper:paper.myPdf.none"));
    await expect(action(page, "replace")).toHaveText(text("paper:paper.myPdf.replace"));
    for (const label of ["normal", "no-abstract", "all-failed", "no-doi"]) expect(paperPage(label).my_pdfs, label).toBeUndefined();
    await page.setViewportSize(PHONE);
    const mobile = page.locator("[data-my-pdf-block='mobile']");
    await expect(mobile).toBeVisible();
    await expect(block(page)).toBeHidden();
    // 手機版：書目下面那一塊，「引用」後面。
    const order = await page.locator("main section h2").evaluateAll((nodes) => nodes.filter((node) => (node as HTMLElement).offsetParent !== null).map((node) => node.textContent));
    expect(order.indexOf(text("paper:paper.myPdf.heading"))).toBe(order.indexOf(text("paper:paper.cite.heading")) + 1);
  });

  test("upload needs the declaration; then it is identified, opens as a plain link, and the paper counts as in my library", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await toForm(page);
    const upload = action(page, "upload");
    await expect(upload).toBeDisabled();
    await pick(page, pdfFile("test-paper.pdf"));
    await expect(block(page).locator("[data-my-pdf='filename']")).toHaveText("test-paper.pdf");
    // 沒勾聲明：「上傳」不能按，按也不送。
    await expect(upload).toBeDisabled();
    await upload.click({ force: true });
    expect(apiMock.upload.batches).toEqual([]);
    await block(page).locator("[data-my-pdf='declare']").check();
    await expect(block(page)).toContainText(text("paper:paper.myPdf.declareNote"));
    await expect(upload).toBeEnabled();
    await upload.click();
    await expect(state(page, "has")).toBeVisible();
    expect(apiMock.upload.batches).toEqual([{ declared: true, share_out_of_scope: false, file_count: 1, target_paper_id: NORMAL }]);
    expect(apiMock.upload.received).toEqual(["test-paper.pdf"]);
    const link = action(page, "open");
    await expect(link).toHaveText(text("paper:paper.myPdf.open"));
    const pdf = apiMock.myPdf.pdfs[NORMAL]![0]!;
    await expect(link).toHaveAttribute("href", contentPath(pdf.id));
    await expect(link).toHaveAttribute("target", "_blank");
    await expect(link).toHaveAttribute("rel", "noopener noreferrer");
    await expect(block(page)).toContainText(text("paper:paper.myPdf.onlyYou"));
    await expect(block(page)).toContainText(text("paper:paper.myPdf.storedOnly"));
    // 上傳成功後，這篇自動算在我的文獻庫裡。
    await expect(page.locator("aside [data-library='in']")).toBeVisible();
    // 按「開啟 PDF」不用程式先把 PDF 抓下來（ADR-0013「開啟 PDF」第 5 點）：按下去之後的請求由 pdf-open.spec.ts 量
    // （這裡還沒按，量不到；審查 C6）。
  });

  test("State Patterns: not a PDF, or over 50 MB — said under the picker and not uploaded", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await toForm(page);
    await block(page).locator("[data-my-pdf='declare']").check();
    await pick(page, { name: "slides.pptx", mimeType: "application/vnd.ms-powerpoint", buffer: Buffer.from("not a pdf") });
    await expect(block(page).getByRole("alert")).toHaveText(text("paper:paper.myPdf.notPdf"));
    await expect(action(page, "upload")).toBeDisabled();
    await action(page, "repick").click();
    // 超過 50 MB：Playwright 不收這麼大的記憶體檔，先寫到這個測試自己的輸出資料夾（測試結束就清掉，不進 repo）。
    const big = test.info().outputPath("scan.pdf");
    writeFileSync(big, pdfFile("scan.pdf", 50 * MIB + 1).buffer);
    await block(page).locator("[data-my-pdf='file']").setInputFiles(big);
    await expect(block(page).getByRole("alert")).toHaveText(text("paper:paper.myPdf.tooLarge"));
    await expect(action(page, "upload")).toBeDisabled();
    expect(apiMock.upload.batches).toEqual([]);
  });

  test("State Patterns: uploading shows the progress bar and cancel; cancel goes back to the picked PDF", async ({ page, apiMock }) => {
    const [held, release] = gate();
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = held;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf", 2 * MIB));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "uploading").getByRole("progressbar", { name: text("paper:paper.myPdf.progress") })).toBeVisible();
    await expect(state(page, "uploading")).toContainText(text("paper:paper.myPdf.uploading"));
    await expect.poll(() => apiMock.upload.putsStarted).toBe(1);
    const aborted = page.waitForEvent("requestfailed", (request) => request.method() === "PUT");
    await action(page, "cancel").click();
    await aborted;
    await expect(state(page, "form")).toBeVisible();
    await expect(block(page).locator("[data-my-pdf='filename']")).toHaveText("test-paper.pdf");
    await expect(block(page).locator("[data-my-pdf='declare']")).toBeChecked();
    release();
    await expect.poll(() => apiMock.upload.putsHandled).toBe(1);
    expect(apiMock.upload.received).toEqual([]);
  });

  test("State Patterns: not uploaded — retry sends the same PDF again", async ({ page, apiMock }) => {
    apiMock.upload.send = "network";
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "failed").getByRole("alert")).toHaveText(text("paper:paper.myPdf.failed"));
    apiMock.upload.send = "ok";
    await action(page, "retry").click();
    await expect(state(page, "has")).toBeVisible();
    expect(apiMock.upload.batches).toHaveLength(2);
  });

  test("State Patterns: no space — the remaining MB and a link to my library", async ({ page, apiMock }) => {
    apiMock.upload.send = "upload_quota_exceeded";
    apiMock.upload.storage = structuredClone(UPLOAD_FIXTURES.storageFull);
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    const left = Math.floor((UPLOAD_FIXTURES.storageFull.limit_bytes - UPLOAD_FIXTURES.storageFull.used_bytes) / MIB);
    const alert = state(page, "form").getByRole("alert");
    await expect(alert).toContainText(fill(text("paper:paper.myPdf.noSpace"), { mb: left }));
    await expect(alert.getByRole("link", { name: text("paper:paper.myPdf.toLibrary") })).toHaveAttribute("href", "/library");
  });

  test("State Patterns: it reads as another paper — the other-PDF choice declines it with no undo; keep puts it here", async ({ page, apiMock }) => {
    apiMock.myPdf.identifyAs = "mismatch_confirm";
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("other.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "mismatch")).toContainText(text("paper:paper.myPdf.mismatch"));
    await expect(state(page, "mismatch")).toContainText(text("paper:paper.myPdf.mismatchAsk"));
    // 兩顆按鈕都指到那兩句（報讀器聽得出在問什麼；P16）。
    for (const name of ["keep", "other"]) {
      const describedBy = await action(page, name).getAttribute("aria-describedby");
      expect(describedBy, name).not.toBeNull();
      const described = block(page).locator(`[id="${describedBy}"]`);
      await expect(described).toContainText(text("paper:paper.myPdf.mismatch"));
      await expect(described).toContainText(text("paper:paper.myPdf.mismatchAsk"));
    }
    await action(page, "other").click();
    await expect(state(page, "form")).toBeVisible();
    await expect(action(page, "pick")).toBeVisible();
    // 沒有復原（State Patterns「對不上時按『換一個 PDF』」）。
    await expect(block(page).getByText(text("library:library.row.restore"), { exact: true })).toHaveCount(0);
    await expect.poll(() => apiMock.upload.decisions.filter((decision) => decision.kind === "decline").map((decision) => decision.ids)).toEqual([[apiMock.upload.items[0]!.id]]);
    // 再傳一次，這次按「放在這一篇」。
    await pick(page, pdfFile("other.pdf"));
    await action(page, "upload").click();
    await expect(state(page, "mismatch")).toBeVisible();
    await action(page, "keep").click();
    await expect(state(page, "has")).toBeVisible();
    expect(apiMock.myPdf.writes.map((write) => [write.kind, write.expected])).toEqual([["place", A]]);
  });

  // epic-6g PR 6（題 16，Kevin 2026-12-21 決定）：兩句中間放從 PDF 讀出的標題（那一項的 pdf_title），不是資料庫那一篇的。
  test("it reads as another paper: the title read from the PDF between the two sentences, as plain text; it stays when keeping it fails", async ({ page, apiMock }) => {
    const title = 'A Title Read From the PDF <img src="x">';
    apiMock.myPdf.identifyAs = "mismatch_confirm";
    apiMock.upload.receivedTitle = title;
    await open(page, apiMock);
    expect(title).not.toContain(paperPage("normal").paper.title);
    await toForm(page);
    await pick(page, pdfFile("other.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    const asked = `${text("paper:paper.myPdf.mismatch")}${title}${text("paper:paper.myPdf.mismatchAsk")}`;
    const described = async () => block(page).locator(`[id="${(await action(page, "keep").getAttribute("aria-describedby"))!}"]`);
    await expect(state(page, "mismatch")).toBeVisible();
    await expect(await described()).toHaveText(asked);
    const quote = block(page).locator("[data-my-pdf='pdf-title']");
    await expect(quote.locator("img")).toHaveCount(0);
    await expect(quote.locator("span")).toHaveCSS("font-size", "16px");
    await expect(quote).toHaveCSS("border-left-width", "1px");
    apiMock.myPdf.writeResult = "failed";
    await action(page, "keep").click();
    await expect.poll(() => apiMock.myPdf.writes.length).toBe(1);
    await expect(action(page, "keep")).toBeEnabled();
    await expect(await described()).toHaveText(asked);
  });

  test("it reads as another paper but no title was read: the two sentences only", async ({ page, apiMock }) => {
    apiMock.myPdf.identifyAs = "mismatch_confirm";
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("other.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "mismatch")).toBeVisible();
    await expect(block(page).locator("[data-my-pdf='pdf-title']")).toHaveCount(0);
  });

  // epic-6g PR 6（題 25，Kevin 2026-12-21 決定）。
  test("State Patterns: deleting my PDF did not work — said under the confirm as an alert; gone while trying again, then it is deleted", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    apiMock.myPdf.writeResult = "failed";
    await open(page, apiMock);
    await action(page, "delete").click();
    const confirm = state(page, "confirm-delete");
    await expect(confirm.getByRole("alert")).toHaveCount(0);
    await action(page, "confirm-delete").click();
    const alert = confirm.getByRole("alert");
    await expect(alert).toHaveText(text("paper:paper.myPdf.deleteFailed"));
    // 在按鈕下面；再確認留著，可以再按。
    const button = (await action(page, "confirm-delete").boundingBox())!;
    expect((await alert.boundingBox())!.y).toBeGreaterThanOrEqual(button.y + button.height);
    await expect(confirm).toContainText("my-copy.pdf");
    // 再按一次：送出中先拿掉那一句。
    const [held, release] = gate();
    apiMock.myPdf.writeGate = held;
    await action(page, "confirm-delete").click();
    await expect(action(page, "confirm-delete")).toBeDisabled();
    await expect(alert).toHaveCount(0);
    release();
    await expect(alert).toHaveText(text("paper:paper.myPdf.deleteFailed"));
    // 按「取消」再打開：不留著上一次的那一句。
    await action(page, "cancel").click();
    await action(page, "delete").click();
    await expect(confirm).toBeVisible();
    await expect(alert).toHaveCount(0);
    apiMock.myPdf.writeResult = "ok";
    await action(page, "confirm-delete").click();
    await expect(state(page, "none")).toBeVisible();
    expect(apiMock.myPdf.writes).toHaveLength(3);
  });

  // mcp-1225 PR 1（題 5，Kevin 2026-12-23 決定）：別的分頁先刪掉了，這一頁自己變成刪除後的樣子；不是這一頁刪的，不寫「已刪除 PDF」。
  test("deleting my PDF when it is already gone (404): read again once, back to no PDF, and it does not say this page deleted it", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    // 用鍵盤按：後面要看焦點，而 Safari 的按鈕用滑鼠按不會有焦點。
    await action(page, "delete").press("Enter");
    await expect(state(page, "confirm-delete")).toContainText("my-copy.pdf");
    // 另一個分頁先刪掉了（標題也換一個，看得出重讀回來了）。
    const fixture = paperPage("normal");
    apiMock.paperByMember[A] = { ...fixture, paper: { ...fixture.paper, title: "Reread: gone" }, my_pdfs: [] };
    apiMock.myPdf.pdfs[NORMAL] = [];
    const reads = () => apiMock.requests.filter((request) => request.method === "GET" && request.path === `/api/v1/papers/${NORMAL}`).length;
    const before = reads();
    const answered = page.waitForResponse((response) => response.request().method() === "DELETE");
    await action(page, "confirm-delete").press("Enter");
    expect((await answered).status()).toBe(404);
    await expect(state(page, "none")).toBeVisible();
    await expect(state(page, "confirm-delete")).toHaveCount(0);
    await expect(action(page, "replace")).toBeFocused();
    await expect(block(page).locator("[data-my-pdf-status]")).toHaveText("");
    await expect(block(page).getByRole("alert")).toHaveCount(0);
    // 只送一次刪除、只重讀一次：重讀回來之後，自己再讓這一頁重讀一次才數，多出來的那一次就看得到。
    await expect(page.locator("main h1")).toHaveText("Reread: gone");
    await rereadPaper(page, apiMock);
    expect(reads()).toBe(before + 2);
    expect(apiMock.myPdf.writes).toEqual([{ kind: "deletePdf", id: PDF_ID, expected: A }]);
  });

  test("deleting my PDF when another tab replaced it (404): the new one shows, nothing else is deleted", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    await action(page, "delete").click();
    apiMock.myPdf.pdfs[NORMAL] = [{ id: OTHER_PDF_ID, filename: "other-copy.pdf", uploaded_at: "2026-12-02T00:00:00Z" }];
    await action(page, "confirm-delete").click();
    await expect(state(page, "has")).toContainText("other-copy.pdf");
    await expect(block(page).locator("[data-my-pdf-status]")).toHaveText("");
    expect(apiMock.myPdf.writes).toEqual([{ kind: "deletePdf", id: PDF_ID, expected: A }]);
  });

  test("already gone (404) but the reread still lists it: it is not shown again, and it neither deletes nor reads in a loop", async ({ page, apiMock }) => {
    // 後端的論文頁資料還是舊的（這裡固定回這一份），刪除回 404：照「刪除成功後重讀沒有成功」一樣，不再顯示那一份。
    apiMock.paperByMember[A] = { ...paperPage("normal"), my_pdfs: [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }] };
    await open(page, apiMock);
    await action(page, "delete").click();
    const reads = () => apiMock.requests.filter((request) => request.method === "GET" && request.path === `/api/v1/papers/${NORMAL}`).length;
    const before = reads();
    const stale = apiMock.paperByMember[A];
    apiMock.paperByMember[A] = { ...stale, paper: { ...stale.paper, title: "Reread: still listed" } };
    await action(page, "confirm-delete").click();
    await expect(page.locator("main h1")).toHaveText("Reread: still listed");
    await expect(state(page, "none")).toBeVisible();
    await expect(block(page)).not.toContainText("my-copy.pdf");
    // 自己再讓這一頁重讀一次才數；那一份還是不顯示。
    await rereadPaper(page, apiMock);
    expect(reads()).toBe(before + 2);
    await expect(block(page)).not.toContainText("my-copy.pdf");
    expect(apiMock.myPdf.writes).toHaveLength(1);
  });

  test("deleting a PDF that is already gone after I deleted one here: the 'deleted' line from before goes away", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    await action(page, "delete").click();
    await action(page, "confirm-delete").click();
    const status = block(page).locator("[data-my-pdf-status]");
    await expect(status).toHaveText(text("paper:paper.myPdf.deleted"));
    // 別的分頁又放上一份，這一頁重讀看到它；按刪除之前別的分頁又刪掉了。
    await rereadPaper(page, apiMock, { title: "Reread: another copy", pdfs: [{ id: OTHER_PDF_ID, filename: "other-copy.pdf", uploaded_at: "2026-12-02T00:00:00Z" }] });
    await action(page, "delete").click();
    await expect(state(page, "confirm-delete")).toContainText("other-copy.pdf");
    apiMock.myPdf.pdfs[NORMAL] = [];
    apiMock.paperByMember[A] = { ...paperPage("normal"), my_pdfs: [] };
    await action(page, "confirm-delete").click();
    await expect(state(page, "none")).toBeVisible();
    await expect(status).toHaveText("");
  });

  test("delete PDF: confirm in place; afterwards it says the PDF was deleted", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    await expect(action(page, "open")).toHaveAttribute("href", contentPath(PDF_ID));
    await action(page, "delete").click();
    await expect(state(page, "confirm-delete")).toContainText(text("paper:paper.myPdf.cannotUndo"));
    await action(page, "cancel").click();
    await expect(state(page, "has")).toBeVisible();
    await action(page, "delete").click();
    // 報讀區在字出現之前就在（按「確定刪除」之前已經在、是空的；P13）。
    const status = block(page).locator("[data-my-pdf-status]");
    await expect(status).toHaveAttribute("role", "status");
    await expect(status).toHaveText("");
    // 記住按之前的那一個節點：刪掉之後填字的要是同一個（換成另一個帶同樣標記的節點，報讀器不會唸；第二輪修正 Q8）。
    const before = await status.elementHandle();
    await action(page, "confirm-delete").click();
    await expect(state(page, "none")).toBeVisible();
    await expect(status).toHaveText(text("paper:paper.myPdf.deleted"));
    expect(await before!.evaluate((node) => [node.isConnected, node.textContent])).toEqual([true, text("paper:paper.myPdf.deleted")]);
    expect(apiMock.myPdf.writes).toEqual([{ kind: "deletePdf", id: PDF_ID, expected: A }]);
  });

  /**
   * 讓論文頁重讀一次：送一筆回報錯誤、替身回 409 summary_changed（畫面照 ADR-0064 重讀這一篇）；等重讀回來。
   * `title` 給了：重讀回來的是這個標題、這幾份 PDF，等畫面換成新標題（新資料已經套用）才回（第二輪修正 Q2）。
   */
  async function rereadPaper(page: Page, apiMock: ApiMockState, reread?: { title: string; pdfs: ApiMockState["myPdf"]["pdfs"][string] }) {
    if (reread !== undefined) {
      apiMock.myPdf.pdfs[NORMAL] = reread.pdfs;
      const fixture = paperPage("normal");
      apiMock.paperByMember[A] = { ...fixture, paper: { ...fixture.paper, title: reread.title }, my_pdfs: reread.pdfs };
    }
    apiMock.summaryReport = "changed";
    const area = page.locator("main [data-summary-report]");
    const form = area.locator("[data-report-form]");
    // 上一次重讀之後回報的表單還開著（送出鍵停用、要重選）：第二次直接用。
    if ((await form.count()) === 0) await area.locator("[data-report-open]").click();
    await form.locator("[data-report-pick='findings']").click();
    await form.getByLabel(text("paper:paper.report.note")).fill("The summary misses a finding");
    const answered = page.waitForResponse((response) => response.request().method() === "GET" && new URL(response.url()).pathname === `/api/v1/papers/${NORMAL}`);
    await form.locator("[data-report-send]").click();
    await answered;
    if (reread !== undefined) await expect(page.locator("main h1")).toHaveText(reread.title);
  }

  test("delete PDF: the confirm is for the PDF it was opened on; if that one is gone after a reread, the confirm closes (P1)", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    await action(page, "delete").click();
    await expect(state(page, "confirm-delete")).toContainText("my-copy.pdf");
    // 確認期間（例如另一個分頁換了檔）重讀到另一份：再確認關掉，回到一般的樣子、顯示新的那一份，什麼都沒刪。
    apiMock.myPdf.pdfs[NORMAL] = [{ id: OTHER_PDF_ID, filename: "other-copy.pdf", uploaded_at: "2026-12-02T00:00:00Z" }];
    await rereadPaper(page, apiMock);
    await expect(state(page, "has")).toContainText("other-copy.pdf");
    await expect(state(page, "confirm-delete")).toHaveCount(0);
    expect(apiMock.myPdf.writes).toEqual([]);
  });

  test("delete PDF: a reread that still lists the PDF keeps the confirm on it, and deleting sends that one (P1)", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    await action(page, "delete").click();
    await expect(state(page, "confirm-delete")).toContainText("my-copy.pdf");
    // 重讀回來另一份排在前面：確認的還是按下去時的那一份。等畫面換成重讀回來的標題（新資料已經套用）才看、才送。
    await rereadPaper(page, apiMock, {
      title: "Reread: the other copy comes first",
      pdfs: [
        { id: OTHER_PDF_ID, filename: "other-copy.pdf", uploaded_at: "2026-12-02T00:00:00Z" },
        { id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" },
      ],
    });
    await expect(state(page, "confirm-delete")).toContainText("my-copy.pdf");
    await expect(state(page, "confirm-delete")).not.toContainText("other-copy.pdf");
    await action(page, "confirm-delete").click();
    await expect.poll(() => apiMock.myPdf.writes).toEqual([{ kind: "deletePdf", id: PDF_ID, expected: A }]);
  });

  test("delete PDF: once the confirmed PDF is gone, the confirm is dropped; when it is listed again it does not come back by itself (Q1)", async ({ page, apiMock }) => {
    const mine = { id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" };
    apiMock.myPdf.pdfs[NORMAL] = [mine];
    await open(page, apiMock);
    await action(page, "delete").click();
    await expect(state(page, "confirm-delete")).toContainText("my-copy.pdf");
    await rereadPaper(page, apiMock, { title: "Reread: only the other copy", pdfs: [{ id: OTHER_PDF_ID, filename: "other-copy.pdf", uploaded_at: "2026-12-02T00:00:00Z" }] });
    await expect(state(page, "has")).toContainText("other-copy.pdf");
    // 原本那一份又列出來：一般的樣子，要再按一次「刪除 PDF」才會再確認。
    await rereadPaper(page, apiMock, { title: "Reread: my copy is back", pdfs: [mine] });
    await expect(state(page, "has")).toContainText("my-copy.pdf");
    await expect(state(page, "confirm-delete")).toHaveCount(0);
    await expect(action(page, "delete")).toBeVisible();
    expect(apiMock.myPdf.writes).toEqual([]);
  });

  test("the server keeps the item (replace_confirm): not uploaded; cancel and retry decline it (P2)", async ({ page, apiMock }) => {
    apiMock.myPdf.identifyAs = "replace_confirm";
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "failed").getByRole("alert")).toHaveText(text("paper:paper.myPdf.failed"));
    await action(page, "cancel").click();
    await expect(state(page, "form")).toBeVisible();
    const declines = () => apiMock.upload.decisions.filter((decision) => decision.kind === "decline").map((decision) => decision.ids);
    await expect.poll(declines).toEqual([[apiMock.upload.items[0]!.id]]);
    await action(page, "upload").click();
    await expect(state(page, "failed")).toBeVisible();
    apiMock.myPdf.identifyAs = "matched";
    await action(page, "retry").click();
    await expect(state(page, "has")).toBeVisible();
    await expect.poll(declines).toEqual([[apiMock.upload.items[0]!.id], [apiMock.upload.items[1]!.id]]);
    expect(apiMock.upload.batches).toHaveLength(3);
  });

  test("reading the batch while identifying keeps failing: it stays identifying and keeps reading, then the PDF is placed (Q3)", async ({ page, apiMock }) => {
    // 那一項還在辨認中（不能「不加入」）：讀不到不放棄，畫面停在「辨認中…」照間隔一直讀（第二輪修正 Q3）。
    apiMock.myPdf.batchReadFailures = Number.MAX_SAFE_INTEGER;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "uploading")).toContainText(text("paper:paper.myPdf.identifying"));
    // 第一輪修正讀 3 次就放棄；讀到第 5 次還在辨認中、沒有「沒有上傳成功」。
    await expect.poll(() => apiMock.myPdf.batchReads).toBeGreaterThanOrEqual(5);
    await expect(state(page, "uploading")).toContainText(text("paper:paper.myPdf.identifying"));
    await expect(state(page, "failed")).toHaveCount(0);
    apiMock.myPdf.batchReadFailures = 0;
    await expect(state(page, "has")).toBeVisible();
    expect(apiMock.upload.decisions).toEqual([]);
    expect(apiMock.upload.batches).toHaveLength(1);
  });

  test("reading the batch fails twice, then it is identified: the PDF is placed (P3)", async ({ page, apiMock }) => {
    apiMock.myPdf.batchReadFailures = 2;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "has")).toBeVisible();
    expect(apiMock.myPdf.batchReads).toBe(3);
    expect(apiMock.upload.decisions).toEqual([]);
  });

  test("identifying: the percentage gives way to the identifying line, with no cancel", async ({ page, apiMock }) => {
    // 一直停在辨認中，直到測試放行：「沒有取消」是在辨認中的畫面上看的，不是辨認完、那一塊換掉之後。
    apiMock.myPdf.identifyingReads = Number.MAX_SAFE_INTEGER;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(state(page, "uploading")).toContainText(text("paper:paper.myPdf.identifying"));
    await expect(state(page, "uploading").locator("[data-my-pdf-action='cancel']")).toHaveCount(0);
    await expect(state(page, "uploading")).toBeVisible();
    apiMock.myPdf.identifyingReads = 0;
    await expect(state(page, "has")).toBeVisible();
  });

  test("State Patterns: remove with my own PDF — not removed, the reason shows under it", async ({ page, apiMock }) => {
    inLibrary(apiMock, NORMAL);
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    const remove = page.locator("aside [data-library='remove']");
    await expect(remove).toHaveAttribute("aria-expanded", "false");
    await remove.click();
    await expect(page.locator("aside [data-library='why']")).toHaveText(text("paper:paper.library.hasPdf"));
    await expect(remove).toHaveAttribute("aria-expanded", "true");
    await remove.click();
    await expect(page.locator("aside [data-library='why']")).toHaveText("");
    expect(apiMock.requests.filter((request) => request.method === "DELETE" && request.path.startsWith("/api/v1/library/"))).toEqual([]);
  });

  test("remove refused by the server (409 library_item_has_pdf): the same reason, still in my library", async ({ page, apiMock }) => {
    inLibrary(apiMock, IN_LIBRARY);
    apiMock.myPdf.refuseRemove[IN_LIBRARY] = "library_item_has_pdf";
    await open(page, apiMock, IN_LIBRARY);
    await page.locator("aside [data-library='remove']").click();
    await expect(page.locator("aside [data-library='why']")).toHaveText(text("paper:paper.library.hasPdf"));
    await expect(page.locator("aside [data-library='in']")).toBeVisible();
  });
});

/** 這一塊裡直接含字的元素，兩兩不重疊（同 a11y-floor.spec.ts 的重疊檢查，只看「我的 PDF」這一塊；容許 1px）。 */
async function overlapsIn(where: Locator): Promise<string[]> {
  return where.evaluate((root) => {
    const elements = [...root.querySelectorAll<HTMLElement>("*")].filter((element) => {
      const hasText = [...element.childNodes].some((node) => node.nodeType === Node.TEXT_NODE && (node.textContent ?? "").trim() !== "");
      const rect = element.getBoundingClientRect();
      return hasText && rect.width > 0 && rect.height > 0 && getComputedStyle(element).visibility !== "hidden";
    });
    const found: string[] = [];
    for (let i = 0; i < elements.length; i += 1) {
      for (let j = i + 1; j < elements.length; j += 1) {
        const a = elements[i]!;
        const b = elements[j]!;
        if (a.contains(b) || b.contains(a)) continue;
        const ra = a.getBoundingClientRect();
        const rb = b.getBoundingClientRect();
        const width = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
        const height = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
        if (width > 1 && height > 1) found.push(`${a.textContent?.slice(0, 30)} x ${b.textContent?.slice(0, 30)}`);
      }
    }
    return found;
  });
}

test.describe("my PDF: no overlapping text in any state (rail at 1280, phone block at 200% zoom 720x450)", () => {
  /** 輔助欄（1280）與手機那一塊（720×450，1440 放大 200%）都沒有重疊的字；看完回到 1280 繼續按。 */
  async function expectNoOverlap(page: Page) {
    expect(await overlapsIn(block(page))).toEqual([]);
    await page.setViewportSize({ width: 720, height: 450 });
    const phone = page.locator("[data-my-pdf-block='mobile']");
    await expect(phone).toBeVisible();
    expect(await overlapsIn(phone)).toEqual([]);
    await page.setViewportSize(DESKTOP);
    await expect(block(page)).toBeVisible();
  }

  test("none, the form with an error, the form ready, has, confirm delete", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await expectNoOverlap(page);
    await toForm(page);
    await pick(page, { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("not a pdf") });
    await expectNoOverlap(page);
    await pick(page, pdfFile("paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await expectNoOverlap(page);
    await action(page, "upload").click();
    await expect(state(page, "has")).toBeVisible();
    await expectNoOverlap(page);
    await action(page, "delete").click();
    await expect(state(page, "confirm-delete")).toBeVisible();
    await expectNoOverlap(page);
  });

  // epic-6g PR 6 第 1 輪修正 W5：這一輪新加的三個樣子。
  test("another paper with a very long title read from the PDF, deleting my PDF did not work, deleting my entry did not work", async ({ page, apiMock }) => {
    apiMock.myPdf.identifyAs = "mismatch_confirm";
    apiMock.upload.receivedTitle = `${"A Very Long Title Read From the PDF ".repeat(6)}${"Unbroken".repeat(12)}`;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("other.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").click();
    await expect(block(page).locator("[data-my-pdf='pdf-title']")).toBeVisible();
    await expectNoOverlap(page);
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    apiMock.myPdf.writeResult = "failed";
    await open(page, apiMock);
    await action(page, "delete").click();
    await action(page, "confirm-delete").click();
    await expect(state(page, "confirm-delete").getByRole("alert")).toBeVisible();
    await expectNoOverlap(page);
    apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: null };
    inLibrary(apiMock, MANUAL);
    await open(page, apiMock, MANUAL);
    await action(page, "delete-entry").click();
    await action(page, "confirm-delete-entry").click();
    await expect(state(page, "delete-entry").getByRole("alert")).toBeVisible();
    await expectNoOverlap(page);
  });
});

/** 這一塊裡看得到的按鈕、連結、勾選框，可點範圍小於 44×44 的（同 a11y-floor.spec.ts 的量法：容許 0.5px）。 */
async function smallTargetsIn(where: Locator): Promise<string[]> {
  return where.evaluate((root) =>
    [...root.querySelectorAll<HTMLElement>("a[href], button, input")]
      .filter((element) => getComputedStyle(element).visibility !== "hidden")
      .map((element) => ({ element, rect: element.getBoundingClientRect() }))
      .filter(({ rect }) => rect.width > 0 && rect.height > 0)
      .filter(({ rect }) => rect.width < 43.5 || rect.height < 43.5)
      .map(({ element, rect }) => `${element.getAttribute("data-my-pdf-action") ?? element.getAttribute("data-my-pdf") ?? element.tagName} ${rect.width}x${rect.height}`),
  );
}

// 第一輪修正 P11（ADR-0037）：每一個樣子都量，輔助欄（1280）與手機那一塊（390）。全站 a11y-floor 只量剛打開的頁面，量不到要先按過的樣子。
test.describe("my PDF: every tap target is at least 44x44 in every state", () => {
  async function expectTargets(page: Page, label: string) {
    expect(await smallTargetsIn(block(page)), `${label} rail`).toEqual([]);
    await page.setViewportSize(PHONE);
    const phone = page.locator("[data-my-pdf-block='mobile']");
    await expect(phone).toBeVisible();
    expect(await smallTargetsIn(phone), `${label} phone`).toEqual([]);
    await page.setViewportSize(DESKTOP);
    await expect(block(page)).toBeVisible();
  }

  test("none, form, picked with a problem, ready, uploading, failed, no space, mismatch", async ({ page, apiMock }) => {
    const [held, release] = gate();
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = held;
    await open(page, apiMock);
    await expectTargets(page, "none");
    await toForm(page);
    await expectTargets(page, "form");
    await pick(page, { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("not a pdf") });
    await expect(block(page).getByRole("alert")).toBeVisible();
    await expectTargets(page, "notpdf");
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await expectTargets(page, "ready");
    await action(page, "upload").click();
    await expect(state(page, "uploading").locator("[data-my-pdf-action='cancel']")).toBeVisible();
    await expectTargets(page, "uploading");
    apiMock.upload.send = "network";
    release();
    await expect(state(page, "failed")).toBeVisible();
    await expectTargets(page, "failed");
    apiMock.upload.send = "upload_quota_exceeded";
    apiMock.upload.storage = structuredClone(UPLOAD_FIXTURES.storageFull);
    await action(page, "retry").click();
    await expect(state(page, "form").getByRole("alert")).toBeVisible();
    await expectTargets(page, "no space");
    apiMock.upload.send = "ok";
    apiMock.upload.storage = structuredClone(UPLOAD_FIXTURES.storage);
    apiMock.myPdf.identifyAs = "mismatch_confirm";
    await action(page, "upload").click();
    await expect(state(page, "mismatch")).toBeVisible();
    await expectTargets(page, "mismatch");
  });

  test("has, confirm delete, deleted; a manual entry and its confirm", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    await expectTargets(page, "has");
    await action(page, "delete").click();
    await expect(state(page, "confirm-delete")).toBeVisible();
    await expectTargets(page, "confirm delete");
    await action(page, "confirm-delete").click();
    await expect(block(page).locator("[data-my-pdf-status]")).toHaveText(text("paper:paper.myPdf.deleted"));
    await expectTargets(page, "deleted");
    apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: null };
    inLibrary(apiMock, MANUAL);
    await open(page, apiMock, MANUAL);
    await expect(action(page, "delete-entry")).toBeVisible();
    await expectTargets(page, "manual");
    await action(page, "delete-entry").click();
    await expect(state(page, "delete-entry")).toBeVisible();
    await expectTargets(page, "manual confirm");
  });
});

// 第一輪修正 P12、P14：用鍵盤按，每一步焦點都在該在的地方（原本那顆按鈕不見了時移到新樣子的第一個能按的；再確認時在「取消」，
// 取消回到「刪除 PDF」／「刪除這筆書目」；移出被擋時留在「移出」）。
test.describe("my PDF: focus after each keyboard step", () => {
  test("open the form, choose a PDF, choose another, upload, cancel the upload", async ({ page, apiMock }) => {
    const [held, release] = gate();
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = held;
    await open(page, apiMock);
    await action(page, "replace").focus();
    await page.keyboard.press("Enter");
    await expect(action(page, "pick")).toBeFocused();
    const choose = async () => {
      const chooser = page.waitForEvent("filechooser");
      await page.keyboard.press("Enter");
      await (await chooser).setFiles(pdfFile("test-paper.pdf"));
    };
    await choose();
    await expect(action(page, "repick")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(action(page, "pick")).toBeFocused();
    await choose();
    await expect(action(page, "repick")).toBeFocused();
    await block(page).locator("[data-my-pdf='declare']").focus();
    await page.keyboard.press("Space");
    await expect(block(page).locator("[data-my-pdf='declare']")).toBeChecked();
    await action(page, "upload").focus();
    await page.keyboard.press("Enter");
    await expect(state(page, "uploading").locator("[data-my-pdf-action='cancel']")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(state(page, "form")).toBeVisible();
    await expect(action(page, "repick")).toBeFocused();
    release();
  });

  /**
   * 這一塊最後一次畫完的焦點判斷已經做完：MyPdfBlock 的 effect 判斷完要不要移焦點，才把這一次畫的樣子（data-my-pdf-view）
   * 抄到 data-my-pdf-focus-checked（第三輪修正 R4）。在畫面已經換成新樣子之後叫：讀到的是新樣子，等兩個一樣。
   * 「焦點沒有被拉回」是負向的斷言，要先確定會拉焦點的那一段已經跑過。
   */
  async function focusChecked(page: Page) {
    const box = block(page).locator("[data-my-pdf-view]");
    const view = await box.getAttribute("data-my-pdf-view");
    expect(view).not.toBeNull();
    await expect(box).toHaveAttribute("data-my-pdf-focus-checked", view!);
  }

  const onBody = (page: Page) => page.evaluate(() => document.activeElement === document.body);

  test("focus on cancel while uploading stays with the block when the upload finishes on its own (Q7)", async ({ page, apiMock }) => {
    // 對照組：焦點沒有被使用者移走，「取消」是這一塊換樣子（上傳完、辨認完，不是按鍵）才不見的，焦點要移到新樣子。
    const [held, release] = gate();
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = held;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").focus();
    await page.keyboard.press("Enter");
    await expect(state(page, "uploading").locator("[data-my-pdf-action='cancel']")).toBeFocused();
    release();
    await expect(state(page, "has")).toBeVisible();
    await expect(action(page, "open")).toBeFocused();
  });

  test("focus moved out of the block is not pulled back when the upload finishes later, even after the outside control disappears (Q7)", async ({ page, apiMock }) => {
    const [held, release] = gate();
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = held;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").focus();
    await page.keyboard.press("Enter");
    const cancel = state(page, "uploading").locator("[data-my-pdf-action='cancel']");
    await expect(cancel).toBeFocused();
    // 使用者把焦點移到這一塊外面的控制項，那個控制項之後不見了，焦點掉到 body（測試自己放的按鈕，不是頁面的）。
    await page.evaluate(() => {
      const outside = document.createElement("button");
      outside.id = "test-outside";
      outside.textContent = "outside";
      document.body.append(outside);
      outside.focus();
    });
    await expect(page.locator("#test-outside")).toBeFocused();
    await page.evaluate(() => document.getElementById("test-outside")!.remove());
    expect(await onBody(page)).toBe(true);
    // 之後上傳完、辨認完，這一塊換了樣子（原本有焦點的「取消」不見了）：焦點不被拉回這一塊。
    release();
    await expect(state(page, "has")).toBeVisible();
    await focusChecked(page);
    expect(await onBody(page)).toBe(true);
  });

  test("focus moved out of the block in the same update that disables the focused control is not pulled back (R3)", async ({ page, apiMock }) => {
    const [held, release] = gate();
    apiMock.upload.send = "hold";
    apiMock.upload.sendGate = held;
    await open(page, apiMock);
    await toForm(page);
    await pick(page, pdfFile("test-paper.pdf"));
    await block(page).locator("[data-my-pdf='declare']").check();
    await action(page, "upload").focus();
    await page.keyboard.press("Enter");
    const cancel = state(page, "uploading").locator("[data-my-pdf-action='cancel']");
    await expect(cancel).toBeFocused();
    // 焦點移到外面的控制項（測試自己放的），同一段程式裡原本有焦點的「取消」停用（拿不住焦點了）：下一個焦點已知、在外面，
    // 照樣算使用者移走（第三輪修正 R3）。之後外面的控制項不見了、焦點掉到 body。
    await page.evaluate(() => {
      const outside = document.createElement("button");
      outside.id = "test-outside";
      outside.textContent = "outside";
      document.body.append(outside);
      outside.focus();
      document.querySelector<HTMLButtonElement>("[data-my-pdf-block='rail'] [data-my-pdf-state='uploading'] [data-my-pdf-action='cancel']")!.disabled = true;
    });
    await expect(page.locator("#test-outside")).toBeFocused();
    await expect(cancel).toBeDisabled();
    await page.evaluate(() => document.getElementById("test-outside")!.remove());
    expect(await onBody(page)).toBe(true);
    release();
    await expect(state(page, "has")).toBeVisible();
    await focusChecked(page);
    expect(await onBody(page)).toBe(true);
  });

  test("focus blurred to the page is not pulled back when the block changes (Q7)", async ({ page, apiMock }) => {
    await open(page, apiMock);
    await action(page, "replace").focus();
    await page.keyboard.press("Enter");
    await expect(action(page, "pick")).toBeFocused();
    // 點了頁面空白處之類：焦點回到 body，「選擇 PDF」還在。
    await page.evaluate(() => (document.activeElement as HTMLElement).blur());
    expect(await onBody(page)).toBe(true);
    // 之後這一塊換了樣子（PDF 放進來，「選擇 PDF」不見了）：焦點不被拉回來。
    await pick(page, pdfFile("test-paper.pdf"));
    await expect(block(page).locator("[data-my-pdf='filename']")).toHaveText("test-paper.pdf");
    await focusChecked(page);
    expect(await onBody(page)).toBe(true);
  });

  test("delete PDF: confirm puts focus on cancel, cancel returns to delete, deleting lands on the replace button", async ({ page, apiMock }) => {
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    await action(page, "delete").focus();
    await page.keyboard.press("Enter");
    await expect(state(page, "confirm-delete").locator("[data-my-pdf-action='cancel']")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(action(page, "delete")).toBeFocused();
    await page.keyboard.press("Enter");
    await action(page, "confirm-delete").focus();
    await page.keyboard.press("Enter");
    await expect(state(page, "none")).toBeVisible();
    await expect(action(page, "replace")).toBeFocused();
  });

  // epic-6g PR 6 第 1 輪修正 W3：送出中兩顆都停用、焦點掉到 body；沒有成功時放回剛按的那一顆，才能照「再試一次」直接再按。
  for (const [what, id, start, confirm] of [
    ["my PDF", NORMAL, "delete", "confirm-delete"],
    ["my entry", MANUAL, "delete-entry", "confirm-delete-entry"],
  ] as const) {
    test(`deleting ${what} did not work: focus is back on the confirm button and Enter tries again; moved elsewhere meanwhile, it is not pulled back`, async ({ page, apiMock }) => {
      if (id === MANUAL) {
        apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: null };
        inLibrary(apiMock, MANUAL);
      } else {
        apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
      }
      apiMock.myPdf.writeResult = "failed";
      await open(page, apiMock, id);
      await action(page, start).focus();
      await page.keyboard.press("Enter");
      await action(page, confirm).focus();
      await page.keyboard.press("Enter");
      const alert = block(page).getByRole("alert");
      await expect(alert).toHaveText(text("paper:paper.myPdf.deleteFailed"));
      await expect(action(page, confirm)).toBeFocused();
      const [held, release] = gate();
      apiMock.myPdf.writeGate = held;
      await page.keyboard.press("Enter");
      await expect(action(page, confirm)).toBeDisabled();
      await expect.poll(() => apiMock.myPdf.writes.length).toBe(2);
      // 停用的按鈕在下一次畫畫面時才掉焦點：等畫過（兩個畫格）再移，量到的一定是「焦點已經掉了、之後使用者移到別處」。
      await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      // 送出中使用者移到別的地方（這一塊外面的連結）：失敗回來時不拉回。
      const elsewhere = page.locator("header a[href]:visible").first();
      await elsewhere.focus();
      release();
      await expect(alert).toHaveText(text("paper:paper.myPdf.deleteFailed"));
      await focusChecked(page);
      await expect(elsewhere).toBeFocused();
    });
  }

  test("remove blocked by my PDF keeps focus on remove; a manual entry's delete confirm and cancel", async ({ page, apiMock }) => {
    inLibrary(apiMock, NORMAL);
    apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "my-copy.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
    await open(page, apiMock);
    const remove = page.locator("aside [data-library='remove']");
    await remove.focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("aside [data-library='why']")).toHaveText(text("paper:paper.library.hasPdf"));
    await expect(remove).toBeFocused();
    apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: null };
    inLibrary(apiMock, MANUAL);
    await open(page, apiMock, MANUAL);
    await action(page, "delete-entry").focus();
    await page.keyboard.press("Enter");
    await expect(state(page, "delete-entry").locator("[data-my-pdf-action='cancel']")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(action(page, "delete-entry")).toBeFocused();
    expect(apiMock.myPdf.writes).toEqual([]);
  });
});

test.describe("manual entry on the paper page", () => {
  // epic-6g PR 6：題 25（刪除這筆書目沒有成功）、題 22（中文標題的字級從 899px 以下就縮）。
  test("deleting my entry did not work: said under the confirm, still on this page; trying again works", async ({ page, apiMock }) => {
    inLibrary(apiMock, MANUAL);
    apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: null };
    apiMock.myPdf.writeResult = "failed";
    await open(page, apiMock, MANUAL);
    await action(page, "delete-entry").click();
    await action(page, "confirm-delete-entry").click();
    const alert = state(page, "delete-entry").getByRole("alert");
    await expect(alert).toHaveText(text("paper:paper.myPdf.deleteFailed"));
    await expect(page).toHaveURL(`${member.baseURL}/papers/${MANUAL}`);
    // 再按一次：送出中先拿掉那一句；按「取消」再打開也不留著（第 1 輪修正 W4）。
    const [held, release] = gate();
    apiMock.myPdf.writeGate = held;
    await action(page, "confirm-delete-entry").click();
    await expect(action(page, "confirm-delete-entry")).toBeDisabled();
    await expect(alert).toHaveCount(0);
    release();
    await expect(alert).toHaveText(text("paper:paper.myPdf.deleteFailed"));
    await action(page, "cancel").click();
    await action(page, "delete-entry").click();
    await expect(state(page, "delete-entry")).toBeVisible();
    await expect(alert).toHaveCount(0);
    apiMock.myPdf.writeResult = "ok";
    await action(page, "confirm-delete-entry").click();
    await expect(page).toHaveURL(`${member.baseURL}/library`);
  });

  // mcp-1225 PR 1（題 5，Kevin 2026-12-23 決定）：和刪除成功走同一條路。
  test("deleting my entry when it is already gone (404): back to my library, that row is not there, sent once", async ({ page, apiMock }) => {
    inLibrary(apiMock, MANUAL);
    apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: null };
    // 找論文的假清單也要有這一篇，範圍「我的文獻庫」才列得出來。
    const title = paperPage("not-applicable").paper.title;
    const others = LIST_FIXTURES.rows;
    apiMock.listRows = [{ row: { ...others[0]!.row, id: MANUAL, title }, topics: [], this_week: false, lab: false, personal: false }, ...others];
    // 先開過列著它的兩份清單（找論文的範圍「我的文獻庫」、我的文獻庫），之後都是站內換頁，暫存留著。
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/search?scope=personal`);
    const found = page.locator(`[data-paper-row="${MANUAL}"]`);
    await expect(found).toBeVisible();
    await page.locator("header").getByRole("link", { name: text("nav:nav.links.library"), exact: true }).click();
    const row = page.locator(`[data-library-row="${MANUAL}"]`);
    await row.getByRole("link", { name: title }).click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${MANUAL}`);
    await action(page, "delete-entry").click();
    await expect(state(page, "delete-entry")).toBeVisible();
    // 另一個分頁先刪掉了：書目不在，也移出了文獻庫，論文頁讀不到。
    delete apiMock.myPdf.manualEntries[MANUAL];
    apiMock.myPdf.deletedEntries.push(MANUAL);
    libraryOf(apiMock, A).items = libraryOf(apiMock, A).items.filter((record) => record.id !== MANUAL);
    const answered = page.waitForResponse((response) => response.request().method() === "DELETE");
    await action(page, "confirm-delete-entry").click();
    expect((await answered).status()).toBe(404);
    await expect(page).toHaveURL(`${member.baseURL}/library`);
    await expect(page.getByRole("heading", { level: 1, name: text("library:library.page.title") })).toBeVisible();
    await expect(page.locator("[data-library-row]").first()).toBeVisible();
    await expect(row).toHaveCount(0);
    // 找論文那一份也丟掉了：站內換回去，範圍「我的文獻庫」照伺服器重讀，那一列不在（沒丟的話 5 分鐘內都會先用舊的）。
    await page.locator("header").getByRole("link", { name: text("nav:nav.links.search"), exact: true }).click();
    await page.getByRole("button", { name: text("search:search.scope.personal"), exact: true }).click();
    await expect(page).toHaveURL(`${member.baseURL}/search?scope=personal`);
    await expect(page.locator("[data-paper-row]")).toHaveCount(libraryOf(apiMock, A).items.length);
    await expect(found).toHaveCount(0);
    expect(apiMock.myPdf.writes).toEqual([{ kind: "deleteEntry", id: MANUAL, expected: A }]);
  });

  test("a Chinese paper title: 30px / 1.45 / 0.03em / 300 from 900px, 24px from 899px down (not only below 768px)", async ({ page, apiMock }) => {
    const base = paperPage("not-applicable");
    const title = decodeURIComponent("%E5%B9%B3%E5%8F%B0%E4%BF%A1%E4%BB%BB%E6%A9%9F%E5%88%B6");
    apiMock.paperByMember[A] = { ...base, paper: { ...base.paper, title } };
    for (const [width, size] of [
      [1280, 30],
      [900, 30],
      [899, 24],
      [768, 24],
      [390, 24],
    ] as const) {
      await open(page, apiMock, MANUAL, { width, height: 900 });
      const heading = page.locator("main h1");
      await expect(heading).toHaveText(title);
      const style = await heading.evaluate((element) => {
        const computed = getComputedStyle(element);
        return [computed.fontSize, computed.lineHeight, computed.letterSpacing, computed.fontWeight].map((value) => Number.parseFloat(value));
      });
      expect(style[0], `${width} size`).toBe(size);
      expect(style[1], `${width} line height`).toBeCloseTo(size * 1.45, 1);
      expect(style[2], `${width} letter spacing`).toBeCloseTo(size * 0.03, 2);
      expect(style[3], `${width} weight`).toBe(300);
    }
  });

  test("badges, venue and DOI as text, the manual message; remove says why; delete goes to my library with no undo", async ({ page, apiMock }) => {
    inLibrary(apiMock, MANUAL);
    // 手填書目的論文頁（後端回的樣子）：沒有摘要、期刊、卷期、DOI 連結；填的出處與 DOI 在 manual_entry。
    const base = paperPage("not-applicable");
    const empty = { journal: null, journal_issn_l: null, volume: null, issue: null, first_page: null, last_page: null, doi: null, doi_url: null };
    apiMock.paperByMember[A] = {
      ...base,
      paper: { ...base.paper, ...empty, in_scope: false },
      abstract: null,
      full_text_links: { doi_url: null, open_access_url: null },
      in_my_library: true,
      is_my_manual_entry: true,
      manual_entry: { venue: "Test Venue", doi: "10.5555/test.manual" },
      my_pdfs: [],
    };
    apiMock.myPdf.manualEntries[MANUAL] = { venue: "Test Venue", doi: "10.5555/test.manual" };
    // 先到我的文獻庫（清單讀完），再從那一列進論文頁（站內換頁，不重新載入；審查 C1）。
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/library`);
    const row = page.locator(`[data-library-row="${MANUAL}"]`);
    await row.getByRole("link", { name: base.paper.title }).click();
    await expect(page).toHaveURL(`${member.baseURL}/papers/${MANUAL}`);
    await expect(page.locator("main h1")).toBeVisible();
    const badges = page.locator("[data-paper-badges]");
    await expect(badges).toHaveText([text("paper:paper.badge.manual"), text("paper:paper.badge.unverified"), text("paper:paper.badge.onlyYou")].join(""));
    await expect(page.locator("[data-block='biblio']")).toContainText("Test Venue");
    await expect(page.locator("[data-manual-doi]")).toHaveText(`${text("paper:paper.biblio.doi")}10.5555/test.manual`);
    await expect(page.locator("[data-manual-doi] a")).toHaveCount(0);
    await expect(page.locator("[data-data-date]")).toHaveCount(0);
    await expect(page.locator("[data-block='no-abstract']")).toContainText(text("paper:paper.manualEntry.noAbstract"));
    // 沒有分類與研究模型（State Patterns「空的：手動輸入書目的論文」；審查 C9）。
    await expect(page.locator("[data-block='classification']")).toHaveCount(0);
    await expect(page.locator("[data-block='research_model']")).toHaveCount(0);
    // 移出：不送出，寫原因。
    await page.locator("aside [data-library='remove']").click();
    await expect(page.locator("aside [data-library='why']")).toHaveText(text("paper:paper.library.manualEntry"));
    // 刪除這筆書目：原地再確認一次，刪完回到我的文獻庫，沒有「復原」。
    await action(page, "delete-entry").click();
    await expect(state(page, "delete-entry")).toContainText(text("paper:paper.myPdf.cannotUndo"));
    await action(page, "confirm-delete-entry").click();
    await expect(page).toHaveURL(`${member.baseURL}/library`);
    await expect(page.getByRole("heading", { level: 1, name: text("library:library.page.title") })).toBeVisible();
    // 清單讀完（另一篇的列出來了）才斷言：那一篇不在、沒有「復原」（第一輪修正 P8）。
    await expect(page.locator(`[data-library-row]:not([data-library-row="${MANUAL}"])`).first()).toBeVisible();
    await expect(page.getByText(text("library:library.row.restore"), { exact: true })).toHaveCount(0);
    await expect(row).toHaveCount(0);
    expect(apiMock.myPdf.writes).toEqual([{ kind: "deleteEntry", id: MANUAL, expected: A }]);
    // 重開原本的網址：那一篇不存在了。
    await page.goto(`${member.baseURL}/papers/${MANUAL}`);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(text("common:states.notFound.message"));
  });

  test("a manual entry in Chinese: the title is zh-Hant in the Chinese face; on the phone venue and year share a line", async ({ page, apiMock }) => {
    const base = paperPage("not-applicable");
    // 中文標題與出處（「平台信任」「碩士論文」）：照百分比編碼寫，程式裡不寫死中文。
    const title = decodeURIComponent("%E5%B9%B3%E5%8F%B0%E4%BF%A1%E4%BB%BB");
    const venue = decodeURIComponent("%E7%A2%A9%E5%A3%AB%E8%AB%96%E6%96%87");
    const empty = { journal: null, journal_issn_l: null, volume: null, issue: null, first_page: null, last_page: null, doi: null, doi_url: null };
    apiMock.paperByMember[A] = {
      ...base,
      paper: { ...base.paper, ...empty, title, publication_year: 2023, in_scope: false },
      abstract: null,
      full_text_links: { doi_url: null, open_access_url: null },
      in_my_library: true,
      is_my_manual_entry: true,
      manual_entry: { venue, doi: null },
      my_pdfs: [],
    };
    apiMock.myPdf.manualEntries[MANUAL] = { venue, doi: null };
    await open(page, apiMock, MANUAL);
    const h1 = page.locator("main h1");
    await expect(h1).toHaveText(title);
    await expect(h1).toHaveAttribute("lang", "zh-Hant");
    await expect(h1).toHaveCSS("font-size", "30px");
    expect(await h1.evaluate((node) => getComputedStyle(node).fontFamily)).toContain("Songti TC");
    await page.setViewportSize(PHONE);
    await expect(h1).toHaveCSS("font-size", "24px");
    // 手機：一般期刊名稱自己一行；手填的出處和年份同一行、中間一個「·」。
    const line = page.locator("[data-block='biblio'] > div").filter({ hasText: venue }).filter({ visible: true });
    await expect(line).toHaveText(`${venue} · 2023`);
    await expect(line.locator("br")).toHaveCount(0);
  });

  test("out of scope: a status tag with its explanation", async ({ page, apiMock }) => {
    const base = paperPage("normal");
    apiMock.paperByMember[A] = { ...base, paper: { ...base.paper, in_scope: false } };
    await open(page, apiMock);
    const tag = page.locator("[data-paper-badge='out-of-scope']");
    await expect(tag).toHaveText(text("paper:paper.badge.outOfScope"));
    await tag.click();
    await expect(page.locator("[data-info-popover]")).toHaveText(text("paper:paper.badge.outOfScopeInfo"));
  });
});

test.describe("PDF not found page", () => {
  test("member site: title, one sentence, a link to my library", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(`${member.baseURL}/pdf-not-found`);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(text("upload:upload.pdfNotFound.title"));
    await expect(page.locator("main")).toContainText(text("upload:upload.pdfNotFound.message"));
    await expect(page).toHaveTitle(new RegExp(text("upload:upload.pdfNotFound.title")));
    await expect(page.locator("footer")).toBeVisible();
    await page.getByRole("link", { name: text("upload:upload.pdfNotFound.toLibrary") }).click();
    await expect(page).toHaveURL(`${member.baseURL}/library`);
  });

  test("demo site: there is no such page", async ({ page }) => {
    await page.goto(`${demo.baseURL}/pdf-not-found`);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(text("common:states.notFound.message"));
    await expect(page.getByText(text("upload:upload.pdfNotFound.title"))).toHaveCount(0);
  });
});

test.describe("log in, then back to the PDF", () => {
  test("next is the open-PDF address: a full-page load to it after logging in", async ({ page, apiMock }) => {
    apiMock.member = null;
    const target = contentPath(PDF_ID);
    const opened: string[] = [];
    await page.context().route(`**${target}`, async (route) => {
      opened.push(new URL(route.request().url()).pathname);
      await route.fulfill({ status: 200, contentType: "text/plain", body: "test-pdf-placeholder" });
    });
    await page.goto(`${member.baseURL}/login?next=${encodeURIComponent(target)}`);
    await page.getByRole("button", { name: text("login:login.button.idle") }).click();
    await expect.poll(() => opened).toEqual([target]);
    await expect(page).toHaveURL(`${member.baseURL}${target}`);
  });

  test("any other /api path goes to the first page", async ({ page, apiMock }) => {
    apiMock.member = null;
    await page.goto(`${member.baseURL}/login?next=${encodeURIComponent("/api/v1/me")}`);
    await page.getByRole("button", { name: text("login:login.button.idle") }).click();
    await expect(page).toHaveURL(`${member.baseURL}/`);
  });
});
