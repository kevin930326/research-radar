// e2e 用的上傳替身（Story 6.8）：上傳項目清單、已用空間、建一批、收一份 PDF、記成看過了、重試、刪除（「不加入」同一個端點）。
// Story 6.9 加：是這一篇、不是、存手填書目、換成新的（等確認的項目處理掉時，我的狀態的等確認篇數跟著扣，照後端重算的結果）。
// PR 6（epic-6g）加：收檔建的項目可以帶從 PDF 讀出的標題（receivedTitle；預設沒有）。
// PR 5（epic-6g）加：清單的 pdf_title（從 PDF 讀出的標題）、is_manual_entry（存了手填書目之後是 true）。
// api-mock.ts 先問這裡，不是上傳的路徑回 undefined、照原本的處理。規則照後端 entrypoints/api/uploads.py：先檢查登入、再比預期成員。
// 「處理中」「做完還沒看」的數字在我的狀態（qa-mock.ts 的 state.qa.status），測試自己設；「做完還沒看」每一批幾個記在
// unseenByBatch，記成看過了時只扣那一批的（還有項目在處理中的批次照後端回 409 upload_batch_processing、不記）。
// 瀏覽器已經中止的收檔（取消、換人、登出）不記成收下（requestfailed）。
import type { Request, Route } from "@playwright/test";

import type { MemberResponse, MemberStatus, StorageUsageResponse, UploadListItemResponse, UploadStatus } from "../src/generated/model";
import uploadFixture from "./fixtures/uploads.json" with { type: "json" };

type Scenario = "done" | "processing" | "overQuota" | "many" | "replace";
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
  /** 接下來幾次讀清單的結果（用完才照 itemsResult）。 */
  itemsQueue: Result[];
  /** 清單的 total（null 是清單的長度；比長度大表示還有更多，清單被截斷）。 */
  itemsTotal: number | null;
  storage: StorageUsageResponse;
  storageResult: Result;
  /** 建一批的結果（等 batchGate 之後才看）。 */
  batchResult: Result;
  /** 設了就等它 resolve 才回建一批（看建批次期間的樣子）。 */
  batchGate: Promise<void> | null;
  /** 收一份 PDF：ok（201）／network（連線斷掉）／hold（等 sendGate）／expired（401）／memberChanged（409）／其他是後端的錯誤代碼。 */
  send: Send;
  /** 照檔名指定的收檔結果（比 send 優先）。 */
  sendByName: Record<string, Send>;
  sendGate: Promise<void> | null;
  /** 收檔的請求進到這裡幾個（測試要中止一份之前，先等它真的送到了）。 */
  putsStarted: number;
  /** 收檔的請求處理完了幾個（含中止的；測試等它當同步點）。 */
  putsHandled: number;
  /** 收下的項目一開始的狀態。 */
  receivedAs: UploadStatus;
  /** 收檔建的項目從 PDF 讀出的標題（清單的 `pdf_title`）；沒讀出是 null。 */
  receivedTitle: string | null;
  /** 重試、刪除的結果（等 actionGate 之後才看）。 */
  actionResult: Result;
  /** 設了就等它 resolve 才回重試、刪除。 */
  actionGate: Promise<void> | null;
  /** 刪除之後清單不再列那一項（批次超過 7 天、項目已經放掉時，ADR-0013）。 */
  declineDrops: boolean;
  /** 收到的建批本文（依序）。 */
  batches: unknown[];
  /** 收到的 PDF 檔名（解碼後，依序）。 */
  received: string[];
  /** 記成看過了的批次 ID（依序；後端拒絕的不算）。 */
  seen: string[];
  /** 每一批還沒看的個數。 */
  unseenByBatch: Record<string, number>;
  /** 接下來幾次記成看過了的結果（用完是 ok）。 */
  seenQueue: Result[];
  /** 是這一篇、不是、存手填書目、換成新的的結果（等 actionGate 之後才看；換成新的另外有 replaceResult）。 */
  decisionResult: Result;
  /** 換成新的：ok、或空間不夠（409 upload_quota_exceeded，兩份都不動）。 */
  replaceResult: "ok" | "upload_quota_exceeded";
  /** 存手填書目之後清單帶不帶 `is_manual_entry`（預設帶，同後端；false 是看「只剩這一頁記得」的時候）。 */
  manualFlag: boolean;
  /** 照項目 ID 指定下一次決定的錯誤（狀態碼、錯誤代碼；用一次就拿掉，再送一次照常處理）。比 decisionResult 優先。 */
  decisionProblems: Record<string, [number, string]>;
  /**
   * 收到的決定（依序；含「不加入」）：哪一種、哪些項目、帶的預期成員、本文。登入、預期成員的檢查之前就記（被拒絕的也在：
   * 測試看得到「用誰的身分送了誰的項目」）。是不是 keepalive 送的這裡看不到。
   */
  decisions: { kind: "confirm" | "reject" | "manual" | "replace" | "decline"; ids: string[]; expected: string | null; body: unknown }[];
  /** 瀏覽器中止的請求（api-mock.ts 從頁面的 requestfailed 記下來；收檔時拿來判斷要不要記成收下）。 */
  aborted: WeakSet<Request>;
}

