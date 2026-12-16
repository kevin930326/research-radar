// 問答的讀寫（Story 5.4）：送出一題並讀串流、我的狀態（今天還能問幾題、本月是否只檢索）；我的問答紀錄在 qa-history.ts（Story 5.5）。
// 只有成員版有；示範站的資料來源是 null，這個檔不會進示範站的建置（e2e/qa-demo-build.spec.ts 檢查）。
// 還沒有第二種實作，不另外寫 interface：型別由這裡的函式推出來（datasource/types.ts 只 import type）。
import { getAskQuestionUrl, getMemberStatus } from "../../generated/api";
import type { MemberStatus, QaQuestionBody } from "../../generated/model";
import { qaHistory } from "./qa-history";
import { QaStreamError, qaCollector, parseQaEvent, sseReader, type QaProgress, type QaResult } from "./qa-stream";
import { API_BASE, expecting, memberChanged } from "./request";

/**
 * 送出一題的結果：
 * - `done`：答完了（五種路由都是；見 QaResult）。
 * - `limited`：今天的題數用完（429 `qa_daily_limit_reached`），沒有開始。
 * - `failed`：沒有完成——`error` 事件、串流半路斷掉、內容不對、開串流前的 503／429 `request_rejected`／其他狀態、連不上。
 * - `signedOut`（401）、`memberChanged`（409 `member_changed`，ADR-0055）。
 * - `aborted`：呼叫端自己中止的（離開頁面、重新送出）。
 */
export type QaAskResult =
  | { kind: "done"; result: QaResult }
  | { kind: "limited" }
  | { kind: "failed" }
  | { kind: "signedOut" }
  | { kind: "memberChanged" }
  | { kind: "aborted" };

/** 我的狀態：`found`／`signedOut`（401）／`memberChanged`（409）。其他錯誤丟出例外。 */
export type MemberStatusResult = { kind: "found"; status: MemberStatus } | { kind: "signedOut" } | { kind: "memberChanged" };

interface AskOptions {
  /** 這個分頁以為的成員，放進請求標頭（ADR-0055）。 */
  expectedMemberId: string;
  /** 中止還在讀的串流。 */
  signal: AbortSignal;
  /** 每收到一批事件叫一次（畫面照著更新）。 */
  onProgress: (progress: QaProgress) => void;
}

async function ask(question: QaQuestionBody, { expectedMemberId, signal, onProgress }: AskOptions): Promise<QaAskResult> {
  try {
    const response = await fetch(getAskQuestionUrl(), {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream", ...expecting(expectedMemberId).headers },
      body: JSON.stringify(question),
      signal,
    });
    if (response.status !== 200) return await refused(response);
    const isStream = response.headers.get("content-type")?.startsWith("text/event-stream") === true;
    if (!isStream || response.body === null) return { kind: "failed" };
    return { kind: "done", result: await readAnswer(response.body, onProgress) };
  } catch {
    // 中止、連不上、串流斷掉、內容不對（QaStreamError）：畫面只分「自己中止」與「這一題沒有完成」。
    return { kind: signal.aborted ? "aborted" : "failed" };
  }
}

/** 一題的串流最多讀幾個位元組：正常的回答只有幾十 KB，超過就當成沒有完成。 */
const STREAM_MAX_BYTES = 2_000_000;
/** 多久一個位元組都沒收到就放棄：後端每 15 秒會送一次 keep-alive，連線靜靜斷掉時才不會永遠停在「正在整理回答…」。 */
const STREAM_IDLE_MS = 60_000;

/** 開串流之前就被擋下（problem+json）。 */
async function refused(response: Response): Promise<QaAskResult> {
  if (response.status === 401) return { kind: "signedOut" };
  const data: unknown = await response.json();
  if (memberChanged({ status: response.status, data })) return { kind: "memberChanged" };
  const code = (data as { code?: unknown } | null)?.code;
  return { kind: response.status === 429 && code === "qa_daily_limit_reached" ? "limited" : "failed" };
}

async function readAnswer(body: ReadableStream<Uint8Array>, onProgress: (progress: QaProgress) => void): Promise<QaResult> {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const sse = sseReader();
  const collector = qaCollector();
  let size = 0;
  try {
    for (;;) {
      const { done, value } = await readOrGiveUp(reader);
      // 沒收到 done 事件就結束：result() 會丟例外（半路斷掉）。
      if (done) return collector.result();
      size += value.byteLength;
      if (size > STREAM_MAX_BYTES) throw new QaStreamError("qa stream: too long");
      const messages = sse.push(decoder.decode(value, { stream: true }));
      for (const message of messages) {
        const event = parseQaEvent(message);
        if (event !== null && collector.add(event)) return collector.result();
      }
      if (messages.length > 0) onProgress(collector.progress());
    }
  } finally {
    // 收到 done 之後的東西不讀；出錯時也放掉連線。
    void reader.cancel().catch(() => undefined);
  }
}

/** 讀下一塊；太久沒有東西就丟例外（這一題當成沒有完成）。 */
async function readOrGiveUp(reader: ReadableStreamDefaultReader<Uint8Array>) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const idle = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new QaStreamError("qa stream: no data")), STREAM_IDLE_MS);
  });
  try {
    return await Promise.race([reader.read(), idle]);
  } finally {
    clearTimeout(timer);
  }
}

async function status(expectedMemberId: string): Promise<MemberStatusResult> {
  const response = await getMemberStatus(expecting(expectedMemberId));
  if (response.status === 200) return { kind: "found", status: response.data };
  if (response.status === 401) return { kind: "signedOut" };
  if (memberChanged(response)) return { kind: "memberChanged" };
  throw new Error(`GET ${API_BASE}/me/status: HTTP ${response.status}`);
}

export const qa = { ask, status, ...qaHistory };
