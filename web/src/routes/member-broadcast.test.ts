// 各分頁之間的「身分可能變了」提示（完整審查 09-H1；routes/member-broadcast.ts）。不用畫面：
// - checkMemberAfterHint：收到提示之後重問「我是誰」的三種結果（沒有人、換人、同一位）與問不到；確認進行中的加入先等結果（D1）。
// - announceMemberChange／listenForMemberChange：訊息不帶資料、外框開著頻道時從同一個頻道送（自己的分頁收不到）、
//   瀏覽器沒有 BroadcastChannel 時不丟錯；真的頻道收得到、關掉之後就不收（測試程序收得掉）。
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { datasource } from "../datasource";
import type { LibrarySource, PaperList } from "../datasource/types";
import { toApiParams } from "../pages/search-filters";
import { sendLibraryChange } from "./library-change";
import { memberCheckOnReturn } from "./member";
import { announceMemberChange, checkMemberAfterHint, listenForMemberChange } from "./member-broadcast";
import { MEMBER_CHANNEL } from "./member-channel";
import { filtersKey, paperListKey } from "./paper-queries";
import { meQuery, memberGeneration, pendingMemberCheck } from "./session";

const A = { member_id: "00000000-0000-4000-8000-00000000000a", display_name: "Test Member A" };
const B = { member_id: "00000000-0000-4000-8000-00000000000b", display_name: "Test Member B" };
const PAPER = "00000000-0000-4000-8000-000000000001";
const OTHER_KEY = ["library", "list", A.member_id];

/** 「我是誰」已經是甲、另外有一份甲的資料在快取裡（看有沒有被清掉）。 */
function signedInAsA(): QueryClient {
  const queryClient = new QueryClient();
  queryClient.setQueryData(meQuery.queryKey, A);
  queryClient.setQueryData(OTHER_KEY, { kind: "found" });
  return queryClient;
}

function addSource(): LibrarySource & { add: ReturnType<typeof vi.fn> } {
  const add = vi.fn(async () => ({ kind: "done" as const, item: {} as never }));
  return { list: () => Promise.reject(new Error("not used")), add, remove: add, restore: add };
}

