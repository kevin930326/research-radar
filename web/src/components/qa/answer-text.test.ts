// 回答的片段怎麼接成段落、出處清單怎麼排（Story 5.4）。
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { AiText } from "../AiText";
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
