// e2e 用的後端替身（Story 3.5）：vite preview 沒有後端，成員版每一頁都要先問「我是誰」，
// 所以用 page.route 回登入相關的四個端點（形狀照 openapi.json，型別直接用產生的）。
// fixtures.ts 每個測試自動裝上，預設是「已登入」；測試要看別的情境就改 state 的欄位。
// Story 3.8 加上論文頁的兩個端點（/api/v1/papers/{id}、/api/v1/display-names）：資料來自 fixtures/papers.json
// （自己編的假論文，scripts/mock-api.mjs 也用同一份）。
// Story 3.14 加上找論文的兩個端點（/api/v1/papers 清單、/api/v1/client-config）：資料來自 fixtures/paper-list.json
// （自己編的假清單，scripts/mock-api.mjs 也用同一份），依網址參數篩選、用位移當 cursor 分頁。
// Story 3.17 加上我的文獻庫的四個端點（GET /api/v1/library、PUT／DELETE /api/v1/library/{id}、
// POST /api/v1/library/{id}/restore）：每位成員各有自己的文獻庫與封存（state.libraries，依成員 ID 分開；審查 F4），
// 找論文的清單與論文頁的 in_my_library、範圍「我的文獻庫」都照目前登入那一位的算。第一位測試成員（MEMBERS[0]，
// 預設登入的那一位）的文獻庫一開始是假清單裡 personal 的那幾列，測試用 state.libraryIds／libraryRemoved 讀寫；
// 其他成員一開始是空的。復原照 ADR-0049：已經在文獻庫 → 200、不動封存；不在 → 用最新一筆封存寫回原本的加入時間
// （回到原本的位置）；沒有封存 → 404（審查 F13）。
// epic-3h PR 3（ADR-0055）：加入、移出、復原要帶「這個分頁以為的成員」（標頭 X-Radar-Expected-Member）。和接到請求時
// 登入的人不同 → 409 member_changed、值不是成員 ID → 400 expected_member_invalid，都不寫。沒帶標頭的照常回應（和後端一樣），
// 但記進 state.writesWithoutExpectedMember，fixtures.ts 在每個測試結束時要求它是空的：新增一種寫入卻沒帶標頭，測試就失敗。
// epic-3h2 PR 1 fix1（ADR-0055）：成員專屬的讀取（論文頁、找論文清單、文獻庫清單）也一樣比對：帶的預期成員和接到請求時登入的人
// 不同 → 409 member_changed、值不是成員 ID → 400，都不回資料；沒帶照常（和後端一樣）。
// Story 3.11 加上修正分類的兩個端點（GET／POST /api/v1/papers/{id}/classification-fixes）：歷史一開始是假資料每一篇的
// classificationHistory；送出時兩欄各至少一個、都是顯示名稱裡有的 key、和目前的不同才收（否則 422），寫一筆在最前面
// （姓名是登入的那一位），之後的論文頁照修正後的分類回。寫入同樣要帶預期成員（沒帶記進 writesWithoutExpectedMember）。
// Story 3.12 加上回報錯誤的端點（POST /api/v1/papers/{id}/summary-reports）：中文重點是 ready、欄位是四欄之一、說明去掉前後空白
// 後有字而且最多 100 個 code point 才收（否則 422）；送來的 zh_summary_id 不是那一篇現在的那一筆就 409 summary_changed（ADR-0064）；
// 收下後那一篇的 reported_fields 多這一欄（照四欄的順序），回中文重點區塊，之後的論文頁也照這個回。寫入同樣要帶預期成員。
// Story 4.2 加上搜尋（清單的 q）：查詢字去掉頭尾空白後是空的、超過 500 字（config/retrieval.yaml 的 query_max_length）、
// 有控制字元 → 422 request_invalid（同後端 clean_search_query 的簡化版）；其他照「標題（不分大小寫）含查詢字的每一個詞」篩，
// 再套範圍與篩選；順序是假清單本來的順序（當作相關度，測試資料可以預期）。state.search 改成 quota／unavailable
// 時，帶 q 的請求回 503 search_quota_exhausted／search_embedding_unavailable（額度用完、向量服務連不上）。
// Story 4.3 加上找相似論文（清單的 similar_to）：q 和 similar_to 同時給 → 422；那一篇不在論文頁假資料、也不在假清單 → 404
// not_found（論文頁假資料的 not-found 也是）；其他照範圍與篩選、不含那一篇、照假清單本來的順序（當作相關度）。
// state.similar 改成 none 時回 0 篇（看「沒有夠相似的論文」）。沒有 similar_to 的請求和原本一樣。
// Story 4.5（系統首頁）加上清單的 has_abstract（true 只留有摘要的、false 只留沒有的；沒帶的請求和原本一樣）與
// state.namesGate（顯示名稱晚一點回，看「還沒有題目？」的骨架）。論文列的 summary_research_question 照 state.listRows 裡的。
// Story 9.3＋9.4（趨勢頁）：從 /trend 這一頁發出的計數方塊請求，預設回 fixtures/trend-cube.json（設計稿示範資料換來的，
// 畫面上看得到圖）；其他頁照舊回 fixtures/cube.json。測試把 state.cubeBody 換掉時，兩種頁都回測試給的那一份。
// Story 5.4（問答）：/me/status、POST /qa 與問答用到的論文在 qa-mock.ts（state.qa）；問答的論文 ID 是它自己的一組，
// 原本的論文回應不變。每次打開頁面先清掉「第一次進來的說明關掉了」的記號（同一個測試裡重開頁面，按鈕才會一樣多；
// 要看記號有沒有留著的測試在 sessionStorage 放 KEEP_QA_NOTE）。
// 其他 /api/ 路徑不處理（交給後面的 route 或預設行為）。
import type { Page, Route } from "@playwright/test";

import type {
  AddedVia,
  ClassificationBlock,
  ClassificationFixEntryResponse,
  DisplayNames,
  ClientConfig,
  FakeLoginBody,
  LibraryItemResponse,
  LibraryPageResponse,
  FakeLoginMode,
  FakeLoginOptionsResponse,
  FakeLoginResultResponse,
  MemberResponse,
  CubeResponse,
  PaperListResponse,
  PaperPageResponse,
  PaperRow,
  SnapshotRef,
  ZhSummaryBlock,
} from "../src/generated/model";
import cubeFixture from "./fixtures/cube.json" with { type: "json" };
import { answerQaRequest, createQaState, qaPaperPage, type QaMockState } from "./qa-mock.ts";
import { answerUploadRequest, createUploadState, type UploadMockState } from "./upload-mock.ts";
import { answerMyPdfRequest, createMyPdfState, removeRefusal, withMyPdf, type MyPdfMockState } from "./my-pdf-mock.ts";
import trendCubeFixture from "./fixtures/trend-cube.json" with { type: "json" };
import listFixtures from "./fixtures/paper-list.json" with { type: "json" };
import fixtures from "./fixtures/papers.json" with { type: "json" };

