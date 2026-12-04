// 搜尋框最多打幾個字（Kevin 2026-12-04 決定 17 甲）：前端的上限和後端設定 config/retrieval.yaml 的 query_max_length 同一個數，
// 改了設定沒改前端（或反過來）就失敗；找論文與系統首頁兩種搜尋框都帶這個上限。
import "../../i18n";

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { SEARCH_QUERY_MAX_LENGTH } from "../../pages/search-filters";
import { SearchBox } from "./SearchBox";

const RETRIEVAL = readFileSync(fileURLToPath(new URL("../../../../config/retrieval.yaml", import.meta.url)), "utf-8");
const backendMax = Number(/^query_max_length:\s*(\d+)\s*$/m.exec(RETRIEVAL)?.[1]);

describe("search box max length", () => {
  it("is the backend's query_max_length (config/retrieval.yaml)", () => {
    expect(backendMax).toBeGreaterThan(0);
    expect(SEARCH_QUERY_MAX_LENGTH).toBe(backendMax);
  });

  it.each(["search", "home"] as const)("the %s box carries it", (variant) => {
    const html = renderToStaticMarkup(<SearchBox variant={variant} query={undefined} examples={false} onSearch={() => {}} />);
    const inputs = html.match(/<input[^>]*>/g) ?? [];
    expect(inputs).toHaveLength(1);
    expect(inputs[0]).toContain(`maxLength="${String(SEARCH_QUERY_MAX_LENGTH)}"`);
  });
});
