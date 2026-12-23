// 論文列第二行的出處（epic-6g PR 6，題 28；react-dom/server 靜態渲染）：放在年份前面；追蹤期刊照舊用代號的名稱；
// 沒有名稱照舊只有年份；出處是外部輸入，當純文字、自成一段（bdi）。
import "../../i18n";

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import listFixtures from "../../../e2e/fixtures/paper-list.json";
import fixtures from "../../../e2e/fixtures/papers.json";
import type { DisplayNames, PaperRow } from "../../generated/model";
import { journalName } from "./filters";
import { Meta } from "./PaperRows";

const NAMES = fixtures.displayNames as DisplayNames;
const TRACKED = listFixtures.rows.find((entry) => entry.row.journal !== null)!.row as unknown as PaperRow;
const OUTSIDE: PaperRow = { ...TRACKED, journal: null, in_scope: false, publication_year: 1994 };

const render = (row: PaperRow, venue?: string | null) => renderToStaticMarkup(<Meta row={row} names={NAMES} venue={venue} noAbstract={false} />);
const text = (html: string) => html.replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();

describe("the venue on a row", () => {
  it("comes before the year, inside its own bdi so a right-to-left name cannot reorder the line", () => {
    const html = render(OUTSIDE, "Journal of Marketing");
    expect(text(html)).toBe("Journal of Marketing ·1994");
    expect(html).toMatch(/<bdi[^>]*>Journal of Marketing<\/bdi>/);
    // 希伯來文的名稱（用跳脫字元寫）：同樣整段在 bdi 裡，分隔點與年份在外面。
    const rtl = render(OUTSIDE, "\u05db\u05ea\u05d1 \u05e2\u05ea");
    expect(rtl).toMatch(/<bdi[^>]*>\u05db\u05ea\u05d1 \u05e2\u05ea<\/bdi>[^\u0590-\u05ff]*1994/);
  });

  it("a tracked journal keeps its own name; the venue is not looked at", () => {
    const html = render(TRACKED, "Another Name");
    expect(text(html)).toContain(journalName(NAMES, TRACKED.journal!));
    expect(html).not.toContain("Another Name");
    expect(html).not.toContain("<bdi");
  });

  it("no name (null, missing, empty): the year only, as before", () => {
    for (const venue of [null, undefined, ""]) {
      const html = render(OUTSIDE, venue);
      expect(text(html)).toBe("1994");
      expect(html).not.toContain("<bdi");
    }
  });

  it("markup in the name is plain text; a long name without spaces may break anywhere", () => {
    const html = render(OUTSIDE, "<b>x</b>");
    expect(html).not.toContain("<b>");
    expect(html).toContain("&lt;b&gt;x&lt;/b&gt;");
    expect(html).toMatch(/<bdi[^>]*class="[^"]*wrap-anywhere/);
  });
});
