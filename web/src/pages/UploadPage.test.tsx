// 上傳頁（Story 6.8）第一次畫的樣子：用 react-dom/server 靜態渲染（ADR-0036 第 7 點，沒有 DOM、effect 不跑）。
// - 從首頁帶過來的 PDF（6.11 會接上）：是這一位帶的就展開第一段、停在「已選 N 個 PDF」，勾選框不勾，沒有建批次（紅線：
//   下載聲明一定要這次在勾選框做出來）；別人帶的不收。
// - 共用的上傳狀態還是上一位的那一刻（換人時外框的 layout effect 還沒清），這一位的頁面也不畫上一位的列（檔名是別人的）。
// 資料全是假的。
import "../i18n";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterContextProvider, createMemoryHistory, createRootRoute, createRoute, createRouter } from "@tanstack/react-router";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { datasource } from "../datasource";
import expected from "../i18n/expected/notice.zh-TW.json";
import { carryFiles, declarationFromCheckbox, resetUploadsForTest, startUpload } from "../routes/upload-session";
import { UploadPage } from "./UploadPage";

const A = "00000000-0000-4000-8000-00000000000a";
const B = "00000000-0000-4000-8000-00000000000b";
const BATCH = "00000000-0000-4000-8000-0000000000b1";
const TEXT: Record<string, string> = expected.strings;
const uploads = datasource.uploads!;

const rootRoute = createRootRoute();
const router = createRouter({
  routeTree: rootRoute.addChildren([
    createRoute({ getParentRoute: () => rootRoute, path: "/upload" }),
    createRoute({ getParentRoute: () => rootRoute, path: "/library" }),
    createRoute({ getParentRoute: () => rootRoute, path: "/papers/$paperId" }),
  ]),
  history: createMemoryHistory({ initialEntries: ["/upload"] }),
});

function pdf(name: string): File {
  return new File([new Uint8Array(10)], name, { type: "application/pdf" });
}

function render(memberId: string): string {
  // 清單讀到是空的（沒有以前的項目）。
  const queryClient = new QueryClient();
  queryClient.setQueryData(["upload-items", memberId], { kind: "found", data: { items: [], total: 0 } });
  return renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <RouterContextProvider router={router}>
        <UploadPage memberId={memberId} onSignedOut={() => {}} onMemberChanged={() => Promise.resolve()} />
      </RouterContextProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  resetUploadsForTest();
  vi.spyOn(uploads, "createBatch").mockResolvedValue({ kind: "done", data: { id: BATCH } as never });
  vi.spyOn(uploads, "sendFile").mockReturnValue(new Promise(() => {}));
});

afterEach(() => {
  vi.restoreAllMocks();
  resetUploadsForTest();
});

describe("files carried from the home page (red line: the declaration is never assumed)", () => {
  it("stop at 'N PDFs selected' with the first section open and the declaration unchecked; nothing is sent", () => {
    carryFiles(A, [pdf("a.pdf"), pdf("b.pdf")]);
    const html = render(A);
    expect(html).toContain("data-upload-chosen");
    expect(html).toContain(TEXT["upload:upload.chosen.count"]!.replace("{{count}}", '<span class="font-mono tracking-002 ">2</span>'));
    expect(html).toMatch(/<input type="checkbox" data-upload="declare"(?![^>]*checked)[^>]*>/);
    expect(html).not.toMatch(/data-upload="start" data-blocked/);
    expect(uploads.createBatch).not.toHaveBeenCalled();
  });

  it("with rows already in the table the first section still opens at 'N PDFs selected'", async () => {
    await startUpload(A, [pdf("earlier.pdf")], declarationFromCheckbox(false, false), () => {});
    carryFiles(A, [pdf("a.pdf")]);
    const html = render(A);
    expect(html).toContain("earlier.pdf");
    expect(html).toContain("data-upload-chosen");
    expect(html).not.toContain('data-upload="again"');
  });

  it("files carried by another member are not shown", () => {
    carryFiles(A, [pdf("a.pdf")]);
    expect(render(B)).not.toContain("data-upload-chosen");
  });
});

describe("member change", () => {
  it("the page for B never draws A's rows, even while the shared state is still A's", async () => {
    await startUpload(A, [pdf("only-a.pdf")], declarationFromCheckbox(true, false), () => {});
    expect(render(A)).toContain("only-a.pdf");
    expect(render(B)).not.toContain("only-a.pdf");
  });
});
