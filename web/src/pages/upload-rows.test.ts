// 上傳頁那一列的字與總結算在哪一項（Story 6.8；ADR-0013「畫面怎麼分得出」第 3 點的對照表逐列一個測試，其餘照狀態表）。
import { describe, expect, it } from "vitest";

import type { UploadStatus } from "../generated/model";
import { formatBytes, notAdded, remainingMb, summarize, uploadRowView } from "./upload-rows";

describe("ADR-0013 status table (how the screen tells the 3 apart)", () => {
  it.each<[string, UploadStatus, UploadStatus | null, ReturnType<typeof uploadRowView>]>([
    ["matched after replace_confirm: replaced", "matched", "replace_confirm", { view: { shape: "title", mark: "replaced" }, category: "replaced" }],
    ["declined after replace_confirm: kept", "declined", "replace_confirm", { view: { shape: "title", mark: "kept" }, category: "kept" }],
    ["expired after replace_confirm: kept", "expired", "replace_confirm", { view: { shape: "title", mark: "kept" }, category: "kept" }],
    ["declined after needs_manual: declined", "declined", "needs_manual", { view: { shape: "text", text: "declined", tone: "tertiary" }, category: "declined" }],
    ["declined after failed (delete): declined", "declined", "failed", { view: { shape: "text", text: "declined", tone: "tertiary" }, category: "declined" }],
    ["declined after mismatch_confirm: declined", "declined", "mismatch_confirm", { view: { shape: "text", text: "declined", tone: "tertiary" }, category: "declined" }],
    ["expired otherwise: PDF gone, counted as failed", "expired", "failed", { view: { shape: "text", text: "expired", tone: "primary" }, category: "failed" }],
    ["over_quota with any prior: over quota", "over_quota", "identifying", { view: { shape: "overQuota" }, category: "overQuota" }],
  ])("%s", (_name, status, prior, expected) => {
    expect(uploadRowView(status, prior)).toEqual(expected);
  });

  it("over_quota is the same whatever came before", () => {
    for (const prior of [null, "needs_manual", "mismatch_confirm", "failed"] as const) {
      expect(uploadRowView("over_quota", prior).category).toBe("overQuota");
    }
  });
});

describe("the rest of the status table (EXPERIENCE.md screen 14)", () => {
  it.each<[UploadStatus, ReturnType<typeof uploadRowView>]>([
    ["received", { view: { shape: "identifying" }, category: "processing" }],
    ["identifying", { view: { shape: "identifying" }, category: "processing" }],
    ["matched", { view: { shape: "title", mark: "added" }, category: "added" }],
    ["duplicate", { view: { shape: "title", mark: "duplicate" }, category: "duplicate" }],
    ["needs_confirm", { view: { shape: "card", text: "confirm" }, category: "awaiting" }],
    ["needs_manual", { view: { shape: "card", text: "manual" }, category: "awaiting" }],
    ["replace_confirm", { view: { shape: "card", text: "replace" }, category: "awaiting" }],
    ["mismatch_confirm", { view: { shape: "blank" }, category: "awaiting" }],
    ["lookup_deferred", { view: { shape: "text", text: "deferred", tone: "secondary" }, category: "deferred" }],
    ["failed", { view: { shape: "failed" }, category: "failed" }],
  ])("%s", (status, expected) => {
    expect(uploadRowView(status, null)).toEqual(expected);
  });
});

describe("summary", () => {
  it("lists the parts in the screen-14 order, skips zeros, counts each PDF once", () => {
    const rows = (["failed", "added", "awaiting", "duplicate", "added", "declined", "overQuota", "kept", "replaced", "deferred"] as const).map(
      (category) => ({ category, outOfScope: false }),
    );
    const result = summarize([...rows, { category: "added", outOfScope: true }, { category: "cancelled", outOfScope: false }, { category: "rejected", outOfScope: false }]);
    expect(result.total).toBe(11);
    expect(result.parts.map((part) => part.item)).toEqual(["added", "duplicate", "replaced", "kept", "awaiting", "deferred", "failed", "overQuota", "declined"]);
    expect(result.parts[0]).toEqual({ item: "added", count: 3 });
    expect(result.outOfScope).toBe(1);
    expect(result.parts.reduce((sum, part) => sum + part.count, 0)).toBe(result.total);
  });

  it("'not added' leaves out what is in the library and what was cancelled", () => {
    expect(["added", "duplicate", "replaced", "kept", "cancelled"].map((category) => notAdded(category as never))).toEqual([false, false, false, false, false]);
    expect(["awaiting", "deferred", "failed", "overQuota", "declined", "rejected", "processing"].every((category) => notAdded(category as never))).toBe(true);
  });
});

describe("storage numbers", () => {
  it("MB below 1 GB, GB with up to two decimals above", () => {
    expect(formatBytes(212 * 1024 * 1024 + 5)).toBe("212 MB");
    expect(formatBytes(1.5 * 1024 ** 3)).toBe("1.5 GB");
    expect(formatBytes(1.46 * 1024 ** 3)).toBe("1.46 GB");
  });

  it("remaining MB never goes negative", () => {
    expect(remainingMb(10, 41 * 1024 * 1024 + 10)).toBe(41);
    expect(remainingMb(2, 1)).toBe(0);
  });
});