interface PaperFixtures {
  displayNames: DisplayNames;
  errors: Record<string, { label: string; status: number; note: string }>;
  slow: Record<string, { label: string; of: string; delayMs: number; note: string }>;
  papers: Record<string, { label: string; note: string; page: PaperPageResponse; classificationHistory?: ClassificationFixEntryResponse[] }>;
}

export const PAPER_FIXTURES = fixtures as unknown as PaperFixtures;

/** 找論文的假清單一列：API 回的 row，加上替身篩選用的欄位。 */
export interface ListFixtureRow {
  row: PaperRow;
  topics: string[];
  /** 方法代號（沒寫是沒有方法）。 */
  methods?: string[];
  this_week: boolean;
  lab: boolean;
  personal: boolean;
}

interface ListFixtures {
  snapshot: SnapshotRef;
  clientConfig: ClientConfig;
  rows: ListFixtureRow[];
}

export const LIST_FIXTURES = listFixtures as unknown as ListFixtures;

/** 追蹤範圍的第一年（同 config/journals.yaml 的 start_year）：更早的年份後端回 422。 */
const START_YEAR = 2016;

/** 搜尋的查詢字最多幾個字（同 config/retrieval.yaml 的 query_max_length）。 */
export const QUERY_MAX_LENGTH = 500;

/**
 * 搜尋（q）的簡化版：不收的查詢字是 null（422）；收的話回「標題要含的詞」（小寫、以空白切開）。
 * 沒有 q 是空陣列（不篩）。
 */
function queryWords(query: URLSearchParams): string[] | null {
  const raw = query.get("q");
  if (raw === null) return [];
  // 控制字元（C0、DEL、C1）不收。
  if ([...raw].some((char) => {
    const code = char.codePointAt(0)!;
    return code <= 0x1f || (code >= 0x7f && code <= 0x9f);
  })) {
    return null;
  }
  const text = raw.trim();
  if (text === "" || [...text].length > QUERY_MAX_LENGTH) return null;
  return text.toLowerCase().split(/\s+/);
}

/**
 * 依網址參數篩選假清單（後端的簡化版，ADR-0050）：期刊、年份多選是「或」，主題、方法預設「或」、*_match=all 時「且」（Story 3.20；unclassified 是沒有主題），
 * 範圍 lab／personal 只留標了的列；依年份新到舊。年份早於追蹤範圍、不認得的期刊／主題／方法代號是 null（422，
 * ADR-0050 第 10 點；認得的是論文頁假資料的顯示名稱）。
 */
export function filterListRows(
  rows: readonly ListFixtureRow[],
  query: URLSearchParams,
  library?: readonly string[],
): ListFixtureRow[] | null {
  const journals = query.getAll("journal");
  const years = query.getAll("year").map(Number);
  const topics = query.getAll("topic");
  const methods = query.getAll("method");
  const scope = query.get("scope") ?? "tracked";
  // 主題、方法多值預設「或」，*_match=all 時「且」；其他值 422（Story 3.20，同後端）。
  const topicMatch = query.get("topic_match") ?? "any";
  const methodMatch = query.get("method_match") ?? "any";
  if (![topicMatch, methodMatch].every((mode) => mode === "any" || mode === "all")) return null;
  if (years.some((year) => !Number.isInteger(year) || year < START_YEAR)) return null;
  const names = PAPER_FIXTURES.displayNames;
  const known = (entries: readonly { key: string }[], keys: string[], extra: string[] = []) =>
    keys.every((key) => extra.includes(key) || entries.some((entry) => entry.key === key));
  if (!known(names.journals, journals) || !known(names.topics, topics, ["unclassified"]) || !known(names.methods, methods)) {
    return null;
  }
  const words = queryWords(query);
  if (words === null) return null;
  // 找相似論文（Story 4.3）：後端不收 q 和 similar_to 同時給（422）；結果不含那一篇。
  const similarTo = query.get("similar_to");
  if (similarTo !== null && query.has("q")) return null;
  return rows
    .filter(
      (entry) =>
        words.every((word) => entry.row.title.toLowerCase().includes(word)) &&
        (journals.length === 0 || journals.includes(entry.row.journal ?? "")) &&
        (years.length === 0 || years.includes(entry.row.publication_year ?? 0)) &&
        (topics.length === 0 ||
          topics[topicMatch === "all" ? "every" : "some"]((topic) =>
            topic === "unclassified" ? entry.topics.length === 0 : entry.topics.includes(topic),
          )) &&
        (methods.length === 0 || methods[methodMatch === "all" ? "every" : "some"]((method) => (entry.methods ?? []).includes(method))) &&
        (query.get("this_week") !== "true" || entry.this_week) &&
        // 系統首頁第三步與「有摘要 N 篇」（Story 4.5）：has_abstract=true 只留有摘要的、false 只留沒有的（同後端）。
        (!query.has("has_abstract") || entry.row.has_abstract === (query.get("has_abstract") === "true")) &&
        (scope === "tracked" || (scope === "lab" ? entry.lab : (library?.includes(entry.row.id) ?? entry.personal))) &&
        entry.row.id !== similarTo,
    )
    // 搜尋（q）與找相似論文時照相關度排：假清單的順序當作相關度的順序（不改）；都沒有照舊依年份新到舊。
    .sort((a, b) => (query.has("q") || similarTo !== null ? 0 : (b.row.publication_year ?? 0) - (a.row.publication_year ?? 0)));
}

/** 找相似論文的那一篇替身認不認得（論文頁假資料或假清單裡有）；不認得的後端回 404（Story 4.3）。 */
export function knownSimilarAnchor(rows: readonly ListFixtureRow[], id: string): boolean {
  return PAPER_FIXTURES.papers[id] !== undefined || rows.some((entry) => entry.row.id === id);
}

