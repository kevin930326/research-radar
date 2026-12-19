// e2e 用的「我的 PDF」替身（Story 6.10）：論文頁多帶的三欄（my_pdfs、is_my_manual_entry、manual_entry）、刪 PDF、
// 刪手填書目、論文頁上傳之後讀那一批（?batch_id=）時辨認完、「放在這一篇」、移出被拒的兩種 409。
// api-mock.ts 先問這裡，不是這幾個路徑回 undefined。收檔照舊由 upload-mock.ts 收（項目在 state.upload.items）。
// 規則照後端（ADR-0013「2026-12-18 補」「2026-12-19 補：畫面要讀的端點」、Story 6.7）：先檢查登入、再比預期成員。
// 沒設的時候論文頁照假資料原本的樣子（四篇 PAPER_PAGES 都沒有 PDF，INVENTORY F19）。資料全是假的。
import type { Route } from "@playwright/test";

import type { ManualEntryResponse, MemberResponse, MyPdfResponse, PaperPageResponse, UploadListItemResponse, UploadStatus } from "../src/generated/model";

export interface MyPdfMockState {
  /** 每一篇論文自己還沒刪的 PDF（論文 ID → 清單）。沒有的照假資料（沒有欄位）。 */
  pdfs: Record<string, MyPdfResponse[]>;
  /** 自己手填的書目（論文 ID → 填的出處與 DOI）：論文頁回 is_my_manual_entry、manual_entry；移出回 409。 */
  manualEntries: Record<string, ManualEntryResponse>;
  /**
   * 刪掉了的手填書目（同後端 AD-26：那一篇不存在了）：論文頁回 404（測試用 paperByMember 給的那一份也一樣），
   * 也已經從刪的那一位的文獻庫拿掉（第一輪修正 P8）。
   */
  deletedEntries: string[];
  /** 刪 PDF、刪手填書目、放在這一篇的結果。 */
  writeResult: "ok" | "failed";
  /** 設了就等它 resolve 才回寫入（看送出中）。 */
  writeGate: Promise<void> | null;
  /** 論文頁上傳的項目，讀那一批時辨認完變成什麼。 */
  identifyAs: UploadStatus;
  /** 讀那一批時還要停在 identifying 幾次（看「辨認中…」）。 */
  identifyingReads: number;
  /** 「放在這一篇」之後變成什麼。 */
  placeAs: UploadStatus;
  /** 移出時後端另外拒絕（畫面以為可以移出，例如別的分頁剛上傳了 PDF）。 */
  refuseRemove: Record<string, "library_item_has_pdf" | "library_item_manual_entry">;
  /** 收到的寫入（依序）：哪一種、ID、帶的預期成員。 */
  writes: { kind: "deletePdf" | "deleteEntry" | "place"; id: string; expected: string | null }[];
  /** 讀那一批的次數。 */
  batchReads: number;
  /** 接下來讀那一批時有幾次回 503（第一輪修正 P3：辨認中讀取失敗不馬上放棄）。 */
  batchReadFailures: number;
}

export function createMyPdfState(): MyPdfMockState {
  return {
    pdfs: {},
    manualEntries: {},
    deletedEntries: [],
    writeResult: "ok",
    writeGate: null,
    identifyAs: "matched",
    identifyingReads: 0,
    placeAs: "matched",
    refuseRemove: {},
    writes: [],
    batchReads: 0,
    batchReadFailures: 0,
  };
}

/** 論文頁的資料加上這位成員自己的三欄（測試設了才加）。 */
export function withMyPdf(state: MyPdfMockState, page: PaperPageResponse): PaperPageResponse {
  const id = page.paper.id;
  const pdfs = state.pdfs[id];
  const manual = state.manualEntries[id];
  return {
    ...page,
    ...(pdfs === undefined ? {} : { my_pdfs: pdfs }),
    ...(manual === undefined ? {} : { is_my_manual_entry: true, manual_entry: manual }),
  };
}

/** 移出這一篇時後端要不要拒絕（有自己的 PDF、是自己手填的書目、或測試指定）。 */
export function removeRefusal(state: MyPdfMockState, paperId: string): string | null {
  if (state.refuseRemove[paperId] !== undefined) return state.refuseRemove[paperId];
  if (state.manualEntries[paperId] !== undefined) return "library_item_manual_entry";
  if ((state.pdfs[paperId] ?? []).length > 0) return "library_item_has_pdf";
  return null;
}

type Problem = (route: Route, status: number, code: string) => Promise<void>;

interface Context {
  asker: MemberResponse | null;
  mismatch: [number, string] | null;
  expected: string | null;
  /** 上傳替身收下的項目與建批的本文（找論文頁上傳的目標）。 */
  uploadItems: UploadListItemResponse[];
  batches: unknown[];
  /** 放上去之後把那一篇算進這位成員的文獻庫。 */
  addToLibrary: (paperId: string) => void;
  /** 刪掉手填書目之後把那一篇從這位成員的文獻庫拿掉（同後端：刪書目同時移出）。 */
  removeFromLibrary: (paperId: string) => void;
  problem: Problem;
}

