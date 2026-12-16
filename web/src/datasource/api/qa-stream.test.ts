// 讀問答串流的解析（Story 5.4，TASK 第 16 組）：事件被切在任何位置、註解行、幾個事件黏在一起、\r\n、不認得的名稱略過；
// 每個事件的欄位與型別都驗，不對就丟錯；事件的順序也驗。資料全是假的。
import { describe, expect, it } from "vitest";

import { parseQaEvent, qaCollector, QaStreamError, sseReader } from "./qa-stream";

const PAPER = "5f000000-0000-4000-8000-000000000001";
const OTHER = "5f000000-0000-4000-8000-000000000002";
const PROVENANCE = { model: "fake-model-1", generated_at: "2026-11-13T06:20:05Z", input_kind: "abstract", human_verified: false };
const DONE = { dropped_citations: 0, grounded: true, provenance: PROVENANCE, no_abstract: [], remaining_questions: 96 };

const sse = (name: string, data: unknown) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
const event = (name: string, data: unknown) => parseQaEvent({ event: name, data: JSON.stringify(data) });

/** 照順序收一整題；回結果。 */
function run(...events: [string, unknown][]) {
  const collector = qaCollector();
  for (const [name, data] of events) collector.add(event(name, data)!);
  return collector.result();
}

describe("sseReader", () => {
  const BODY = `: keep-alive\n\n${sse("status", { code: "searching" })}${sse("text", { text: "one\ntwo" })}: keep-alive\n\n${sse("done", DONE)}`;
  const WHOLE = [
    { event: "status", data: '{"code":"searching"}' },
    { event: "text", data: '{"text":"one\\ntwo"}' },
    { event: "done", data: JSON.stringify(DONE) },
  ];

  it("reads several events glued together and skips comment lines", () => {
    expect(sseReader().push(BODY)).toEqual(WHOLE);
  });

  it("gives the same events wherever the chunks are cut", () => {
    for (let cut = 0; cut <= BODY.length; cut += 1) {
      const reader = sseReader();
      expect([...reader.push(BODY.slice(0, cut)), ...reader.push(BODY.slice(cut))], `cut at ${cut}`).toEqual(WHOLE);
    }
    const reader = sseReader();
    expect([...BODY].flatMap((char) => reader.push(char))).toEqual(WHOLE);
  });

  it("accepts CRLF line ends, joins several data lines, and drops an event that is not finished", () => {
    expect(sseReader().push("event: text\r\ndata: {\r\ndata: }\r\n\r\nevent: done\r\ndata: {}\r\n")).toEqual([{ event: "text", data: "{\n}" }]);
  });

  it("an event without data is not an event, and its name does not leak into the next one", () => {
    expect(sseReader().push("event: done\n\ndata: {}\n\n")).toEqual([{ event: "", data: "{}" }]);
  });
});

