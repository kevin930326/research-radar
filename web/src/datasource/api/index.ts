// 成員版的資料來源：呼叫同網域的後端 API（呼叫函式由 orval 從 openapi.json 產生，Story 3.4）。
import {
  addLibraryItem,
  classificationFixes as getClassificationFixes,
  clientConfig as getClientConfig,
  cube as getCube,
  displayNames as getDisplayNames,
  fakeLogin,
  fixClassification as postClassificationFix,
  fakeLoginOptions,
  listLibrary,
  listPapers,
  logout,
  me as getMe,
  paper as getPaper,
  removeLibraryItem,
  reportSummary as postSummaryReport,
  restoreLibraryItem,
} from "../../generated/api";
import {
  FakeLoginMode,
  type FakeLoginBody,
  type LibraryItemResponse,
  type LibraryPageResponse,
  type ListLibraryParams,
  type PaperListResponse,
  type PaperRow,
} from "../../generated/model";
import type {
  ClassificationFixBody,
  ClassificationFixesResult,
  ClassificationFixResult,
  SummaryReportBody,
  SummaryReportResult,
  ClientConfigResult,
  CubeResult,
  DataSource,
  DisplayNamesResult,
  LibraryChangeResult,
  LibraryFilters,
  LibraryRemoveRefusal,
  LibraryList,
  LibraryListResult,
  LibrarySource,
  LoginOutcome,
  Member,
  MemberSession,
  PaperList,
  PaperListFilters,
  PaperListResult,
  PaperResult,
  PaperSource,
} from "../types";
import { qa } from "./qa";
import { uploads } from "./uploads";
import { API_BASE, expecting, memberChanged } from "./request";

export { API_BASE } from "./request";

const session: MemberSession = {
  async me(): Promise<Member | null> {
    const response = await getMe();
    if (response.status === 200) {
      return response.data;
    }
    // 沒登入與登入過期都是 401 not_authenticated（3.3 分不出兩者，由呼叫端依「本來在站內」判斷）。
    if (response.status === 401) {
      return null;
    }
    throw new Error(`GET ${API_BASE}/me: HTTP ${response.status}`);
  },

  async logIn({ memberId, next }): Promise<LoginOutcome> {
    try {
      // 假登入的模式：開發環境（pick_member）要帶一位成員，試用環境（access_admin）由後端決定只登入管理者。
      const options = await fakeLoginOptions();
      if (options.status !== 200) {
        return { kind: "failed" };
      }
      const body: FakeLoginBody = { next: next ?? null };
      if (options.data.mode === FakeLoginMode.pick_member) {
        body.member_id = memberId ?? options.data.members[0]?.member_id ?? null;
      }
      const response = await fakeLogin(body);
      if (response.status === 200) {
        return { kind: "signedIn", next: response.data.next };
      }
      if (response.status === 403 && response.data.code === "login_rejected") {
        return { kind: "denied" };
      }
      return { kind: "failed" };
    } catch {
      // 網路錯誤、回應不是 JSON：都當作沒有登入成功。
      return { kind: "failed" };
    }
  },

  async logOut(): Promise<void> {
    const response = await logout();
    if (response.status !== 204) {
      throw new Error(`POST ${API_BASE}/auth/logout: HTTP ${response.status}`);
    }
  },
};

/** 回報錯誤時後端說送出的那一筆中文重點已經不是現在有效的（409 `summary_changed`，ADR-0064）。其他 409 不算。 */
function summaryChanged(response: { status: number; data: unknown }): boolean {
  return response.status === 409 && (response.data as { code?: unknown } | null)?.code === "summary_changed";
}

/** 讀到的資料記下是用誰的身分讀的（沒帶預期成員就不放這個欄位）。 */
function readAs(expectedMemberId: string | undefined): { readAs?: string } {
  return expectedMemberId === undefined ? {} : { readAs: expectedMemberId };
}

