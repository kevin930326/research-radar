// 論文頁與找論文共用的查詢（Story 3.8、3.14）：資料都經 datasource（ADR-0010 第 1 點），快取規則寫在這裡。
import { queryOptions, type Query, type QueryClient, type QueryKey } from "@tanstack/react-query";

import { datasource } from "../datasource";
import type { LibraryFilters, LibraryList, LibrarySource, PaperList, PaperListFilters, PaperResult, PaperSource, ReadAs } from "../datasource/types";
import { libraryFiltersKey } from "../pages/library-filters";
import { MAX_SHOWN } from "../pages/search-filters";

/** 成員版才有的論文讀取函式；示範站的論文頁是 Story 3.9。 */
export function paperSource(): PaperSource {
  const source = datasource.papers;
  if (source === null) {
    throw new Error("paper source is only available in the member build");
  }
  return source;
}

// 顯示名稱是設定值，同一位成員登入期間不會變：讀到就留著（登出、換人時 clearMemberQueries 會清掉）。
// 路由先讀一次；畫面掛上時不再自動重讀，沒讀到也不自動重試（按「重試」才讀）。
export const displayNamesQuery = queryOptions({
  queryKey: ["display-names"],
  queryFn: () => paperSource().displayNames(),
  retry: false,
  staleTime: Infinity,
  retryOnMount: false,
});

// 設定值（一頁幾篇）同樣登入期間不會變。
export const clientConfigQuery = queryOptions({
  queryKey: ["client-config"],
  queryFn: () => paperSource().clientConfig(),
  retry: false,
  staleTime: Infinity,
  retryOnMount: false,
});

/** 清單的資料每週才更新一次：5 分鐘內回到同一組條件直接用快取。 */
const LIST_STALE_MS = 5 * 60 * 1000;
/**
 * 清單沒有畫面在用之後，快取留多久：從論文頁按上一頁回來時還在，停在原本的位置（AD-21；審查 S1-7）。
 * 預設的 5 分鐘太短，看一篇論文就可能超過。
 */
const LIST_GC_MS = 30 * 60 * 1000;

/** 成員專屬查詢的鍵最後一段：讀取帶的預期成員（沒有就不加；ADR-0055）。不同成員的讀取是不同的查詢，不會接到別人進行中的讀取或結果（審查 fix2 N1）。 */
function memberKey(memberId: string | undefined): [] | [string] {
  return memberId === undefined ? [] : [memberId];
}

/** 找論文清單的查詢鍵（`filters` 是 filtersKey 的結果）。 */
export function paperListKey(filters: string, limit: number, memberId?: string): QueryKey {
  return ["paper-list", filters, limit, ...memberKey(memberId)];
}

/**
 * 我的文獻庫清單的查詢鍵。`filters`（Story 6.11）是 libraryFiltersKey 的結果，放在最後：沒有篩選（空字串、沒給）時不加這一段，
 * 鍵和 6.11 之前一樣（INVENTORY F22）。
 */
export function libraryListKey(limit: number, memberId?: string, filters = ""): QueryKey {
  return ["library", limit, ...memberKey(memberId), ...(filters === "" ? [] : [filters])];
}

/** 這個文獻庫清單的鍵是哪一組篩選（libraryListKey 的反過來）；沒有那一段是空字串。 */
function libraryKeyFilters(queryKey: QueryKey, memberId: string | undefined): string {
  const at = memberId === undefined ? 2 : 3;
  return typeof queryKey[at] === "string" ? (queryKey[at] as string) : "";
}

/** 論文頁的查詢鍵。 */
export function paperKey(paperId: string, memberId?: string): QueryKey {
  return ["papers", paperId, ...memberKey(memberId)];
}

/**
 * 論文頁的一篇（Story 3.8）。讀取帶這一頁認定的成員當預期成員（ADR-0055）；讀到的結果記下是用誰讀的（readAs）。
 * 鍵最後一段是這一位（審查 fix2 N1）。找論文的相似標籤（Story 4.3）也用它拿那一篇的標題：從論文頁按過來時快取裡已經有。
 */
export const paperQuery = (paperId: string, memberId: string) =>
  queryOptions({ queryKey: paperKey(paperId, memberId), queryFn: () => paperSource().paper(paperId, memberId), retry: false });

/** 篩選條件的鍵：排好順序的字串（物件當鍵時 TanStack 會做部分比對，不同條件可能被當成同一組）。 */
export function filtersKey(filters: PaperListFilters): string {
  return JSON.stringify(Object.entries(filters).sort(([a], [b]) => a.localeCompare(b)));
}

