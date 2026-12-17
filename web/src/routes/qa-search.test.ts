// 問答頁網址參數的整理（validateQaSearch，2026-12-16 加上 `entry`）：紀錄編號只收標準寫法的 UUID，其他一律丟掉。
import { describe, expect, it } from "vitest";

import { validateQaSearch } from "./member";

const ID = "5f1e0000-0000-4000-8000-000000000006";
const NONE = { tab: undefined, q: undefined, scope: undefined, entry: undefined };

describe("validateQaSearch", () => {
  it("keeps a record number written the standard way, alone or with the tab", () => {
    expect(validateQaSearch({ entry: ID })).toEqual({ ...NONE, entry: ID });
    expect(validateQaSearch({ entry: ID, tab: "history" })).toEqual({ ...NONE, entry: ID, tab: "history" });
  });

  it.each([
    ["empty", ""],
    ["words", "nonsense"],
    ["a number", 12345],
    ["true", true],
    ["null", null],
    ["a list", [ID]],
    ["an object", { id: ID }],
    ["upper case", ID.toUpperCase()],
    ["one upper-case letter", ID.replace("f", "F")],
    ["no hyphens", ID.replaceAll("-", "")],
    ["braces", `{${ID}}`],
    ["urn", `urn:uuid:${ID}`],
    ["one letter too many", `${ID}0`],
    ["one letter too few", ID.slice(1)],
    ["spaces around", ` ${ID} `],
    ["a line break after", `${ID}\n`],
    ["a letter that is not hexadecimal", ID.replace("5", "g")],
    ["a script", "<script>alert(1)</script>"],
    ["a path", `../${ID}`],
    ["very long", "a".repeat(5000)],
  ])("drops %s", (_, entry) => {
    const result = validateQaSearch({ entry });
    expect(result).toEqual(NONE);
    // 要寫出來：少寫的話路由會把網址上原本的值接回來。
    expect(Object.keys(result)).toContain("entry");
  });

  it("a carried sentence wins over a record; a meaningless one does not count", () => {
    expect(validateQaSearch({ entry: ID, q: "Trust", scope: "lab" })).toEqual({ ...NONE, q: "Trust", scope: "lab" });
    expect(validateQaSearch({ entry: ID, q: 2024 })).toEqual({ ...NONE, q: "2024" });
    expect(validateQaSearch({ entry: ID, q: "  " })).toEqual({ ...NONE, entry: ID });
    expect(validateQaSearch({ entry: ID, q: ["Trust"] })).toEqual({ ...NONE, entry: ID });
  });
});
