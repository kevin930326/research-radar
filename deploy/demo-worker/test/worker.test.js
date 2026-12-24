// 示範站 Worker 的測試（`npm test`，Node 內建的測試執行器）。儲存空間與靜態資產是假的；真的執行環境由
// `wrangler dev` 的本機模式另外驗。這些測試不在 CI；CI 守的是 tests/arch/test_demo_worker.py。

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import worker from "../src/index.js";
import { etagMatches, route } from "../src/rules.js";

const SECURITY_HEADERS = JSON.parse(readFileSync(new URL("../src/security-headers.json", import.meta.url), "utf-8"));
const IMMUTABLE = "private, max-age=31536000, immutable";
const SHELL = '<!doctype html><div id="root"></div>';
const OBJECTS = {
  "data/manifest.json": '{"export_id":"2-1"}',
  "data/2-1/home.json": '{"journals":[]}',
  "data/2-1/papers/000.json": '{"papers":[]}',
  // 不該讀得到的：同一個 bucket 裡名稱不合規則的東西。
  "data/2-1/notes.txt": "private",
  "backup/full.json": "private",
  "secret.json": "private",
};

/** 假的環境：記下向儲存空間要過哪些鍵、向靜態資產要過幾次。 */
function makeEnv({ bucketError, assetsError, assetsResponse } = {}) {
  const asked = [];
  const cancelled = [];
  const find = (key) => {
    asked.push(key);
    if (bucketError) throw bucketError;
    return Object.hasOwn(OBJECTS, key) ? { httpEtag: `"etag-${key}"` } : null;
  };
  let assetRequests = 0;
  return {
    asked,
    cancelled,
    assetRequests: () => assetRequests,
    BUCKET: {
      head: async (key) => find(key),
      get: async (key) => {
        const object = find(key);
        if (object === null) return null;
        const body = new ReadableStream({
          pull(controller) {
            controller.enqueue(new TextEncoder().encode(OBJECTS[key]));
            controller.close();
          },
          cancel: () => void cancelled.push(key),
        }, { highWaterMark: 0 });
        return { ...object, body };
      },
    },
    ASSETS: {
      fetch: async (request) => {
        assetRequests += 1;
        if (assetsError) throw assetsError;
        return assetsResponse ?? new Response(request.method === "HEAD" ? null : SHELL, {
          headers: { "Content-Type": "text/html", "Cache-Control": "public, max-age=0, must-revalidate" },
        });
      },
    },
  };
}

function send(path, init, env = makeEnv()) {
  return worker.fetch(new Request(`https://demo.example${path}`, init), env);
}

function assertSecured(response) {
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) assert.equal(response.headers.get(name), value, name);
}

async function assertFailure(response, status, code) {
  assert.equal(response.status, status);
  assert.equal(response.headers.get("Content-Type"), "application/json; charset=utf-8");
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await response.json(), { error: code });
  assertSecured(response);
}

test("the manifest is revalidated every time", async () => {
  const response = await send("/data/manifest.json");

  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Cache-Control"), "no-cache");
  assert.equal(response.headers.get("ETag"), '"etag-data/manifest.json"');
  assert.equal(response.headers.get("Content-Type"), "application/json; charset=utf-8");
  assert.equal(await response.text(), OBJECTS["data/manifest.json"]);
  assertSecured(response);
});

for (const path of ["/data/2-1/home.json", "/data/2-1/papers/000.json"]) {
  test(`a versioned file is kept for a year: ${path}`, async () => {
    const response = await send(path);

    assert.equal(response.status, 200);
    assert.equal(response.headers.get("Cache-Control"), IMMUTABLE);
    assert.equal(await response.text(), OBJECTS[path.slice(1)]);
    assertSecured(response);
  });
}

for (const path of [
  "/data/manifest.json",
  "/data/2-1/home.json",
]) {
  test(`304 when the visitor already has it: ${path}`, async () => {
    const etag = `"etag-${path.slice(1)}"`;
    for (const value of [etag, `W/${etag}`, `"other", W/${etag}`, "*"]) {
      for (const method of ["GET", "HEAD"]) {
        const env = makeEnv();
        const response = await send(path, { method, headers: { "If-None-Match": value } }, env);

        assert.equal(response.status, 304, `${method} ${value}`);
        assert.equal(response.body, null);
        assert.equal(response.headers.get("ETag"), etag);
        // 長期快取只有 200 能帶；瀏覽器沿用它存著的那一份的標頭。
        assert.equal(response.headers.get("Cache-Control"), path.includes("2-1") ? null : "no-cache");
        assertSecured(response);
        assert.deepEqual(env.cancelled, method === "GET" ? [path.slice(1)] : []);
      }
    }
  });
}

test("an old, malformed or empty If-None-Match gets the whole file", async () => {
  for (const value of ['"old"', "etag-data/manifest.json", '"', "", "W/"]) {
    const response = await send("/data/manifest.json", { headers: { "If-None-Match": value } });
    assert.equal(response.status, 200, value);
    assert.equal(await response.text(), OBJECTS["data/manifest.json"]);
  }
  assert.equal(etagMatches(null, '"a"'), false);
});

test("a data file that is not in the bucket is a JSON 404, never the page shell", async () => {
  for (const method of ["GET", "HEAD"]) {
    const env = makeEnv();
    const response = await send("/data/9-9/home.json", { method }, env);
    assert.deepEqual(env.asked, ["data/9-9/home.json"]);
    assert.equal(env.assetRequests(), 0);
    if (method === "GET") await assertFailure(response, 404, "not_found");
    else assert.deepEqual([response.status, response.body, response.headers.get("Cache-Control")], [404, null, "no-store"]);
  }
});

