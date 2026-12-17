// e2e 用的問答替身（Story 5.4）：`/api/v1/me/status`、`POST /api/v1/qa` 與問答用到的論文（fixtures/qa.json）。api-mock.ts 先問這裡，
// 不是問答的路徑回 undefined、照原本的處理。規則照後端 entrypoints/api/qa.py：登入與預期成員的檢查在開串流之前。
// Playwright 的 route.fulfill 只能整份一次回，要看串流中途的樣子用 stepQaStream：真的請求照樣送、照樣記錄，頁面裡的 fetch
// 把回來的內容切成事件，測試放行幾個才給幾個。
import type { Page, Route } from "@playwright/test";

import type { MemberResponse, MemberStatus, PaperPageResponse, QaHistoryEntry } from "../src/generated/model";
import historyFixture from "./fixtures/qa-history.json" with { type: "json" };
import qaFixture from "./fixtures/qa.json" with { type: "json" };

// Story 5.5 加上問答紀錄（GET／DELETE /api/v1/qa/history、/api/v1/qa/history/{id}；假資料在 fixtures/qa-history.json）：每位成員各自一份，
// 答完一題（四種存紀錄的路由）多一筆，一頁 20 筆。

/** 一個 SSE 事件：名稱與內容（內容可以故意寫錯）。 */
export type QaEventFixture = [string, unknown];

interface QaFixtures {
  papers: { id: string; title: string; journal: string; publication_year: number; authors: string[]; doi: string; cited_by_count: number | null }[];
  answers: Record<"answer" | "dropped" | "notFound" | "count" | "research" | "retrieval", { question: string; events: QaEventFixture[] }>;
}

export const QA_FIXTURES = qaFixture as unknown as QaFixtures;

export interface QaMockState {
  /** 我的狀態回的內容；有出處的回答會少一題（ADR-0076），其他路由不扣。 */
  status: MemberStatus;
  statusResult: "ok" | "failed" | "expired" | "memberChanged";
  /** 設了就等它 resolve 才回我的狀態；內容是請求到的那一刻的（晚回來的舊狀態）。 */
  statusGate: Promise<void> | null;
  /**
   * 送出一題：auto 照問題的字挑一種回答（對不到的回 answer）；其他是開串流之前就被擋下的（401、429 的兩種、503）。
   */
  ask: "auto" | "expired" | "limit" | "rejected" | "unavailable";
  /** 設了就回這些事件（不照問題挑）。沒有 done 或 error 就是串流半路斷掉。 */
  events: QaEventFixture[] | null;
  /** 設了就等它 resolve 才回。 */
  askGate: Promise<void> | null;
  /** 這幾篇（論文 ID）讀不到：404。 */
  missingPapers: string[];
  /** 問答紀錄（member_id → 新到舊）；沒列到的成員預設只有 1 筆：links.spec.ts 會逐一按每個按鈕，列太多會超過時間。 */
  records: Record<string, QaHistoryEntry[]>;
  /** 讀清單、讀一筆、刪除各自的結果。 */
  historyResult: QaReadResult;
  recordResult: QaReadResult;
  deleteResult: QaReadResult;
  /** 設了就等它 resolve 才回；清單的內容是請求到的那一刻的（晚回來的舊清單）。 */
  historyGate: Promise<void> | null;
  recordGate: Promise<void> | null;
  deleteGate: Promise<void> | null;
}

type QaReadResult = "ok" | "failed" | "expired" | "memberChanged";

export const QA_PAGE_SIZE = 20;

/** 紀錄假資料：`few` 是設計稿的 5 筆（四種路由都有），`many` 是 47 筆。ID 越新的越大。 */
export function qaRecords(kind: "few" | "many"): QaHistoryEntry[] {
  const rows: { answer: string; question: string; scope?: string; created_at: string }[] = historyFixture[kind];
  return rows.map((row, index) => recordOf(recordId(rows.length - index), row.question, row.scope ?? "tracked", row.created_at, QA_FIXTURES.answers[row.answer as keyof QaFixtures["answers"]].events));
}

function recordId(number: number): string {
  return `5f1e0000-0000-4000-8000-${String(number).padStart(12, "0")}`;
}

/** 一題的事件收成存下來的那一筆（同後端：文字與出處依序、route 與 done 的內容）。 */
function recordOf(id: string, question: string, scope: string, createdAt: string, events: readonly QaEventFixture[]): QaHistoryEntry {
  const last = (name: string) => events.find(([event]) => event === name)?.[1] as Record<string, unknown>;
  const { no_abstract: noAbstract, ...done } = last("done");
  return {
    id,
    question,
    scope,
    created_at: createdAt,
    answer: { ...last("route"), ...done, segments: events.filter(([name]) => name === "text" || name === "citation").map(([, data]) => data) },
    no_abstract: noAbstract,
  } as unknown as QaHistoryEntry;
}

