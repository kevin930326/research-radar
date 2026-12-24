// 資料來源層的函式清單（AD-21、ADR-0010）：成員版（api）與示範站（static）兩種實作都要滿足它。
// 頁面與元件只能 import 入口（datasource/index.ts）與這個檔。
import type {
  AddedVia,
  AiBlockState,
  ClassificationFixBody,
  ClassificationFixesResponse,
  ClientConfig,
  CubeResponse,
  DisplayNames,
  LibraryItemResponse,
  LibraryPageResponse,
  ListPapersParams,
  MemberResponse,
  PaperListResponse,
  PaperPageResponse,
  PaperRow,
  Provenance,
  SnapshotRef,
  SummaryReportBody,
  ZhSummaryBlock,
} from "../generated/model";
import type { qa } from "./api/qa";
import type { uploads } from "./api/uploads";

/** 這份建置是哪一個站：成員版或示範站。 */
export type SiteKind = "member" | "demo";

/** 登入的成員（`GET /api/v1/me`）：ID 與顯示名稱，不含 email。 */
export type Member = MemberResponse;

/**
 * 按「用 Google 帳號登入」之後的結果（Story 3.5）：
 * - `signedIn`：登入成功，`next` 是後端確認過的站內路徑。
 * - `denied`：後端回 `login_rejected`（帳號不在實驗室的名單裡）。
 * - `failed`：其他任何失敗（網路、伺服器錯誤、假登入沒開）。
 */
export type LoginOutcome = { kind: "signedIn"; next: string } | { kind: "denied" } | { kind: "failed" };

/** 登入、登出、我是誰（只有成員版有；示範站沒有後端，是 null）。 */
export interface MemberSession {
  /** 目前登入的成員；沒登入或登入過期（401）回 null，其他錯誤丟出例外。 */
  me(): Promise<Member | null>;
  /**
   * 登入（開發與試用期間是假登入，ADR-0046）。`memberId` 只在開發環境（可以選人）有用：
   * 沒給就用假登入清單的第一位。`next` 是登入後要回去的站內路徑。不丟例外。
   */
  logIn(request: { memberId?: string; next?: string }): Promise<LoginOutcome>;
  /** 登出；沒有成功時丟出例外。 */
  logOut(): Promise<void>;
}

/** 論文頁的資料（`GET /api/v1/papers/{id}`）：書目、目前的摘要、三個 AI 區塊、全文連結、快照。 */
export type PaperPage = PaperPageResponse;
export type { ClassificationFixBody, SummaryReportBody };

/** 期刊、主題、方法的顯示名稱（`GET /api/v1/display-names`）。 */
export type { DisplayNames };

/**
 * 成員專屬的讀取（論文頁、找論文清單、我的文獻庫清單）讀到的資料是用誰的身分讀的：讀取時帶的「這個分頁以為的成員」
 * （`X-Radar-Expected-Member`），後端比對過和 session 的成員相同才回（ADR-0055）。沒帶就是 undefined（沒有比對）。
 * 畫面上的寫入用它當預期成員：標頭＝這份資料的主人，不是「路由現在認定的人」。
 */
export type ReadAs = string | undefined;

/**
 * 讀一篇論文的結果（Story 3.8）：
 * - `found`：讀到了；`readAs` 見 ReadAs。
 * - `notFound`：看不到、不存在（後端回同一個 404，分不出來）。
 * - `signedOut`：沒登入或登入過期（401）。
 * - `memberChanged`：帶的預期成員和現在登入的人不同（409 `member_changed`，另一個分頁換了人），後端沒回資料（ADR-0055）。
 * 其他錯誤（網路、伺服器錯誤、回應看不懂）丟出例外，畫面顯示「載入失敗」。
 */
export type PaperResult =
  | { kind: "found"; page: PaperPage; readAs?: ReadAs }
  | { kind: "notFound" }
  | { kind: "signedOut" }
  | { kind: "memberChanged" };

/**
 * 讀顯示名稱的結果（Story 3.8）：
 * - `found`：讀到了。
 * - `signedOut`：沒登入或登入過期（401），和論文的 401 一樣回登入頁。
 * 其他錯誤丟出例外，畫面只有分類那一行顯示「沒有載入成功」與「重試」。
 */
export type DisplayNamesResult = { kind: "found"; names: DisplayNames } | { kind: "signedOut" };

