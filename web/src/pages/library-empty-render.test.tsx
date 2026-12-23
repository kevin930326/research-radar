// 空的文獻庫（epic-6g PR 6，題 35；react-dom/server 靜態渲染）：有等確認的論文時，「有 N 篇等你確認」在「還沒有論文」上面；
// 0 篇、還沒讀到時什麼都不放（不留空的一塊）。
import "../i18n";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterContextProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it } from "vitest";

import listFixtures from "../../e2e/fixtures/paper-list.json";
import fixtures from "../../e2e/fixtures/papers.json";
import expected from "../i18n/expected/notice.zh-TW.json";
import { libraryListKey } from "../routes/paper-queries";
import { resetUploadsForTest, switchUploadsTo } from "../routes/upload-session";
import { LibraryPage } from "./LibraryPage";

const A = "00000000-0000-4000-8000-00000000000a";
const CONFIG = listFixtures.clientConfig;
const TEXT = expected.strings as Record<string, string>;

const rootRoute = createRootRoute();
const router = createRouter({
  routeTree: rootRoute.addChildren([
    createRoute({ getParentRoute: () => rootRoute, path: "/library" }),
    createRoute({ getParentRoute: () => rootRoute, path: "/upload" }),
  ]),
  history: createMemoryHistory({ initialEntries: ["/library"] }),
});

function render(awaiting: number | null): string {
  const queryClient = new QueryClient();
  queryClient.setQueryData(["client-config"], { kind: "found", config: CONFIG });
  queryClient.setQueryData(["display-names"], { kind: "found", names: fixtures.displayNames });
  queryClient.setQueryData(libraryListKey(CONFIG.library_page_size, A), { kind: "found", list: { items: [], pending: [], next_cursor: null, total: 0 }, readAs: A });
  queryClient.setQueryData(["upload-items", A], { kind: "found", data: { items: [], total: 0 } });
  if (awaiting !== null) {
    queryClient.setQueryData(["upload-status", A], {
      kind: "found",
      data: { remaining_questions: 1, daily_question_limit: 1, qa_retrieval_only: false, processing_uploads: 0, unseen_uploads: 0, awaiting_confirmation: awaiting },
    });
  }
  return renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <RouterContextProvider router={router}>
        <LibraryPage shown={undefined} memberId={A} onMore={() => {}} onSignedOut={() => {}} onMemberChanged={() => {}} />
      </RouterContextProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  resetUploadsForTest();
  switchUploadsTo(A);
});

describe("an empty library with uploads waiting for me", () => {
  it("2 waiting: the line above 'no papers yet', linking to the third section of the upload page; no filters come with it", () => {
    const html = render(2);
    const line = html.indexOf("data-library-awaiting");
    expect(line).toBeGreaterThan(0);
    expect(line).toBeLessThan(html.indexOf(TEXT["library:library.empty.message"]!));
    expect(html).toContain(TEXT["library:library.awaiting.count"]!.replace("{{count}}", "2"));
    expect(html).toContain('href="/upload#upload-confirm"');
    expect(html).not.toContain("data-library-filters");
  });

  it("0 waiting, or not known yet: exactly the same page without the line", () => {
    const none = render(0);
    expect(none).toContain(TEXT["library:library.empty.message"]!);
    expect(none).not.toContain("data-library-awaiting");
    expect(render(null)).toBe(none);
    // 空的那一塊裡第一個就是訊息條，上面沒有空的段落。
    expect(none).toMatch(/data-state="empty"><div role="status"/);
  });
});