/** 論文頁假資料的一篇換成論文列（加入我的文獻庫時用；論文頁的論文不一定在假清單裡）。 */
function rowFromPage(page: PaperPageResponse): PaperRow {
  const paper = page.paper;
  return {
    id: paper.id,
    title: paper.title,
    authors: paper.authors.slice(0, 3),
    author_count: paper.authors.length,
    publication_year: paper.publication_year,
    journal: paper.journal,
    journal_issn_l: paper.journal_issn_l,
    doi: paper.doi,
    doi_url: paper.doi_url,
    has_abstract: page.abstract !== null,
    in_scope: paper.in_scope,
    is_retracted: paper.is_retracted,
    in_my_library: false,
    summary_research_question: null,
  };
}

/** 文獻庫的一筆：先找假清單，再找論文頁假資料；都沒有是 undefined（後端回 404）。 */
export function libraryItem(rows: readonly ListFixtureRow[], id: string, addedAt = INITIAL_ADDED_AT, via: AddedVia = "manual"): LibraryItemResponse | undefined {
  const fromList = rows.find((entry) => entry.row.id === id)?.row;
  const fromPage = PAPER_FIXTURES.papers[id]?.page;
  const row = fromList ?? (fromPage === undefined ? undefined : rowFromPage(fromPage));
  if (row === undefined) return undefined;
  return { paper: { ...row, in_my_library: true }, added_via: via, added_at: addedAt };
}

/** 文獻庫的一頁（依加入時間新到舊）：cursor 是位移（「o50」）。 */
export function libraryPage(rows: readonly ListFixtureRow[], records: readonly LibraryRecord[], cursor: string | null, pageSize: number): LibraryPageResponse {
  const offset = cursor !== null && /^o\d+$/.test(cursor) ? Number(cursor.slice(1)) : 0;
  const items = records.slice(offset, offset + pageSize).flatMap((record) => libraryItem(rows, record.id, record.addedAt, record.via) ?? []);
  const next = offset + pageSize < records.length ? `o${offset + pageSize}` : null;
  return { items, next_cursor: next, total: records.length };
}

/**
 * GET /api/v1/library 的回應（Story 6.11）：照網址的篩選（`added_via`、`has_my_pdf`、`out_of_scope`，同後端：先篩再分頁、
 * total 是符合的篇數），每一筆帶這位成員自己的 `has_my_pdf`、`is_manual_entry`（照 state.myPdf；同後端一律有值）與出處
 * `venue_name`（epic-6g PR 6；有期刊代號的是 null，同後端 ADR-0083）。
 */
function libraryAnswer(state: ApiMockState, records: readonly LibraryRecord[], params: URLSearchParams): LibraryPageResponse {
  const hasPdf = (id: string) => (state.myPdf.pdfs[id] ?? []).length > 0;
  const venueOf = (row: PaperRow) => (row.journal !== null ? null : (state.myPdf.manualEntries[row.id]?.venue ?? state.venueNames[row.id] ?? null));
  const via = params.get("added_via");
  const rowOf = (id: string) => libraryItem(state.listRows, id)?.paper;
  const matching = records.filter(
    (record) =>
      (via === null || (record.via ?? "manual") === via) &&
      (params.get("has_my_pdf") !== "true" || hasPdf(record.id)) &&
      (params.get("out_of_scope") !== "true" || rowOf(record.id)?.in_scope === false),
  );
  const page = libraryPage(state.listRows, matching, params.get("cursor"), state.clientConfig.library_page_size);
  return {
    ...page,
    items: page.items.map((item) => ({ ...item, has_my_pdf: hasPdf(item.paper.id), is_manual_entry: state.myPdf.manualEntries[item.paper.id] !== undefined, venue_name: venueOf(item.paper) })),
  };
}

/** 文獻庫的一筆（論文 ID＋加入時間）；封存裡的也是這個形狀（復原時寫回原本的加入時間）。 */
export interface LibraryRecord {
  id: string;
  addedAt: string;
  /** 第一次是怎麼加入的（Story 6.11 的篩選）；沒寫是 manual（6.11 之前的替身都是這個）。 */
  via?: AddedVia;
}

/** 一位成員的文獻庫（依加入時間新到舊）與封存（依移出的先後，最新的在最後）。 */
export interface MemberLibrary {
  items: LibraryRecord[];
  removed: LibraryRecord[];
}

/** 一開始就在文獻庫的那幾篇的加入時間：第 i 篇早 i 小時（新的在前）。 */
const INITIAL_ADDED_AT = "2026-11-01T00:00:00.000Z";
function initialRecords(ids: readonly string[]): LibraryRecord[] {
  return ids.map((id, index) => ({ id, addedAt: new Date(Date.parse(INITIAL_ADDED_AT) - index * 3_600_000).toISOString() }));
}

/** 依加入時間新到舊放進去（復原時回到原本的位置）。 */
function insertRecord(items: readonly LibraryRecord[], record: LibraryRecord): LibraryRecord[] {
  const index = items.findIndex((entry) => entry.addedAt < record.addedAt);
  return index < 0 ? [...items, record] : [...items.slice(0, index), record, ...items.slice(index)];
}

/** 篩選後的一頁：cursor 是位移（「o20」）。 */
export function listPage(rows: readonly ListFixtureRow[], cursor: string | null, pageSize: number, snapshot: SnapshotRef): PaperListResponse {
  const offset = cursor !== null && /^o\d+$/.test(cursor) ? Number(cursor.slice(1)) : 0;
  const items = rows.slice(offset, offset + pageSize).map((entry) => entry.row);
  const next = offset + pageSize < rows.length ? `o${offset + pageSize}` : null;
  return { items, next_cursor: next, total: rows.length, snapshot };
}

/** 假資料裡某一種狀態的論文 ID（label 對到 papers.json 的 label）。 */
export function paperId(label: string): string {
  const groups = [PAPER_FIXTURES.papers, PAPER_FIXTURES.errors, PAPER_FIXTURES.slow];
  for (const group of groups) {
    const found = Object.entries(group).find(([, entry]) => entry.label === label);
    if (found !== undefined) return found[0];
  }
  throw new Error(`no paper fixture labelled ${label}`);
}

/** 假資料裡某一種狀態的論文資料。 */
export function paperPage(label: string): PaperPageResponse {
  const entry = PAPER_FIXTURES.papers[paperId(label)];
  if (entry === undefined) throw new Error(`${label} is not a paper page fixture`);
  return entry.page;
}

export const MEMBERS: MemberResponse[] = [
  { member_id: "00000000-0000-4000-8000-00000000000a", display_name: "Test Member A" },
  { member_id: "00000000-0000-4000-8000-00000000000b", display_name: "Test Member B" },
];

export interface ApiRequest {
  method: string;
  path: string;
  body: unknown;
}

