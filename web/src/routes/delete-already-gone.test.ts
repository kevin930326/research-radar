// 論文頁刪除 PDF、刪除手填書目時，後端說那一份已經不見了（mcp-1225 PR 1；Kevin 2026-12-23 決定：畫面自己變成刪除後的樣子）。
// 這裡用真的 sendPaperWrite（世代號、401、換人都照正式的規則），只有請求是假的。處理器做的事（重讀、收起確認）在
// e2e/paper-my-pdf.spec.ts。只有 404 而且代碼是 `not_found` 才算「不見了」。
import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import { sendDelete } from "./paper-my-pdf";
import { sendPaperWrite, type PaperWrite } from "./paper-write";
import { clearMemberQueries } from "./session";

const MEMBER = "00000000-0000-4000-8000-00000000000a";

type Answer = Awaited<ReturnType<Parameters<typeof sendDelete>[1]>>;

/** 和 usePaperWrite 一樣送（`alwaysFollow`），只是換人與回登入頁換成記下來。 */
function setUp() {
  const queryClient = new QueryClient();
  const onSignedOut = vi.fn();
  const onMemberChanged = vi.fn();
  const write = <T, R>(request: PaperWrite<T, R>) =>
    sendPaperWrite(queryClient, request, onSignedOut, { expectedMemberId: MEMBER, onMemberChanged, alwaysFollow: true });
  return { queryClient, onSignedOut, onMemberChanged, write };
}

describe("sendDelete when the server says it is already gone", () => {
  it.each<[string, Answer, string]>([
    ["404 not_found: already gone", { kind: "failed", status: 404, code: "not_found" }, "alreadyGone"],
    ["404 with another code: as before", { kind: "failed", status: 404, code: "route_missing" }, "unchanged"],
    ["404 without a code: as before", { kind: "failed", status: 404, code: null }, "unchanged"],
    ["another status with the same code: failed", { kind: "failed", status: 500, code: "not_found" }, "failed"],
    ["deleted here: not 'already gone'", { kind: "done", data: {} }, "deleted"],
  ])("%s", async (_label, answer, outcome) => {
    const { write, onSignedOut, onMemberChanged } = setUp();
    const request = vi.fn(async () => answer);
    expect(await sendDelete(write, request)).toBe(outcome);
    // 只送一次，不重試。
    expect(request).toHaveBeenCalledExactlyOnceWith(MEMBER);
    expect(onSignedOut).not.toHaveBeenCalled();
    expect(onMemberChanged).not.toHaveBeenCalled();
  });

  it("404 whose body cannot be read as JSON (the request throws): failed, like a network error", async () => {
    // 中間的代理回 404 加一頁 HTML：產生的用戶端 JSON.parse 丟 SyntaxError，不會走到上面看狀態碼那一段。
    const { write, onSignedOut, onMemberChanged } = setUp();
    const request = vi.fn(() => Promise.reject(new SyntaxError("not JSON")));
    expect(await sendDelete(write, request)).toBe("failed");
    expect(request).toHaveBeenCalledExactlyOnceWith(MEMBER);
    expect(onSignedOut).not.toHaveBeenCalled();
    expect(onMemberChanged).not.toHaveBeenCalled();
  });

  it("the member changed while it was on the way: unchanged, the new member's page is left alone", async () => {
    const { queryClient, write } = setUp();
    const outcome = await sendDelete(write, async () => {
      await clearMemberQueries(queryClient);
      return { kind: "failed", status: 404, code: "not_found" };
    });
    expect(outcome).toBe("unchanged");
  });

  it("401 and another member (409) still follow their own way", async () => {
    const signedOut = setUp();
    expect(await sendDelete(signedOut.write, async () => ({ kind: "signedOut" }))).toBe("unchanged");
    expect(signedOut.onSignedOut).toHaveBeenCalledTimes(1);
    const changed = setUp();
    expect(await sendDelete(changed.write, async () => ({ kind: "memberChanged" }))).toBe("unchanged");
    expect(changed.onMemberChanged).toHaveBeenCalledTimes(1);
  });
});
