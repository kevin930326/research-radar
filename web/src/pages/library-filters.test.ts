// 我的文獻庫的篩選（Story 6.11）：網址參數怎麼讀、查詢鍵怎麼組；沒有篩選時查詢鍵和 6.11 之前一樣（INVENTORY F22）。
import { describe, expect, it } from "vitest";

import { libraryListKey } from "../routes/paper-queries";
import { hasLibraryFilters, libraryFiltersKey, libraryFiltersOf, validateLibrarySearch } from "./library-filters";

const A = "00000000-0000-4000-8000-00000000000a";

describe("validateLibrarySearch", () => {
  it("keeps what it understands, drops the rest", () => {
    expect(validateLibrarySearch({})).toEqual({});
    expect(validateLibrarySearch({ added_via: "upload", has_my_pdf: true, out_of_scope: "true", shown: 100 })).toEqual({
      added_via: "upload",
      has_my_pdf: true,
      out_of_scope: true,
      shown: 100,
    });
    expect(validateLibrarySearch({ added_via: "shared_list" })).toEqual({ added_via: "shared_list" });
    expect(validateLibrarySearch({ added_via: "manual" })).toEqual({ added_via: "manual" });
  });

  it("an unknown 'added via' is 'all'; switches only turn on with true", () => {
    expect(validateLibrarySearch({ added_via: "other", has_my_pdf: false, out_of_scope: "yes", shown: 0 })).toEqual({});
    expect(validateLibrarySearch({ added_via: undefined, shown: 1.5 })).toEqual({});
  });
});

describe("filters and the query key", () => {
  it("libraryFiltersOf leaves out 'shown'", () => {
    expect(libraryFiltersOf({ shown: 100, has_my_pdf: true })).toEqual({ has_my_pdf: true });
    expect(libraryFiltersOf({ shown: 100 })).toEqual({});
  });

  it("hasLibraryFilters", () => {
    expect(hasLibraryFilters({})).toBe(false);
    expect(hasLibraryFilters({ added_via: "manual" })).toBe(true);
    expect(hasLibraryFilters({ out_of_scope: true })).toBe(true);
  });

  it("the key part is fixed in order, empty without filters", () => {
    expect(libraryFiltersKey({})).toBe("");
    expect(libraryFiltersKey({ out_of_scope: true, has_my_pdf: true, added_via: "upload" })).toBe("added_via=upload&has_my_pdf=true&out_of_scope=true");
    expect(libraryFiltersKey({ has_my_pdf: true })).toBe("has_my_pdf=true");
  });

  it("without filters the library key is the same as before Story 6.11 (F22); with filters it adds one part", () => {
    expect(libraryListKey(50, A)).toEqual(["library", 50, A]);
    expect(libraryListKey(50, A, "")).toEqual(["library", 50, A]);
    expect(libraryListKey(50)).toEqual(["library", 50]);
    expect(libraryListKey(50, A, "has_my_pdf=true")).toEqual(["library", 50, A, "has_my_pdf=true"]);
  });
});
