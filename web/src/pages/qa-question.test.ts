// 送出前的問題整理、「整理這個方向已有的研究」的前綴、說明關掉的記號（Story 5.4）。
import { afterEach, describe, expect, it, vi } from "vitest";

import { closeNote, noteClosed, NOTE_KEY } from "./qa-note";
import { cleanQuestion, organizeQuestion, QUESTION_MAX_LENGTH } from "./qa-question";

describe("cleanQuestion", () => {
  it.each([
    ["  one \n\ttwo\r\nthree  ", "one  two three"],
    ["one two three\u0000four", "one two three four"],
    ["one​two‮three﻿", "onetwothree"],
    ["\u{1f469}‍\u{1f4bb}", "\u{1f469}‍\u{1f4bb}"],
    ["one\ud800two", "onetwo"],
    [" \n​ ", ""],
  ])("%j → %j", (from, to) => {
    expect(cleanQuestion(from)).toBe(to);
  });
});

describe("organizeQuestion", () => {
  const PREFIX = "Sort: ";

  it("puts the prefix in front, once", () => {
    expect(organizeQuestion(PREFIX, "one")).toBe("Sort: one");
    expect(organizeQuestion(PREFIX, "Sort: one")).toBe("Sort: one");
  });

  it("never goes over the limit, and never cuts a character in half", () => {
    const cut = organizeQuestion(PREFIX, "\u{1f469}".repeat(QUESTION_MAX_LENGTH));
    expect(Array.from(cut)).toHaveLength(QUESTION_MAX_LENGTH);
    expect(cut.endsWith("\u{1f469}")).toBe(true);
  });
});

describe("the closed note mark", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("stores one mark and nothing else", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("window", { localStorage: { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => store.set(key, value) } });
    expect(noteClosed()).toBe(false);
    closeNote();
    expect(noteClosed()).toBe(true);
    expect([...store]).toEqual([[NOTE_KEY, "1"]]);
  });

  it("a browser that blocks storage does not break the page", () => {
    vi.stubGlobal("window", {
      get localStorage(): Storage {
        throw new DOMException("denied", "SecurityError");
      },
    });
    expect(noteClosed()).toBe(false);
    expect(() => closeNote()).not.toThrow();
  });
});
