// 示範站的 Worker（ADR-0007、ADR-0086）：每個請求都先到這裡。`/data/` 讀 R2，其他交給靜態資產（頁面殼）。
// 規則在 rules.js。部署步驟在 docs/deploy/demo.md。

import { dataHeaders, etagMatches, failure, pageResponse, route } from "./rules.js";

export default {
  async fetch(request, env) {
    const { method } = request;
    if (method !== "GET" && method !== "HEAD") {
      return failure(method, 405, "method_not_allowed", { Allow: "GET, HEAD" });
    }
    const { kind, key } = route(new URL(request.url).pathname);
    if (kind === "missing") return failure(method, 404, "not_found");
    try {
      if (kind === "page") return pageResponse(await env.ASSETS.fetch(request));
      return await dataResponse(request, env.BUCKET, kind, key);
    } catch {
      // 不記錯誤的內容：裡面可能有 bucket 名稱這類內部資訊。
      return failure(method, 503, "unavailable");
    }
  },
};

async function dataResponse(request, bucket, kind, key) {
  const { method } = request;
  const object = method === "HEAD" ? await bucket.head(key) : await bucket.get(key);
  if (object === null) return failure(method, 404, "not_found");
  // 自己比，不用 R2 的 `onlyIf`：HEAD 沒有那個參數，而且收到格式不對的 `If-None-Match` 要當成沒帶。
  const status = etagMatches(request.headers.get("If-None-Match"), object.httpEtag) ? 304 : 200;
  const headers = dataHeaders(kind, status, object.httpEtag);
  if (status === 304) {
    await object.body?.cancel();
    return new Response(null, { status, headers });
  }
  return new Response(object.body ?? null, { headers });
}
