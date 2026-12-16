// 讀問答的串流（Story 5.4；ADR-0006）：`POST /api/v1/qa` 回的 SSE 是一個一個事件，每個事件是
// `event: <名稱>`、`data: <一行 JSON>`、一個空行；`:` 開頭的是註解行（keep-alive）。瀏覽器內建的 EventSource 只能 GET，
// 產生的 `askQuestion` 又是整份讀完才解析，所以自己讀。這個檔只做解析與檢查，不碰網路（qa.ts 送請求）。
//
// 串流裡的字是模型寫的、出處是後端驗證過的，到這裡一律當作使用者輸入再驗一次（AGENTS.md）：
// - 每個事件的欄位與型別都要對；不是合法 JSON、型別不對，整題當成沒有完成（丟 QaStreamError），不照著畫。
// - 不認得的事件名稱略過（後端之後多一種事件時舊的前端還能用）。
// - 順序也驗：文字與出處只能出現在 `route: answer` 之後、`done` 之前要有 `route`、同一個編號不能指到兩篇論文。
import type { MemberStatus, Provenance, QaAnswer, QaNoAbstractItem, QaRoute } from "../../generated/model";

/** 串流的內容不對（欄位、型別、順序，或半路斷掉）：這一題當成沒有完成。 */
export class QaStreamError extends Error {}

interface SseMessage {
  event: string;
  data: string;
}

/**
 * 把收到的字拆成事件：事件可能被切在兩個 chunk 中間、也可能幾個黏在一起。`push` 回這一段裡已經完整的事件，
 * 沒完整的留到下一次。行尾可以是 `\n` 或 `\r\n`。
 */
export function sseReader(): { push: (chunk: string) => SseMessage[] } {
  let rest = "";
  let event = "";
  let data: string[] = [];
  return {
    push(chunk) {
      rest += chunk;
      const messages: SseMessage[] = [];
      for (let end = rest.indexOf("\n"); end !== -1; end = rest.indexOf("\n")) {
        const line = rest.slice(0, end).replace(/\r$/, "");
        rest = rest.slice(end + 1);
        if (line === "") {
          // 空行：一個事件結束。沒有 data 的（只有註解行）不算事件。
          if (data.length > 0) messages.push({ event, data: data.join("\n") });
          event = "";
          data = [];
          continue;
        }
        if (line.startsWith(":")) continue;
        const colon = line.indexOf(":");
        const field = colon === -1 ? line : line.slice(0, colon);
        const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "event") event = value;
        else if (field === "data") data.push(value);
      }
      return messages;
    },
  };
}

type QaEvent =
  | { name: "status"; code: "searching" | "composing" }
  | { name: "route"; route: QaRoute; topicKey: string | null }
  | { name: "text"; text: string }
  | { name: "citation"; number: number; paperId: string }
  | { name: "done"; done: QaDone }
  | { name: "error" };

interface QaDone {
  droppedCitations: number;
  grounded: boolean;
  provenance: Provenance | null;
  noAbstract: QaNoAbstractItem[];
  remainingQuestions: number | null;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ROUTES: Record<QaRoute, true> = {
  answer: true,
  not_found: true,
  count_redirect: true,
  research_question: true,
  retrieval_only: true,
};

type Fields = Record<string, unknown>;

function bad(what: string): never {
  throw new QaStreamError(`qa stream: ${what}`);
}

function fields(value: unknown, what: string): Fields {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Fields) : bad(what);
}

function text(value: unknown, what: string): string {
  return typeof value === "string" && value !== "" ? value : bad(what);
}

function flag(value: unknown, what: string): boolean {
  return typeof value === "boolean" ? value : bad(what);
}

function whole(value: unknown, min: number, what: string): number {
  return Number.isSafeInteger(value) && (value as number) >= min ? (value as number) : bad(what);
}

function paperId(value: unknown, what: string): string {
  return typeof value === "string" && UUID.test(value) ? value : bad(what);
}

/** 沒有這個欄位和 null 是同一件事（後端的可選欄位）。 */
function optional<T>(value: unknown, read: (value: unknown) => T): T | null {
  return value === undefined || value === null ? null : read(value);
}

function provenance(value: unknown): Provenance {
  const raw = fields(value, "provenance");
  const generatedAt = text(raw.generated_at, "provenance.generated_at");
  if (Number.isNaN(Date.parse(generatedAt))) bad("provenance.generated_at");
  // 畫面不用 input_kind：看過型別就好，不逐值比對。
  return {
    model: optional(raw.model, (model) => text(model, "provenance.model")),
    generated_at: generatedAt,
    input_kind: optional(raw.input_kind, (kind) => text(kind, "provenance.input_kind")) as Provenance["input_kind"],
    human_verified: flag(raw.human_verified, "provenance.human_verified"),
  };
}