for (const path of [
  "/data",
  "/data/",
  "/data/2-1",
  "/data/2-1/",
  "/data/2-1/notes.txt",
  "/data/2-1/manifest.json",
  "/data/2-1/home.json/",
  "/data/2-1/papers/0.json",
  "/data/2-1/papers/0000.json",
  "/data/02-1/home.json",
  "/data/0-1/home.json",
  "/data/1234567890-1/home.json",
  "/data//manifest.json",
  "/data/2-1//home.json",
  "/data/manifest.json%00",
  "/data/%6danifest.json",
  "/data/2-1%2fhome.json",
  "/data/..%2fsecret.json",
  "/data/2-1/..%2f..%2f..%2fbackup%2ffull.json",
  "/data/%252e%252e/secret.json",
  "/preview",
  "/preview/",
  "/preview/manifest.json",
  "/preview/2-1/home.json",
]) {
  test(`not a known data file, so nothing is read: ${path}`, async () => {
    const env = makeEnv();
    const response = await send(path, undefined, env);
    assert.deepEqual(env.asked, []); // 先看有沒有向儲存空間要東西：這是最要緊的一項
    assert.equal(env.assetRequests(), 0);
    await assertFailure(response, 404, "not_found");
  });
}

test("no path reads anything but the known data files", async () => {
  const known = new Set(["data/manifest.json", "data/2-1/home.json"]);
  for (const path of [
    "/data/../secret.json",
    "/data/%2e%2e/secret.json",
    "/data/2-1/../../backup/full.json",
    "/data\\..\\secret.json",
    "/x/../data/2-1/home.json",
    "/data/2-1/./home.json",
    "//data/manifest.json",
    "/DATA/manifest.json",
    "/%64ata/manifest.json",
    "/secret.json",
    "/backup/full.json",
    "/data/manifest.json?key=secret.json",
    "/data/manifest.json;/../secret.json",
  ]) {
    const env = makeEnv();
    const text = await (await send(path, undefined, env)).text();
    assert.ok(env.asked.every((key) => known.has(key)), path);
    assert.notEqual(text, "private", path);
  }
});

for (const path of ["/", "/papers", "/papers/01a2a4ba-3b2b-7964-b938-297eaf7dcd46", "/assets/gone.js", "/database"]) {
  test(`everything else is the static site, with the security headers: ${path}`, async () => {
    const env = makeEnv();
    const response = await send(path, undefined, env);

    assert.equal(response.status, 200);
    assert.equal(await response.text(), SHELL);
    // 找不到的 `/assets/…` 也是頁面殼：不能標成長期快取。
    assert.equal(response.headers.get("Cache-Control"), "public, max-age=0, must-revalidate");
    assert.deepEqual([env.asked, env.assetRequests()], [[], 1]);
    assertSecured(response);
  });
}

test("redirects, 304 and errors from the static site keep their status and get the headers", async () => {
  for (const [status, headers, cache] of [
    [307, { Location: "/" }, null],
    [304, { ETag: '"a"', "Cache-Control": "public, max-age=0, must-revalidate" }, "public, max-age=0, must-revalidate"],
    [404, { "Cache-Control": "public, max-age=60" }, "no-store"],
    [500, {}, "no-store"],
  ]) {
    const response = await send("/x", undefined, makeEnv({ assetsResponse: new Response(null, { status, headers }) }));
    assert.equal(response.status, status);
    assert.equal(response.headers.get("Location"), headers.Location ?? null);
    assert.equal(response.headers.get("Cache-Control"), cache);
    assertSecured(response);
  }
});

for (const method of ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"]) {
  test(`${method} is refused before anything is read`, async () => {
    for (const path of ["/", "/data/manifest.json", "/preview/x"]) {
      const env = makeEnv();
      const response = await send(path, { method }, env);
      assert.equal(response.headers.get("Allow"), "GET, HEAD");
      await assertFailure(response, 405, "method_not_allowed");
      assert.deepEqual([env.asked, env.assetRequests()], [[], 0]);
    }
  });
}

test("HEAD has the same headers and no body", async () => {
  for (const path of ["/data/manifest.json", "/data/2-1/home.json", "/", "/preview/x"]) {
    const [get, head] = await Promise.all([send(path), send(path, { method: "HEAD" })]);
    assert.equal(head.status, get.status, path);
    assert.equal(head.body, null, path);
    assert.deepEqual([...head.headers], [...get.headers], path);
  }
});

test("a storage error is a fixed answer without the message", async () => {
  for (const method of ["GET", "HEAD"]) {
    const env = makeEnv({ bucketError: new Error("bucket test-bucket is gone") });
    const response = await send("/data/manifest.json", { method }, env);
    if (method === "GET") await assertFailure(response, 503, "unavailable");
    else assert.deepEqual([response.status, response.body, response.headers.get("Cache-Control")], [503, null, "no-store"]);
  }
  await assertFailure(await send("/", undefined, makeEnv({ assetsError: new Error("boom") })), 503, "unavailable");
});

test("nothing is printed when something fails", async (t) => {
  const printed = ["log", "info", "warn", "error", "debug"].map((name) => t.mock.method(console, name, () => {}));
  await send("/data/manifest.json", undefined, makeEnv({ bucketError: new Error("internal") }));
  await send("/", undefined, makeEnv({ assetsError: new Error("internal") }));
  assert.equal(printed.reduce((sum, { mock }) => sum + mock.callCount(), 0), 0);
});

test("only known data files carry a key", () => {
  assert.deepEqual(route("/data/manifest.json"), { kind: "manifest", key: "data/manifest.json" });
  assert.deepEqual(route("/data/12-3/galaxy.json"), { kind: "file", key: "data/12-3/galaxy.json" });
  assert.deepEqual(route("/data/12-3/other.json"), { kind: "missing" });
  assert.deepEqual(route("/dataset"), { kind: "page" });
});
