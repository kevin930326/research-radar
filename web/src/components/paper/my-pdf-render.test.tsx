// 「我的 PDF」畫出來的字（epic-6g PR 6；react-dom/server 靜態渲染）：「是另一篇」中間的標題（題 16）、刪除沒有成功那一句（題 25）。
import "../../i18n";

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import expected from "../../i18n/expected/notice.zh-TW.json";
import { MyPdfBlock, type MyPdfControl, type MyPdfView } from "./MyPdfBlock";

const TEXT: Record<string, string> = { ...expected.strings, ...Object.fromEntries(Object.entries(expected.otherSources).map(([key, entry]) => [key, entry.text])) };
const say = (key: string) => {
  const value = TEXT[`paper:paper.myPdf.${key}`];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value;
};

function render(view: MyPdfView): string {
  const noop = () => {};
  const control: MyPdfControl = {
    view,
    manual: view.kind === "deleteEntry",
    onStartReplace: noop,
    onPick: noop,
    onRepick: noop,
    onDeclared: noop,
    onUpload: noop,
    onCancelForm: noop,
    onCancelUpload: noop,
    onRetry: noop,
    onCancelFailed: noop,
    onKeep: noop,
    onOther: noop,
    onDelete: noop,
    onCancelDelete: noop,
    onConfirmDelete: noop,
    onDeleteEntry: noop,
    onCancelDeleteEntry: noop,
    onConfirmDeleteEntry: noop,
  };
  return renderToStaticMarkup(<MyPdfBlock control={control} placement="rail" />);
}
/** 看得到的字（標籤拿掉）。 */
const text = (html: string) => html.replace(/<[^>]+>/g, "|").replace(/\|+/g, "|");

describe("it reads as another paper: the title read from the PDF between the two sentences", () => {
  const mismatch = (pdfTitle: string | null) => render({ kind: "mismatch", filename: "other.pdf", pdfTitle, busy: false });

  it("sentence, title, sentence — in that order, inside the text both buttons point at", () => {
    const html = mismatch("A Title Read From the PDF");
    expect(text(html)).toContain(`|${say("mismatch")}|A Title Read From the PDF|${say("mismatchAsk")}|`);
    const id = /aria-describedby="([^"]+)"/.exec(html)![1]!;
    const asked = html.slice(html.indexOf(`id="${id}"`), html.indexOf('data-my-pdf-action="keep"'));
    expect(asked).toContain("A Title Read From the PDF");
    expect(asked).toContain('lang="en"');
  });

  it("nothing read (null or empty): nothing between the two sentences", () => {
    for (const title of [null, ""]) {
      const html = mismatch(title);
      expect(html).not.toContain('data-my-pdf="pdf-title"');
      expect(text(html)).toContain(`|${say("mismatch")}|${say("mismatchAsk")}|`);
    }
  });

  it("a title with markup is plain text", () => {
    const html = mismatch('<img src="x" onerror="alert(1)">');
    expect(html).not.toContain("<img");
    expect(html).toContain("&lt;img src=");
  });
});

describe("deleting did not work: the sentence under the confirm", () => {
  it.each([
    ["the PDF", (failed: boolean, busy = false): MyPdfView => ({ kind: "confirmDelete", filename: "my.pdf", busy, failed }), "confirm-delete"],
    ["the entry", (failed: boolean, busy = false): MyPdfView => ({ kind: "deleteEntry", busy, failed }), "confirm-delete-entry"],
  ] as const)("%s: after the buttons, as an alert; not there before", (_label, view, button) => {
    const html = render(view(true));
    const alert = html.indexOf('role="alert"');
    expect(alert).toBeGreaterThan(html.indexOf(`data-my-pdf-action="${button}"`));
    expect(alert).toBeGreaterThan(html.indexOf('data-my-pdf-action="cancel"'));
    expect(text(html.slice(alert))).toContain(say("deleteFailed"));
    for (const other of [render(view(false)), render(view(false, true))]) {
      expect(other).not.toContain('role="alert"');
      expect(text(other)).not.toContain(say("deleteFailed"));
    }
  });
});