export interface ApiMockState {
  /** 目前登入的成員；null 是沒登入（/me 回 401）。 */
  member: MemberResponse | null;
  mode: FakeLoginMode;
  /** 假登入清單（GET /auth/fake-login 回的 members）；登入頁沒指定成員時用第一位。 */
  loginList: MemberResponse[];
  /** 登入：成功／伺服器錯誤／不在名單裡（403 login_rejected）。 */
  login: "ok" | "failed" | "denied";
  /** 登出：成功（204）／伺服器錯誤。 */
  logout: "ok" | "failed";
  /** /me 改成伺服器錯誤（看「載入失敗」）。 */
  meFails: boolean;
  /** 設了就等它 resolve 才回應（看「登入中…」「登出中…」、很慢的「我是誰」）。 */
  meGate: Promise<void> | null;
  loginGate: Promise<void> | null;
  logoutGate: Promise<void> | null;
  /** 論文頁：設了就等它 resolve 才回論文（看載入中的骨架）。 */
  paperGate: Promise<void> | null;
  /** 某一位成員（成員 ID）看到的論文改成這一份（不管哪個論文 ID）：測換人登入時不會露出上一位的資料。 */
  paperByMember: Record<string, PaperPageResponse>;
  /** 顯示名稱：成功／伺服器錯誤（500）／登入過期（401）。 */
  displayNames: "ok" | "failed" | "expired";
  /** 顯示名稱：設了就等它 resolve 才回（系統首頁「還沒有題目？」的骨架，Story 4.5）。 */
  namesGate: Promise<void> | null;
  /** 找論文的清單：成功／伺服器錯誤（500）／登入過期（401）。 */
  list: "ok" | "failed" | "expired";
  /** 找論文：設了就等它 resolve 才回清單（看載入中的骨架、「載入中…」）。 */
  listGate: Promise<void> | null;
  /** 搜尋（清單帶 q 的請求）：成功／今天的額度用完（503 search_quota_exhausted）／向量服務連不上（503 search_embedding_unavailable）。 */
  search: "ok" | "quota" | "unavailable";
  /** 找相似論文（清單帶 similar_to 的請求，Story 4.3）：照篩選回／none 是 0 篇（「沒有夠相似的論文」）。 */
  similar: "ok" | "none";
  /** client-config 回的設定（預設是 fixtures/paper-list.json 的；測試可以換一頁幾篇）。 */
  clientConfig: ClientConfig;
  /** 找論文的假清單（預設是 fixtures/paper-list.json 的每一列；測試可以換成別的）。 */
  listRows: ListFixtureRow[];
  /** 追蹤範圍外的論文的期刊名稱（論文 ID → 名稱；文獻庫的 `venue_name`）。手填書目的出處在 myPdf.manualEntries。 */
  venueNames: Record<string, string>;
  /** 每位成員的文獻庫與封存（成員 ID → 那一位的）。沒有的成員是空的。 */
  libraries: Record<string, MemberLibrary>;
  /**
   * 第一位測試成員（MEMBERS[0]）文獻庫裡的論文 ID（新加入的在前）。預設是假清單裡 personal 的那幾列。
   * 指定時照順序給加入時間（第 i 篇早 i 小時），封存不動。
   */
  libraryIds: string[];
  /** 第一位測試成員的封存（移出過、可以復原的；最新的在最後）。 */
  libraryRemoved: LibraryRecord[];
  /** 加入時間用的時鐘（每加入一篇往後 1 秒）。 */
  libraryClock: number;
  /** 文獻庫清單：成功／伺服器錯誤（500）／登入過期（401）。 */
  library: "ok" | "failed" | "expired";
  /** 文獻庫清單：設了就等它 resolve 才回（看載入中的骨架）。 */
  libraryGate: Promise<void> | null;
  /** 加入、移出、復原：成功／伺服器錯誤（500）／登入過期（401）。 */
  libraryChange: "ok" | "failed" | "expired";
  /** 加入、移出、復原：設了就等它 resolve 才回（看送出中）。 */
  libraryChangeGate: Promise<void> | null;
  /** 計數方塊（資料涵蓋範圍）：成功／伺服器錯誤（500）／登入過期（401）。 */
  cube: "ok" | "failed" | "expired";
  /** 計數方塊：設了就等它 resolve 才回（看載入中的骨架）。 */
  cubeGate: Promise<void> | null;
  /**
   * 計數方塊回的內容（預設 fixtures/cube.json；測試可以換，例如沒有快照）。沒換的時候，從 /trend 這一頁發出的請求
   * 回 TREND_CUBE_FIXTURE；換了就每一頁都回這一份。
   */
  cubeBody: CubeResponse;
  /** 修正分類的送出：成功／伺服器錯誤（500）／登入過期（401）。 */
  classificationFix: "ok" | "failed" | "expired";
  /** 修正分類的送出：設了就等它 resolve 才回（看「送出中…」）。 */
  classificationFixGate: Promise<void> | null;
  /** 每一篇的修正歷史（論文 ID → 新的在前；沒有的照假資料的 classificationHistory）。 */
  fixHistories: Record<string, ClassificationFixEntryResponse[]>;
  /** 修正過的論文的分類區塊（論文 ID → 修正後的）。 */
  fixedBlocks: Record<string, ClassificationBlock>;
  /**
   * 回報錯誤的送出：成功／伺服器錯誤（500）／登入過期（401）／changed（收到時先把那一篇的中文重點換成新的一筆，所以送來的
   * zh_summary_id 對不上，回 409 summary_changed；之後的論文頁回新的那一筆）。
   */
  summaryReport: "ok" | "failed" | "expired" | "changed";
  /** 回報錯誤的送出：設了就等它 resolve 才回（看「送出中…」）。 */
  summaryReportGate: Promise<void> | null;
  /** 收到回報的論文的中文重點區塊（論文 ID → 回報後的）。 */
  reportedBlocks: Record<string, ZhSummaryBlock>;
  /** 問答（Story 5.4；qa-mock.ts）。 */
  qa: QaMockState;
  /** 上傳（Story 6.8；upload-mock.ts）。 */
  upload: UploadMockState;
  /** 論文頁的「我的 PDF」（Story 6.10；my-pdf-mock.ts）。 */
  myPdf: MyPdfMockState;
  /** 收到的請求（依序）。 */
  requests: ApiRequest[];
  /** 沒帶 X-Radar-Expected-Member 的加入、移出、復原、修正分類、回報錯誤（fixtures.ts 在測試結束時要求是空的；ADR-0055）。 */
  writesWithoutExpectedMember: ApiRequest[];
}