describe("parseQaEvent", () => {
  it("ignores names it does not know, even when the data is not JSON", () => {
    expect(parseQaEvent({ event: "trace", data: "nope" })).toBeNull();
    expect(parseQaEvent({ event: "", data: "{}" })).toBeNull();
  });

  it("data that is not JSON, or not an object, is an error", () => {
    for (const data of ["{", "", "null", "[]", '"text"', "1"]) {
      expect(() => parseQaEvent({ event: "text", data }), data).toThrow(QaStreamError);
    }
  });

  it.each([
    ["status", { code: "thinking" }],
    ["status", {}],
    ["route", { route: "toString", topic_key: null }],
    ["route", { route: "guess" }],
    ["route", { route: "count_redirect", topic_key: 3 }],
    ["route", { route: "count_redirect", topic_key: "" }],
    ["text", { text: 3 }],
    ["text", { text: "" }],
    ["text", {}],
    ["text", { kind: "citation", text: "one" }],
    ["citation", { kind: "text", number: 1, paper_id: PAPER }],
    ["citation", { number: "1", paper_id: PAPER }],
    ["citation", { number: 0, paper_id: PAPER }],
    ["citation", { number: 1.5, paper_id: PAPER }],
    ["citation", { number: 1, paper_id: "../login" }],
    ["citation", { number: 1 }],
    ["done", { ...DONE, dropped_citations: -1 }],
    ["done", { ...DONE, dropped_citations: "0" }],
    ["done", { ...DONE, grounded: "true" }],
    ["done", { ...DONE, provenance: "model" }],
    ["done", { ...DONE, provenance: { ...PROVENANCE, human_verified: 0 } }],
    ["done", { ...DONE, provenance: { ...PROVENANCE, generated_at: "yesterday-ish" } }],
    ["done", { ...DONE, no_abstract: undefined }],
    ["done", { ...DONE, no_abstract: [{ paper_id: "x", cited_by_count: 1, publication_year: 2020 }] }],
    ["done", { ...DONE, no_abstract: [{ paper_id: PAPER, cited_by_count: "1", publication_year: 2020 }] }],
    ["done", { ...DONE, remaining_questions: "96" }],
    ["error", {}],
  ])("%s with wrong fields is an error: %j", (name, data) => {
    expect(() => event(name, data)).toThrow(QaStreamError);
  });

  it("missing optional fields read as null", () => {
    expect(event("route", { route: "not_found" })).toEqual({ name: "route", route: "not_found", topicKey: null });
    const parsed = event("done", { dropped_citations: 2, grounded: false, no_abstract: [{ paper_id: PAPER }] });
    expect(parsed).toEqual({
      name: "done",
      done: { droppedCitations: 2, grounded: false, provenance: null, noAbstract: [{ paper_id: PAPER, cited_by_count: null, publication_year: null }], remainingQuestions: null },
    });
  });
});

describe("qaCollector", () => {
  const ANSWER: [string, unknown] = ["route", { route: "answer", topic_key: null }];
  const CITE: [string, unknown] = ["citation", { number: 1, paper_id: PAPER }];

  it("collects an answer in order", () => {
    const result = run(["status", { code: "composing" }], ANSWER, ["text", { text: "one" }], CITE, ["done", { ...DONE, dropped_citations: 2 }]);
    expect(result).toEqual({
      answer: {
        route: "answer",
        segments: [{ kind: "text", text: "one" }, { kind: "citation", number: 1, paper_id: PAPER }],
        dropped_citations: 2,
        grounded: true,
        provenance: PROVENANCE,
        topic_key: null,
      },
      no_abstract: [],
      remaining_questions: 96,
    });
  });

  it("the status never goes back", () => {
    const collector = qaCollector();
    collector.add(event("status", { code: "composing" })!);
    collector.add(event("status", { code: "searching" })!);
    expect(collector.progress().phase).toBe("composing");
  });

  it("an answer with nothing verified becomes not found and loses its text", () => {
    for (const result of [run(ANSWER, ["text", { text: "one" }], CITE, ["done", { ...DONE, grounded: false }]), run(ANSWER, ["text", { text: "one" }], ["done", DONE])]) {
      expect(result.answer).toMatchObject({ route: "not_found", segments: [], grounded: false });
    }
  });

  it.each<[string, [string, unknown][]]>([
    ["no done", [ANSWER, ["text", { text: "one" }], CITE]],
    ["done before route", [["done", DONE]]],
    ["text before route", [["text", { text: "one" }]]],
    ["text in a route that is not an answer", [["route", { route: "not_found" }], ["text", { text: "one" }]]],
    ["citation in a route that is not an answer", [["route", { route: "count_redirect" }], CITE]],
    ["route twice", [ANSWER, ANSWER]],
    ["one number for two papers", [ANSWER, CITE, ["citation", { number: 1, paper_id: OTHER }]]],
    ["an error event", [ANSWER, ["text", { text: "one" }], ["error", { code: "qa_failed" }]]],
    ["an answer without provenance", [ANSWER, ["text", { text: "one" }], CITE, ["done", { ...DONE, provenance: null }]]],
  ])("%s is an error", (_, events) => {
    expect(() => run(...events)).toThrow(QaStreamError);
  });
});
