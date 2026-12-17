// 回答的片段怎麼接成段落、出處清單怎麼排（Story 5.4）；出處編號照第一次出現的順序從 1 連號（Epic 6c PR 2）。
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import i18n from "../../i18n";
import { AiText } from "../AiText";
import { answerParagraphs, answerSources, plainStart } from "./answer-text";
import { AnswerText, sourceAnchor } from "./AnswerText";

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
  it("numbers papers from 1 in the order they first appear and lists a paper once", () => {
    expect(answerSources([cite(3), text("[7]"), cite(1), cite(2, "p1"), cite(3)])).toEqual([
      { number: 1, paperId: "p3" },
      { number: 2, paperId: "p1" },
    ]);
  });
});

describe("display numbers", () => {
  /** 內文裡出處的編號（照出現的順序）。 */
  const shownNumbers = (segments: Parameters<typeof answerParagraphs>[0]) =>
    answerParagraphs(segments).flatMap((pieces) => pieces.flatMap((piece) => (piece.kind === "citation" ? [[piece.number, piece.paperId] as const] : [])));

  it("numbers that skip become 1, 2, 3 in order of first appearance", () => {
    const segments = [text("a"), cite(4), text("b"), cite(9), text("c\nd"), cite(2)];
    expect(shownNumbers(segments)).toEqual([
      [1, "p4"],
      [2, "p9"],
      [3, "p2"],
    ]);
    expect(answerSources(segments)).toEqual([
      { number: 1, paperId: "p4" },
      { number: 2, paperId: "p9" },
      { number: 3, paperId: "p2" },
    ]);
  });

  it("one paper under two numbers gets one number and one row", () => {
    const segments = [cite(5, "pa"), text("x"), cite(7, "pb"), cite(8, "pa"), text("y"), cite(5, "pa")];
    expect(shownNumbers(segments)).toEqual([
      [1, "pa"],
      [2, "pb"],
      [1, "pa"],
      [1, "pa"],
    ]);
    expect(answerSources(segments)).toEqual([
      { number: 1, paperId: "pa" },
      { number: 2, paperId: "pb" },
    ]);
  });

  it("two papers the server gave the same number still get their own numbers", () => {
    expect(answerSources([cite(3, "pa"), cite(3, "pb")])).toEqual([
      { number: 1, paperId: "pa" },
      { number: 2, paperId: "pb" },
    ]);
  });

  it("while the answer streams in, a number already shown never changes", () => {
    const full = [text("one "), cite(6, "pc"), text("two\n"), cite(2, "pa"), cite(6, "pc"), text("three "), cite(4, "pb"), cite(2, "pa"), text("end")];
    let before: (readonly [number, string])[] = [];
    let sourcesBefore: { number: number; paperId: string }[] = [];
    for (let length = 0; length <= full.length; length += 1) {
      const now = shownNumbers(full.slice(0, length));
      const sourcesNow = answerSources(full.slice(0, length));
      expect(now.slice(0, before.length)).toEqual(before);
      expect(sourcesNow.slice(0, sourcesBefore.length)).toEqual(sourcesBefore);
      before = now;
      sourcesBefore = sourcesNow;
    }
    expect(before.map(([number]) => number)).toEqual([1, 2, 1, 3, 2]);
  });

  it("the text, the list, the accessible names and the anchors use the same numbers", () => {
    const segments = [text("a"), cite(7, "px"), text("b"), cite(3, "py"), cite(9, "px"), text("see [9]."), cite(12, "pz")];
    const sources = answerSources(segments);
    const html = renderToStaticMarkup(createElement(AnswerText, { segments, onCite: () => undefined }));
    const links = [...html.matchAll(/<a href="#([^"]+)" data-qa-cite="(\d+)" aria-label="([^"]+)"[^>]*>[^[]*\[(\d+)\]/g)].map(([, anchor, data, label, shown]) => ({
      anchor,
      data: Number(data),
      label,
      shown: Number(shown),
    }));
    const paperOf = shownNumbers(segments).map(([, paperId]) => paperId);
    expect(links).toHaveLength(4);
    links.forEach((link, index) => {
      const row = sources.find((source) => source.paperId === paperOf[index])!;
      expect(link.anchor).toBe(sourceAnchor(row.number));
      expect(link.data).toBe(row.number);
      expect(link.shown).toBe(row.number);
      expect(link.label).toBe(i18n.t("qa:qa.answer.cite", { number: row.number }));
    });
    expect(links.map((link) => link.shown)).toEqual([1, 2, 1, 3]);
    // 文字裡的「[9]」仍然只是字。
    expect(html).toContain("see [9].");
  });

  it("text that looks like a number stays text and takes no number", () => {
    const segments = [text("as [9] and [1] say "), cite(9, "pq"), text(" [2]")];
    expect(answerParagraphs(segments)).toEqual([
      [{ kind: "text", text: "as [9] and [1] say " }, { kind: "citation", number: 1, paperId: "pq" }, { kind: "text", text: " [2]" }],
    ]);
    expect(answerSources(segments)).toEqual([{ number: 1, paperId: "pq" }]);
  });
});

describe("plainStart", () => {
  /** 經 AiText 畫出來之後看得到的字。 */
  const shown = (text: string) => {
    const html = renderToStaticMarkup(createElement(AiText, { inline: true, text: plainStart(text) }));
    return html.replace(/<[^>]*>/g, "").replaceAll("&gt;", ">").replaceAll("&lt;", "<").replaceAll("&amp;", "&");
  };

  it.each([
    "1. one",
    "2) one",
    "2023.",
    "- one",
    "-",
    "+ one",
    "## one",
    "> one",
    ">0.05 is not significant",
    ">= 3 papers",
    "---",
    "* * *",
    "___",
    "```",
    "~~~",
    "[note]: see above",
    "[note] see above",
    "2020 was",
    "-5%",
    "1.5 times",
  ])("%j is shown as it is", (text) => {
    expect(shown(text)).toBe(text);
  });

  it("bold stays bold, and leading spaces do not turn the text into code", () => {
    expect(plainStart("**one** - two")).toBe("**one** - two");
    expect(shown("**one** - two")).toBe("one - two");
    expect(shown("     - one")).toBe("- one");
  });
});