/** 前端要用的設定值（`GET /api/v1/client-config`）：時區、文獻庫與找論文一頁的篇數。 */
export type { ClientConfig };

/** 讀設定值的結果（Story 3.14）：401 回 `signedOut`（回登入頁），其他錯誤丟出例外。 */
export type ClientConfigResult = { kind: "found"; config: ClientConfig } | { kind: "signedOut" };

/**
 * 計數方塊（Story 3.15、AD-19）：每本期刊每一年的 `total` 與 `with_abstract` 篇數、規則的設定值、快照。
 * 成員版是 `GET /api/v1/cube`，示範站是 `preview/<匯出編號>/cube.json`，形狀相同。比例由 `web/src/stats/` 算。
 */
export type Cube = CubeResponse;

/** 讀計數方塊的結果：401 回 `signedOut`（回登入頁），其他錯誤丟出例外。 */
export type CubeResult = { kind: "found"; cube: Cube } | { kind: "signedOut" };

/** 找論文的篩選條件（`GET /api/v1/papers` 的參數，不含 cursor：cursor 由資料來源層自己接）。 */
export type PaperListFilters = Omit<ListPapersParams, "cursor">;

/**
 * 找論文的清單：API 的回應形狀（要顯示的論文、下一頁的 cursor、符合條件的總篇數、快照），
 * 加上 `pending`：已經讀到、但超過要求的篇數而沒放進 `items` 的論文（一頁的篇數和要求的篇數不一樣時，
 * 例如起始狀態只要 3 篇）。下一次「再載入」先用 `pending`，用完才照 `next_cursor` 讀下一頁。
 */
export interface PaperList extends PaperListResponse {
  pending: PaperRow[];
}

/**
 * 列出論文的結果（Story 3.14）：
 * - `found`：讀到了（`items` 最多到要求的篇數，多讀到的放在 `pending`）；`readAs` 見 ReadAs。
 * - `signedOut`：沒登入或登入過期（401）。
 * - `memberChanged`：帶的預期成員和現在登入的人不同（409，ADR-0055）。
 * - `notFound`：只在這次請求帶了 `similar_to`（找相似論文，Story 4.3）時：那一篇不存在、看不到或被排除（404 `not_found`，ADR-0002）。
 * 條件不合法（422 `request_invalid`，ADR-0047）、沒帶 `similar_to` 的 404 與其他錯誤丟出例外，
 * 畫面顯示 State Patterns「12. 找論文」的「錯誤」（「沒有載入成功」＋「重新整理」）。
 */
export type PaperListResult =
  | { kind: "found"; list: PaperList; readAs?: ReadAs }
  | { kind: "signedOut" }
  | { kind: "memberChanged" }
  | { kind: "notFound" };

/** 論文頁與找論文用的讀取函式（只有成員版有；示範站的論文頁與論文清單在 DemoPaperSource）。 */
export interface PaperSource {
  /** 讀一篇論文。`paperId` 由呼叫端先確認是 UUID。給了 `expectedMemberId` 就帶上預期成員的標頭（ADR-0055）。 */
  paper(paperId: string, expectedMemberId?: string): Promise<PaperResult>;
  /** 顯示名稱；401 回 `signedOut`，其他沒有成功時丟出例外。 */
  displayNames(): Promise<DisplayNamesResult>;
  /** 設定值；401 回 `signedOut`，其他沒有成功時丟出例外。 */
  clientConfig(): Promise<ClientConfigResult>;
  /**
   * 依條件列出論文，一頁一頁往下讀，直到有 `limit` 篇或沒有下一頁（AD-21：網址只記目前顯示幾篇，
   * 重新整理時一次拿回來）。給了 `previous`（同一組條件上一次拿到的清單）就從它的下一頁接著讀（「再載入」）。
   * 總篇數與快照用最後一次回應的。每一頁都帶 `expectedMemberId`（給了的話；ADR-0055）。
   */
  list(filters: PaperListFilters, limit: number, previous?: PaperList | null, expectedMemberId?: string): Promise<PaperListResult>;
  /** 計數方塊（資料涵蓋範圍，Story 3.15）；401 回 `signedOut`，其他沒有成功時丟出例外。 */
  cube(): Promise<CubeResult>;
  /** 一篇論文的分類區塊與修正歷史（Story 3.11）。給了 `expectedMemberId` 就帶上預期成員的標頭（ADR-0055）。 */
  classificationFixes(paperId: string, expectedMemberId?: string): Promise<ClassificationFixesResult>;
  /**
   * 修正一篇論文的分類（Story 3.11）：主題與方法一次送、理由選填。`expectedMemberId` 是畫面上那份論文頁資料的 `readAs`
   * （ADR-0055），畫面一律經 useClassificationFix 送，一定會帶。
   */
  fixClassification(paperId: string, body: ClassificationFixBody, expectedMemberId?: string): Promise<ClassificationFixResult>;
  /**
   * 回報一篇論文的中文重點錯誤（Story 3.12）：畫面上看到的那一筆中文重點（`zh_summary_id`）＋欄位＋說明。`expectedMemberId` 同 fixClassification（畫面一律經
   * useSummaryReport 送，一定會帶）。
   */
  reportSummary(paperId: string, body: SummaryReportBody, expectedMemberId?: string): Promise<SummaryReportResult>;
}

