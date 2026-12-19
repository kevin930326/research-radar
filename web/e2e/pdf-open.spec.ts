// 開啟 PDF 在瀏覽器裡的四件事（AR-43；ADR-0013「開啟 PDF」）：從論文頁按「開啟 PDF」（新分頁、一般的連結）、
// 直接開網址、上一頁再下一頁、另存的檔名與內容，各有一般大小與 50 MB 兩種。都在全站 CSP 下跑（vite preview 的標頭）。
//
// PDF 的回應是假的，但標頭照後端一字不差：
// - radar/entrypoints/api/uploads.py 的 pdf_content_headers()（開啟 PDF 的整組固定標頭，只寫在那裡），
//   tests/unit/test_pdf_open_headers.py 的 test_the_headers_are_exactly_the_fixed_set 鎖住同一組；
// - 再加上 radar/entrypoints/api/web.py 的 apply_security_headers() 補上的全站安全標頭（PDF 這條路徑的自己的標頭不被
//   蓋掉，所以 X-Content-Type-Options 兩邊都有、值一樣），來源是 security_headers.json（expected.ts 讀進來）。
// 不送 Accept-Ranges（v1 不支援分段讀取）。
//
// 無頭瀏覽器沒有內建的 PDF 檢視器，inline 的 PDF 會變成下載：所以這裡量的是「瀏覽器拿到的標頭」「存下來的檔名與每個位元組」
// 「下載不改掉目前的頁面、上一頁再下一頁回得來」；PDF 在分頁裡顯示、在檢視器裡上一頁再下一頁，留給正式主機上手動確認
// （寫在 pr7-decisions.md 的 AR-43 表）。
import type { Download, Page, Request, Response } from "@playwright/test";

import { paperId } from "./api-mock.ts";
import { SECURITY_HEADERS } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const NORMAL = paperId("normal");
const PDF_ID = "00000000-0000-4000-8000-0000000006aa";
const CONTENT = `/api/v1/pdf-files/${PDF_ID}/content`;
const MIB = 1024 * 1024;
const SIZES = [{ name: "small", pad: 4 * 1024 }, { name: "50 MB", pad: 50 * MIB }];

/** 測試時產生的 PDF（不放進 repo）：可以打開的最小 PDF，中間塞一段指定大小的資料流。 */
function pdfBytes(pad: number): Buffer {
  const head = Buffer.from(
    "%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n" +
      "3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n",
  );
  const stream = Buffer.concat([Buffer.from(`4 0 obj<</Length ${pad}>>stream\n`), Buffer.alloc(pad, 0x30), Buffer.from("\nendstream endobj\n")]);
  const tail = Buffer.from(`xref\n0 1\n0000000000 65535 f \ntrailer<</Size 5/Root 1 0 R>>\nstartxref\n${head.length + stream.length}\n%%EOF\n`);
  return Buffer.concat([head, stream, tail]);
}

/** 後端 ascii_filename() 的備用檔名規則（英數字、`.`、`_`、`-` 以外換成 `_`；主檔名沒有英數字時換成 document）。 */
function asciiFilename(filename: string): string {
  const dot = filename.lastIndexOf(".");
  const stem = dot < 0 ? filename : filename.slice(0, dot);
  const extension = dot < 0 ? "" : filename.slice(dot);
  const safe = stem.replace(/[^A-Za-z0-9._-]/g, "_");
  return `${/[A-Za-z0-9]/.test(safe) ? safe : "document"}${extension.replace(/[^A-Za-z0-9._-]/g, "_")}`;
}

/** pdf_content_headers(filename, size) 加上全站安全標頭：瀏覽器拿到的整組。 */
function backendHeaders(filename: string, size: number): Record<string, string> {
  return {
    ...SECURITY_HEADERS,
    "Content-Type": "application/pdf",
    "Content-Disposition": `inline; filename="${asciiFilename(filename)}"; filename*=UTF-8''${encodeURIComponent(filename)}`,
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
    "Content-Length": String(size),
  };
}

type Served = { requests: Request[] };

/** PDF 的網址由整個瀏覽器環境接手（新分頁也算），回後端那組標頭；記下每一次請求。 */
async function servePdf(page: Page, filename: string, bytes: Buffer): Promise<Served> {
  const served: Served = { requests: [] };
  await page.context().route(`**${CONTENT}`, async (route) => {
    served.requests.push(route.request());
    await route.fulfill({ status: 200, body: bytes, headers: backendHeaders(filename, bytes.length) });
  });
  return served;
}

async function expectSaved(download: Download, filename: string, bytes: Buffer) {
  expect(download.suggestedFilename()).toBe(filename);
  const saved = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of saved) chunks.push(chunk as Buffer);
  const all = Buffer.concat(chunks);
  expect(all.length).toBe(bytes.length);
  expect(all.equals(bytes)).toBe(true);
}

function expectHeaders(response: Response, filename: string, size: number) {
  const got = response.headers();
  const want = backendHeaders(filename, size);
  // 每一個都在、值一樣；也沒有多出分段讀取。
  for (const [name, value] of Object.entries(want)) expect(got[name.toLowerCase()], name).toBe(value);
  expect(got["accept-ranges"]).toBeUndefined();
}