/**
 * 找論文的清單：同一組條件、要 `limit` 篇。快取裡同一組條件已經有別的篇數的清單（「再載入」之前的那一份、
 * 起始狀態的前 3 篇）時，從讀到最多的那一份接著讀，不重讀前面的（cursor 不進網址，AD-21）。
 * 沒有可以接著讀的（重新整理、直接打開網址）時最多讀 MAX_SHOWN 篇；之後照樣可以再載入（審查 S1-3）。
 *
 * 範圍「我的文獻庫」有本頁移出、留在原地的列（heldRows）時（Kevin 2026-11-20 決定；PR #114 審查 R1、R2）：
 * - 那一份只在真的要往後讀（「再載入」：它比這次要的少）時拿來接著讀；比這次要的多或一樣多（換條件再換回來、上一頁回到較少的篇數）
 *   就不用它，照伺服器重讀，移出的那一列才會不見、篇數照伺服器。
 * - 接著讀的時候，伺服器的 total 已經不算那幾列：把它們加回去，「找到 N 篇」「已顯示 n／N」才不會變小、再載入也不會提早消失。
 *   加之前用論文 ID 向伺服器確認（論文頁的 in_my_library）：在別的分頁又加回去的那幾篇伺服器已經算了，不再加，列也改回「已加入」。
 *   新讀到的一頁裡和前面重複的論文（別的分頁加回去、排到後面）只留前面那一列。
 *
 * `memberId`：這一頁認定的成員（路由的 context）。每一個讀取都帶它當預期成員（ADR-0055）：讀到的就是這一位的（結果的
 * `readAs`），不是就回 memberChanged。接著讀只接同一位讀的那一份（`readAs` 相同）：不把上一位的列接到這一位的清單裡。
 * 查詢鍵最後一段是這一位（paperListKey）：換人後的頁面不會接到上一位進行中的讀取或留下的 409（審查 fix2 N1）。
 * 接著讀時確認暫留列的補查回 memberChanged：整份清單回 memberChanged（走換人流程），不當成查不到（審查 fix2 N2）。
 */
export function paperListQuery(queryClient: QueryClient, filters: PaperListFilters, limit: number, memberId?: string) {
  const key = filtersKey(filters);
  const personal = isPersonalList(["paper-list", key]);
  return queryOptions({
    queryKey: paperListKey(key, limit, memberId),
    queryFn: async () => {
      let previous: PaperList | null = null;
      for (const [queryKey, data] of queryClient.getQueriesData<{ kind: string; list?: PaperList; readAs?: ReadAs }>({
        queryKey: ["paper-list", key],
      })) {
        // 自己這一份不算（重讀時要真的重讀）；別人讀的那一份也不算。
        if (queryKey[2] === limit || data?.kind !== "found" || data.list === undefined || data.readAs !== memberId) continue;
        if (personal && heldRows(data.list).length > 0 && listSize(data.list) >= limit) continue;
        if (previous === null || listSize(data.list) > listSize(previous)) previous = data.list;
      }
      // 沒有預期成員時照原本的參數呼叫（不多一個 undefined）。
      const expecting: [] | [string] = memberId === undefined ? [] : [memberId];
      const result = await paperSource().list(filters, previous === null ? Math.min(limit, MAX_SHOWN) : limit, previous, ...expecting);
      // 沒有真的讀新的一頁（上一份已經夠、或已經讀完）時，total 就是上一份的（已經算過移出的那幾列），不再加。
      const read = previous !== null && listSize(previous) < limit && previous.next_cursor !== null;
      if (!personal || previous === null || !read || result.kind !== "found") return result;
      const held = heldRows(previous);
      if (held.length === 0) return result;
      const back = await addedElsewhere(held.map((row) => row.id), memberId);
      if (back === "memberChanged") return { kind: "memberChanged" as const };
      // 新讀到的一頁裡又出現的暫留列：伺服器回的列一定在文獻庫裡，也算加回去了（論文 ID 的確認讀不到時，照畫面算，
      // 篇數才不會比列多；確認審查 C3）。
      const fresh = new Set([...result.list.items, ...result.list.pending].slice(listSize(previous)).map((row) => row.id));
      for (const row of held) if (fresh.has(row.id)) back.add(row.id);
      const seen = new Set<string>();
      const rows = [...result.list.items, ...result.list.pending]
        .filter((row) => {
          if (seen.has(row.id)) return false;
          seen.add(row.id);
          return true;
        })
        .map((row) => (back.has(row.id) ? { ...row, in_my_library: true } : row));
      const items = rows.slice(0, limit);
      return {
        ...result,
        list: { ...result.list, items, pending: rows.slice(items.length), total: result.list.total + held.length - back.size },
      };
    },
    retry: false,
    staleTime: LIST_STALE_MS,
    gcTime: LIST_GC_MS,
    // 範圍是我的文獻庫、而且有本頁移出暫留的列的那一份：切回視窗、重新連線時不自動重讀，移出的那一列才會留在原地到重新整理或
    // 換條件（Kevin 2026-11-20 決定）。沒有暫留列的照預設（過期了就重讀：別的分頁加入的、換了人都會跟上；審查 R2）。
    ...(personal
      ? { refetchOnWindowFocus: (query: HeldCheck) => !hasHeldRows(query), refetchOnReconnect: (query: HeldCheck) => !hasHeldRows(query) }
      : {}),
  });
}