type Send = "ok" | "network" | "hold" | "expired" | "memberChanged" | "upload_not_pdf" | "upload_too_large" | "upload_quota_exceeded";

export function createUploadState(): UploadMockState {
  return {
    items: [],
    itemsResult: "ok",
    itemsQueue: [],
    itemsTotal: null,
    storage: structuredClone(UPLOAD_FIXTURES.storage),
    storageResult: "ok",
    batchResult: "ok",
    batchGate: null,
    send: "ok",
    sendByName: {},
    sendGate: null,
    putsStarted: 0,
    putsHandled: 0,
    receivedAs: "identifying",
    receivedTitle: null,
    actionResult: "ok",
    actionGate: null,
    declineDrops: false,
    batches: [],
    received: [],
    seen: [],
    unseenByBatch: {},
    aborted: new WeakSet(),
    seenQueue: [],
    decisionResult: "ok",
    replaceResult: "ok",
    manualFlag: true,
    decisionProblems: {},
    decisions: [],
  };
}

type Problem = (route: Route, status: number, code: string) => Promise<void>;

const BATCH_ID = "00000000-0000-4000-8000-0000000000c1";

function isUploadPath(path: string): boolean {
  return path === "/api/v1/upload-items" || path.startsWith("/api/v1/upload-items/") || path === "/api/v1/uploads" || path.startsWith("/api/v1/uploads/") || path === "/api/v1/me/storage";
}

const AWAITING: readonly UploadStatus[] = ["needs_confirm", "needs_manual", "replace_confirm", "mismatch_confirm"];