/** 一篇論文的分類區塊（照目前的有效值）與修正歷史（新的在前，只有姓名；Story 3.11）。 */
export type ClassificationFixes = ClassificationFixesResponse;

/**
 * 讀修正歷史的結果：`found`（`readAs` 見 ReadAs）／`notFound`（看不到、不存在）／`signedOut`（401）／
 * `memberChanged`（409 `member_changed`，ADR-0055）。其他錯誤丟出例外。
 */
export type ClassificationFixesResult =
  | { kind: "found"; fixes: ClassificationFixes; readAs?: ReadAs }
  | { kind: "notFound" }
  | { kind: "signedOut" }
  | { kind: "memberChanged" };

/**
 * 送出修正的結果：
 * - `done`：寫好了，`fixes` 是修正後的分類區塊與歷史。
 * - `rejected`：後端不收（422：不是分類表的 key、和目前一樣、理由太長等），什麼都沒寫。
 * - `notFound`／`signedOut`／`memberChanged`：同讀取（409 時後端什麼都沒寫）。
 * 其他錯誤（網路、伺服器錯誤）丟出例外。
 */
export type ClassificationFixResult =
  | { kind: "done"; fixes: ClassificationFixes }
  | { kind: "rejected" }
  | { kind: "notFound" }
  | { kind: "signedOut" }
  | { kind: "memberChanged" };

/**
 * 送出回報的結果：
 * - `done`：寫好了，`zhSummary` 是回報後的中文重點區塊（`reported_fields` 多了這一欄）。
 * - `rejected`：後端不收（422：不是四欄之一、說明沒寫或太長、有不收的字元、中文重點不是 ready 等），什麼都沒寫。
 * - `summaryChanged`：送出的 `zh_summary_id` 已經不是現在有效的那一筆（409 `summary_changed`，送出前重新產生了；
 *   ADR-0064），什麼都沒寫。和換了人的 `memberChanged` 不同。
 * - `notFound`／`signedOut`／`memberChanged`：同修正分類（409 時後端什麼都沒寫）。
 * 其他錯誤（網路、伺服器錯誤）丟出例外。
 */
export type SummaryReportResult =
  | { kind: "done"; zhSummary: ZhSummaryBlock }
  | { kind: "rejected" }
  | { kind: "summaryChanged" }
  | { kind: "notFound" }
  | { kind: "signedOut" }
  | { kind: "memberChanged" };

/**
 * 我的文獻庫的清單（`GET /api/v1/library`，Story 3.16）：API 的回應形狀（這一頁的筆、下一頁的 cursor、總篇數），
 * 加上 `pending`：已經讀到、但超過要求的篇數而沒放進 `items` 的筆（同 `PaperList`）。
 */
export interface LibraryList extends LibraryPageResponse {
  pending: LibraryItemResponse[];
}

/** 文獻庫的一筆（論文列、怎麼加入的、加入時間、有沒有自己的 PDF、是不是自己手填的書目）。 */
export type LibraryItem = LibraryItemResponse;

/**
 * 我的文獻庫的篩選（Story 6.11；名稱和網址、`GET /api/v1/library` 的參數相同）。省略的欄位是不篩：
 * `added_via` 一次選一個（我上傳的、別人分享的、我自己加入的）；`has_my_pdf`、`out_of_scope` 是兩個獨立的開關，只有打開（true）。
 */
