// 示範站 Worker 的規則（純函式，不碰儲存空間與靜態資產）：網址是哪一種、每一種回應帶什麼標頭。

import SECURITY_HEADERS from "./security-headers.json" with { type: "json" };

// 認得的資料檔：和 radar/domain/demo_export.py 的 DEMO_FILE_PATH_PATTERN 一字不差，加新檔時兩邊一起改
// （tests/arch/test_demo_worker.py 比對）。
export const DATA_FILE =
  /^[1-9][0-9]{0,8}-[1-9][0-9]{0,8}\/(?:taxonomy\.json|papers-index\.json|titles\.json|cube\.json|home\.json|galaxy\.json|papers\/[0-9]{3}\.json)$/;

const MANIFEST = "/data/manifest.json";

/**
 * 這個路徑（`URL.pathname`，不解碼）要怎麼處理：`manifest`、`file`（帶匯出編號的資料檔）、`missing`、`page`。
 * 前兩種才有 `key`（儲存空間裡的名稱），所以別的東西沒有路讀得到。
 * 不解碼：任何 `%`、`//` 都對不上樣式，不用一個一個擋；`..` 在 `URL` 裡就先收掉了。
 */
export function route(pathname) {
  if (pathname === MANIFEST) return { kind: "manifest", key: pathname.slice(1) };
  if (pathname.startsWith("/data/") && DATA_FILE.test(pathname.slice("/data/".length))) {
    return { kind: "file", key: pathname.slice(1) };
  }
  // `/preview/` 是開發預覽的位置：前端忘了用 `/data/` 建置時，要看到 404，不能拿到一頁 HTML。
  if (/^\/(?:data|preview)(?:\/|$)/.test(pathname)) return { kind: "missing" };
  return { kind: "page" };
}

/**
 * 讀得到的資料檔（`status` 是 200 或 304）帶的標頭。
 * manifest 會被換掉，每次都要問有沒有新的；帶匯出編號的檔換了內容就是另一個網址，可以一直留著。
 * 長期快取只給 200：帶編號的檔回 304 時不送 `Cache-Control`，瀏覽器沿用它存著的那一份的標頭。
 */
export function dataHeaders(kind, status, etag) {
  const headers = { "Content-Type": "application/json; charset=utf-8", ETag: etag };
  if (kind === "manifest") headers["Cache-Control"] = "no-cache";
  // `private`：只讓訪客自己的瀏覽器留，中間的快取不留，撤下內容時才不用另外去清。
  else if (status === 200) headers["Cache-Control"] = "private, max-age=31536000, immutable";
  return withSecurity(headers);
}

/** 固定的 JSON 錯誤，一律不快取。`code` 是寫死的代號，不放內部訊息。 */
export function failure(method, status, code, extra = {}) {
  const headers = withSecurity({
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    ...extra,
  });
  return new Response(method === "HEAD" ? null : `${JSON.stringify({ error: code })}\n`, { status, headers });
}

/** 靜態資產（含頁面殼）的回應：加上安全標頭。不另外給長期快取：找不到的 `/assets/…` 也是回頁面殼。 */
export function pageResponse(asset) {
  const response = new Response(asset.body, asset);
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) response.headers.set(name, value);
  if (response.status >= 400) response.headers.set("Cache-Control", "no-store");
  return response;
}

/** `If-None-Match` 有沒有對上（弱比較：Cloudflare 壓縮回應時會把 ETag 改成 `W/"…"`）。看不懂的當成沒對上。 */
export function etagMatches(header, etag) {
  if (header === null) return false;
  return header.trim() === "*" || (header.match(/"[^"]*"/g) ?? []).includes(etag);
}

function withSecurity(headers) {
  return new Headers({ ...headers, ...SECURITY_HEADERS });
}