/** 一個項目換狀態；從等確認變成不是等確認時，我的狀態的等確認篇數扣一（後端每次讀都重算，替身照著扣）。 */
function settle(item: UploadListItemResponse, status: MemberStatus, next: Partial<UploadListItemResponse> & { status: UploadStatus }): void {
  const wasAwaiting = AWAITING.includes(item.status);
  Object.assign(item, { prior_status: item.status, ...next });
  if (wasAwaiting && !AWAITING.includes(item.status)) status.awaiting_confirmation = Math.max(0, status.awaiting_confirmation - 1);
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
  const decision = /^\/api\/v1\/upload-items\/([^/]+)\/(confirm-candidate|reject-candidate|manual-entry|confirm-replace)$/.exec(path);
  const kinds: Record<string, "confirm" | "reject" | "manual" | "replace"> = { "confirm-candidate": "confirm", "reject-candidate": "reject", "manual-entry": "manual", "confirm-replace": "replace" };
  if (method === "POST" && (decision !== null || path === "/api/v1/upload-items/decline")) {
    const body = request.postData() === null ? null : (request.postDataJSON() as unknown);
    const ids = decision === null ? (body as { item_ids: string[] }).item_ids : [decodeURIComponent(decision[1]!)];
    state.decisions.push({ kind: decision === null ? "decline" : kinds[decision[2]!]!, ids, expected: request.headers()["x-radar-expected-member"] ?? null, body });
  }
  if (asker === null) {
    await problem(route, 401, "not_authenticated");
    return true;
  }
  if (mismatch !== null) {
    await problem(route, ...mismatch);
    return true;
  }
  if (method === "GET" && path === "/api/v1/upload-items") {
    if (!(await refused(route, state.itemsQueue.shift() ?? state.itemsResult, problem))) await ok(route, { items: state.items, total: state.itemsTotal ?? state.items.length });
    return true;
  }
  if (method === "GET" && path === "/api/v1/me/storage") {
    if (!(await refused(route, state.storageResult, problem))) await ok(route, state.storage);
    return true;
  }
  if (method === "POST" && path === "/api/v1/uploads") {
    const body = request.postDataJSON() as { declared: boolean; share_out_of_scope: boolean };
    state.batches.push(body);
    await state.batchGate;
    if (await refused(route, state.batchResult, problem)) return true;
    await created(route, { id: BATCH_ID, declared: body.declared, share_out_of_scope: body.share_out_of_scope, created_at: "2026-12-19T02:00:00Z" });
    return true;
  }
  const put = /^\/api\/v1\/uploads\/([^/]+)\/items$/.exec(path);
  if (method === "PUT" && put !== null) {
    state.putsStarted += 1;
    const filename = decodeURIComponent((await request.allHeaders())["x-radar-filename"] ?? "");
    const send = () => state.sendByName[filename] ?? state.send;
    if (send() === "hold") await state.sendGate;
    const result = send();
    if (state.aborted.has(request) || request.failure() !== null) {
      // 瀏覽器已經中止（取消、換人、登出）：不記成收下。
      state.putsHandled += 1;
      return true;
    }
    if (result === "network") await route.abort("connectionreset");
    else if (result === "expired") await problem(route, 401, "not_authenticated");
    else if (result === "memberChanged") await problem(route, 409, "member_changed");
    else if (result === "upload_not_pdf") await problem(route, 422, result);
    else if (result === "upload_too_large") await problem(route, 413, result);
    else if (result === "upload_quota_exceeded") await problem(route, 409, result);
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
        pdf_title: state.receivedTitle,
        is_manual_entry: false,
      };
      state.items.push(item);
      await created(route, { id, batch_id: item.batch_id, status: item.status, size_bytes: item.size_bytes });
    }
    state.putsHandled += 1;
    return true;
  }
  const seen = /^\/api\/v1\/uploads\/([^/]+)\/seen$/.exec(path);
  if (method === "POST" && seen !== null) {
    const batch = decodeURIComponent(seen[1]!);
    if (await refused(route, state.seenQueue.shift() ?? "ok", problem)) return true;
    if (state.items.some((item) => item.batch_id === batch && (item.status === "received" || item.status === "identifying"))) {
      await problem(route, 409, "upload_batch_processing");
      return true;
    }
    state.seen.push(batch);
    status.unseen_uploads = Math.max(0, status.unseen_uploads - (state.unseenByBatch[batch] ?? 0));
    delete state.unseenByBatch[batch];
    await ok(route, {});
    return true;
  }
  const retry = /^\/api\/v1\/upload-items\/([^/]+)\/retry$/.exec(path);
  if (method === "POST" && retry !== null) {
    await state.actionGate;
    if (await refused(route, state.actionResult, problem)) return true;
    const item = state.items.find((candidate) => candidate.id === decodeURIComponent(retry[1]!));
    if (item !== undefined) Object.assign(item, { prior_status: item.status, status: "identifying" });
    await ok(route, {});
    return true;
  }
  if (method === "POST" && path === "/api/v1/upload-items/decline") {
    await state.actionGate;
    if (await refused(route, state.actionResult, problem)) return true;
    const ids = (request.postDataJSON() as { item_ids: string[] }).item_ids;
    for (const item of state.items.filter((candidate) => ids.includes(candidate.id) && candidate.status !== "declined")) settle(item, status, { status: "declined" });
    if (state.declineDrops) state.items = state.items.filter((candidate) => !ids.includes(candidate.id));
    await ok(route, {});
    return true;
  }
  if (method === "POST" && decision !== null) {
    const id = decodeURIComponent(decision[1]!);
    const kind = kinds[decision[2]!]!;
    const body = request.postData() === null ? null : (request.postDataJSON() as unknown);
    await state.actionGate;
    const once = state.decisionProblems[id];
    if (once !== undefined) {
      delete state.decisionProblems[id];
      await problem(route, ...once);
      return true;
    }
    if (await refused(route, state.decisionResult, problem)) return true;
    const item = state.items.find((candidate) => candidate.id === id);
    const expected = { confirm: "needs_confirm", reject: "needs_confirm", manual: "needs_manual", replace: "replace_confirm" }[kind];
    if (item === undefined || item.status !== expected) {
      await problem(route, 409, "upload_item_status_changed");
      return true;
    }
    if (kind === "replace" && state.replaceResult === "upload_quota_exceeded") {
      await problem(route, 409, "upload_quota_exceeded");
      return true;
    }
    if (kind === "confirm") settle(item, status, { status: "matched", paper: item.candidate, candidate: null });
    else if (kind === "reject") settle(item, status, { status: "needs_manual", candidate: null, manual_reason: "not_found" });
    else if (kind === "manual") {
      const entry = body as { title: string; year: number | null };
      const paper = { id: `00000000-0000-4000-8000-0000000009${id.slice(-2)}`, title: entry.title, journal: null, journal_issn_l: null, publication_year: entry.year };
      settle(item, status, { status: "matched", paper, ...(state.manualFlag ? { is_manual_entry: true } : {}) });
    } else settle(item, status, { status: "matched", replace: null });
    await ok(route, { id, status: item.status, prior_status: item.prior_status });
    return true;
  }
  await problem(route, 404, "not_found");
  return true;
}
