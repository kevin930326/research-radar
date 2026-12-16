// 回答的片段怎麼接成段落、出處清單怎麼排（Story 5.4）。
import { describe, expect, it } from "vitest";

import { answerParagraphs, answerSources, plainStart } from "./answer-text";

const text = (value: string) => ({ kind: "text" as const, text: value });
const cite = (number: number, paper = `p${number}`) => ({ kind: "citation" as const, number, paper_id: paper });

describe("answerParagraphs", () => {
  it("joins text split by the stream, breaks on new lines, drops empty paragraphs", () => {
    expect(answerParagraphs([text("one"), text("two\n"), text("\nthree"), cite(1), text(".\r\n\r\n"), text("  \n")])).toEqual([
      [{ kind: "text", text: "onetwo" }],
      [{ kind: "text", text: "three" }, { kind: "citation", number: 1, paperId: "p1" }, { kind: "text", text: "." }],
    ]);
  });

  it("text that looks like a source number stays text", () => {
    expect(answerParagraphs([text("see [9].")])).toEqual([[{ kind: "text", text: "see [9]." }]]);
  });

  it("nothing in, nothing out", () => {
    expect(answerParagraphs([])).toEqual([]);
  });
});

describe("answerSources", () => {
  it("sorts by number and lists a paper once, under its first number", () => {
    expect(answerSources([cite(3), text("[7]"), cite(1), cite(2, "p1"), cite(3)])).toEqual([
      { number: 1, paperId: "p1" },
      { number: 3, paperId: "p3" },
    ]);
  });
});

describe("plainStart", () => {
  it.each([
    ["1. one", "1\\. one"],
    ["2) one", "2\\) one"],
    ["- one", "\\- one"],
    ["## one", "\\## one"],
    ["> one", "\\> one"],
    ["2020 was", "2020 was"],
    ["**one**", "**one**"],
    ["-5%", "-5%"],
    ["1.5 times", "1.5 times"],
    ["---", "\\---"],
    ["* * *", "\\* * *"],
    ["-", "\\-"],
    ["[note]: see above", "\\[note]: see above"],
    ["[note] see above", "[note] see above"],
    ["**one** - two", "**one** - two"],
  ])("%j → %j", (from, to) => {
    expect(plainStart(from)).toBe(to);
  });
});