export interface LibraryFilters {
  added_via?: AddedVia;
  has_my_pdf?: true;
  out_of_scope?: true;
}

/**
 * 列出我的文獻庫的結果：`found`（`items` 最多到要求的篇數；`readAs` 見 ReadAs）／`signedOut`（401）／
 * `memberChanged`（帶的預期成員和現在登入的人不同，409，ADR-0055）。
 * 其他錯誤丟出例外，畫面顯示 State Patterns「13. 我的文獻庫」的「錯誤」。
 */
export type LibraryListResult = { kind: "found"; list: LibraryList; readAs?: ReadAs } | { kind: "signedOut" } | { kind: "memberChanged" };

/**
 * 加入、移出、復原一篇的結果（Story 3.16 的三個端點）：
 * - `done`：成功，`item` 是後端回的那一筆（加入、復原是現在那一筆；移出是移出前那一筆）。
 * - `notFound`：看不到、不存在、不在文獻庫、沒有可以復原的（後端回同一個 404）。
 * - `signedOut`：沒登入或登入過期（401）。
 * - `memberChanged`：帶了「這個分頁以為的成員」，後端說和現在登入的人不同（409 `member_changed`，另一個分頁換了人），
 *   什麼都沒寫（ADR-0055）。
 * - `refused`：移出被拒（有自己的 PDF、或是自己手填的書目；Story 6.7），什麼都沒改。
 * 其他錯誤（網路、伺服器錯誤）丟出例外。
 */
export type LibraryChangeResult =
  | { kind: "done"; item: LibraryItem }
  | { kind: "notFound" }
  | { kind: "signedOut" }
  | { kind: "memberChanged" }
  | { kind: "refused"; reason: LibraryRemoveRefusal };

/**
 * 移出被拒的原因（Story 6.7 的 409；State Patterns「8. 論文頁」最後兩列）：這篇有自己上傳的 PDF（`library_item_has_pdf`）、
 * 這篇是自己手填的書目（`library_item_manual_entry`）。
 */
export type LibraryRemoveRefusal = "hasPdf" | "manualEntry";

/**
 * 我的文獻庫（只有成員版有；示範站沒有文獻庫）。
 * 加入、移出、復原的 `expectedMemberId`：畫面上那份資料是用誰的身分讀的（資料的 `readAs`），放進請求標頭；
 * 和現在登入的人不同時後端不寫、回 `memberChanged`（ADR-0055）。畫面一律經 useLibraryChange 送，一定會帶。
 */
export interface LibrarySource {
  /**
   * 依加入時間新到舊列出，一頁一頁往下讀到有 `limit` 篇或沒有下一頁；給了 `previous` 就接著讀（「再載入」）。
   * 每一頁都帶 `expectedMemberId`（給了的話；ADR-0055）。`filters`：篩選（Story 6.11；沒給是全部，請求和以前一樣）；
   * `previous` 要是同一組篩選讀的。
   */
  list(limit: number, previous?: LibraryList | null, expectedMemberId?: string, filters?: LibraryFilters): Promise<LibraryListResult>;
  /** 加入（冪等：已經在了回原本那一筆）。`paperId` 由呼叫端先確認是 UUID。 */
  add(paperId: string, expectedMemberId?: string): Promise<LibraryChangeResult>;
  /** 移出。 */
  remove(paperId: string, expectedMemberId?: string): Promise<LibraryChangeResult>;
  /** 復原剛移出的那一篇（回到原本那一筆）。 */
  restore(paperId: string, expectedMemberId?: string): Promise<LibraryChangeResult>;
}

/** 問答的讀寫（Story 5.4）。只有成員版一種實作，不另外寫 interface：型別就是 api/qa.ts 匯出的那一組函式。 */
export type QaSource = typeof qa;
export type { MemberStatusResult, QaAskResult } from "./api/qa";
export type { QaProgress } from "./api/qa-stream";

/** 上傳頁與導覽列的上傳進度（Story 6.8）。只有成員版一種實作，不另外寫 interface（同 QaSource）。 */
export type UploadSource = typeof uploads;
export type { SendResult, UploadRead, UploadWrite } from "./api/uploads";

