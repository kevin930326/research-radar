// 示範站首頁的靜態星系圖（瀏覽器不支援畫布時用；ADR-0085 決定 6）：從設計稿的正常狀態存出星系本體，透明底。
// 一次性的工具，不接進建置；圖存進 src/assets/ 之後跟著 repo 走，設計稿的星系改了才要重跑。
// 圖畫的是設計稿內嵌的 2026-11-12 開放書目資料，和之後每週更新的資料會有出入。
//
// 用法（在 web/ 底下）：node scripts/galaxy-image.mjs
//
// 尺寸與品質：1440 寬時這張圖顯示成 1380px。設計稿算好的是 2808px，直接存約 940 KB（WebP 0.8）、PNG 3.5 MB；
// 只有不支援畫布的瀏覽器會下載，縮成 1600px、品質 0.7，約 390 KB。
/* global document, console */
import { Buffer } from "node:buffer";
import { writeFileSync } from "node:fs";
import { URL, fileURLToPath } from "node:url";

import { chromium } from "playwright-core";

const DESIGN = new URL("../../docs/ux/reference/screens/home-demo.html#bar=0", import.meta.url);
const OUT = fileURLToPath(new URL("../src/assets/galaxy.webp", import.meta.url));
const SIDE = 1600;
const QUALITY = 0.7;

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
  await page.goto(DESIGN.href);
  const encoded = await page.evaluate(
    async ({ side, quality }) => {
      const image = document.getElementById("gimg");
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = side;
      canvas.height = side;
      const context = canvas.getContext("2d");
      context.imageSmoothingQuality = "high";
      context.drawImage(image, 0, 0, side, side);
      return canvas.toDataURL("image/webp", quality);
    },
    { side: SIDE, quality: QUALITY },
  );
  const [head, body] = encoded.split(",");
  if (head !== "data:image/webp;base64") throw new Error(`沒有存成 WebP：${head}`);
  const bytes = Buffer.from(body, "base64");
  writeFileSync(OUT, bytes);
  console.log(`src/assets/galaxy.webp：${SIDE}×${SIDE}，${Math.round(bytes.length / 1024)} KB`);
} finally {
  await browser.close();
}