function listSize(list: PaperList): number {
  return list.items.length + list.pending.length;
}

/**
 * 範圍「我的文獻庫」的清單裡，本頁移出、留在原地的列：伺服器回的列一定在文獻庫裡，in_my_library 是 false 的只會是在這一頁
 * 按了移出（markInLibrary 改的）。
 */
export function heldRows(list: PaperList): PaperList["items"] {
  return [...list.items, ...list.pending].filter((row) => !row.in_my_library);
}

/** 看一份查詢有沒有暫留列只需要鍵與資料。 */
type HeldCheck = { queryKey: QueryKey; state: { data: unknown } };

/** 這一份找論文的清單是範圍「我的文獻庫」、而且有本頁移出暫留的列。 */
export function hasHeldRows(query: HeldCheck): boolean {
  const data = query.state.data as { kind?: string; list?: PaperList } | undefined;
  return isPersonalList(query.queryKey) && data?.kind === "found" && data.list !== undefined && heldRows(data.list).length > 0;
}

/**
 * 這幾篇裡，伺服器說已經在我的文獻庫的（別的分頁又加回去了）。讀不到的當成還不在（照畫面）。
 * 帶同一個預期成員：任一篇回 memberChanged（主清單讀完、補查之前換了人）就回 "memberChanged"，清單照換人處理（審查 fix2 N2）。
 */
async function addedElsewhere(ids: readonly string[], memberId: string | undefined): Promise<Set<string> | "memberChanged"> {
  const answers = await Promise.allSettled(ids.map((id) => paperSource().paper(id, memberId)));
  if (answers.some((answer) => answer.status === "fulfilled" && answer.value.kind === "memberChanged")) return "memberChanged";
  return new Set(
    ids.filter((_, index) => {
      const answer = answers[index];
      return answer?.status === "fulfilled" && answer.value.kind === "found" && answer.value.page.in_my_library;
    }),
  );
}

// --- 資料涵蓋範圍（Story 3.15）與系統首頁的資料現況（Story 4.5）---------------------------------------

// 計數方塊與「本週新增」的篇數：資料涵蓋範圍與系統首頁共用同一份快取（同一組鍵；Story 3.15 時寫在 routes/member.tsx，
// Story 4.5 首頁也要用，搬到這裡，內容不變）。計數方塊每週才更新一次：5 分鐘內回來直接用快取（和找論文清單一樣）。
const COVERAGE_STALE_MS = 5 * 60 * 1000;
export const cubeQuery = queryOptions({
  queryKey: ["coverage", "cube"],
  queryFn: () => paperSource().cube(),
  retry: false,
  staleTime: COVERAGE_STALE_MS,
});
/** 「本週新增」的篇數：找論文清單帶 this_week 的總篇數（只讀一頁、只用 total；列裡有成員專屬的欄位，這裡不用）。 */
export const thisWeekQuery = queryOptions({
  queryKey: ["coverage", "this-week"],
  queryFn: () => paperSource().list({ this_week: true }, 1),
  retry: false,
  staleTime: COVERAGE_STALE_MS,
});

// --- 我的文獻庫（Story 3.17）-----------------------------------------------------------------------

/** 成員版才有的文獻庫讀寫函式；示範站沒有文獻庫。 */
export function librarySource(): LibrarySource {
  const source = datasource.library;
  if (source === null) {
    throw new Error("library source is only available in the member build");
  }
  return source;
}