/**
 * 示範站論文清單的一列（Story 3.14 示範站；`preview/<匯出編號>/papers-index.json` 第 i 個值＋`titles.json` 第 i 個標題，
 * demo-openapi.json 的 `DemoPapersIndex`、`DemoTitles`）。欄位照匯出的原樣，只把來歷的位置換成來歷本身。
 */
export interface DemoPaperRow {
  id: string;
  title: string;
  doi: string | null;
  /** DOI 的連結（`https://doi.org/…`，資料來源層照後端的規則從 DOI 組出來）；沒有 DOI 是 null。 */
  doiUrl: string | null;
  /** 期刊代號（taxonomy.json 的 key）。 */
  journal: string | null;
  year: number | null;
  /** 分類區塊的狀態；摘要來源不允許公開的論文是 null（沒有標籤）。 */
  classificationState: AiBlockState | null;
  /** 分類的來歷（AI 標章）；沒有來歷是 null。 */
  classificationProvenance: Provenance | null;
  /** 有效分類的代號；沒有值是 null。 */
  topics: string[] | null;
  methods: string[] | null;
  hasAbstract: boolean;
  hasFullContent: boolean;
  isNewThisWeek: boolean;
}

/** 示範站論文清單要用的全部資料：快照、匯出編號、一頁幾篇、顯示名稱，與每一篇（照匯出的列順序）。 */
/** 示範站 `preview/manifest.json` 裡論文清單要用的部分（快照、匯出編號、一次顯示幾篇、列出的檔）。 */
export interface DemoManifest {
  snapshot: SnapshotRef;
  exportId: string;
  /** manifest 的 `client_config.paper_list_page_size`（一次顯示幾篇；AD-21：前端不另外寫一份）。 */
  pageSize: number;
  /** manifest 列出的檔（相對於 `preview/` 的路徑）。 */
  files: readonly string[];
  /** manifest 的 `summary`：篇數、有摘要、有完整內容（資料涵蓋範圍，Story 3.15）、本週新增（首頁，Story 13.1）。 */
  summary: {
    paperCount: number;
    withAbstractCount: number;
    fullContentCount: number;
    newThisWeekCount: number;
    /** 最早與最晚的出版年（首頁的時間軸與「2016 年至今」）；沒有任何一篇有年份時兩個都是 null。 */
    firstYear: number | null;
    lastYear: number | null;
  };
}

/** 示範站首頁的一本期刊＝星系的一條旋臂（`home.json`，Story 13.1）。 */
export interface DemoHomeJournal {
  key: string;
  /** 旋臂旁邊與標記上寫的簡稱。 */
  shortName: string;
  name: string;
}

/** 示範站首頁要用的 `home.json`（檢查過）：全部追蹤中的期刊，陣列的順序就是旋臂的順序。發現卡現在固定沒有，不讀。 */
export interface DemoHome {
  /** 這份清單是哪一次匯出的：星系的期刊存的是清單裡的位置，配到別次的清單會變成別本期刊。 */
  exportId: string;
  journals: DemoHomeJournal[];
}

/** 示範站首頁星系的 `galaxy.json`（檢查過）：一欄一個陣列，第 i 個值是同一篇，列順序和 `titles.json` 相同。 */
export interface DemoGalaxy {
  /** 是哪一次匯出的：標題要和它同一次匯出才可以配上去。 */
  exportId: string;
  year: (number | null)[];
  hasAbstract: boolean[];
  /** 累計被引用次數；沒有資料是 null。 */
  citedByCount: (number | null)[];
  /** 這一篇的期刊在 `DemoHome.journals` 裡的位置；沒對到追蹤的期刊是 null。 */
  journal: (number | null)[];
}

/** 示範站首頁指到星星時要用的 `titles.json`（檢查過）：第 i 個值和 `DemoGalaxy` 的第 i 顆星是同一篇。 */
export interface DemoTitles {
  exportId: string;
  id: string[];
  /** 可能是空字串（來源沒有標題）。 */
  title: string[];
}

/** 示範站資料涵蓋範圍要用的資料（Story 3.15）：`cube.json` 與 `taxonomy.json`（期刊的顯示名稱）。 */
export interface DemoCoverage {
  cube: Cube;
  names: DisplayNames;
}

