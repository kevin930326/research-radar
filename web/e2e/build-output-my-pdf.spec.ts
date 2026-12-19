// Story 6.10（第一輪修正 P7；審查 B L2、C4）：論文頁的「我的 PDF」、狀態標記、手填書目的書目與說法、「找不到這份 PDF」頁、
// 這幾個功能用的端點，都只在成員版的建置裡。畫面那一層（PaperPage.test、demo-paper.test、demo-paper.spec）只看得到「有沒有畫出來」，
// 這一條看「有沒有進示範站的建置」：之後示範站從共用的檔匯入東西時，不會把成員版的這幾塊一起帶進去。
// 介面文字在兩站共用的 i18n 裡（JSON 的鍵是一層一層的），所以看的是元件的記號、端點路徑，與成員版那一側才用到的完整 i18n 鍵
// （`t("paper.myPdf.heading")` 這種點起來的字串只出現在叫它的程式裡）。每個記號先確認成員版真的有，才證明「示範站沒有」不是因為記號寫錯。
// 讀建置結果的檔案、不開瀏覽器（同 build-output.spec.ts；那一份不動，這是新的檔）。
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { expect, test } from "@playwright/test";

const WEB_ROOT = fileURLToPath(new URL("../", import.meta.url));

function jsText(outDir: string): string {
  const assets = `${WEB_ROOT}${outDir}/assets/`;
  return readdirSync(assets)
    .filter((name) => name.endsWith(".js"))
    .map((name) => readFileSync(`${assets}${name}`, "utf-8"))
    .join("\n");
}

const MEMBER_ONLY = [
  // 元件的記號（MyPdfBlock、PaperBadges、ManualEntry、PdfNotFoundPage）。
  "data-my-pdf-block",
  "data-my-pdf-action",
  "data-my-pdf-status",
  // 引號一起比：兩站共用的書目有放標記的那一格 `data-paper-badges`（插槽，示範站不給內容），標記本身是 `data-paper-badge`。
  '"data-paper-badge"',
  "data-manual-doi",
  "pdf-not-found",
  // 端點（刪 PDF、刪手填書目、放在這一篇、開啟 PDF）。
  "pdf-files",
  "manual-entries",
  "place-on-paper",
  // 成員版那一側才用到的 i18n 鍵。
  "paper.myPdf.heading",
  "paper.myPdf.replace",
  "paper.badge.manual",
  "paper.badge.outOfScope",
  "paper.manualEntry.noAbstract",
  "upload.pdfNotFound.title",
];

test("demo build has no my PDF, status tags, manual entry or PDF-not-found page", () => {
  const member = jsText("dist");
  const demo = jsText("dist-demo");
  for (const marker of MEMBER_ONLY) {
    expect(member.includes(marker), `member has ${marker}`).toBe(true);
    expect(demo.includes(marker), `demo has ${marker}`).toBe(false);
  }
});
