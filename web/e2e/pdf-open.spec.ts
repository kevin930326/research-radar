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
// 「下載不改掉目前的頁面、上一頁再下一頁回得來」；PDF 在分頁裡顯示、在檢視器裡上一頁再下一頁（歷史要經過開 PDF 的那一頁：
// 下載不留歷史，無頭瀏覽器做不到），留給正式主機上手動確認（寫在 pr7-decisions.md 的 AR-43 表）。
// 測試用的 PDF 是合法的（第一輪修正 P9）：交叉引用表寫的是每個物件真的位置、填充放在頁面引用的內容串流裡、總長正好是標示的大小；
// 「產生的 PDF 結構正確」那一條自己檢查一次（檢視器打不打得開，一樣留給手動確認）。
import type { Download, Page, Request, Response } from "@playwright/test";

import { paperId } from "./api-mock.ts";
import { SECURITY_HEADERS } from "./expected.ts";
import { expect, test } from "./fixtures.ts";
import { SITES } from "./pages.ts";

const member = SITES[0]!;
const NORMAL = paperId("normal");
const PDF_ID = "00000000-0000-4000-8000-0000000006aa";
const CONTENT = `/api/v1/pdf-files/${PDF_ID}/content`;
/** 是不是這一份 PDF 的網址：比解析後的路徑，帶查詢參數的也算（第三輪修正 R5）。 */
const isContent = (url: string | URL): boolean => new URL(url).pathname === CONTENT;
const MIB = 1024 * 1024;
const SIZES = [{ name: "small", total: 4 * 1024 }, { name: "50 MB", total: 50 * MIB }];

/** 頁面的三個物件（目錄、頁樹、一頁；那一頁的內容是第 4 個物件）。 */
const PDF_OBJECTS = [
  "<</Type/Catalog/Pages 2 0 R>>",
  "<</Type/Pages/Kids[3 0 R]/Count 1>>",
  "<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Resources<<>>/Contents 4 0 R>>",
];
/** 內容串流：畫一個方塊；後面接空白（空白在內容串流裡是合法的分隔），用來把檔案撐到要的大小。 */
const PDF_DRAWING = "q 0.2 0.4 0.8 rg 20 20 160 160 re f Q\n";

/** 照填充的長度組一份 PDF：每個物件的位置記進交叉引用表，startxref 指到 xref。 */
function buildPdf(pad: number): Buffer {
  const parts: Buffer[] = [];
  let at = 0;
  const add = (chunk: Buffer) => {
    parts.push(chunk);
    at += chunk.length;
  };
  add(Buffer.from("%PDF-1.4\n"));
  const offsets: number[] = [];
  PDF_OBJECTS.forEach((body, index) => {
    offsets.push(at);
    add(Buffer.from(`${index + 1} 0 obj\n${body}\nendobj\n`));
  });
  const content = Buffer.concat([Buffer.from(PDF_DRAWING), Buffer.alloc(pad, 0x20)]);
  offsets.push(at);
  add(Buffer.concat([Buffer.from(`4 0 obj\n<</Length ${content.length}>>\nstream\n`), content, Buffer.from("\nendstream\nendobj\n")]));
  const xref = at;
  const entries = offsets.map((offset) => `${String(offset).padStart(10, "0")} 00000 n \n`).join("");
  add(Buffer.from(`xref\n0 ${offsets.length + 1}\n0000000000 65535 f \n${entries}trailer\n<</Size ${offsets.length + 1}/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`));
  return Buffer.concat(parts);
}

/** 測試時產生的 PDF（不放進 repo）：總長正好是 `total` 個位元組（填充的長度改變數字的位數時再調一次）。 */
function pdfBytes(total: number): Buffer {
  let pad = 0;
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const size = buildPdf(pad).length;
    if (size === total) break;
    pad += total - size;
  }
  const bytes = buildPdf(pad);
  if (bytes.length !== total) throw new Error(`test PDF is ${bytes.length} bytes, not ${total}`);
  return bytes;
}

