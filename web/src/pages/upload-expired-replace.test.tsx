// 上傳頁表格「沒有換」那一列寫哪一句（mcp-1225 PR 1；Kevin 2026-12-23 決定）：等確認取代滿 7 天到期、而且這一篇已經沒有自己的 PDF
// （清單的 `has_my_pdf` 明確是 false）只寫「沒有換」；其他照舊寫長句。短句是長句的開頭，所以寫短句的那幾條都另外斷言沒有長句。
// react-dom/server 靜態渲染（ADR-0036 第 7 點，effect 不跑），資料全是假的。
import "../i18n";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterContextProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { UploadListItemResponse, UploadStatus } from "../generated/model";
import expected from "../i18n/expected/notice.zh-TW.json";
import { resetUploadsForTest } from "../routes/upload-session";
import { UploadPage } from "./UploadPage";

const A = "00000000-0000-4000-8000-00000000000a";
const TEXT: Record<string, string> = expected.strings;
const LONG = TEXT["upload:upload.row.kept"]!;
const SHORT = TEXT["upload:upload.row.keptGone"]!;
const TITLE = "Designing for Trust in Blockchain Platforms";

const rootRoute = createRootRoute();
const router = createRouter({
  routeTree: rootRoute.addChildren([
    createRoute({ getParentRoute: () => rootRoute, path: "/upload" }),
    createRoute({ getParentRoute: () => rootRoute, path: "/library" }),
    createRoute({ getParentRoute: () => rootRoute, path: "/papers/$paperId" }),
  ]),
  history: createMemoryHistory({ initialEntries: ["/upload"] }),
});

/** 那一列右邊的字（標籤拿掉）。 */
function row(status: UploadStatus, prior: UploadStatus, extra: Partial<UploadListItemResponse> = {}): string {
  const item: UploadListItemResponse = {
    id: "00000000-0000-4000-8000-000000000501",
    batch_id: "00000000-0000-4000-8000-0000000000b1",
    filename: "file-1.pdf",
    status,
    prior_status: prior,
    manual_reason: null,
    declared: true,
    size_bytes: 10,
    page_count: 12,
    created_at: "2026-12-19T01:00:00Z",
    paper: { id: "00000000-0000-4000-8000-000000000607", title: TITLE, journal: "TEM", journal_issn_l: null, publication_year: 2020 },
    candidate: null,
    target_paper: null,
    replace: null,
    ...extra,
  };
  const queryClient = new QueryClient();
  queryClient.setQueryData(["upload-items", A], { kind: "found", data: { items: [item], total: 1 } });
  queryClient.setQueryData(["upload-storage", A], { kind: "found", data: { used_bytes: 0, limit_bytes: 1610612736 } });
  const html = renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <RouterContextProvider router={router}>
        <UploadPage memberId={A} onSignedOut={() => {}} onMemberChanged={() => Promise.resolve()} />
      </RouterContextProvider>
    </QueryClientProvider>,
  );
  const table = html.slice(html.indexOf("data-upload-table"));
  expect(table).toContain('data-upload-row="kept"');
  return table.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
}

beforeEach(() => resetUploadsForTest());
afterEach(() => resetUploadsForTest());

describe("a replace that expired after 7 days", () => {
  it("the short sentence is the start of the long one (so the tests below check both)", () => {
    expect(LONG.startsWith(SHORT)).toBe(true);
    expect(LONG).not.toBe(SHORT);
  });

  it("I have no PDF of that paper any more: only the short sentence, still under the title", () => {
    const shown = row("expired", "replace_confirm", { has_my_pdf: false });
    expect(shown).toContain(TITLE);
    expect(shown).toContain(SHORT);
    expect(shown).not.toContain(LONG);
  });

  it("the paper cannot be seen any more: the short sentence without a title", () => {
    const shown = row("expired", "replace_confirm", { has_my_pdf: false, paper: null });
    expect(shown).not.toContain(TITLE);
    expect(shown).toContain(SHORT);
    expect(shown).not.toContain(LONG);
  });

  it.each<[string, Partial<UploadListItemResponse>]>([
    ["I still have one", { has_my_pdf: true }],
    ["null (not known)", { has_my_pdf: null }],
    ["the field is missing", {}],
  ])("%s: the long sentence", (_label, extra) => {
    expect(row("expired", "replace_confirm", extra)).toContain(LONG);
  });

  it("'keep the current one' keeps the long sentence whatever the field says", () => {
    expect(row("declined", "replace_confirm", { has_my_pdf: false })).toContain(LONG);
  });
});