/** 這一位的紀錄（第一次問到時放進 state，之後的新增與刪除都改它）。 */
export function recordsOf(state: QaMockState, memberId: string): QaHistoryEntry[] {
  return (state.records[memberId] ??= qaRecords("few").slice(0, 1));
}

export function createQaState(): QaMockState {
  return {
    status: { remaining_questions: 97, daily_question_limit: 100, qa_retrieval_only: false, processing_uploads: 0, unseen_uploads: 0, awaiting_confirmation: 0 },
    statusResult: "ok",
    statusGate: null,
    ask: "auto",
    events: null,
    askGate: null,
    missingPapers: [],
    records: {},
    historyResult: "ok",
    recordResult: "ok",
    deleteResult: "ok",
    historyGate: null,
    recordGate: null,
    deleteGate: null,
  };
}

/** 事件 → SSE 的字（後端的格式；前面多一行註解，同 keep-alive）。 */
export function sseBody(events: readonly QaEventFixture[]): string {
  return [": keep-alive\n\n", ...events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`)].join("");
}

/** 問答假資料的一篇換成論文頁的形狀：只有書目是它自己的，其他借一篇論文頁假資料。 */
export function qaPaperPage(id: string, base: PaperPageResponse): PaperPageResponse | undefined {
  const paper = QA_FIXTURES.papers.find((entry) => entry.id === id);
  return paper === undefined ? undefined : { ...base, paper: { ...base.paper, ...paper, doi_url: `https://doi.org/${paper.doi}` } };
}

/** 這個問題回哪些事件（done 補上剩餘題數；只有有出處的回答扣一題，同後端）。 */
export function answerEvents(state: QaMockState, question: string): QaEventFixture[] {
  const { answers } = QA_FIXTURES;
  const picked = Object.values(answers).find((entry) => entry.question === question) ?? answers.answer;
  const events = state.events ?? (state.status.qa_retrieval_only ? answers.retrieval : picked).events;
  const route = events.find(([name]) => name === "route")?.[1] as { route?: unknown } | undefined;
  return events.map(([name, data]) => {
    if (name !== "done" || typeof data !== "object" || data === null) return [name, data];
    if (route?.route === "answer" && (data as { grounded?: unknown }).grounded === true) {
      state.status = { ...state.status, remaining_questions: Math.max(0, state.status.remaining_questions - 1) };
    }
    return [name, { remaining_questions: state.status.remaining_questions, ...data }];
  });
}

type Problem = (route: Route, status: number, code: string) => Promise<void>;

/** 問答的端點；不是問答的路徑回 undefined（還沒回應）。`mismatch` 是預期成員比對的結果（api-mock.ts 算好的）。 */
export async function answerQaRequest(
  route: Route,
  state: QaMockState,
  asker: MemberResponse | null,
  mismatch: [number, string] | null,
  problem: Problem,
): Promise<true | undefined> {
  const request = route.request();
  const { pathname: path, searchParams } = new URL(request.url());
  if (path === HISTORY_PATH || path.startsWith(`${HISTORY_PATH}/`)) {
    await answerHistoryRequest(route, state, asker, mismatch, problem, path.slice(HISTORY_PATH.length + 1), searchParams.get("cursor"));
    return true;
  }
  if (request.method() === "GET" && path === "/api/v1/me/status") {
    const body = JSON.stringify(state.status);
    if (state.statusGate !== null) await state.statusGate;
    if (asker === null || state.statusResult === "expired") await problem(route, 401, "not_authenticated");
    else if (state.statusResult === "memberChanged") await problem(route, 409, "member_changed");
    else if (mismatch !== null) await problem(route, ...mismatch);
    else if (state.statusResult === "failed") await problem(route, 500, "internal_error");
    else await route.fulfill({ status: 200, contentType: "application/json", body }).catch(() => undefined);
    return true;
  }
  if (request.method() === "POST" && path === "/api/v1/qa") {
    const { question, scope } = request.postDataJSON() as { question: string; scope: string };
    await state.askGate;
    if (asker === null || state.ask === "expired") await problem(route, 401, "not_authenticated");
    else if (mismatch !== null) await problem(route, ...mismatch);
    else if (/[\p{Cc}\p{Zl}\p{Zp}]|(?!‍)\p{Cf}/u.test(question) || question.trim() === "" || [...question].length > 500) await problem(route, 422, "request_invalid");
    else if (state.ask === "limit") await problem(route, 429, "qa_daily_limit_reached");
    else if (state.ask === "rejected") await problem(route, 429, "request_rejected");
    else if (state.ask === "unavailable") await problem(route, 503, "qa_not_configured");
    else {
      const events = answerEvents(state, question);
      keepRecord(state, asker.member_id, question, scope, events);
      // 離開頁面或重新送出時請求可能已經中止：回不了就算了。
      await route
        .fulfill({ status: 200, headers: { "content-type": "text/event-stream; charset=utf-8", "cache-control": "no-store" }, body: sseBody(events) })
        .catch(() => undefined);
    }
    return true;
  }
  return undefined;
}

const HISTORY_PATH = "/api/v1/qa/history";

/** 答完的一題存一筆（只檢索的、沒有 done 的不存，同後端）。時間接在最新的一筆後面，截圖不會跟著今天的日期變。 */
function keepRecord(state: QaMockState, memberId: string, question: string, scope: string, events: readonly QaEventFixture[]): void {
  const route = events.find(([name]) => name === "route")?.[1] as { route?: unknown } | undefined;
  if (route === undefined || route.route === "retrieval_only" || !events.some(([name]) => name === "done")) return;
  const records = recordsOf(state, memberId);
  const newest = records[0];
  const at = newest === undefined ? "2026-11-13T06:20:05Z" : new Date(Date.parse(newest.created_at) + 60_000).toISOString();
  records.unshift(recordOf(recordId(newest === undefined ? 1 : Number(newest.id.slice(-12)) + 1), question, scope, at, events));
}

/** 問答紀錄：`id` 是空字串時是整份清單。 */
async function answerHistoryRequest(
  route: Route,
  state: QaMockState,
  asker: MemberResponse | null,
  mismatch: [number, string] | null,
  problem: Problem,
  id: string,
  cursor: string | null,
): Promise<void> {
  const deleting = route.request().method() === "DELETE";
  const result = deleting ? state.deleteResult : id === "" ? state.historyResult : state.recordResult;
  const records = asker === null ? [] : recordsOf(state, asker.member_id);
  // 位置是「上一頁最後一筆的 ID」：中間多一筆或刪一筆都不會重複或漏掉（同後端的做法）。
  const rest = cursor === null ? records : records.filter((record) => record.id < cursor);
  const page = { items: rest.slice(0, QA_PAGE_SIZE).map(({ id, question, created_at, answer }) => ({ id, question, created_at, route: answer.route })), total: records.length };
  const listBody = { ...page, next_cursor: rest.length > QA_PAGE_SIZE ? page.items.at(-1)!.id : null };
  await (deleting ? state.deleteGate : id === "" ? state.historyGate : state.recordGate);
  if (asker === null || result === "expired") return problem(route, 401, "not_authenticated");
  if (result === "memberChanged") return problem(route, 409, "member_changed");
  if (mismatch !== null) return problem(route, ...mismatch);
  if (result === "failed") return problem(route, 500, "internal_error");
  const json = (body: unknown) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) }).catch(() => undefined);
  if (id === "") {
    if (deleting) return json({ deleted_count: records.splice(0).length });
    return json(listBody);
  }
  const at = records.findIndex((record) => record.id === id);
  if (at < 0) return problem(route, 404, "not_found");
  return json(deleting ? { deleted_count: records.splice(at, 1).length } : records[at]);
}