export interface DemoPaperIndex {
  snapshot: SnapshotRef;
  exportId: string;
  /** manifest 的 `client_config.paper_list_page_size`（一次顯示幾篇；AD-21：前端不另外寫一份）。 */
  pageSize: number;
  names: DisplayNames;
  rows: DemoPaperRow[];
}

/**
 * 示範站論文頁是哪一種（Story 3.9；EXPERIENCE.md 畫面 8 的三種示範站版本，Kevin 2026-11-25 決定用 `demo_eligible` 分）：
 * - `full`：有完整內容（分片裡有 `full`）。
 * - `noAbstract`：示範站可用（`demo_eligible`）但沒有摘要。
 * - `biblioOnly`：示範站不可用（授權不允許轉載），只有書目與分類。
 * - `withheld`：示範站可用、有摘要，卻沒有完整內容（摘要來源不允許公開，ADR-0052 第 8 點）。設計稿與 EXPERIENCE.md
 *   沒有這一種：書目與分類之後什麼都不放（列給 Kevin）。
 */
export type DemoPaperKind = "full" | "noAbstract" | "biblioOnly" | "withheld";

/**
 * 示範站的一篇論文（`preview/<匯出編號>/papers/NNN.json` 裡的一篇，檢查過）。
 * `page` 是成員版論文頁的形狀，給共用的論文頁元件用：成員版才有的欄位填「沒有」（沒有人修正、沒有人回報、
 * 不在文獻庫、追蹤範圍內），示範站沒有的區塊照 `kind` 填狀態（見 static/preview.ts 的 demoPaperPage）。
 */
export interface DemoPaper {
  kind: DemoPaperKind;
  /** 索引的「有沒有摘要」（摘要不公開的論文也可能是 true）。 */
  hasAbstract: boolean;
  page: PaperPageResponse;
}

/** 示範站的論文清單與論文頁（只有示範站有；讀 `preview/` 的靜態檔，篩選在瀏覽器裡做）。 */
export interface DemoPaperSource {
  /** 讀 manifest（資料截至哪一天先用它顯示）；讀不到或形狀不對就丟出例外。 */
  manifest(): Promise<DemoManifest>;
  /** 讀 manifest 指到的分類表、索引、標題；任何一個讀不到、形狀不對、和 manifest 不是同一次匯出就丟出例外。 */
  index(manifest: DemoManifest): Promise<DemoPaperIndex>;
  /**
   * 讀一篇論文（Story 3.9）：在索引裡找到這一篇的位置，讀它所在的分片（每 200 篇一個）。
   * 索引裡沒有這一篇回 null（找不到這一頁）；分片讀不到、形狀不對、和 manifest 不是同一次匯出就丟出例外。
   */
  paper(manifest: DemoManifest, index: DemoPaperIndex, paperId: string): Promise<DemoPaper | null>;
  /** 讀 manifest 指到的計數方塊與分類表（Story 3.15）；讀不到、形狀不對、和 manifest 不是同一次匯出就丟出例外。 */
  coverage(manifest: DemoManifest): Promise<DemoCoverage>;
  /** 首頁（Story 13.4）的期刊清單、星系、標題：讀不到、形狀不對、和 manifest 不是同一次匯出就丟出例外。 */
  home(manifest: DemoManifest): Promise<DemoHome>;
  galaxy(manifest: DemoManifest, home: DemoHome): Promise<DemoGalaxy>;
  titles(manifest: DemoManifest): Promise<DemoTitles>;
}

export interface DataSource {
  siteKind(): SiteKind;
  /** 成員版的登入狀態；示範站是 null（示範站的後端功能不存在，State Patterns「全站共用」）。 */
  session: MemberSession | null;
  /** 成員版的論文頁與找論文；示範站是 null（示範站的論文頁與清單讀 `demoPapers`）。 */
  papers: PaperSource | null;
  /** 我的文獻庫（Story 3.17）；示範站沒有，是 null。 */
  library: LibrarySource | null;
  /** 問答（Story 5.4）；示範站沒有，是 null。 */
  qa: QaSource | null;
  /** 上傳（Story 6.8）；示範站沒有，是 null。 */
  uploads: UploadSource | null;
  /** 示範站的論文清單（Story 3.14 示範站）與論文頁（Story 3.9）；成員版沒有（篇數連結開找論文），是 null。 */
  demoPapers: DemoPaperSource | null;
}