const papers: PaperSource = {
  async paper(paperId: string, expectedMemberId?: string): Promise<PaperResult> {
    // 路徑參數一定要編碼：呼叫端已確認是 UUID，這裡再保險一次，不讓 ../ 之類的字跑出這個路徑。
    const response = await getPaper(encodeURIComponent(paperId), expecting(expectedMemberId));
    if (response.status === 200) {
      return { kind: "found", page: response.data, ...readAs(expectedMemberId) };
    }
    if (memberChanged(response)) {
      return { kind: "memberChanged" };
    }
    if (response.status === 404) {
      return { kind: "notFound" };
    }
    if (response.status === 401) {
      return { kind: "signedOut" };
    }
    throw new Error(`GET ${API_BASE}/papers/{id}: HTTP ${response.status}`);
  },

  async displayNames(): Promise<DisplayNamesResult> {
    const response = await getDisplayNames();
    if (response.status === 200) {
      return { kind: "found", names: response.data };
    }
    // 和論文的 401 一樣：登入過期由路由清快取、回登入頁（Codex 審查 3.8 中 3）。
    if (response.status === 401) {
      return { kind: "signedOut" };
    }
    throw new Error(`GET ${API_BASE}/display-names: HTTP ${response.status}`);
  },

  async clientConfig(): Promise<ClientConfigResult> {
    const response = await getClientConfig();
    if (response.status === 200) {
      return { kind: "found", config: response.data };
    }
    if (response.status === 401) {
      return { kind: "signedOut" };
    }
    throw new Error(`GET ${API_BASE}/client-config: HTTP ${response.status}`);
  },

  async cube(): Promise<CubeResult> {
    const response = await getCube();
    if (response.status === 200) {
      return { kind: "found", cube: response.data };
    }
    if (response.status === 401) {
      return { kind: "signedOut" };
    }
    throw new Error(`GET ${API_BASE}/cube: HTTP ${response.status}`);
  },

  async classificationFixes(paperId: string, expectedMemberId?: string): Promise<ClassificationFixesResult> {
    const response = await getClassificationFixes(encodeURIComponent(paperId), expecting(expectedMemberId));
    if (response.status === 200) {
      return { kind: "found", fixes: response.data, ...readAs(expectedMemberId) };
    }
    if (memberChanged(response)) return { kind: "memberChanged" };
    if (response.status === 404) return { kind: "notFound" };
    if (response.status === 401) return { kind: "signedOut" };
    throw new Error(`GET ${API_BASE}/papers/{id}/classification-fixes: HTTP ${response.status}`);
  },

  // 修正分類（Story 3.11）：寫入的標頭同樣只在這裡加（expecting）；422 是後端不收，什麼都沒寫。
  async fixClassification(paperId: string, body: ClassificationFixBody, expectedMemberId?: string): Promise<ClassificationFixResult> {
    const response = await postClassificationFix(encodeURIComponent(paperId), body, expecting(expectedMemberId));
    if (response.status === 200) return { kind: "done", fixes: response.data };
    if (memberChanged(response)) return { kind: "memberChanged" };
    if (response.status === 422) return { kind: "rejected" };
    if (response.status === 404) return { kind: "notFound" };
    if (response.status === 401) return { kind: "signedOut" };
    throw new Error(`POST ${API_BASE}/papers/{id}/classification-fixes: HTTP ${response.status}`);
  },

  // 回報中文重點錯誤（Story 3.12）：同修正分類，標頭只在這裡加（expecting）；422 是後端不收，什麼都沒寫。
  async reportSummary(paperId: string, body: SummaryReportBody, expectedMemberId?: string): Promise<SummaryReportResult> {
    const response = await postSummaryReport(encodeURIComponent(paperId), body, expecting(expectedMemberId));
    if (response.status === 200) return { kind: "done", zhSummary: response.data.zh_summary };
    if (memberChanged(response)) return { kind: "memberChanged" };
    if (summaryChanged(response)) return { kind: "summaryChanged" };
    if (response.status === 422) return { kind: "rejected" };
    if (response.status === 404) return { kind: "notFound" };
    if (response.status === 401) return { kind: "signedOut" };
    throw new Error(`POST ${API_BASE}/papers/{id}/summary-reports: HTTP ${response.status}`);
  },

  async list(filters: PaperListFilters, limit: number, previous?: PaperList | null, expectedMemberId?: string): Promise<PaperListResult> {
    // 「再載入」：從上一次的清單接著讀（先用它多讀到的 pending，再照 next_cursor 讀下一頁）。
    let rows: PaperRow[] = previous ? [...previous.items, ...previous.pending] : [];
    let last: Omit<PaperListResponse, "items"> | null = previous
      ? { next_cursor: previous.next_cursor, total: previous.total, snapshot: previous.snapshot }
      : null;
    while (last === null || (rows.length < limit && last.next_cursor !== null)) {
      const cursor: string | undefined = last?.next_cursor ?? undefined;
      const response = await listPapers(cursor === undefined ? filters : { ...filters, cursor }, expecting(expectedMemberId));
      if (response.status === 401) {
        return { kind: "signedOut" };
      }
      if (memberChanged(response)) {
        return { kind: "memberChanged" };
      }
      // 找相似論文的那一篇不存在、看不到或被排除（Story 4.3）：只有這次帶 similar_to 才當 notFound。
      // 沒帶 similar_to 的 404（後端不會這樣回）照其他錯誤丟出例外，畫面是「沒有載入成功」，不會停在骨架（審查 O1）。
      if (response.status === 404 && filters.similar_to != null) {
        return { kind: "notFound" };
      }
      if (response.status !== 200) {
        // 422（條件不合法，ADR-0047）、沒帶 similar_to 的 404 與其他錯誤：畫面顯示「錯誤」。
        throw new Error(`GET ${API_BASE}/papers: HTTP ${response.status}`);
      }
      const page = response.data;
      rows = [...rows, ...page.items];
      last = {
        // 空的一頁卻還有下一頁（後端不會這樣回）：當作沒有下一頁，不會一直打下去。
        next_cursor: page.items.length === 0 ? null : page.next_cursor,
        total: page.total,
        snapshot: page.snapshot,
      };
    }
    // 只放要求的篇數（型別的約定），多讀到的留在 pending，下一次接著用。
    return { kind: "found", list: { ...last, items: rows.slice(0, limit), pending: rows.slice(limit) }, ...readAs(expectedMemberId) };
  },
};

