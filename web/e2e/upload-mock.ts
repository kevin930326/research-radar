// e2e 用的上傳替身（Story 6.8）：上傳項目清單、已用空間、建一批、收一份 PDF、記成看過了、重試、刪除（「不加入」同一個端點）。
// api-mock.ts 先問這裡，不是上傳的路徑回 undefined、照原本的處理。規則照後端 entrypoints/api/uploads.py：先檢查登入、再比預期成員。
// 「處理中」「做完還沒看」的數字在我的狀態（qa-mock.ts 的 state.qa.status），測試自己設；記成看過了時「做完還沒看」歸零。
import type { Route } from "@playwright/test";

import type { MemberResponse, MemberStatus, StorageUsageResponse, UploadListItemResponse, UploadStatus } from "../src/generated/model";
import uploadFixture from "./fixtures/uploads.json" with { type: "json" };

type Scenario = "done" | "processing" | "overQuota";
export const UPLOAD_FIXTURES = uploadFixture as unknown as {
  storage: StorageUsageResponse;
  storageFull: StorageUsageResponse;
  scenarios: Record<Scenario, UploadListItemResponse[]>;
};

/** 一份假清單（深拷貝：測試改狀態不會改到假資料）。 */
export function uploadItems(scenario: Scenario): UploadListItemResponse[] {
  return structuredClone(UPLOAD_FIXTURES.scenarios[scenario]);
}

type Result = "ok" | "failed" | "expired" | "memberChanged";

export interface UploadMockState {
  /** 上傳項目清單（收下的 PDF 接在後面）。 */
  items: UploadListItemResponse[];
  itemsResult: Result;
  storage: StorageUsageResponse;
  storageResult: Result;
  /** 建一批的結果。 */
  batchResult: Result;
  /** 收一份 PDF：ok（201）／network（連線斷掉）／hold（等 sendGate）／其他是後端的錯誤代碼。 */
  send: "ok" | "network" | "hold" | "upload_not_pdf" | "upload_too_large" | "upload_quota_exceeded";
  sendGate: Promise<void> | null;
  /** 收下的項目一開始的狀態。 */
  receivedAs: UploadStatus;
  /** 重試、刪除的結果。 */
  actionResult: Result;
  /** 收到的建批本文（依序）。 */
  batches: unknown[];
  /** 收到的 PDF 檔名（解碼後，依序）。 */
  received: string[];
  /** 記成看過了的批次 ID（依序）。 */
  seen: string[];
}

export function createUploadState(): UploadMockState {
  return {
    items: [],
    itemsResult: "ok",
    storage: structuredClone(UPLOAD_FIXTURES.storage),
    storageResult: "ok",
    batchResult: "ok",
    send: "ok",
    sendGate: null,
    receivedAs: "identifying",
    actionResult: "ok",
    batches: [],
    received: [],
    seen: [],
  };
}

type Problem = (route: Route, status: number, code: string) => Promise<void>;

const BATCH_ID = "00000000-0000-4000-8000-0000000000c1";

function isUploadPath(path: string): boolean {
  return path === "/api/v1/upload-items" || path.startsWith("/api/v1/upload-items/") || path === "/api/v1/uploads" || path.startsWith("/api/v1/uploads/") || path === "/api/v1/me/storage";
}

async function created(route: Route, value: unknown): Promise<void> {
  await route.fulfill({ status: 201, contentType: "application/json", body: JSON.stringify(value) });
}

async function ok(route: Route, value: unknown): Promise<void> {
  await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });
}

/** 讀寫的結果不是 ok 時回對應的錯誤；是 ok 回 false（照常處理）。 */
async function refused(route: Route, result: Result, problem: Problem): Promise<boolean> {
  if (result === "ok") return false;
  if (result === "expired") await problem(route, 401, "not_authenticated");
  else if (result === "memberChanged") await problem(route, 409, "member_changed");
  else await problem(route, 500, "internal_error");
  return true;
}

