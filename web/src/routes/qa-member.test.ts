// 問答頁只換網址參數時沿用成員（memberToKeep，Kevin 2026-12-17 選 B）：四個條件都成立才沿用，少一個就照問。
import { describe, expect, it } from "vitest";

import type { Member } from "../datasource/types";
import { isQaPath, memberToKeep } from "./qa-member";

const ME: Member = { member_id: "00000000-0000-4000-8000-000000000001", display_name: "Me" } as Member;
const OTHER: Member = { member_id: "00000000-0000-4000-8000-000000000002", display_name: "Other" } as Member;
const ENTRY = "5f1e0000-0000-4000-8000-000000000006";
const at = (href: string) => ({ pathname: new URL(href, "https://site.invalid").pathname, href });

/** 四個條件都成立的樣子：在問答頁、只換網址參數、快取與畫面是同一位。 */
const KEEP = { preload: false, from: at("/qa"), to: at(`/qa?entry=${ENTRY}`), cached: ME, shown: ME };

describe("memberToKeep", () => {
  it("keeps the cached member when all four hold", () => {
    expect(memberToKeep(KEEP)).toBe(ME);
    // 拿掉編號、切手機分頁、換另一筆、收下帶來的句子，都是同一種。
    expect(memberToKeep({ ...KEEP, from: at(`/qa?entry=${ENTRY}`), to: at("/qa") })).toBe(ME);
    expect(memberToKeep({ ...KEEP, from: at(`/qa?entry=${ENTRY}`), to: at(`/qa?tab=history&entry=${ENTRY}`) })).toBe(ME);
    expect(memberToKeep({ ...KEEP, from: at("/qa?q=words"), to: at("/qa") })).toBe(ME);
  });

  it("keeps the cached one, not the one on the screen, when they are the same member", () => {
    const fresher = { ...ME, display_name: "Me again" };
    expect(memberToKeep({ ...KEEP, cached: fresher })).toBe(fresher);
  });

  it("(a) asks when the page before was not the questions page, or there was none yet", () => {
    expect(memberToKeep({ ...KEEP, from: undefined })).toBeNull();
    for (const href of ["/", "/search?q=qa", "/library", "/papers/qa", "/qa/x", "/qaa", "/login?next=%2Fqa"]) {
      expect(memberToKeep({ ...KEEP, from: at(href) }), href).toBeNull();
    }
  });

  it("(b) asks when it goes to another page", () => {
    for (const href of ["/", "/search", "/papers/5f1e0000-0000-4000-8000-000000000001", "/qa/x", "/coverage"]) {
      expect(memberToKeep({ ...KEEP, to: at(href) }), href).toBeNull();
    }
  });

  it("(c) asks when the address is the same (router.invalidate after a switch)", () => {
    expect(memberToKeep({ ...KEEP, from: at("/qa"), to: at("/qa") })).toBeNull();
    expect(memberToKeep({ ...KEEP, from: at(`/qa?entry=${ENTRY}`), to: at(`/qa?entry=${ENTRY}`) })).toBeNull();
  });

  it("(d) asks when the cache has no member, or another member than the screen", () => {
    expect(memberToKeep({ ...KEEP, cached: undefined })).toBeNull();
    expect(memberToKeep({ ...KEEP, cached: null })).toBeNull();
    expect(memberToKeep({ ...KEEP, shown: undefined })).toBeNull();
    expect(memberToKeep({ ...KEEP, cached: OTHER })).toBeNull();
    expect(memberToKeep({ ...KEEP, shown: OTHER })).toBeNull();
  });

  it("asks when preloading", () => {
    expect(memberToKeep({ ...KEEP, preload: true })).toBeNull();
  });
});

describe("isQaPath", () => {
  it("matches the questions page the way the router does", () => {
    for (const path of ["/qa", "/qa/", "/qa//", "/QA", "/Qa/"]) expect(isQaPath(path), path).toBe(true);
    for (const path of ["/", "/qa/x", "/qaa", "/xqa", "qa", "/search"]) expect(isQaPath(path), path).toBe(false);
  });
});
