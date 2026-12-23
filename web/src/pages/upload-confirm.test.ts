// 上傳頁第三段的判斷（Story 6.9）：哪些項目有卡片、那一張畫成什麼、手填書目送出去的內容（沒填標題不送）、
// 換成新的時空間不夠的兩個數字（只用伺服器給的）。資料全是假的。
import { describe, expect, it } from "vitest";

import type { StorageUsageResponse, UploadListItemResponse, UploadStatus } from "../generated/model";
import { EMPTY_DRAFT, cardView, manualBody, manualFieldError, needsCard, replaceShortfall, savedAsManual, splitAuthors, yearInput } from "./upload-confirm";

const MIB = 1024 * 1024;
// 全形的分隔字與一個中文字（程式裡不寫死中文，lint 規則）。
const [COMMA, SEMICOLON, FULL_COMMA, YEAR] = [0x3001, 0xff1b, 0xff0c, 0x5e74].map((code) => String.fromCodePoint(code)) as [string, string, string, string];

function item(status: UploadStatus, prior: UploadStatus | null = null): UploadListItemResponse {
  return {
    id: "00000000-0000-4000-8000-000000000507",
    batch_id: "00000000-0000-4000-8000-0000000000b1",
    filename: "scan0012.pdf",
    status,
    prior_status: prior,
    manual_reason: null,
    declared: true,
    size_bytes: MIB,
    page_count: 12,
    created_at: "2026-12-19T01:00:00Z",
    paper: null,
    candidate: null,
    target_paper: null,
    replace: null,
  };
}

describe("needsCard", () => {
  it("is only for needs_confirm, needs_manual and replace_confirm (mismatch_confirm is Story 6.10)", () => {
    expect(["needs_confirm", "needs_manual", "replace_confirm"].every((status) => needsCard(item(status as UploadStatus)))).toBe(true);
    for (const status of ["matched", "duplicate", "declined", "expired", "failed", "over_quota", "mismatch_confirm", "identifying"] as const) {
      expect(needsCard(item(status)), status).toBe(false);
    }
  });
});

describe("cardView", () => {
  it("waiting cards follow the server's status", () => {
    expect(cardView(item("needs_confirm"), undefined, false, 0)).toEqual({ kind: "candidate" });
    expect(cardView(item("needs_manual"), undefined, false, 0)).toEqual({ kind: "manual" });
    expect(cardView(item("replace_confirm"), undefined, false, 0)).toEqual({ kind: "replace" });
  });

  it("'not added' pressed here: undo while not sent; no undo once sending or sent", () => {
    expect(cardView(item("needs_manual"), { sending: false, sentAt: null }, false, 0)).toEqual({ kind: "declinedHere" });
    expect(cardView(item("needs_manual"), { sending: true, sentAt: null }, false, 0)).toEqual({ kind: "declined" });
    expect(cardView(item("needs_manual"), { sending: false, sentAt: 1 }, false, 0)).toEqual({ kind: "declined" });
  });

  it("a sent 'not added' gives way to a list read after it arrived (the server decides)", () => {
    expect(cardView(item("needs_manual"), { sending: false, sentAt: 100 }, false, 50)).toEqual({ kind: "declined" });
    expect(cardView(item("needs_manual"), { sending: false, sentAt: 100 }, false, 150)).toEqual({ kind: "manual" });
  });

  it("after a decision: added (manual tags only for the member's own manual entry), replaced, kept, duplicate, over quota", () => {
    expect(cardView(item("matched", "needs_confirm"), undefined, false, 0)).toEqual({ kind: "added", manual: false });
    expect(cardView(item("matched", "needs_manual"), undefined, true, 0)).toEqual({ kind: "added", manual: true });
    expect(cardView(item("matched", "replace_confirm"), undefined, false, 0)).toEqual({ kind: "replaced" });
    expect(cardView(item("declined", "replace_confirm"), undefined, false, 0)).toEqual({ kind: "kept" });
    expect(cardView(item("expired", "replace_confirm"), undefined, false, 0)).toEqual({ kind: "kept" });
    expect(cardView(item("declined", "needs_manual"), undefined, false, 0)).toEqual({ kind: "declined" });
    expect(cardView(item("duplicate", "needs_confirm"), undefined, false, 0)).toEqual({ kind: "duplicate" });
    expect(cardView(item("over_quota", "needs_manual"), undefined, false, 0)).toEqual({ kind: "overQuota" });
    expect(cardView(item("failed"), undefined, false, 0)).toEqual({ kind: "gone" });
  });

  it("a manual entry that is a duplicate, got a new PDF or kept its PDF has no manual tags", () => {
    for (const [status, prior, kind] of [["duplicate", "needs_manual", "duplicate"], ["matched", "replace_confirm", "replaced"], ["declined", "replace_confirm", "kept"], ["expired", "replace_confirm", "kept"]] as const) {
      expect(cardView(item(status, prior), undefined, true, 0), status).toEqual({ kind });
    }
  });
});