async function ok(route: Route, value: unknown): Promise<void> {
  await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });
}

/** 放上去：那一篇多一份 PDF（檔名是收檔時的），算在文獻庫裡。 */
function place(state: MyPdfMockState, context: Context, item: UploadListItemResponse, paperId: string): void {
  const count = Object.values(state.pdfs).flat().length + 1;
  state.pdfs[paperId] = [{ id: `00000000-0000-4000-8000-0000000006${String(count).padStart(2, "0")}`, filename: item.filename, uploaded_at: "2026-12-19T02:00:02Z" }];
  context.addToLibrary(paperId);
}

/** 最後一次建批帶的目標論文（論文頁上傳）；沒有是 null。 */
function targetOf(batches: unknown[]): string | null {
  const last = batches.at(-1) as { target_paper_id?: string } | undefined;
  return last?.target_paper_id ?? null;
}

/** 這幾個路徑的請求；不是的回 undefined。 */
export async function answerMyPdfRequest(route: Route, state: MyPdfMockState, context: Context): Promise<true | undefined> {
  const request = route.request();
  const url = new URL(request.url());
  const path = url.pathname;
  const method = request.method();
  const deletePdf = /^\/api\/v1\/pdf-files\/([^/]+)$/.exec(path);
  const deleteEntry = /^\/api\/v1\/manual-entries\/([^/]+)$/.exec(path);
  const placeOn = /^\/api\/v1\/upload-items\/([^/]+)\/place-on-paper$/.exec(path);
  const batchRead = method === "GET" && path === "/api/v1/upload-items" && url.searchParams.has("batch_id");
  const write =
    method === "DELETE" && deletePdf !== null
      ? { kind: "deletePdf" as const, id: decodeURIComponent(deletePdf[1]!) }
      : method === "DELETE" && deleteEntry !== null
        ? { kind: "deleteEntry" as const, id: decodeURIComponent(deleteEntry[1]!) }
        : method === "POST" && placeOn !== null
          ? { kind: "place" as const, id: decodeURIComponent(placeOn[1]!) }
          : null;
  if (write === null && !batchRead) return undefined;
  if (write !== null) state.writes.push({ ...write, expected: context.expected });
  if (context.asker === null) {
    await context.problem(route, 401, "not_authenticated");
    return true;
  }
  if (context.mismatch !== null) {
    await context.problem(route, ...context.mismatch);
    return true;
  }
  if (batchRead) {
    state.batchReads += 1;
    if (state.batchReadFailures > 0) {
      state.batchReadFailures -= 1;
      await context.problem(route, 503, "internal_error");
      return true;
    }
    const batchId = url.searchParams.get("batch_id");
    const target = targetOf(context.batches);
    const items = context.uploadItems.filter((item) => item.batch_id === batchId);
    for (const item of items) {
      if (item.status !== "identifying" && item.status !== "received") continue;
      if (state.identifyingReads > 0) continue;
      item.prior_status = item.status;
      item.status = state.identifyAs;
      if (target !== null && (item.status === "matched" || item.status === "duplicate")) place(state, context, item, target);
    }
    if (state.identifyingReads > 0) state.identifyingReads -= 1;
    await ok(route, { items, total: items.length });
    return true;
  }
  await state.writeGate;
  if (state.writeResult === "failed") {
    await context.problem(route, 500, "internal_error");
    return true;
  }
  if (write!.kind === "deletePdf") {
    const paperId = Object.keys(state.pdfs).find((key) => state.pdfs[key]!.some((pdf) => pdf.id === write!.id));
    if (paperId === undefined) {
      await context.problem(route, 404, "not_found");
      return true;
    }
    state.pdfs[paperId] = state.pdfs[paperId]!.filter((pdf) => pdf.id !== write!.id);
    await ok(route, { id: write!.id, paper_id: paperId, deleted_at: "2026-12-19T03:00:00Z" });
    return true;
  }
  if (write!.kind === "deleteEntry") {
    if (state.manualEntries[write!.id] === undefined) {
      await context.problem(route, 404, "not_found");
      return true;
    }
    if ((state.pdfs[write!.id] ?? []).length > 0) {
      await context.problem(route, 409, "manual_entry_has_pdf");
      return true;
    }
    delete state.manualEntries[write!.id];
    state.deletedEntries.push(write!.id);
    context.removeFromLibrary(write!.id);
    await ok(route, { paper_id: write!.id });
    return true;
  }
  const item = context.uploadItems.find((candidate) => candidate.id === write!.id);
  const target = targetOf(context.batches);
  if (item === undefined || item.status !== "mismatch_confirm" || target === null) {
    await context.problem(route, 409, "upload_item_status_changed");
    return true;
  }
  item.prior_status = item.status;
  item.status = state.placeAs;
  if (item.status === "matched") place(state, context, item, target);
  await ok(route, { id: item.id, status: item.status, prior_status: item.prior_status });
  return true;
}