/**
 * 我的文獻庫的清單（要 `limit` 篇）。規則同 `paperListQuery`：快取裡有篇數不同的一份就接著讀（「再載入」）。
 * 每次打開這一頁都重讀（`refetchOnMount: "always"`）；頁面開著的時候不自動重讀（切回視窗、重新連線都不讀）：
 * 移出的那一列要留在原地顯示「已移出」＋「復原」，離開頁面後才消失（State Patterns「13. 我的文獻庫」）。
 * `memberId`：同 `paperListQuery`（讀取帶預期成員、只接同一位讀的那一份、鍵最後一段是這一位；ADR-0055）。
 */
export function libraryListQuery(queryClient: QueryClient, limit: number, memberId?: string, filters: LibraryFilters = {}) {
  const filtersKey = libraryFiltersKey(filters);
  return queryOptions({
    queryKey: libraryListKey(limit, memberId, filtersKey),
    queryFn: () => {
      let previous: LibraryList | null = null;
      const size = (list: LibraryList) => list.items.length + list.pending.length;
      for (const [queryKey, data] of queryClient.getQueriesData<{ kind: string; list?: LibraryList; readAs?: ReadAs }>({
        queryKey: ["library"],
      })) {
        // 只接同一位、同一組篩選讀的那一份（篩選不同的清單不能接著讀；Story 6.11）。
        if (queryKey[1] === limit || data?.kind !== "found" || data.list === undefined || data.readAs !== memberId) continue;
        if (libraryKeyFilters(queryKey, memberId) !== filtersKey) continue;
        if (previous === null || size(data.list) > size(previous)) previous = data.list;
      }
      const want = previous === null ? Math.min(limit, MAX_SHOWN) : limit;
      // 沒有篩選時照舊只傳三個參數（請求與呼叫都和 6.11 之前一樣）。
      return filtersKey === "" ? librarySource().list(want, previous, memberId) : librarySource().list(want, previous, memberId, filters);
    },
    retry: false,
    staleTime: Infinity,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
}

/** 我的文獻庫的總篇數（`found`）、登入過期（`signedOut`）或換了人（`memberChanged`，ADR-0055）。 */
export type LibraryCountResult = { kind: "found"; total: number } | { kind: "signedOut" } | { kind: "memberChanged" };

/**
 * 我的文獻庫一共幾篇（`GET /api/v1/library` 第一頁的 total；只讀一頁）。找論文範圍選「我的文獻庫」、沒有條件、
 * 0 篇時用它分辨「文獻庫是空的」與「文獻庫有論文、但都不在找論文的範圍裡」（F11，Kevin 2026-11-20）。
 * 鍵不放在 `["library", …]` 底下：那一組是文獻庫清單，`libraryListQuery` 會把同一組的每一份當成可以接著讀的上一份。
 * 每次用到都重讀（`staleTime` 0、`gcTime` 0）：別的分頁、我的文獻庫那一頁改過的篇數不會留著舊的。
 * 只要總篇數，但 API 沒有只回篇數的寫法，照樣讀第一頁（不改後端）。
 * `memberId`：讀取帶的預期成員（同 `paperListQuery`，鍵最後一段也是這一位；ADR-0055）。
 */
export function libraryCountQuery(memberId?: string) {
  return queryOptions({
    queryKey: ["library-count", ...memberKey(memberId)],
    queryFn: async (): Promise<LibraryCountResult> => {
      const result = await librarySource().list(0, null, memberId);
      return result.kind === "found" ? { kind: "found", total: result.list.total } : result;
    },
    retry: false,
    staleTime: 0,
    // 沒有畫面在用就丟掉：下次用到時不先拿舊的篇數顯示一下才換（審查）。
    gcTime: 0,
  });
}

/** 系統首頁「我的文獻庫」最近加入幾篇（EXPERIENCE.md 畫面 11 第 3 點）。 */
export const HOME_RECENT = 3;

/**
 * 系統首頁的「我的文獻庫」（Story 4.5）：總篇數與最近加入的 HOME_RECENT 篇（`GET /api/v1/library` 第一頁，依加入時間新到舊）。
 * 鍵不放在 `["library", …]` 底下（理由同 libraryCountQuery：那一組是文獻庫清單，會被當成可以接著讀的上一份），
 * 加入或移出之後（markInLibrary）首頁開著就重讀這一份：篇數、最近加入跟著更新（審查 O-H1）；這一區排在哪裡
 * （文獻庫有論文時排在「還沒有題目？」上面，Kevin 2026-12-02 決定第 4 點）由首頁在第一次讀到時定下，停留期間不換位置。
 * 每次打開首頁都重讀（`staleTime` 0、`gcTime` 0：沒有畫面在用就丟掉，下次不先顯示舊的）。
 * `memberId`：讀取帶的預期成員（同 `paperListQuery`，鍵最後一段也是這一位；ADR-0055）。
 */
export function homeLibraryQuery(memberId?: string) {
  return queryOptions({
    queryKey: ["home-library", ...memberKey(memberId)],
    queryFn: () => librarySource().list(HOME_RECENT, null, memberId),
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
}

/**
 * 加入或移出之後，快取裡這一篇的「在不在我的文獻庫」跟著改：論文頁、找論文的清單（每一份）。
 * 找論文的清單正在讀的（「再載入」、重讀）先取消：那一份是改之前讀的（伺服器那一頁也可能在寫入生效前讀），
 * 讀完會把「已加入」蓋回去（審查 F10）。改完之後，畫面正在用的清單重讀一次，以伺服器為準；
 * 範圍是我的文獻庫、有本頁移出暫留列的那幾份例外，只標成過期（見下面）。沒在用的標成過期，下次打開時重讀。文獻庫清單在下次打開時本來就會重讀；文獻庫篇數（libraryCountQuery）與首頁的「我的文獻庫」（homeLibraryQuery）同樣處理。
 * `stillCurrent`：等取消的這段期間可能換了人（登出、登入過期、換人登入），寫快取前再問一次；回 false 就什麼都不寫、
 * 回 false（審查 G1）。回 true 表示寫了。
 */
export async function markInLibrary(
  queryClient: QueryClient,
  paperId: string,
  inLibrary: boolean,
  stillCurrent: () => boolean = () => true,
): Promise<boolean> {
  await queryClient.cancelQueries({ queryKey: ["paper-list"] });
  if (!stillCurrent()) return false;
  // 論文頁的鍵最後一段是讀的成員（paperKey）：這一篇的每一份都改（換人時快取已經清過，只會有現在這一位的）。
  queryClient.setQueriesData<PaperResult>({ queryKey: ["papers", paperId] }, (data) =>
    data?.kind === "found" ? { ...data, page: { ...data.page, in_my_library: inLibrary } } : data,
  );
  const mark = (rows: PaperList["items"]) =>
    rows.map((row) => (row.id === paperId ? { ...row, in_my_library: inLibrary } : row));
  queryClient.setQueriesData<{ kind: string; list?: PaperList }>({ queryKey: ["paper-list"] }, (data) =>
    data?.kind === "found" && data.list !== undefined
      ? { ...data, list: { ...data.list, items: mark(data.list.items), pending: mark(data.list.pending) } }
      : data,
  );
  // 範圍是我的文獻庫、而且（改完之後）有本頁移出暫留的列的那幾份只標成過期、不馬上重讀：移出的那一列留在原地變回
  // 「加入我的文獻庫」、「找到 N 篇」不變（Kevin 2026-11-20 決定）；換條件、重新整理、之後再回來才照伺服器。沒有暫留列的
  // （加入、或沒移出過）照一般規則重讀（審查 R2）；沒有資料的（例如剛被取消的第一次讀取）也照常重讀，不然畫面會一直是骨架。
  const keep = (query: Query) => hasHeldRows(query);
  void queryClient.invalidateQueries({ queryKey: ["paper-list"], refetchType: "none", predicate: keep });
  void queryClient.invalidateQueries({ queryKey: ["paper-list"], refetchType: "active", predicate: (query) => !keep(query) });
  void queryClient.invalidateQueries({ queryKey: ["library-count"], refetchType: "active" });
  // 系統首頁「我的文獻庫」的篇數與最近加入（首頁開著才重讀；審查 O-H1）。
  void queryClient.invalidateQueries({ queryKey: ["home-library"], refetchType: "active" });
  return true;
}

/** 這一份找論文的清單是不是範圍「我的文獻庫」（鍵的第二段是 filtersKey）。 */
export function isPersonalList(queryKey: QueryKey): boolean {
  const key = queryKey[1];
  if (typeof key !== "string") return false;
  try {
    const entries = JSON.parse(key) as unknown;
    return Array.isArray(entries) && entries.some((entry) => Array.isArray(entry) && entry[0] === "scope" && entry[1] === "personal");
  } catch {
    return false;
  }
}