function noAbstract(value: unknown): QaNoAbstractItem[] {
  if (!Array.isArray(value)) return bad("no_abstract");
  return value.map((entry) => {
    const raw = fields(entry, "no_abstract");
    return {
      paper_id: paperId(raw.paper_id, "no_abstract.paper_id"),
      cited_by_count: optional(raw.cited_by_count, (count) => whole(count, 0, "no_abstract.cited_by_count")),
      publication_year: optional(raw.publication_year, (year) => whole(year, 0, "no_abstract.publication_year")),
    };
  });
}

/** 一個 SSE 事件 → 檢查過的問答事件；不認得的名稱回 null，欄位不對丟 QaStreamError。 */
export function parseQaEvent(message: SseMessage): QaEvent | null {
  const { event: name } = message;
  if (!["status", "route", "text", "citation", "done", "error"].includes(name)) return null;
  let json: unknown;
  try {
    json = JSON.parse(message.data);
  } catch {
    return bad(`${name} is not JSON`);
  }
  const raw = fields(json, name);
  switch (name) {
    case "status":
      return raw.code === "searching" || raw.code === "composing" ? { name, code: raw.code } : bad("status.code");
    case "route":
      if (typeof raw.route !== "string" || !Object.hasOwn(ROUTES, raw.route)) return bad("route.route");
      return { name, route: raw.route as QaRoute, topicKey: optional(raw.topic_key, (key) => text(key, "route.topic_key")) };
    case "text":
      if ((raw.kind ?? name) !== name) return bad("text.kind");
      return { name, text: text(raw.text, "text.text") };
    case "citation":
      if ((raw.kind ?? name) !== name) return bad("citation.kind");
      return { name, number: whole(raw.number, 1, "citation.number"), paperId: paperId(raw.paper_id, "citation.paper_id") };
    case "done":
      return {
        name,
        done: {
          droppedCitations: whole(raw.dropped_citations, 0, "done.dropped_citations"),
          grounded: flag(raw.grounded, "done.grounded"),
          provenance: optional(raw.provenance, provenance),
          noAbstract: noAbstract(raw.no_abstract),
          remainingQuestions: optional(raw.remaining_questions, (count) => whole(count, 0, "done.remaining_questions")),
        },
      };
    default:
      // error：只有代碼，畫面上只有一句話，代碼不顯示。
      text(raw.code, "error.code");
      return { name: "error" };
  }
}

/** 還在回答時畫面要的東西。 */
export interface QaProgress {
  phase: QaPhase;
  segments: QaAnswer["segments"];
}
type QaPhase = "searching" | "composing";

/** 一題答完的結果：和問答紀錄同一個形狀（`answer`、`no_abstract`），再加今天還能問幾題。 */
export interface QaResult {
  answer: QaAnswer;
  no_abstract: QaNoAbstractItem[];
  remaining_questions: MemberStatus["remaining_questions"] | null;
}

/**
 * 把一題的事件照順序收起來。`add` 回 true 表示這一題結束了（收到 `done`），結果在 `result()`；
 * 收到 `error`、或順序不對就丟 QaStreamError。
 */
export function qaCollector(): { add: (event: QaEvent) => boolean; progress: () => QaProgress; result: () => QaResult } {
  let phase: QaPhase = "searching";
  let route: { route: QaRoute; topicKey: string | null } | null = null;
  let segments: QaAnswer["segments"] = [];
  let done: QaDone | null = null;
  const papers = new Map<number, string>();

  return {
    add(event) {
      switch (event.name) {
        case "status":
          // 只往前走：開始整理之後不會再退回「正在找」。
          if (phase === "searching") phase = event.code;
          return false;
        case "route":
          if (route !== null) bad("route twice");
          route = event;
          return false;
        case "text":
          if (route?.route !== "answer") bad("text outside an answer");
          segments = [...segments, { kind: "text", text: event.text }];
          return false;
        case "citation":
          if (route?.route !== "answer") bad("citation outside an answer");
          if ((papers.get(event.number) ?? event.paperId) !== event.paperId) bad("citation number reused");
          papers.set(event.number, event.paperId);
          segments = [...segments, { kind: "citation", number: event.number, paper_id: event.paperId }];
          return false;
        case "done":
          if (route === null) bad("done before route");
          done = event.done;
          return true;
        case "error":
          return bad("error event");
      }
    },
    progress: () => ({ phase, segments }),
    result() {
      if (route === null || done === null) return bad("ended before done");
      // 一個通過驗證的出處都沒有的回答不顯示（後端的紀錄也記成找不到，services/qa.py）：字整段拿掉。
      const unsupported = route.route === "answer" && (!done.grounded || papers.size === 0);
      const answered = route.route === "answer" && !unsupported;
      // 模型寫的字一定要有 AI 標章（ADR-0010 第 8 點）；沒有來歷就不顯示。
      if (answered && done.provenance === null) bad("answer without provenance");
      return {
        answer: {
          route: unsupported ? "not_found" : route.route,
          segments: answered ? segments : [],
          dropped_citations: done.droppedCitations,
          grounded: answered,
          provenance: done.provenance,
          topic_key: route.topicKey,
        },
        no_abstract: done.noAbstract,
        remaining_questions: done.remainingQuestions,
      };
    },
  };
}