describe("after a hint from another tab, ask who is signed in again (09-H1)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("nobody: the cache is cleared and the tab goes to the login page; nothing else runs", async () => {
    const queryClient = signedInAsA();
    vi.spyOn(datasource.session!, "me").mockResolvedValue(null);
    const toLogin = vi.fn();
    const follow = vi.fn();
    expect(await checkMemberAfterHint(queryClient, { toLogin, follow })).toBe("changed");
    expect(toLogin).toHaveBeenCalledTimes(1);
    expect(follow).not.toHaveBeenCalled();
    expect(queryClient.getQueryData(OTHER_KEY)).toBeUndefined();
  });

  it("another member: the existing 'member changed' flow runs; no login page", async () => {
    const queryClient = signedInAsA();
    vi.spyOn(datasource.session!, "me").mockResolvedValue(B);
    const toLogin = vi.fn();
    const follow = vi.fn();
    expect(await checkMemberAfterHint(queryClient, { toLogin, follow })).toBe("changed");
    expect(follow).toHaveBeenCalledTimes(1);
    expect(toLogin).not.toHaveBeenCalled();
    // loadMember 認出別人時已經清掉上一位的快取（之後的換人流程照舊）。
    expect(queryClient.getQueryData(OTHER_KEY)).toBeUndefined();
  });

  it("the same member: nothing moves (the cache stays, no flow runs)", async () => {
    const queryClient = signedInAsA();
    vi.spyOn(datasource.session!, "me").mockResolvedValue(A);
    const toLogin = vi.fn();
    const follow = vi.fn();
    const before = memberGeneration(queryClient);
    expect(await checkMemberAfterHint(queryClient, { toLogin, follow })).toBe("same");
    expect(toLogin).not.toHaveBeenCalled();
    expect(follow).not.toHaveBeenCalled();
    expect(queryClient.getQueryData(OTHER_KEY)).toEqual({ kind: "found" });
    expect(memberGeneration(queryClient)).toBe(before);
  });

  it("cannot ask (offline, server error): nothing moves, not signed out", async () => {
    const queryClient = signedInAsA();
    vi.spyOn(datasource.session!, "me").mockRejectedValue(new Error("HTTP 500"));
    const toLogin = vi.fn();
    const follow = vi.fn();
    expect(await checkMemberAfterHint(queryClient, { toLogin, follow })).toBe("unknown");
    expect(toLogin).not.toHaveBeenCalled();
    expect(follow).not.toHaveBeenCalled();
    expect(queryClient.getQueryData(OTHER_KEY)).toEqual({ kind: "found" });
  });

  it("D1: an add pressed while the check is on its way waits; another member means it is not sent", async () => {
    const queryClient = signedInAsA();
    let answer: (member: typeof B) => void = () => {};
    vi.spyOn(datasource.session!, "me").mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const job = checkMemberAfterHint(queryClient, { toLogin: () => {}, follow: () => {} });
    const source = addSource();
    const sent = sendLibraryChange(queryClient, source, PAPER, "add", () => {}, { expectedMemberId: A.member_id });
    answer(B);
    await job;
    expect(await sent).toBe("failed");
    expect(source.add).not.toHaveBeenCalled();
    expect(pendingMemberCheck(queryClient)).toBeUndefined();
  });

  it("D1: the same member means the waiting add is sent", async () => {
    const queryClient = signedInAsA();
    let answer: (member: typeof A) => void = () => {};
    vi.spyOn(datasource.session!, "me").mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const job = checkMemberAfterHint(queryClient, { toLogin: () => {}, follow: () => {} });
    const source = addSource();
    const sent = sendLibraryChange(queryClient, source, PAPER, "add", () => {}, { expectedMemberId: A.member_id });
    answer(A);
    await job;
    await sent;
    expect(source.add).toHaveBeenCalledTimes(1);
  });

  it("Codex H1: a 'who am I' already on its way when the hint arrives (sent before the other tab changed) is not trusted; a new one is asked", async () => {
    const queryClient = signedInAsA();
    let answerOld: (member: typeof A) => void = () => {};
    const me = vi
      .spyOn(datasource.session!, "me")
      .mockReturnValueOnce(new Promise((resolve) => (answerOld = resolve)))
      .mockResolvedValue(B);
    // 例如換頁時路由的登入檢查問的，在另一個分頁換成乙之前就送出了。
    const earlier = queryClient.fetchQuery(meQuery);
    const toLogin = vi.fn();
    const follow = vi.fn();
    const job = checkMemberAfterHint(queryClient, { toLogin, follow });
    answerOld(A);
    await earlier;
    expect(await job).toBe("changed");
    expect(me).toHaveBeenCalledTimes(2);
    expect(follow).toHaveBeenCalledTimes(1);
    expect(toLogin).not.toHaveBeenCalled();
  });

  it("Codex H1: an earlier 'nobody' answer on its way (signed out, then straight back in) does not send the tab to the login page", async () => {
    const queryClient = signedInAsA();
    let answerOld: (member: null) => void = () => {};
    vi.spyOn(datasource.session!, "me")
      .mockReturnValueOnce(new Promise((resolve) => (answerOld = resolve)))
      .mockResolvedValue(A);
    const earlier = queryClient.fetchQuery(meQuery);
    const toLogin = vi.fn();
    const follow = vi.fn();
    const job = checkMemberAfterHint(queryClient, { toLogin, follow });
    answerOld(null);
    await earlier;
    expect(await job).toBe("same");
    expect(toLogin).not.toHaveBeenCalled();
    expect(follow).not.toHaveBeenCalled();
  });

  it("Codex H2: a search-page return check already running when the hint arrives is waited for too; an add pressed meanwhile waits for the new answer and is not sent", async () => {
    const queryClient = signedInAsA();
    // 找論文有一列暫留：切回視窗才會確認（同 member-check.test.ts 的 holdRow）。
    const key = paperListKey(filtersKey(toApiParams({ scope: "personal" })), 20, A.member_id);
    const row = { id: PAPER, title: "Fake paper", in_my_library: false } as unknown as PaperList["items"][number];
    queryClient.setQueryData(key, { kind: "found", list: { items: [row], pending: [], next_cursor: null, total: 1 }, readAs: A.member_id });
    const stop = new QueryObserver(queryClient, { queryKey: key, queryFn: () => new Promise<never>(() => {}), staleTime: Infinity }).subscribe(() => {});
    let answerNew: (member: typeof B) => void = () => {};
    const answer = new Promise<typeof B>((resolve) => (answerNew = resolve));
    // 第一次問的一直不回（之後被取消）；之後問的都等 answerNew。
    vi.spyOn(datasource.session!, "me").mockReturnValueOnce(new Promise(() => {})).mockReturnValue(answer);
    const { confirm, leave } = memberCheckOnReturn(queryClient, { swap: () => {}, toLogin: () => {}, reload: () => {} });
    const first = confirm("focus");
    const hint = checkMemberAfterHint(queryClient, { toLogin: () => {}, follow: () => {} });
    const source = addSource();
    const sent = sendLibraryChange(queryClient, source, PAPER, "add", () => {}, { expectedMemberId: A.member_id });
    // 再切回一次：找論文的確認取消路上的請求、重新問。
    leave();
    const second = confirm("focus");
    // 新的答案還沒回來：一筆都不能送。
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    expect(source.add).not.toHaveBeenCalled();
    answerNew(B);
    await Promise.all([first, second, hint]);
    expect(await sent).toBe("failed");
    expect(source.add).not.toHaveBeenCalled();
    stop();
  });

  it("the hint's own request cancelled by a search-page return check: the old member TanStack hands back is not trusted; it asks again and the waiting add waits", async () => {
    // 快取原本有資料時，請求被取消，TanStack Query 不丟「已取消」，而是把舊資料（甲）當答案還回來（修正確認 F1）。
    const queryClient = signedInAsA();
    const key = paperListKey(filtersKey(toApiParams({ scope: "personal" })), 20, A.member_id);
    const row = { id: PAPER, title: "Fake paper", in_my_library: false } as unknown as PaperList["items"][number];
    queryClient.setQueryData(key, { kind: "found", list: { items: [row], pending: [], next_cursor: null, total: 1 }, readAs: A.member_id });
    const stop = new QueryObserver(queryClient, { queryKey: key, queryFn: () => new Promise<never>(() => {}), staleTime: Infinity }).subscribe(() => {});
    let answerNew: (member: typeof B) => void = () => {};
    const answer = new Promise<typeof B>((resolve) => (answerNew = resolve));
    // 提示問的那一次一直不回（之後被取消）；之後問的都等 answerNew。
    const me = vi.spyOn(datasource.session!, "me").mockReturnValueOnce(new Promise(() => {})).mockReturnValue(answer);
    // 提示先到、加入在等它；找論文切回視窗的確認併進同一個請求；離開再切回，取消那個請求、重新問。
    const hint = checkMemberAfterHint(queryClient, { toLogin: () => {}, follow: () => {} });
    const source = addSource();
    const sent = sendLibraryChange(queryClient, source, PAPER, "add", () => {}, { expectedMemberId: A.member_id });
    const { confirm, leave } = memberCheckOnReturn(queryClient, { swap: () => {}, toLogin: () => {}, reload: () => {} });
    const first = confirm("focus");
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    leave();
    const second = confirm("focus");
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    // 新的答案還沒回來：提示沒有結論、加入沒有送。
    expect(source.add).not.toHaveBeenCalled();
    answerNew(B);
    expect(await hint).toBe("changed");
    await Promise.all([first, second]);
    expect(await sent).toBe("failed");
    expect(source.add).not.toHaveBeenCalled();
    expect(me).toHaveBeenCalledTimes(2);
    stop();
  });

  it("the flow throwing does not reject, and a waiting add is not sent", async () => {
    const queryClient = signedInAsA();
    vi.spyOn(datasource.session!, "me").mockResolvedValue(B);
    const follow = vi.fn(async () => {
      throw new Error("reload failed");
    });
    const job = checkMemberAfterHint(queryClient, { toLogin: () => {}, follow });
    const source = addSource();
    const sent = sendLibraryChange(queryClient, source, PAPER, "add", () => {}, { expectedMemberId: A.member_id });
    expect(await job).toBe("changed");
    expect(await sent).toBe("failed");
    expect(source.add).not.toHaveBeenCalled();
  });
});

