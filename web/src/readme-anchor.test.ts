// 示範站首頁的「架構與評估」連到 GitHub 上 README 的那一段（ADR-0085）：首頁的字、連結的錨點、README 的標題
// 三個要一樣，不然訪客點了只會停在頁面最上面（或別的段落），連結本身不會報錯。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { DEMO_ABOUT_URL } from "../build-target.ts";
import expected from "./i18n/expected/notice.zh-TW.json";

const README = readFileSync(fileURLToPath(new URL("../../README.md", import.meta.url)), "utf-8");

/** GitHub 替一個標題取的錨點：小寫、拿掉標點、空白變連字號；中文保留。 */
function anchorOf(heading: string): string {
  return heading
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}\p{Pc}\- ]/gu, "")
    .replaceAll(" ", "-");
}

/**
 * 一份 Markdown 裡每個標題的錨點。程式碼區塊與 HTML 註解裡的不算；同名的第二個起加 -1、-2。
 * 註解換成一個字而不是拿掉：同一行註解後面的 `##` 在 GitHub 上也不是標題。沒有收尾的註解算到檔尾。
 */
function anchorsIn(markdown: string): string[] {
  const anchors: string[] = [];
  const seen = new Map<string, number>();
  let fence = "";
  for (const line of markdown.replace(/<!--[\s\S]*?(?:-->|$)/g, "-").split(/\r?\n/)) {
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1] ?? "";
    if (fence !== "") {
      if (marker.startsWith(fence) && line.trim() === marker) fence = "";
      continue;
    }
    if (marker !== "") {
      fence = marker;
      continue;
    }
    const heading = /^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$/.exec(line)?.[1];
    if (heading === undefined) continue;
    const anchor = anchorOf(heading);
    const count = seen.get(anchor) ?? 0;
    seen.set(anchor, count + 1);
    anchors.push(count === 0 ? anchor : `${anchor}-${count}`);
  }
  return anchors;
}

describe("anchorsIn", () => {
  it("follows the GitHub rules for heading anchors", () => {
    const markdown = [
      "# Research Radar",
      "## Setup & Tests (v2)",
      "## Setup & Tests (v2) ##",
      "```bash",
      "# only a comment",
      "```",
      "#no space, not a heading",
      "<!--",
      "## Hidden",
      "-->",
      "<!-- note --> ## Same line",
      "### after_the-fence",
      "<!-- never closed",
      "## Hidden to the end",
    ].join("\n");
    expect(anchorsIn(markdown)).toEqual(["research-radar", "setup--tests-v2", "setup--tests-v2-1", "after_the-fence"]);
  });
});

describe("DEMO_ABOUT_URL", () => {
  it("points at the README heading with the same words as the link on the homepage", () => {
    const anchor = decodeURIComponent(new URL(DEMO_ABOUT_URL).hash.slice(1));
    expect(anchor).toBe(anchorOf(expected.strings["demo:demo.home.about"]));
    expect(anchorsIn(README)).toContain(anchor);
  });
});