/** 產生的 PDF 結構對不對：startxref 指到 xref；每一筆的位置正好是那個物件的開頭；內容串流的長度和標示的一樣、被頁面引用、後面直接是 xref。 */
function pdfProblems(bytes: Buffer): string[] {
  const problems: string[] = [];
  const tail = bytes.subarray(Math.max(0, bytes.length - 64)).toString("latin1");
  const start = Number(/startxref\n(\d+)\n%%EOF\n$/.exec(tail)?.[1] ?? -1);
  if (bytes.subarray(start, start + 5).toString("latin1") !== "xref\n") problems.push(`startxref ${start} is not the xref`);
  const table = bytes.subarray(start, start + 200).toString("latin1");
  const count = Number(/^xref\n0 (\d+)\n/.exec(table)?.[1] ?? 0);
  const rows = table.split("\n").slice(2, 2 + count);
  // 物件一個接一個：第一個緊接在檔頭後面，下一個緊接在上一個的 endobj 後面（中間沒有沒被引用的位元組）。
  let expected = "%PDF-1.4\n".length;
  rows.slice(1).forEach((row, index) => {
    const offset = Number(row.slice(0, 10));
    const head = bytes.subarray(offset, offset + 12).toString("latin1");
    if (!head.startsWith(`${index + 1} 0 obj\n`)) problems.push(`object ${index + 1} is not at ${offset}`);
    if (offset !== expected) problems.push(`object ${index + 1} starts at ${offset}, not right after the previous one (${expected})`);
    if (index < rows.length - 2) expected = bytes.indexOf("endobj\n", offset) + "endobj\n".length;
  });
  const contentAt = Number(rows[4]?.slice(0, 10) ?? -1);
  const header = bytes.subarray(contentAt, contentAt + 64).toString("latin1");
  const length = Number(/<<\/Length (\d+)>>\nstream\n/.exec(header)?.[1] ?? -1);
  const body = contentAt + header.indexOf("stream\n") + "stream\n".length;
  if (bytes.subarray(body + length, body + length + 10).toString("latin1") !== "\nendstream") problems.push(`stream length ${length} is wrong`);
  // 內容串流之後緊接著 xref：填充都在串流裡（被頁面引用），不是夾在物件外面。
  if (bytes.subarray(body + length, start).toString("latin1") !== "\nendstream\nendobj\n") problems.push("bytes outside the content stream");
  if (!bytes.subarray(0, 400).toString("latin1").includes("/Contents 4 0 R")) problems.push("the page does not use the content stream");
  return problems;
}

/** 後端 ascii_filename() 的備用檔名規則（英數字、`.`、`_`、`-` 以外換成 `_`；主檔名沒有英數字時換成 document）。 */
function asciiFilename(filename: string): string {
  const dot = filename.lastIndexOf(".");
  const stem = dot < 0 ? filename : filename.slice(0, dot);
  const extension = dot < 0 ? "" : filename.slice(dot);
  const safe = stem.replace(/[^A-Za-z0-9._-]/g, "_");
  return `${/[A-Za-z0-9]/.test(safe) ? safe : "document"}${extension.replace(/[^A-Za-z0-9._-]/g, "_")}`;
}

/**
 * 後端 `quote(filename, safe='')` 的百分比編碼：英數字與 `_.-~` 以外都編碼。`encodeURIComponent` 另外留著 `!'()*`，
 * 補編那五個，兩邊對任何檔名都一樣（審查 B L6、C7）。
 */
