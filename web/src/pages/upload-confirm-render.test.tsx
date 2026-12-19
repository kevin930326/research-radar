// 上傳頁第三段第一次畫的樣子（Story 6.9；react-dom/server 靜態渲染，effect 不跑）：按了「不加入」還沒送出的，標題旁的等確認篇數、
// 總結、表格那一列、那一張都扣掉（全站一個算法）；手填書目、要不要換的那一張畫出來的字。資料全是假的。
import "../i18n";

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterContextProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { UploadListItemResponse, UploadStatus } from "../generated/model";
import { declineLater, resetUploadsForTest, switchUploadsTo } from "../routes/upload-session";
import { UploadPage } from "./UploadPage";

const A = "00000000-0000-4000-8000-00000000000a";
const MIB = 1024 * 1024;

const rootRoute = createRootRoute();
const router = createRouter({
  routeTree: rootRoute.addChildren([
    createRoute({ getParentRoute: () => rootRoute, path: "/upload" }),
    createRoute({ getParentRoute: () => rootRoute, path: "/library" }),
    createRoute({ getParentRoute: () => rootRoute, path: "/papers/$paperId" }),
  ]),
  history: createMemoryHistory({ initialEntries: ["/upload"] }),
});

function item(n: number, status: UploadStatus, extra: Partial<UploadListItemResponse> = {}): UploadListItemResponse {
  return {
    id: `00000000-0000-4000-8000-0000000005${String(n).padStart(2, "0")}`,
    batch_id: "00000000-0000-4000-8000-0000000000b1",
    filename: `file-${n}.pdf`,
    status,
    prior_status: null,
    manual_reason: null,
    declared: true,
    size_bytes: MIB,
    page_count: 12,
    created_at: "2026-12-19T01:00:00Z",
    paper: null,
    candidate: null,
    target_paper: null,
    replace: null,
    ...extra,
  };
}

const paper = { id: "00000000-0000-4000-8000-000000000607", title: "Designing for Trust in Blockchain Platforms", journal: "TEM", journal_issn_l: null, publication_year: 2020 };

function render(items: UploadListItemResponse[], awaiting: number): string {
  const queryClient = new QueryClient();
  queryClient.setQueryData(["upload-items", A], { kind: "found", data: { items, total: items.length } });
  queryClient.setQueryData(["upload-status", A], {
    kind: "found",
    data: { remaining_questions: 1, daily_question_limit: 1, qa_retrieval_only: false, processing_uploads: 0, unseen_uploads: 0, awaiting_confirmation: awaiting },
  });
  queryClient.setQueryData(["upload-storage", A], { kind: "found", data: { used_bytes: 0, limit_bytes: 1610612736 } });
  return renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <RouterContextProvider router={router}>
        <UploadPage memberId={A} onSignedOut={() => {}} onMemberChanged={() => Promise.resolve()} />
      </RouterContextProvider>
    </QueryClientProvider>,
  );
}

const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
const count = (html: string) => /data-confirm-count[^>]*>(\d+)</.exec(html)?.[1];

beforeEach(() => {
  resetUploadsForTest();
  switchUploadsTo(A);
});

afterEach(() => {
  resetUploadsForTest();
});

describe("'not added' pressed and not sent yet", () => {
  const items = [item(0, "matched", { paper }), item(7, "needs_confirm", { candidate: paper }), item(8, "needs_manual")];

  it("before: 2 waiting everywhere", () => {
    const html = render(items, 2);
    expect(count(html)).toBe("2");
    expect(text(html)).toContain("2 篇等你確認");
  });

  it("after: the heading, the summary, the table row and the card all take it off", () => {
    declineLater(A, items[2]!.id);
    const html = render(items, 2);
    expect(count(html)).toBe("1");
    expect(text(html)).toContain("1 篇等你確認");
    expect(text(html)).toContain("1 個沒有加入");
    expect(html).toMatch(/data-confirm-card="declinedHere"/);
    expect(text(html)).toContain("復原");
  });
});

describe("cards", () => {
  it("a candidate: the PDF's filename first, the database paper, 'this one' and 'not it'", () => {
    const html = render([item(7, "needs_confirm", { candidate: paper, filename: "scan0012.pdf" })], 1);
    const card = text(html.slice(html.indexOf("data-confirm-card")));
    expect(card).toMatch(/scan0012\.pdf 資料庫裡的論文 Designing for Trust in Blockchain Platforms TEM · 2020 是這一篇 不是/);
  });

  it("manual entry: five fields, save, only you see it, not added; two or more get 'save all (N)'", () => {
    const one = text(render([item(8, "needs_manual")], 1));
    expect(one).toMatch(/標題 作者 年份 期刊或出處 DOI（選填） 儲存 儲存後只有你看得到 不加入/);
    expect(one).not.toContain("全部儲存");
    expect(text(render([item(8, "needs_manual"), item(9, "needs_manual")], 2))).toContain("全部儲存（ 2 篇）");
  });

  it("replace: the paper, current and new with pages and Taipei upload dates, swap / keep and the warning", () => {
    const replace = {
      current: { filename: "social-commerce-preprint.pdf", page_count: 18, uploaded_at: "2026-09-02T17:00:00Z", size_bytes: 3 * MIB },
      incoming: { filename: "TEM-2023-social-commerce.pdf", page_count: 24, uploaded_at: "2026-11-13T02:00:00Z", size_bytes: 48 * MIB },
    };
    const html = text(render([item(9, "replace_confirm", { paper, replace })], 1));
    expect(html).toMatch(/原本的 social-commerce-preprint\.pdf 18 頁 · 2026-09-03 上傳 新的 TEM-2023-social-commerce\.pdf 24 頁 · 2026-11-13 上傳 換成新的 不換 原本的會刪除，無法復原/);
    expect(html).not.toContain("空間不夠");
  });
});

describe("one count for the whole site", () => {
  it("only routes/upload-queries.ts reads awaiting_confirmation; the upload page uses useAwaitingConfirmation", () => {
    const src = fileURLToPath(new URL("..", import.meta.url));
    const files = (dir: string): string[] =>
      readdirSync(dir).flatMap((name) => {
        const path = join(dir, name);
        if (statSync(path).isDirectory()) return name === "generated" ? [] : files(path);
        return /\.(ts|tsx)$/.test(name) && !name.includes(".test.") ? [path] : [];
      });
    // 註解不算（只看程式）。
    const code = (path: string) => readFileSync(path, "utf-8").replace(/^\s*(\/\/|\*|\/\*\*).*$/gm, "");
    const readers = files(src).filter((path) => code(path).includes("awaiting_confirmation"));
    expect(readers.map((path) => path.slice(src.length))).toEqual(["routes/upload-queries.ts"]);
    expect(readFileSync(join(src, "pages/UploadPage.tsx"), "utf-8")).toContain("useAwaitingConfirmation(memberId)");
  });

  it("leaving is caught with pagehide only, never unload / beforeunload (they break the back-forward cache)", () => {
    const src = fileURLToPath(new URL("..", import.meta.url));
    const session = readFileSync(join(src, "routes/upload-session.ts"), "utf-8").replace(/^\s*\/\/.*$/gm, "");
    expect(session).toContain('addEventListener("pagehide"');
    expect(session).not.toMatch(/["'](before)?unload["']/);
  });
});