/** 成員版資料涵蓋範圍的假計數方塊（Story 3.15；數字是編的）。 */
export const CUBE_FIXTURE: CubeResponse = { rows: cubeFixture.rows, params: cubeFixture.params, snapshot: cubeFixture.snapshot } as CubeResponse;

/**
 * 趨勢頁的假計數方塊（Story 9.3＋9.4）：設計稿 trend.html 內嵌的示範資料換成計數方塊的列（只取篇數；換法寫在檔裡的 _note），
 * 畫面上的數字和設計稿相同。檔裡的 displayNames 只給 scripts/mock-api.mjs 用，這裡不讀。
 */
export const TREND_CUBE_FIXTURE: CubeResponse = {
  rows: trendCubeFixture.rows,
  params: trendCubeFixture.params,
  snapshot: trendCubeFixture.snapshot,
} as CubeResponse;

/** 這個請求是不是從趨勢頁（/trend）發出的：看發出請求的那一頁的網址。 */
function fromTrendPage(route: Route): boolean {
  try {
    return new URL(route.request().frame().url()).pathname === "/trend";
  } catch {
    // 不是從頁面發的（例如 service worker）：當成其他頁。
    return false;
  }
}

/** 加入、移出、復原帶的「這個分頁以為的成員」標頭（小寫：Playwright 給的標頭名稱都是小寫）。 */
export const EXPECTED_MEMBER_HEADER = "x-radar-expected-member";
const MEMBER_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** 帶的預期成員和登入的人比對（ADR-0055）：不同 409、格式不對 400；沒帶或相同是 null（照常）。登入檢查之後才呼叫。 */
function expectedMemberProblem(expected: string | undefined, asker: MemberResponse): [number, string] | null {
  if (expected === undefined) return null;
  if (!MEMBER_ID_PATTERN.test(expected)) return [400, "expected_member_invalid"];
  return expected.toLowerCase() === asker.member_id ? null : [409, "member_changed"];
}

/** 這位成員的文獻庫（沒有就建一個空的）。 */
export function libraryOf(state: ApiMockState, memberId: string): MemberLibrary {
  state.libraries[memberId] ??= { items: [], removed: [] };
  return state.libraries[memberId];
}

const FIRST_MEMBER_ID = "00000000-0000-4000-8000-00000000000a";

export function createApiState(): ApiMockState {
  return {
    member: MEMBERS[0]!,
    mode: "pick_member",
    loginList: MEMBERS,
    login: "ok",
    logout: "ok",
    meFails: false,
    meGate: null,
    loginGate: null,
    logoutGate: null,
    paperGate: null,
    paperByMember: {},
    displayNames: "ok",
    namesGate: null,
    list: "ok",
    listGate: null,
    search: "ok",
    similar: "ok",
    clientConfig: LIST_FIXTURES.clientConfig,
    listRows: LIST_FIXTURES.rows,
    venueNames: {},
    libraries: {
      [FIRST_MEMBER_ID]: {
        items: initialRecords(LIST_FIXTURES.rows.filter((entry) => entry.personal).map((entry) => entry.row.id)),
        removed: [],
      },
    },
    get libraryIds(): string[] {
      return libraryOf(this, FIRST_MEMBER_ID).items.map((record) => record.id);
    },
    set libraryIds(ids: string[]) {
      libraryOf(this, FIRST_MEMBER_ID).items = initialRecords(ids);
    },
    get libraryRemoved(): LibraryRecord[] {
      return [...libraryOf(this, FIRST_MEMBER_ID).removed];
    },
    set libraryRemoved(records: LibraryRecord[]) {
      libraryOf(this, FIRST_MEMBER_ID).removed = [...records];
    },
    libraryClock: 0,
    library: "ok",
    libraryGate: null,
    libraryChange: "ok",
    libraryChangeGate: null,
    cube: "ok",
    cubeGate: null,
    cubeBody: CUBE_FIXTURE,
    classificationFix: "ok",
    classificationFixGate: null,
    fixHistories: {},
    fixedBlocks: {},
    summaryReport: "ok",
    summaryReportGate: null,
    reportedBlocks: {},
    qa: createQaState(),
    upload: createUploadState(),
    myPdf: createMyPdfState(),
    requests: [],
    writesWithoutExpectedMember: [],
  };
}

/** 一個要手動放行的閘門：回傳 [閘門, 放行]。 */
export function gate(): [Promise<void>, () => void] {
  let release = () => {};
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return [promise, release];
}

const TITLES: Record<number, string> = {
  401: "Unauthorized",
  403: "Forbidden",
  400: "Bad Request",
  404: "Not Found",
  409: "Conflict",
  422: "Unprocessable Entity",
  500: "Internal Server Error",
  503: "Service Unavailable",
};
const ERROR_CODES: Record<number, string> = { 401: "not_authenticated", 404: "not_found", 500: "internal_error" };

async function problem(route: Route, status: number, code: string): Promise<void> {
  await route.fulfill({
    status,
    contentType: "application/problem+json",
    body: JSON.stringify({ type: "about:blank", title: TITLES[status], status, code }),
  });
}

async function json(route: Route, value: unknown): Promise<void> {
  await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });
}

/** 一欄送來的 key：字串的清單、不重複、都在顯示名稱裡；不合格是 null。排好順序。 */
function fixKeys(value: unknown, entries: readonly { key: string }[]): string[] | null {
  if (!Array.isArray(value) || value.length === 0 || value.some((key) => typeof key !== "string")) return null;
  const keys = value as string[];
  if (new Set(keys).size !== keys.length || keys.some((key) => !entries.some((entry) => entry.key === key))) return null;
  return [...keys].sort();
}

/** 這一篇現在的修正歷史與分類區塊（修正過就是修正後的）。 */
function fixHistoryOf(state: ApiMockState, id: string): ClassificationFixEntryResponse[] {
  return state.fixHistories[id] ?? PAPER_FIXTURES.papers[id]?.classificationHistory ?? [];
}

