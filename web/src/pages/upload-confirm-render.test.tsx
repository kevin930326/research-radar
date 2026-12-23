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
import expected from "../i18n/expected/notice.zh-TW.json";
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

const TEXT: Record<string, string> = { ...expected.strings, ...Object.fromEntries(Object.entries(expected.otherSources).map(([key, entry]) => [key, entry.text])) };
const say = (key: string, values: Record<string, string | number> = {}) => {
  const value = TEXT[`upload:upload.${key}`];
  if (value === undefined) throw new Error(`no expected text ${key}`);
  return value.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name]));
};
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
    expect(text(html)).toContain(say("summary.awaiting", { count: 2 }));
  });

  it("after: the heading, the summary, the table row and the card all take it off", () => {
    declineLater(A, items[2]!.id);
    const html = render(items, 2);
    expect(count(html)).toBe("1");
    expect(text(html)).toContain(say("summary.awaiting", { count: 1 }));
    expect(text(html)).toContain(say("summary.declined", { count: 1 }));
    expect(html).toMatch(/data-confirm-card="declinedHere"/);
    expect(text(html)).toContain(say("confirm.undo"));
  });
});

describe("cards", () => {
  it("a candidate: the PDF's filename first, the database paper, 'this one' and 'not it'", () => {
    const html = render([item(7, "needs_confirm", { candidate: paper, filename: "scan0012.pdf" })], 1);
    const card = text(html.slice(html.indexOf("data-confirm-card")));
    expect(card).toContain(`scan0012.pdf ${say("confirm.inDatabase")} Designing for Trust in Blockchain Platforms TEM · 2020 ${say("confirm.yes")} ${say("confirm.no")}`);
  });

  it("a candidate with the PDF's own title: it comes before the database paper, as plain text with its language", () => {
    const card = (pdfTitle: string | null) => {
      const html = render([item(7, "needs_confirm", { candidate: paper, filename: "scan0012.pdf", pdf_title: pdfTitle })], 1);
      return html.slice(html.indexOf("data-confirm-card"));
    };
    const english = card("DESIGNING FOR TRUST");
    expect(text(english)).toContain(`scan0012.pdf ${say("confirm.inPdf")} DESIGNING FOR TRUST ${say("confirm.inDatabase")} Designing for Trust in Blockchain Platforms`);
    expect(/data-confirm-pdf-title.*?lang="([^"]*)"/.exec(english)?.[1]).toBe("en");
    // 「平台信任」（測試裡不寫死中文）。
    const chinese = card(String.fromCodePoint(0x5e73, 0x53f0, 0x4fe1, 0x4efb));
    expect(/data-confirm-pdf-title.*?lang="([^"]*)"/.exec(chinese)?.[1]).toMatch(/^zh/);
    expect(card("<b>x</b>")).toContain("&lt;b&gt;x&lt;/b&gt;");
    for (const none of [null, ""]) {
      expect(card(none)).not.toContain("data-confirm-pdf-title");
      expect(text(card(none))).not.toContain(say("confirm.inPdf"));
    }
  });

  it("the table marks a manual entry from the list alone (nothing saved on this page), and no other row", () => {
    const row = (extra: Partial<UploadListItemResponse>) => text(render([item(8, "matched", { paper: { ...paper, journal: null }, ...extra })], 0));
    for (const key of ["manual", "unverified"]) {
      expect(row({ is_manual_entry: true })).toContain(say(`confirm.${key}`));
      expect(row({ is_manual_entry: false })).not.toContain(say(`confirm.${key}`));
      expect(row({})).not.toContain(say(`confirm.${key}`));
    }
  });

  it("a manual entry whose PDF was swapped, is a duplicate, or was not swapped has no marks in the table", () => {
    for (const [status, prior, key] of [["matched", "replace_confirm", "replaced"], ["duplicate", "needs_manual", "duplicate"], ["declined", "replace_confirm", "kept"], ["expired", "replace_confirm", "kept"]] as const) {
      const html = text(render([item(8, status, { prior_status: prior, paper: { ...paper, journal: null }, is_manual_entry: true })], 0));
      expect(html, status).toContain(paper.title);
      expect(html, status).toContain(say(`row.${key}`));
      for (const mark of ["manual", "unverified"]) expect(html, status).not.toContain(say(`confirm.${mark}`));
    }
  });

  it("manual entry: five fields, save, only you see it, not added; two or more get 'save all (N)'", () => {
    const oneHtml = render([item(8, "needs_manual")], 1);
    expect(text(oneHtml)).toContain(["title", "authors", "year", "venue", "doi", "save", "saveNote", "decline"].map((key) => say(`confirm.${key}`)).join(" "));
    // 只有一張：沒有「全部儲存」（看原始的 HTML，不是拿掉標籤之後的字）。
    expect(oneHtml).toContain('data-confirm="save"');
    expect(oneHtml).not.toContain('data-confirm="save-all"');
    const two = render([item(8, "needs_manual"), item(9, "needs_manual")], 2);
    expect(text(two.slice(two.indexOf("data-confirm=\"save-all\""))).replace(/ /g, "")).toContain(say("confirm.saveAll", { count: 2 }).replace(/ /g, ""));
  });

  it("replace: the paper, current and new with pages and Taipei upload dates, swap / keep and the warning", () => {
    const replace = {
      current: { filename: "social-commerce-preprint.pdf", page_count: 18, uploaded_at: "2026-09-02T17:00:00Z", size_bytes: 3 * MIB },
      incoming: { filename: "TEM-2023-social-commerce.pdf", page_count: 24, uploaded_at: "2026-11-13T02:00:00Z", size_bytes: 48 * MIB },
    };
    const html = text(render([item(9, "replace_confirm", { paper, replace })], 1));
    expect(html).toContain(
      [
        say("confirm.current"),
        "social-commerce-preprint.pdf",
        say("confirm.version", { pages: 18, date: "2026-09-03" }),
        say("confirm.incoming"),
        "TEM-2023-social-commerce.pdf",
        say("confirm.version", { pages: 24, date: "2026-11-13" }),
        say("confirm.swap"),
        say("confirm.keep"),
        say("confirm.swapNote"),
      ].join(" "),
    );
    expect(html).not.toContain(say("confirm.noSpace", { more: 45, left: 0 }).slice(0, 4));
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

  it("leaving is caught with pagehide only, never unload / beforeunload anywhere in src (they break the back-forward cache)", () => {
    const src = fileURLToPath(new URL("..", import.meta.url));
    const self = fileURLToPath(import.meta.url);
    // web/src 底下每一個檔（測試、樣式、JSON 都算），只排除產生的檔（generated）與這一條守門測試自己。
    const files = (dir: string): string[] =>
      readdirSync(dir).flatMap((name) => {
        const path = join(dir, name);
        if (statSync(path).isDirectory()) return name === "generated" ? [] : files(path);
        return path === self ? [] : [path];
      });
    const code = (path: string) => readFileSync(path, "utf-8").replace(/^\s*(\/\/|\*|\/\*\*).*$/gm, "");
    const all = files(src);
    expect(all.length).toBeGreaterThan(50);
    expect(all.some((path) => path.endsWith(".test.ts"))).toBe(true);
    expect(all.some((path) => path.endsWith(".json"))).toBe(true);
    expect(all.filter((path) => /["'`](before)?unload["'`]|\bon(before)?unload\b/.test(code(path))).map((path) => path.slice(src.length))).toEqual([]);
    expect(code(join(src, "routes/upload-session.ts"))).toContain('addEventListener("pagehide"');
  });
});