/**
 * 移出被拒的兩個代碼（Story 6.7）→ 畫面用的原因。其他 409 照舊丟例外。用 Map：代碼是外部輸入，`constructor` 這類字
 * 不能拿到物件原型上的東西（審查 PR 7 B L1）。
 */
const REMOVE_REFUSALS = new Map<string, LibraryRemoveRefusal>([
  ["library_item_has_pdf", "hasPdf"],
  ["library_item_manual_entry", "manualEntry"],
]);

/**
 * 加入、移出、復原三種寫入都從這裡送出（標頭只在這裡加）：給了 `expectedMemberId` 就帶上 `EXPECTED_MEMBER_HEADER`。
 * 200 回那一筆、404 notFound、401 signedOut、409 `member_changed` 是 memberChanged（換了人，後端什麼都沒寫），
 * 移出（`refusable`）時 409 `library_item_has_pdf`／`library_item_manual_entry` 是 refused（移出被拒，Story 6.7），其他丟例外。
 */
async function change(
  name: string,
  expectedMemberId: string | undefined,
  call: (options: RequestInit) => Promise<{ status: number; data: unknown }>,
  refusable = false,
): Promise<LibraryChangeResult> {
  const response = await call(expecting(expectedMemberId));
  if (response.status === 200) {
    return { kind: "done", item: response.data as LibraryItemResponse };
  }
  if (response.status === 404) {
    return { kind: "notFound" };
  }
  if (response.status === 401) {
    return { kind: "signedOut" };
  }
  if (memberChanged(response)) {
    return { kind: "memberChanged" };
  }
  const code = (response.data as { code?: unknown } | null)?.code;
  const refusal = refusable && response.status === 409 && typeof code === "string" ? REMOVE_REFUSALS.get(code) : undefined;
  if (refusal !== undefined) {
    return { kind: "refused", reason: refusal };
  }
  throw new Error(`${name}: HTTP ${response.status}`);
}