/** 送出一次修正（規則見檔頭）；不收回 null。 */
function applyFix(state: ApiMockState, id: string, body: unknown, member: MemberResponse): { classification: ClassificationBlock; history: ClassificationFixEntryResponse[] } | null {
  const block = state.fixedBlocks[id] ?? PAPER_FIXTURES.papers[id]?.page.classification;
  if (block === undefined) return null;
  const sent = (body ?? {}) as { topic?: unknown; method?: unknown; reason?: unknown };
  const topic = fixKeys(sent.topic, PAPER_FIXTURES.displayNames.topics);
  const method = fixKeys(sent.method, PAPER_FIXTURES.displayNames.methods);
  const reason = typeof sent.reason === "string" && sent.reason.trim() !== "" ? sent.reason.trim() : null;
  const current = block.state === "ready" ? block.value : null;
  const same = (keys: string[] | null, field: { keys: string[] } | null | undefined) =>
    keys !== null && field != null && keys.join("|") === [...field.keys].sort().join("|");
  if (topic === null || method === null || (same(topic, current?.topic) && same(method, current?.method))) return null;
  if (reason !== null && [...reason].length > 100) return null;
  const history = [{ fixed_at: "2026-11-21T02:00:00Z", member_name: member.display_name, topic, method, reason }, ...fixHistoryOf(state, id)];
  const latest = new Map<string, ClassificationFixEntryResponse>();
  for (const entry of history) if (!latest.has(entry.member_name)) latest.set(entry.member_name, entry);
  const picks = [...latest.values()];
  const signature = (entry: ClassificationFixEntryResponse) => `${String(entry.topic)}/${String(entry.method)}`;
  const disagree = picks.some((entry) => signature(entry) !== signature(picks[0]!));
  const field = (keys: string[]) => ({ keys, human_verified: true, fix_member_count: picks.length, members_disagree: disagree });
  const classification = {
    state: "ready",
    value: { topic: field(topic), method: field(method), fix_member_count: picks.length },
    provenance: { ...(block.provenance ?? { model: null, generated_at: "2026-11-21T02:00:00Z", input_kind: null }), human_verified: true },
  } as ClassificationBlock;
  state.fixHistories[id] = history;
  state.fixedBlocks[id] = classification;
  return { classification, history };
}

const SUMMARY_FIELDS = ["research_question", "method", "theory", "findings"];

/** 「重新產生」後那一篇的新一筆中文重點（ID 換掉、沒有回報、發現換一句）。 */
export const REGENERATED_FINDINGS = "Fake findings after the summary was regenerated.";

/** 把那一篇的中文重點換成新的一筆（summaryReport: "changed"）。 */
function regenerate(state: ApiMockState, id: string): void {
  const block = state.reportedBlocks[id] ?? PAPER_FIXTURES.papers[id]?.page.zh_summary;
  if (block === undefined || block.state !== "ready" || block.value == null) return;
  const value = { ...block.value, zh_summary_id: `${block.value.zh_summary_id}-regenerated`, findings: REGENERATED_FINDINGS, reported_fields: [] };
  state.reportedBlocks[id] = { ...block, value } as ZhSummaryBlock;
}

/** 送出一次回報（規則見檔頭）；不收回 422 或 409 的原因，收下回新的中文重點區塊。 */
function applyReport(state: ApiMockState, id: string, body: unknown): ZhSummaryBlock | "request_invalid" | "summary_changed" {
  const block = state.reportedBlocks[id] ?? PAPER_FIXTURES.papers[id]?.page.zh_summary;
  if (block === undefined || block.state !== "ready" || block.value == null) return "request_invalid";
  const sent = (body ?? {}) as { zh_summary_id?: unknown; field?: unknown; note?: unknown };
  const note = typeof sent.note === "string" ? sent.note.trim() : "";
  if (typeof sent.zh_summary_id !== "string" || typeof sent.field !== "string" || !SUMMARY_FIELDS.includes(sent.field) || note === "" || [...note].length > 100) {
    return "request_invalid";
  }
  if (sent.zh_summary_id !== block.value.zh_summary_id) return "summary_changed";
  const fields = new Set<string>([...block.value.reported_fields, sent.field]);
  const reported = { ...block, value: { ...block.value, reported_fields: SUMMARY_FIELDS.filter((field) => fields.has(field)) } } as ZhSummaryBlock;
  state.reportedBlocks[id] = reported;
  return reported;
}

/** 放了這個 sessionStorage 的鍵，打開頁面時就不清掉問答說明的記號。 */
export const KEEP_QA_NOTE = "e2e-keep-qa-note";

