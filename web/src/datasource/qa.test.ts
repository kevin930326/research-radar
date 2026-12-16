// 問答的資料來源（Story 5.4）：送出時的路徑、方法、本文、預期成員的標頭（ADR-0055）；每一種回應對到的結果；
// 串流的字被切在一個中文字中間也讀得對；中止；我的狀態。示範站沒有問答。資料全是假的。
import { afterEach, describe, expect, it, vi } from "vitest";

import fixture from "../../e2e/fixtures/qa.json" with { type: "json" };
import { datasource } from "./api";
import { datasource as demo } from "./static";

const MEMBER = "00000000-0000-4000-8000-00000000000a";
const QUESTION = { question: "a fake question", scope: "lab" as const };
const qa = datasource.qa!;
const EVENTS = fixture.answers.answer.events as [string, unknown][];
const BODY = EVENTS.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join("");

/** 回一個串流，一次給 `size` 個位元組。 */
function stream(body: string, size = 7): Response {
  const bytes = new TextEncoder().encode(body);
  let at = 0;
  return new Response(
    new ReadableStream<Uint8Array>({
      pull(controller) {
        if (at >= bytes.length) return controller.close();
        controller.enqueue(bytes.slice(at, at + size));
        at += size;
      },
    }),
    { headers: { "content-type": "text/event-stream; charset=utf-8" } },
  );
}

function problem(status: number, code: string) {
  return new Response(JSON.stringify({ type: "about:blank", title: "x", status, code }), { status, headers: { "content-type": "application/problem+json" } });
}

function ask(response: Response | Error, signal = new AbortController().signal, onProgress = vi.fn()) {
  const fetchMock = response instanceof Error ? vi.fn().mockRejectedValueOnce(response) : vi.fn().mockResolvedValueOnce(response);
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, onProgress, result: qa.ask(QUESTION, { expectedMemberId: MEMBER, signal, onProgress }) };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("qa.ask", () => {
  it("POST sends the question, the scope and the expected member", async () => {
    const { fetchMock, result } = ask(stream(BODY));
    await result;
    const [url, init] = fetchMock.mock.calls[0]! as [string, RequestInit];
    expect(url).toBe("/api/v1/qa");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual(QUESTION);
    expect(new Headers(init.headers).get("X-Radar-Expected-Member")).toBe(MEMBER);
  });

  it("reads the stream whatever the chunk size, also inside one Chinese character", async () => {
    for (const size of [1, 2, 7, 4096]) {
      const { onProgress, result } = ask(stream(BODY, size));
      const answer = await result;
      expect(answer.kind, `${size}`).toBe("done");
      if (answer.kind !== "done") continue;
      expect(answer.result.answer.segments).toEqual(EVENTS.filter(([name]) => name === "text" || name === "citation").map(([, data]) => data));
      if (size === 1) expect(onProgress).toHaveBeenCalledWith({ phase: "searching", segments: [] });
    }
  });

  it.each([
    [problem(401, "not_authenticated"), "signedOut"],
    [problem(409, "member_changed"), "memberChanged"],
    [problem(409, "something_else"), "failed"],
    [problem(429, "qa_daily_limit_reached"), "limited"],
    [problem(429, "request_rejected"), "failed"],
    [problem(422, "request_invalid"), "failed"],
    [problem(503, "qa_not_configured"), "failed"],
    [new Response("<html>", { status: 502 }), "failed"],
    [new Response(BODY, { headers: { "content-type": "text/html" } }), "failed"],
    [stream(""), "failed"],
    [stream(BODY.slice(0, BODY.indexOf("event: done"))), "failed"],
    [stream(`${BODY.slice(0, BODY.indexOf("event: done"))}event: error\ndata: {"code":"qa_failed"}\n\n`), "failed"],
    [new TypeError("offline"), "failed"],
  ])("answer %# maps to %s", async (response, kind) => {
    expect((await ask(response).result).kind).toBe(kind);
  });

  it("gives up after a minute without a single byte; a keep-alive starts the minute again", async () => {
    vi.useFakeTimers();
    let controller!: ReadableStreamDefaultController<Uint8Array>;
    const cancel = vi.fn();
    const body = new ReadableStream<Uint8Array>({ start: (given) => void (controller = given), cancel });
    const settled = vi.fn();
    const { result } = ask(new Response(body, { headers: { "content-type": "text/event-stream" } }));
    void result.then(settled);
    await vi.advanceTimersByTimeAsync(59_000);
    controller.enqueue(new TextEncoder().encode(": keep-alive\n\n"));
    await vi.advanceTimersByTimeAsync(59_000);
    expect(settled).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(settled).toHaveBeenCalledWith({ kind: "failed" });
    expect(cancel).toHaveBeenCalled();
  });

  it("gives up on an answer that is far too long", async () => {
    const padding = `: ${"x".repeat(100_000)}\n\n`;
    expect((await ask(stream(padding.repeat(10) + BODY, 65_536)).result).kind).toBe("done");
    expect((await ask(stream(padding.repeat(21) + BODY, 65_536)).result).kind).toBe("failed");
  });

  it("stopping it ourselves is not a failure", async () => {
    const controller = new AbortController();
    controller.abort();
    expect((await ask(new DOMException("Aborted", "AbortError"), controller.signal).result).kind).toBe("aborted");
  });
});

describe("qa.status", () => {
  const STATUS = { remaining_questions: 3, daily_question_limit: 100, qa_retrieval_only: false };

  it("maps the answers; other errors are thrown", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json(STATUS))
      .mockResolvedValueOnce(problem(401, "not_authenticated"))
      .mockResolvedValueOnce(problem(409, "member_changed"))
      .mockResolvedValueOnce(problem(500, "internal_error"));
    vi.stubGlobal("fetch", fetchMock);
    expect(await qa.status(MEMBER)).toEqual({ kind: "found", status: STATUS });
    const [url, init] = fetchMock.mock.calls[0]! as [string, RequestInit];
    expect(url).toBe("/api/v1/me/status");
    expect(new Headers(init.headers).get("X-Radar-Expected-Member")).toBe(MEMBER);
    expect(await qa.status(MEMBER)).toEqual({ kind: "signedOut" });
    expect(await qa.status(MEMBER)).toEqual({ kind: "memberChanged" });
    await expect(qa.status(MEMBER)).rejects.toThrow("HTTP 500");
  });
});

it("the demo site has no question answering", () => {
  expect(demo.qa).toBeNull();
});