describe("manual entry body", () => {
  it("a blank title (spaces too) is not sent", () => {
    expect(manualBody(EMPTY_DRAFT)).toBeNull();
    expect(manualBody({ ...EMPTY_DRAFT, title: "   ", authors: "Author A" })).toBeNull();
  });

  it("only the title is required; blank fields are null and no authors are sent when blank", () => {
    expect(manualBody({ ...EMPTY_DRAFT, title: "  Platform trust  " })).toEqual({ title: "Platform trust", year: null, venue: null, doi: null });
    expect(manualBody({ title: "T", authors: `Author A${COMMA}Author B`, year: "2024", venue: " Thesis ", doi: "10.1000/test" })).toEqual({
      title: "T",
      authors: ["Author A", "Author B"],
      year: 2024,
      venue: "Thesis",
      doi: "10.1000/test",
    });
  });

  it("authors split on the ideographic comma, full-width or ASCII semicolons or new lines first (commas inside names stay), commas only when nothing else", () => {
    expect(splitAuthors("Author, A.; Author, B.")).toEqual(["Author, A.", "Author, B."]);
    expect(splitAuthors("Author A\nAuthor B")).toEqual(["Author A", "Author B"]);
    expect(splitAuthors(`Author A${SEMICOLON}Author, B.`)).toEqual(["Author A", "Author, B."]);
    expect(splitAuthors(`Author A, Author B ,${FULL_COMMA}Author C`)).toEqual(["Author A", "Author B", "Author C"]);
    expect(splitAuthors(" , ")).toEqual([]);
  });

  it("the year field keeps digits only, at most 4", () => {
    expect(yearInput("20a24")).toBe("2024");
    expect(yearInput("202456")).toBe("2024");
    expect(yearInput(YEAR)).toBe("");
  });
});

describe("replaceShortfall (numbers only from the server)", () => {
  const storage: StorageUsageResponse = { used_bytes: 1568669696, limit_bytes: 1610612736 };
  const version = (size: number) => ({ filename: "x.pdf", page_count: 1, uploaded_at: "2026-11-13T02:00:00Z", size_bytes: size });

  it("more = new − current (rounded up), left = limit − used (same function as the first section)", () => {
    expect(replaceShortfall({ current: version(3 * MIB), incoming: version(48 * MIB) }, storage)).toEqual({ more: 45, left: 40 });
    expect(replaceShortfall({ current: version(3 * MIB), incoming: version(3 * MIB + 1) }, storage)).toEqual({ more: 1, left: 40 });
  });

  it("the current PDF already gone counts as 0; a smaller new one is 0", () => {
    expect(replaceShortfall({ current: null, incoming: version(48 * MIB) }, storage).more).toBe(48);
    expect(replaceShortfall({ current: version(9 * MIB), incoming: version(3 * MIB) }, storage).more).toBe(0);
  });
});

describe("savedAsManual", () => {
  const one = item("matched", "needs_manual");

  const here = new Map([[one.id, "Title"]]);

  it("the list decides, also against what was saved on this page (the entry was deleted in another tab)", () => {
    expect(savedAsManual({ ...one, is_manual_entry: true }, new Map())).toBe(true);
    expect(savedAsManual({ ...one, is_manual_entry: false }, here)).toBe(false);
    expect(savedAsManual({ ...one, is_manual_entry: false }, new Map())).toBe(false);
  });

  it("only a list without the field (an older answer) goes by what was just saved on this page", () => {
    expect(savedAsManual(one, here)).toBe(true);
    expect(savedAsManual(one, new Map())).toBe(false);
    expect(savedAsManual(one, new Map([["another", "Title"]]))).toBe(false);
  });
});

describe("manualFieldError", () => {
  it("only the year and DOI codes name a field; everything else keeps the general sentence", () => {
    expect(manualFieldError("upload_manual_year_invalid")).toBe("year");
    expect(manualFieldError("upload_manual_doi_invalid")).toBe("doi");
    for (const code of ["upload_manual_title_invalid", "request_invalid", "internal_error", "", null]) expect(manualFieldError(code), String(code)).toBeNull();
  });
});