export async function installApiMock(page: Page, state: ApiMockState): Promise<void> {
  await page.addInitScript((keep) => {
    try {
      if (window.sessionStorage.getItem(keep) === null) window.localStorage.removeItem("research-radar:qa-note-closed");
    } catch {
      // 還沒打開網址的空白頁沒有儲存空間。
    }
  }, KEEP_QA_NOTE);
  page.on("requestfailed", (request) => state.upload.aborted.add(request));
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    let body: unknown;
    try {
      body = request.postDataJSON() as unknown;
    } catch {
      body = request.postData();
    }

    if (method === "GET" && path === "/api/v1/me") {
      state.requests.push({ method, path, body });
      await state.meGate;
      if (state.meFails) return problem(route, 500, "internal_error");
      return state.member === null ? problem(route, 401, "not_authenticated") : json(route, state.member);
    }
    if (path.startsWith("/api/v1/upload") || path === "/api/v1/me/storage" || path.startsWith("/api/v1/pdf-files/") || path.startsWith("/api/v1/manual-entries/")) {
      const asker = state.member;
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      state.requests.push({ method, path, body: method === "PUT" ? null : body });
      if (method !== "GET" && expected === undefined) state.writesWithoutExpectedMember.push({ method, path, body: null });
      const mismatch = asker === null ? null : expectedMemberProblem(expected, asker);
      const addToLibrary = (paperId: string) => {
        if (asker === null) return;
        const library = libraryOf(state, asker.member_id);
        if (library.items.some((record) => record.id === paperId)) return;
        state.libraryClock += 1;
        library.items = insertRecord(library.items, { id: paperId, addedAt: new Date(Date.parse("2026-11-10T00:00:00.000Z") + state.libraryClock * 1000).toISOString() });
      };
      const removeFromLibrary = (paperId: string) => {
        if (asker === null) return;
        const library = libraryOf(state, asker.member_id);
        library.items = library.items.filter((record) => record.id !== paperId);
      };
      const myPdfContext = { asker, mismatch, expected: expected ?? null, uploadItems: state.upload.items, batches: state.upload.batches, addToLibrary, removeFromLibrary, problem };
      if ((await answerMyPdfRequest(route, state.myPdf, myPdfContext)) === true) return undefined;
      if ((await answerUploadRequest(route, state.upload, state.qa.status, asker, mismatch, problem)) === true) return undefined;
    }
    if (path === "/api/v1/me/status" || path === "/api/v1/qa" || path === "/api/v1/qa/history" || path.startsWith("/api/v1/qa/history/")) {
      const asker = state.member;
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      // 記下請求和看要不要先卡住（…Gate）在同一刻：測試看到請求就放開下一次，這一次才真的有卡住。
      state.requests.push({ method, path, body });
      if (method !== "GET" && expected === undefined) state.writesWithoutExpectedMember.push({ method, path, body });
      const mismatch = asker === null ? null : expectedMemberProblem(expected, asker);
      if ((await answerQaRequest(route, state.qa, asker, mismatch, problem)) === true) return undefined;
    }
    if (method === "GET" && path === "/api/v1/auth/fake-login") {
      state.requests.push({ method, path, body });
      const options: FakeLoginOptionsResponse = { mode: state.mode, members: state.mode === "pick_member" ? state.loginList : [] };
      return json(route, options);
    }
    if (method === "POST" && path === "/api/v1/auth/fake-login") {
      state.requests.push({ method, path, body });
      await state.loginGate;
      if (state.login === "failed") return problem(route, 500, "internal_error");
      const sent = (body ?? {}) as FakeLoginBody;
      const member =
        state.mode === "access_admin" ? MEMBERS[0] : MEMBERS.find((candidate) => candidate.member_id === sent.member_id);
      if (state.login === "denied" || member === undefined) return problem(route, 403, "login_rejected");
      state.member = member;
      const next = typeof sent.next === "string" && sent.next.startsWith("/") && !sent.next.startsWith("//") ? sent.next : "/";
      const result: FakeLoginResultResponse = { next };
      return json(route, result);
    }
    if (method === "GET" && path === "/api/v1/display-names") {
      state.requests.push({ method, path, body });
      if (state.namesGate !== null) await state.namesGate;
      if (state.member === null || state.displayNames === "expired") return problem(route, 401, "not_authenticated");
      if (state.displayNames === "failed") return problem(route, 500, "internal_error");
      return json(route, PAPER_FIXTURES.displayNames);
    }
    if (method === "GET" && path === "/api/v1/client-config") {
      state.requests.push({ method, path, body });
      if (state.member === null) return problem(route, 401, "not_authenticated");
      return json(route, state.clientConfig);
    }
    if (method === "GET" && path === "/api/v1/cube") {
      state.requests.push({ method, path, body });
      const asker = state.member;
      await state.cubeGate;
      if (asker === null || state.cube === "expired") return problem(route, 401, "not_authenticated");
      if (state.cube === "failed") return problem(route, 500, "internal_error");
      return json(route, state.cubeBody === CUBE_FIXTURE && fromTrendPage(route) ? TREND_CUBE_FIXTURE : state.cubeBody);
    }
    if (method === "GET" && path === "/api/v1/papers") {
      state.requests.push({ method, path: `${path}${url.search}`, body });
      // 接到請求時就照這時登入的那一位、這時的文獻庫算好回應（伺服器在這時讀資料庫）；閘門只延遲送出（審查 G2、G3）。
      const asker = state.member;
      const mine = asker === null ? [] : libraryOf(state, asker.member_id).items.map((record) => record.id);
      const similarTo = url.searchParams.get("similar_to");
      const similarMissing = similarTo !== null && !knownSimilarAnchor(state.listRows, similarTo);
      const filtered = filterListRows(state.listRows, url.searchParams, mine);
      const rows = filtered !== null && similarTo !== null && state.similar === "none" ? [] : filtered;
      const pageSize = LIST_FIXTURES.clientConfig.paper_list_page_size;
      const page = rows === null ? null : listPage(rows, url.searchParams.get("cursor"), pageSize, LIST_FIXTURES.snapshot);
      const answer = page === null ? null : { ...page, items: page.items.map((row) => ({ ...row, in_my_library: mine.includes(row.id) })) };
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      await state.listGate;
      if (asker === null || state.list === "expired") return problem(route, 401, "not_authenticated");
      const mismatch = expectedMemberProblem(expected, asker);
      if (mismatch !== null) return problem(route, ...mismatch);
      if (state.list === "failed") return problem(route, 500, "internal_error");
      if (answer === null) return problem(route, 422, "request_invalid");
      if (similarMissing) return problem(route, 404, "not_found");
      if (url.searchParams.has("q") && state.search === "quota") return problem(route, 503, "search_quota_exhausted");
      if (url.searchParams.has("q") && state.search === "unavailable") return problem(route, 503, "search_embedding_unavailable");
      return json(route, answer);
    }
    if (method === "GET" && path === "/api/v1/library") {
      state.requests.push({ method, path: `${path}${url.search}`, body });
      // 同上：接到請求時就照這時的成員與文獻庫算好（審查 G2）。
      const asker = state.member;
      const answer =
        asker === null
          ? null
          : libraryAnswer(state, libraryOf(state, asker.member_id).items, url.searchParams);
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      await state.libraryGate;
      if (asker === null || answer === null || state.library === "expired") return problem(route, 401, "not_authenticated");
      const mismatch = expectedMemberProblem(expected, asker);
      if (mismatch !== null) return problem(route, ...mismatch);
      if (state.library === "failed") return problem(route, 500, "internal_error");
      return json(route, answer);
    }
    const libraryMatch = /^\/api\/v1\/library\/([^/]+)(\/restore)?$/.exec(path);
    if (libraryMatch !== null && (method === "PUT" || method === "DELETE" || (method === "POST" && libraryMatch[2] !== undefined))) {
      state.requests.push({ method, path, body });
      // 請求是誰送的，看接到時的 cookie（審查 G2）；閘門放行後才寫（看送出中）。
      const asker = state.member;
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      if (expected === undefined) state.writesWithoutExpectedMember.push({ method, path, body });
      await state.libraryChangeGate;
      if (asker === null || state.libraryChange === "expired") return problem(route, 401, "not_authenticated");
      // 和後端一樣：登入檢查之後、寫入之前比對（ADR-0055）。
      const mismatch = expectedMemberProblem(expected, asker);
      if (mismatch !== null) return problem(route, ...mismatch);
      if (state.libraryChange === "failed") return problem(route, 500, "internal_error");
      const id = decodeURIComponent(libraryMatch[1]!);
      if (libraryItem(state.listRows, id) === undefined) return problem(route, 404, "not_found");
      const library = libraryOf(state, asker.member_id);
      const current = library.items.find((record) => record.id === id);
      const respond = (record: LibraryRecord) => json(route, libraryItem(state.listRows, id, record.addedAt));
      if (method === "PUT") {
        if (current !== undefined) return respond(current);
        state.libraryClock += 1;
        const added = { id, addedAt: new Date(Date.parse("2026-11-10T00:00:00.000Z") + state.libraryClock * 1000).toISOString() };
        library.items = insertRecord(library.items, added);
        return respond(added);
      }
      if (method === "DELETE") {
        if (current === undefined) return problem(route, 404, "not_found");
        // 有自己的 PDF、或是自己手填的書目：不移出（Story 6.7；測試設了 myPdf 才會有）。
        const refusal = removeRefusal(state.myPdf, id);
        if (refusal !== null) return problem(route, 409, refusal);
        library.items = library.items.filter((record) => record !== current);
        library.removed = [...library.removed, current];
        // 回移出前的那一筆，只有 in_my_library 是 false（和後端一樣，ADR-0053 更新 2026-11-21）。
        const removed = libraryItem(state.listRows, id, current.addedAt)!;
        return json(route, { ...removed, paper: { ...removed.paper, in_my_library: false } });
      }
      // 復原（ADR-0049）：已經在文獻庫 → 回現在那一筆、不動封存；不在 → 用最新一筆封存、寫回原本的加入時間。
      if (current !== undefined) return respond(current);
      const latest = library.removed.findLastIndex((record) => record.id === id);
      if (latest < 0) return problem(route, 404, "not_found");
      const record = library.removed[latest]!;
      library.removed = library.removed.filter((_, index) => index !== latest);
      library.items = insertRecord(library.items, record);
      return respond(record);
    }
    const fixMatch = /^\/api\/v1\/papers\/([^/]+)\/classification-fixes$/.exec(path);
    if (fixMatch !== null && (method === "GET" || method === "POST")) {
      state.requests.push({ method, path, body });
      const asker = state.member;
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      const id = decodeURIComponent(fixMatch[1]!);
      if (method === "GET") {
        if (asker === null) return problem(route, 401, "not_authenticated");
        const mismatch = expectedMemberProblem(expected, asker);
        if (mismatch !== null) return problem(route, ...mismatch);
        const entry = PAPER_FIXTURES.papers[id];
        if (entry === undefined) return problem(route, 404, "not_found");
        return json(route, { classification: state.fixedBlocks[id] ?? entry.page.classification, history: fixHistoryOf(state, id) });
      }
      if (expected === undefined) state.writesWithoutExpectedMember.push({ method, path, body });
      await state.classificationFixGate;
      if (asker === null || state.classificationFix === "expired") return problem(route, 401, "not_authenticated");
      const mismatch = expectedMemberProblem(expected, asker);
      if (mismatch !== null) return problem(route, ...mismatch);
      if (state.classificationFix === "failed") return problem(route, 500, "internal_error");
      if (PAPER_FIXTURES.papers[id] === undefined) return problem(route, 404, "not_found");
      const fixed = applyFix(state, id, body, asker);
      return fixed === null ? problem(route, 422, "request_invalid") : json(route, fixed);
    }
    const reportMatch = /^\/api\/v1\/papers\/([^/]+)\/summary-reports$/.exec(path);
    if (reportMatch !== null && method === "POST") {
      state.requests.push({ method, path, body });
      const asker = state.member;
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      const id = decodeURIComponent(reportMatch[1]!);
      if (expected === undefined) state.writesWithoutExpectedMember.push({ method, path, body });
      await state.summaryReportGate;
      if (asker === null || state.summaryReport === "expired") return problem(route, 401, "not_authenticated");
      const mismatch = expectedMemberProblem(expected, asker);
      if (mismatch !== null) return problem(route, ...mismatch);
      if (state.summaryReport === "failed") return problem(route, 500, "internal_error");
      if (PAPER_FIXTURES.papers[id] === undefined) return problem(route, 404, "not_found");
      if (state.summaryReport === "changed") regenerate(state, id);
      const reported = applyReport(state, id, body);
      if (reported === "request_invalid") return problem(route, 422, reported);
      if (reported === "summary_changed") return problem(route, 409, reported);
      return json(route, { zh_summary: reported });
    }
    const qaPaper = method === "GET" && path.startsWith("/api/v1/papers/") ? qaPaperPage(path.slice("/api/v1/papers/".length), paperPage("normal")) : undefined;
    if (qaPaper !== undefined) {
      state.requests.push({ method, path, body });
      const asker = state.member;
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      await state.paperGate;
      if (asker === null) return problem(route, 401, "not_authenticated");
      const mismatch = expectedMemberProblem(expected, asker);
      if (mismatch !== null) return problem(route, ...mismatch);
      if (state.qa.missingPapers.includes(qaPaper.paper.id)) return problem(route, 404, "not_found");
      return json(route, qaPaper);
    }
    if (method === "GET" && path.startsWith("/api/v1/papers/")) {
      state.requests.push({ method, path, body });
      // 接到請求時就記下是誰、這時的文獻庫（審查 G2）。
      const asker = state.member;
      const library = asker === null ? [] : [...libraryOf(state, asker.member_id).items];
      const expected = (await request.allHeaders())[EXPECTED_MEMBER_HEADER];
      await state.paperGate;
      if (asker === null) return problem(route, 401, "not_authenticated");
      const mismatch = expectedMemberProblem(expected, asker);
      if (mismatch !== null) return problem(route, ...mismatch);
      // 刪掉了的手填書目（Story 6.10；測試刪了才有）：那一篇不存在了。
      if (state.myPdf.deletedEntries.includes(decodeURIComponent(path.slice("/api/v1/papers/".length)))) return problem(route, 404, "not_found");
      const own = state.paperByMember[asker.member_id];
      if (own !== undefined) return json(route, own);
      const mine = (page: PaperPageResponse) => ({
        ...withMyPdf(state.myPdf, page),
        classification: state.fixedBlocks[page.paper.id] ?? page.classification,
        zh_summary: state.reportedBlocks[page.paper.id] ?? page.zh_summary,
        in_my_library: library.some((record) => record.id === page.paper.id),
      });
      let id = decodeURIComponent(path.slice("/api/v1/papers/".length));
      const error = PAPER_FIXTURES.errors[id];
      if (error !== undefined) return problem(route, error.status, ERROR_CODES[error.status] ?? "internal_error");
      id = PAPER_FIXTURES.slow[id]?.of ?? id;
      const entry = PAPER_FIXTURES.papers[id];
      return entry === undefined ? problem(route, 404, "not_found") : json(route, mine(entry.page));
    }
    if (method === "POST" && path === "/api/v1/auth/logout") {
      state.requests.push({ method, path, body });
      await state.logoutGate;
      if (state.logout === "failed") return problem(route, 500, "internal_error");
      state.member = null;
      return route.fulfill({ status: 204 });
    }
    return route.fallback();
  });
}