function quoteFilename(filename: string): string {
  return encodeURIComponent(filename).replace(/[!'()*]/g, (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`);
}

/** pdf_content_headers(filename, size) 加上全站安全標頭：瀏覽器拿到的整組。 */
function backendHeaders(filename: string, size: number): Record<string, string> {
  return {
    ...SECURITY_HEADERS,
    "Content-Type": "application/pdf",
    "Content-Disposition": `inline; filename="${asciiFilename(filename)}"; filename*=UTF-8''${quoteFilename(filename)}`,
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
    "Content-Length": String(size),
  };
}

type Served = { requests: Request[] };

/** PDF 的網址由整個瀏覽器環境接手（新分頁也算），回後端那組標頭；記下每一次請求。 */
async function servePdf(page: Page, filename: string, bytes: Buffer): Promise<Served> {
  const served: Served = { requests: [] };
  await page.context().route((url) => isContent(url), async (route) => {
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
 * WebKit（Playwright 的 macOS 版）這時不發下載事件、拿不到存下來的檔案：檔名與宣告的大小看回應標頭，
 * 實際另存留給正式主機上的 Safari 手動確認（pr7-decisions.md 的 AR-43 表）。
 */
async function navigateToPdf(page: Page, engine: string): Promise<{ response: Response; download: Download | null }> {
  const download = engine === "webkit" ? Promise.resolve(null) : page.waitForEvent("download");
  const [saved, response, outcome] = await Promise.all([
    download,
    page.waitForResponse((answer) => isContent(answer.url())),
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

// 中間有 `!'()` 的檔名：filename* 照後端的 quote() 編（`*` 瀏覽器另存時會換掉，只在下面那一條比編碼）。
const PUNCTUATED = "test (copy)!'.pdf";

test("filename* is encoded like the backend's quote(filename, safe='')", () => {
  expect(quoteFilename("a!b'c(d)e*f~g_h.i-j k")).toBe("a%21b%27c%28d%29e%2Af~g_h.i-j%20k");
});

// 這份檔失敗時不留 trace：trace 會把 50 MB 的回應本文整份存進去，CI 上傳失敗產物時很大（審查 C11）。
// Playwright 不准在 describe 裡關 trace（會換一個 worker），只能整份檔一起關；4 KiB 那幾條失敗時看錯誤訊息與截圖。
test.use({ trace: "off" });

for (const size of SIZES) {
  test.describe(`open a PDF (${size.name})`, () => {
    const bytes = pdfBytes(size.total);

    test("the generated PDF is well formed and exactly the stated size", () => {
      expect(bytes.length).toBe(size.total);
      expect(pdfProblems(bytes)).toEqual([]);
    });

    test("the open link starts a top-level request in a new tab, not a fetch from the paper page", async ({ page, apiMock }) => {
      apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "test-paper.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
      const served = await servePdf(page, "test-paper.pdf", bytes);
      const paper = `${member.baseURL}/papers/${NORMAL}`;
      // 論文頁自己發出的 PDF 請求（請求一發出就記下，不經過替身；審查 C5）。進論文頁之前就開始記，載入時先抓的也收得到
      // （第二輪修正 Q6）。新分頁收到的 PDF 回應另外記（整個瀏覽器環境的，看是哪一頁）。
      const fromPaper: Request[] = [];
      page.on("request", (request) => {
        if (isContent(request.url())) fromPaper.push(request);
      });
      const answered: Response[] = [];
      page.context().on("response", (response) => {
        if (isContent(response.url())) answered.push(response);
      });
      await page.goto(paper);
      const link = page.locator("[data-my-pdf-block='rail'] [data-my-pdf-action='open']");
      // 開啟連結可以按了（論文頁的資料已經畫好）：到這裡論文頁沒有讀過 PDF。
      await expect(link).toHaveAttribute("href", CONTENT);
      expect(fromPaper).toEqual([]);
      expect(served.requests).toEqual([]);
      const [tab] = await Promise.all([page.waitForEvent("popup"), link.click()]);
      // 新分頁裡的 PDF 怎麼顯示看引擎（Chromium 無頭模式的新分頁不回報下載）：這裡看請求與回應，存下來的檔案在下面直接開的測試量。
      // 回應等「至少一筆」：WebKit 對同一次導覽會回報兩次回應事件（替身只收到一次請求，下面核對）。
      await expect.poll(() => answered.some((response) => response.frame().page() === tab)).toBe(true);
      const request = served.requests.find((entry) => entry.frame().page() === tab)!;
      expect(request.method()).toBe("GET");
      expect(request.isNavigationRequest()).toBe(true);
      expect(request.resourceType()).toBe("document");
      // 兩個頁面的請求：新分頁正好一次（導覽本身），論文頁一次都沒有；論文頁沒有被換掉。
      expect(served.requests.filter((entry) => entry.frame().page() === tab)).toHaveLength(1);
      expect(fromPaper).toEqual([]);
      expect(served.requests.every((entry) => entry.frame().page() === tab)).toBe(true);
      expect(answered.every((response) => response.frame().page() === tab)).toBe(true);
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

    test("a filename with !'() is encoded the way the backend's quote() does", async ({ page, browserName }) => {
      await servePdf(page, PUNCTUATED, bytes);
      const received = await navigateToPdf(page, browserName);
      expectHeaders(received.response, PUNCTUATED, bytes.length);
      expect(received.response.headers()["content-disposition"]).toContain("filename*=UTF-8''test%20%28copy%29%21%27.pdf");
      await expectReceived(received, PUNCTUATED, bytes);
    });

    test("back then forward after opening in the same tab returns to a working paper page", async ({ page, apiMock, browserName }) => {
      apiMock.myPdf.pdfs[NORMAL] = [{ id: PDF_ID, filename: "test-paper.pdf", uploaded_at: "2026-12-01T00:00:00Z" }];
      await servePdf(page, "test-paper.pdf", bytes);
      const before = `${member.baseURL}/library`;
      const paper = `${member.baseURL}/papers/${NORMAL}`;
      // 先開另一頁再進論文頁，上一頁才有地方回去（Firefox 分頁的第一次載入會取代一開始的空白頁，不留上一頁）。
      await page.goto(before);
      await page.goto(paper);
      await expect(page.locator("main h1")).toBeVisible();
      await expectReceived(await navigateToPdf(page, browserName), "test-paper.pdf", bytes);
      // 開 PDF 之後還在論文頁；上一頁回到前一頁、下一頁回到論文頁，標題與「開啟 PDF」的連結照常。
      expect(page.url()).toBe(paper);
      await page.goBack();
      expect(page.url()).toBe(before);
      await page.goForward();
      expect(page.url()).toBe(paper);
      await expect(page.locator("main h1")).toBeVisible();
      await expect(page.locator("[data-my-pdf-block='rail'] [data-my-pdf-action='open']")).toHaveAttribute("href", CONTENT);
    });
  });
}
