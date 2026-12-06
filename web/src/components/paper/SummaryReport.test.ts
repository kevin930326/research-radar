// 回報錯誤的草稿記住「開始填的時候畫面上那一筆中文重點」（10-H1；ADR-0064 的 2026-12-06 補記）。
// 打開時記下、409 `summary_changed` 清掉草稿時一起清成「還沒記」、下一次選欄位或打字的那一刻再記、記了之後不跟著畫面換；
// 送出帶記下的那一筆，還沒記就不送。表單的互動與「重讀回來之後才按送出」的整段流程在 e2e/summary-report.spec.ts（10-H1）。
import { describe, expect, it } from "vitest";

import { clearedForm, editedForm, openedForm, reportBody } from "./SummaryReport";

const OLD = "z1000000-0000-4000-8000-000000000001";
const NEW = `${OLD}-regenerated`;

describe("the report draft keeps the summary version it was started on (10-H1)", () => {
  it("opening the form records the version on screen", () => {
    expect(openedForm(OLD)).toEqual({ field: null, note: "", status: "idle", version: OLD });
  });

  it("later edits keep the version recorded when the form was opened, even after the screen shows a new one", () => {
    const picked = editedForm(openedForm(OLD), { field: "findings" }, NEW);
    const typed = editedForm(picked, { note: "x" }, NEW);
    expect(typed.version).toBe(OLD);
    expect(reportBody(typed)).toEqual({ zh_summary_id: OLD, field: "findings", note: "x" });
  });

  it("a summary-changed answer clears the recorded version with the draft", () => {
    expect(clearedForm()).toEqual({ field: null, note: "", status: "failed", version: null });
  });

  it("after clearing, the first edit records the version on screen at that moment, and later edits do not move it", () => {
    // 重讀還沒回來時重選：記到的是畫面上還是舊的那一筆。
    const refilledEarly = editedForm(editedForm(clearedForm(), { field: "findings" }, OLD), { note: "x" }, NEW);
    expect(reportBody(refilledEarly)).toEqual({ zh_summary_id: OLD, field: "findings", note: "x" });
    // 新的一筆已經在畫面上才開始填：記到新的那一筆。
    const refilledLate = editedForm(editedForm(clearedForm(), { note: "x" }, NEW), { field: "method" }, NEW);
    expect(reportBody(refilledLate)).toEqual({ zh_summary_id: NEW, field: "method", note: "x" });
  });

  it("the edit keeps the failed status and the other half of the draft", () => {
    const form = editedForm({ field: "theory", note: "kept", status: "failed", version: OLD }, { note: "changed" }, NEW);
    expect(form).toEqual({ field: "theory", note: "changed", status: "failed", version: OLD });
  });

  it("nothing is sent without a recorded version, a field, or a note with text", () => {
    expect(reportBody({ field: "findings", note: "x", status: "idle", version: null })).toBeNull();
    expect(reportBody({ field: null, note: "x", status: "idle", version: OLD })).toBeNull();
    expect(reportBody({ field: "findings", note: "   ", status: "idle", version: OLD })).toBeNull();
  });

  it("the note is sent with surrounding whitespace removed", () => {
    expect(reportBody({ field: "findings", note: "  x  ", status: "idle", version: OLD })).toEqual({ zh_summary_id: OLD, field: "findings", note: "x" });
  });

  it("a summary without an ID on screen records nothing", () => {
    expect(openedForm(null).version).toBeNull();
    expect(editedForm(clearedForm(), { field: "findings" }, null).version).toBeNull();
  });
});