/** 假的 BroadcastChannel：記下開了幾個、各送了什麼、關了沒。 */
class FakeChannel {
  static opened: FakeChannel[] = [];
  posted: unknown[] = [];
  closed = false;
  onmessage: ((event: MessageEvent) => void) | null = null;
  constructor(readonly name: string) {
    FakeChannel.opened.push(this);
  }
  postMessage(message: unknown): void {
    this.posted.push(message);
  }
  close(): void {
    this.closed = true;
  }
}

describe("the hint between tabs (09-H1)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    FakeChannel.opened = [];
  });

  it("without BroadcastChannel nothing throws", () => {
    vi.stubGlobal("BroadcastChannel", undefined);
    expect(() => announceMemberChange()).not.toThrow();
    const stop = listenForMemberChange(() => {});
    expect(() => stop()).not.toThrow();
  });

  it("a BroadcastChannel that throws on opening does not block signing in or out", () => {
    vi.stubGlobal(
      "BroadcastChannel",
      class {
        constructor() {
          throw new Error("blocked");
        }
      },
    );
    expect(() => announceMemberChange()).not.toThrow();
    expect(() => listenForMemberChange(() => {})()).not.toThrow();
  });

  it("with no frame listening (login page): a channel is opened just to send null, then closed", () => {
    vi.stubGlobal("BroadcastChannel", FakeChannel);
    announceMemberChange();
    expect(FakeChannel.opened).toHaveLength(1);
    const [sent] = FakeChannel.opened;
    expect(sent!.name).toBe(MEMBER_CHANNEL);
    expect(sent!.posted).toEqual([null]);
    expect(sent!.closed).toBe(true);
  });

  it("with the frame listening (signing out): sent from the frame's own channel, so this tab does not hear itself", () => {
    vi.stubGlobal("BroadcastChannel", FakeChannel);
    const stop = listenForMemberChange(() => {});
    announceMemberChange();
    expect(FakeChannel.opened).toHaveLength(1);
    expect(FakeChannel.opened[0]!.posted).toEqual([null]);
    stop();
    expect(FakeChannel.opened[0]!.closed).toBe(true);
    // 停止聽之後再送：臨時開一個（外框的那一個已經關了）。
    announceMemberChange();
    expect(FakeChannel.opened).toHaveLength(2);
    expect(FakeChannel.opened[1]!.posted).toEqual([null]);
  });

  it("the listener calls back without handing over the message", () => {
    vi.stubGlobal("BroadcastChannel", FakeChannel);
    const onHint = vi.fn();
    const stop = listenForMemberChange(onHint);
    FakeChannel.opened[0]!.onmessage?.(new MessageEvent("message", { data: { member_id: A.member_id } }));
    expect(onHint).toHaveBeenCalledTimes(1);
    expect(onHint.mock.calls[0]).toEqual([]);
    stop();
    expect(FakeChannel.opened[0]!.onmessage).toBeNull();
  });

  it("a real channel: a message from another channel of the same name reaches the listener; after stopping, none does", async () => {
    // 收不到時不要等到整個測試逾時才結束、也不要留下沒關的頻道（Codex 審查中）：每次收訊最多等一秒，所有頻道在 finally 關掉。
    const within = async <T>(promise: Promise<T>) => {
      let timer: ReturnType<typeof setTimeout> | undefined;
      try {
        return await Promise.race([promise, new Promise<never>((_, reject) => (timer = setTimeout(() => reject(new Error("no message within 1s")), 1000)))]);
      } finally {
        clearTimeout(timer);
      }
    };
    let heard: () => void = () => {};
    const first = new Promise<void>((resolve) => (heard = resolve));
    const onHint = vi.fn(() => heard());
    const stop = listenForMemberChange(onHint);
    const otherTab = new BroadcastChannel(MEMBER_CHANNEL);
    const witness = new BroadcastChannel(MEMBER_CHANNEL);
    try {
      otherTab.postMessage(null);
      await within(first);
      expect(onHint).toHaveBeenCalledTimes(1);
      stop();
      // 關掉之後再送：用另一個同名頻道確認訊息確實送出了，外框的已經不收。
      const arrived = new Promise<unknown>((resolve) => (witness.onmessage = (event) => resolve(event.data)));
      otherTab.postMessage(null);
      expect(await within(arrived)).toBeNull();
      expect(onHint).toHaveBeenCalledTimes(1);
    } finally {
      stop();
      otherTab.close();
      witness.close();
    }
  });
});