/** 上傳的端點；不是上傳的路徑回 undefined。`mismatch` 是預期成員比對的結果（api-mock.ts 算好的）。 */
export async function answerUploadRequest(
  route: Route,
  state: UploadMockState,
  status: MemberStatus,
  asker: MemberResponse | null,
  mismatch: [number, string] | null,
  problem: Problem,
): Promise<true | undefined> {
  const request = route.request();
  const path = new URL(request.url()).pathname;
  const method = request.method();
  if (!isUploadPath(path)) return undefined;
  if (asker === null) {
    await problem(route, 401, "not_authenticated");
    return true;
  }
  if (mismatch !== null) {
    await problem(route, ...mismatch);
    return true;
  }
  if (method === "GET" && path === "/api/v1/upload-items") {
    if (!(await refused(route, state.itemsResult, problem))) await ok(route, { items: state.items, total: state.items.length });
    return true;
  }
  if (method === "GET" && path === "/api/v1/me/storage") {
    if (!(await refused(route, state.storageResult, problem))) await ok(route, state.storage);
    return true;
  }
  if (method === "POST" && path === "/api/v1/uploads") {
    const body = request.postDataJSON() as { declared: boolean; share_out_of_scope: boolean };
    state.batches.push(body);
    if (await refused(route, state.batchResult, problem)) return true;
    await created(route, { id: BATCH_ID, declared: body.declared, share_out_of_scope: body.share_out_of_scope, created_at: "2026-12-19T02:00:00Z" });
    return true;
  }
  const put = /^\/api\/v1\/uploads\/([^/]+)\/items$/.exec(path);
  if (method === "PUT" && put !== null) {
    const filename = decodeURIComponent((await request.allHeaders())["x-radar-filename"] ?? "");
    if (state.send === "hold") await state.sendGate;
    if (state.send === "network") {
      await route.abort("connectionreset");
      return true;
    }
    if (state.send === "upload_not_pdf") await problem(route, 422, state.send);
    else if (state.send === "upload_too_large") await problem(route, 413, state.send);
    else if (state.send === "upload_quota_exceeded") await problem(route, 409, state.send);
    else {
      state.received.push(filename);
      const id = `00000000-0000-4000-8000-0000000007${String(state.received.length).padStart(2, "0")}`;
      const item: UploadListItemResponse = {
        id,
        batch_id: decodeURIComponent(put[1]!),
        filename,
        status: state.receivedAs,
        prior_status: "received",
        manual_reason: null,
        declared: true,
        size_bytes: 1024,
        page_count: null,
        created_at: "2026-12-19T02:00:01Z",
        paper: null,
        candidate: null,
        target_paper: null,
        replace: null,
      };
      state.items.push(item);
      await created(route, { id, batch_id: item.batch_id, status: item.status, size_bytes: item.size_bytes });
    }
    return true;
  }
  const seen = /^\/api\/v1\/uploads\/([^/]+)\/seen$/.exec(path);
  if (method === "POST" && seen !== null) {
    state.seen.push(decodeURIComponent(seen[1]!));
    status.unseen_uploads = 0;
    await ok(route, {});
    return true;
  }
  const retry = /^\/api\/v1\/upload-items\/([^/]+)\/retry$/.exec(path);
  if (method === "POST" && retry !== null) {
    if (await refused(route, state.actionResult, problem)) return true;
    const item = state.items.find((candidate) => candidate.id === decodeURIComponent(retry[1]!));
    if (item !== undefined) Object.assign(item, { prior_status: item.status, status: "identifying" });
    await ok(route, {});
    return true;
  }
  if (method === "POST" && path === "/api/v1/upload-items/decline") {
    if (await refused(route, state.actionResult, problem)) return true;
    const ids = (request.postDataJSON() as { item_ids: string[] }).item_ids;
    for (const item of state.items.filter((candidate) => ids.includes(candidate.id))) Object.assign(item, { prior_status: item.status, status: "declined" });
    await ok(route, {});
    return true;
  }
  await problem(route, 404, "not_found");
  return true;
}