/**
 * 直接開 PDF 的網址：無頭瀏覽器把它當下載，導覽本身會被 Playwright 回報成「開始下載」。
 * WebKit（Playwright 的 macOS 版）這時不發下載事件、拿不到存下來的檔案：檔名看標頭、內容看回應本文，
 * 實際另存留給正式主機上的 Safari 手動確認（pr7-decisions.md 的 AR-43 表）。
 */
async function navigateToPdf(page: Page, engine: string): Promise<{ response: Response; download: Download | null }> {
  const download = engine === "webkit" ? Promise.resolve(null) : page.waitForEvent("download");
  const [saved, response, outcome] = await Promise.all([
    download,
    page.waitForResponse((answer) => answer.url().endsWith(CONTENT)),
    page.goto(`${member.baseURL}${CONTENT}`).then(
      () => "loaded",
      (error: Error) => error.message,
    ),
  ]);
  expect(outcome === "loaded" || outcome.includes("Download is starting"), outcome).toBe(true);
  return { response, download: saved };
}

/**
 * 存下來的檔名與每個位元組和送出的一樣（無頭瀏覽器讀不到下載回應的本文，只能比存下來的檔案）。
 * WebKit 沒有下載事件：改看瀏覽器收到的標頭裡，原始檔名（filename*）解回來是不是這個檔名、大小對不對。
 */
async function expectReceived(received: { response: Response; download: Download | null }, filename: string, bytes: Buffer) {
  if (received.download !== null) return expectSaved(received.download, filename, bytes);
  const headers = received.response.headers();
  const encoded = /filename\*=UTF-8''([^;]+)/.exec(headers["content-disposition"] ?? "")?.[1];
  expect(decodeURIComponent(encoded ?? "")).toBe(filename);
  expect(headers["content-length"]).toBe(String(bytes.length));
}

// 中文檔名（「論文 第二版」）：照 filename* 的百分比編碼寫，程式裡不寫死中文。
const CHINESE = `${decodeURIComponent("%E8%AB%96%E6%96%87%20%E7%AC%AC%E4%BA%8C%E7%89%88")}.pdf`;

for (const size of SIZES) {
  test.describe(`open a PDF (${size.name})`, () => {
    const bytes = pdfBytes(size.pad);

    test("the open link starts a top-level request in a new tab, not a fetch from the paper page", async ({ page, apiMock }) => {
      apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "test-paper.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
      const served = await servePdf(page, "test-paper.pdf", bytes);
      const paper = `${member.baseURL}/papers/${NORMAL}`;
      await page.goto(paper);
      const [tab] = await Promise.all([page.waitForEvent("popup"), page.locator("[data-my-pdf-block='rail'] [data-my-pdf-action='open']").click()]);
      // 新分頁裡的 PDF 怎麼顯示看引擎（Chromium 無頭模式的新分頁不回報下載）：這裡只看請求，存下來的檔案在下面直接開的測試量。
      await expect.poll(() => served.requests.length).toBe(1);
      const request = served.requests[0]!;
      expect(request.method()).toBe("GET");
      expect(request.isNavigationRequest()).toBe(true);
      expect(request.resourceType()).toBe("document");
      expect(request.frame().page()).toBe(tab);
      // 論文頁沒有被換掉，自己也沒有去讀 PDF。
      expect(page.url()).toBe(paper);
      await expect(page.locator("main h1")).toBeVisible();
    });

    test("opening the address directly gets the backend headers and the file", async ({ page, browserName }) => {
      await servePdf(page, "test-paper.pdf", bytes);
      const received = await navigateToPdf(page, browserName);
      expect(received.response.status()).toBe(200);
      expectHeaders(received.response, "test-paper.pdf", bytes.length);
      await expectReceived(received, "test-paper.pdf", bytes);
    });

    test("a Chinese filename is saved as the original name", async ({ page, browserName }) => {
      await servePdf(page, CHINESE, bytes);
      const received = await navigateToPdf(page, browserName);
      expectHeaders(received.response, CHINESE, bytes.length);
      expect(received.response.headers()["content-disposition"]).toContain('filename="document.pdf"');
      await expectReceived(received, CHINESE, bytes);
    });

    test("back then forward after opening in the same tab returns to a working paper page", async ({ page, apiMock, browserName }) => {
      apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "test-paper.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
      await servePdf(page, "test-paper.pdf", bytes);
      const paper = `${member.baseURL}/papers/${NORMAL}`;
      await page.goto(paper);
      await expect(page.locator("main h1")).toBeVisible();
      await expectReceived(await navigateToPdf(page, browserName), "test-paper.pdf", bytes);
      // 下載不留下一頁：還在論文頁，上一頁離開、下一頁回來，畫面照常。
      expect(page.url()).toBe(paper);
      await page.goBack();
      expect(page.url()).not.toBe(paper);
      await page.goForward();
      expect(page.url()).toBe(paper);
      await expect(page.locator("main h1")).toBeVisible();
      await expect(page.locator("[data-my-pdf-block='rail'] [data-my-pdf-action='open']")).toHaveAttribute("href", CONTENT);
    });
  });
}
