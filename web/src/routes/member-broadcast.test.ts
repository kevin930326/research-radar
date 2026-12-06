// 各分頁之間的「身分可能變了」提示（完整審查 09-H1；routes/member-broadcast.ts）。不用畫面：
// - checkMemberAfterHint：收到提示之後重問「我是誰」的三種結果（沒有人、換人、同一位）與問不到；確認進行中的加入先等結果（D1）。
// - announceMemberChange／listenForMemberChange：訊息不帶資料、外框開著頻道時從同一個頻道送（自己的分頁收不到）、
//   瀏覽器沒有 BroadcastChannel 時不丟錯；真的頻道收得到、關掉之後就不收（測試程序收得掉）。
import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { datasource } from "../datasource";
import type { LibrarySource } from "../datasource/types";
import { sendLibraryChange } from "./library-change";
import { announceMemberChange, checkMemberAfterHint, listenForMemberChange } from "./member-broadcast";
import { MEMBER_CHANNEL } from "./member-channel";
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
    let heard: () => void = () => {};
    const first = new Promise<void>((resolve) => (heard = resolve));
    const onHint = vi.fn(() => heard());
    const stop = listenForMemberChange(onHint);
    const otherTab = new BroadcastChannel(MEMBER_CHANNEL);
    try {
      otherTab.postMessage(null);
      await first;
      expect(onHint).toHaveBeenCalledTimes(1);
      stop();
      // 關掉之後再送：用另一個同名頻道確認訊息確實送出了，外框的已經不收。
      const witness = new BroadcastChannel(MEMBER_CHANNEL);
      const arrived = new Promise<unknown>((resolve) => (witness.onmessage = (event) => resolve(event.data)));
      otherTab.postMessage(null);
      expect(await arrived).toBeNull();
      witness.close();
      expect(onHint).toHaveBeenCalledTimes(1);
    } finally {
      otherTab.close();
    }
  });
});