/** 篩選換成 `GET /api/v1/library` 的參數：只放有選的（沒選的不送，後端的預設就是不篩）。 */
function libraryParams(filters: LibraryFilters): ListLibraryParams {
  return {
    ...(filters.added_via === undefined ? {} : { added_via: filters.added_via }),
    ...(filters.has_my_pdf === true ? { has_my_pdf: true } : {}),
    ...(filters.out_of_scope === true ? { out_of_scope: true } : {}),
  };
}

const library: LibrarySource = {
  async list(limit: number, previous?: LibraryList | null, expectedMemberId?: string, filters: LibraryFilters = {}): Promise<LibraryListResult> {
    // 同找論文的 list：先用上一次多讀到的 pending，不夠才照 next_cursor 讀下一頁。
    // 篩選（Story 6.11）只放有打開的參數：沒有篩選時請求和以前一樣。
    let rows: LibraryItemResponse[] = previous ? [...previous.items, ...previous.pending] : [];
    let last: Omit<LibraryPageResponse, "items"> | null = previous
      ? { next_cursor: previous.next_cursor, total: previous.total }
      : null;
    while (last === null || (rows.length < limit && last.next_cursor !== null)) {
      const cursor: string | undefined = last?.next_cursor ?? undefined;
      const params = { ...libraryParams(filters), ...(cursor === undefined ? {} : { cursor }) };
      const response = await listLibrary(Object.keys(params).length === 0 ? undefined : params, expecting(expectedMemberId));
      if (response.status === 401) {
        return { kind: "signedOut" };
      }
      if (memberChanged(response)) {
        return { kind: "memberChanged" };
      }
      if (response.status !== 200) {
        throw new Error(`GET ${API_BASE}/library: HTTP ${response.status}`);
      }
      const page = response.data;
      rows = [...rows, ...page.items];
      last = { next_cursor: page.items.length === 0 ? null : page.next_cursor, total: page.total };
    }
    return { kind: "found", list: { ...last, items: rows.slice(0, limit), pending: rows.slice(limit) }, ...readAs(expectedMemberId) };
  },

  // 路徑參數一定要編碼（同論文頁）。
  add: (paperId, expectedMemberId) =>
    change(`PUT ${API_BASE}/library/{id}`, expectedMemberId, (options) => addLibraryItem(encodeURIComponent(paperId), options)),
  remove: (paperId, expectedMemberId) =>
    change(`DELETE ${API_BASE}/library/{id}`, expectedMemberId, (options) => removeLibraryItem(encodeURIComponent(paperId), options), true),
  restore: (paperId, expectedMemberId) =>
    change(`POST ${API_BASE}/library/{id}/restore`, expectedMemberId, (options) =>
      restoreLibraryItem(encodeURIComponent(paperId), options),
    ),
};

const impl = {
  siteKind: () => "member" as const,
  session,
  papers,
  library,
  qa,
  uploads,
  // 成員版沒有獨立的論文清單：篇數連結一律開找論文（EXPERIENCE.md 畫面 7）。
  demoPapers: null,
  // e2e 用它確認示範站的建置結果不含 API 程式（成員版的建置結果帶著 /api/v1）。
  apiBase: API_BASE,
};

export const datasource: DataSource = impl;