/** 頁面這邊的放行器（stepQaStream 裝的）。 */
interface QaSteps {
  /** 目前這一題的事件（還沒給頁面的）。 */
  queue: Uint8Array[];
  controller: ReadableStreamDefaultController<Uint8Array> | null;
  aborted: number;
}
declare global {
  interface Window {
    __qaSteps?: QaSteps;
  }
}

/**
 * 在打開頁面之前呼叫：之後問答的串流要測試放行才往下走。回一個函式，`release(n)` 給頁面 n 個事件（不給就是剩下的全部，
 * 然後結束串流）；`aborted()` 是頁面中止過幾次。
 */
export async function stepQaStream(page: Page): Promise<{ release: (count?: number) => Promise<void>; aborted: () => Promise<number> }> {
  await page.addInitScript(() => {
    const steps: QaSteps = { queue: [], controller: null, aborted: 0 };
    window.__qaSteps = steps;
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const response = await realFetch(input, init);
      if (response.headers.get("content-type")?.startsWith("text/event-stream") !== true) return response;
      const encoder = new TextEncoder();
      const parts = (await response.text()).split("\n\n").filter((part) => part !== "" && !part.startsWith(":"));
      steps.queue = parts.map((part) => encoder.encode(`${part}\n\n`));
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          steps.controller = controller;
          init?.signal?.addEventListener("abort", () => {
            steps.aborted += 1;
            controller.error(new DOMException("Aborted", "AbortError"));
          });
        },
      });
      return new Response(body, { status: response.status, headers: response.headers });
    };
  });
  return {
    async release(count) {
      await page.waitForFunction(() => (window.__qaSteps?.controller ?? null) !== null);
      await page.evaluate((amount) => {
        const steps = window.__qaSteps!;
        for (const part of steps.queue.splice(0, amount ?? steps.queue.length)) steps.controller?.enqueue(part);
        if (amount === null) {
          steps.controller?.close();
          steps.controller = null;
        }
      }, count ?? null);
    },
    aborted: () => page.evaluate(() => window.__qaSteps?.aborted ?? 0),
  };
}
