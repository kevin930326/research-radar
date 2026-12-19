// 「不加入」（Story 6.9；ADR-0013「不加入」決定 B、ADR-0055）：按了不送；站內離開才用一般的請求送、帶按的那一位；關頁時用
// keepalive 送；換人途中、換了人不送（不能用別人的身分送）；等確認篇數全站一個算法，送到之後不扣兩次。資料全是假的。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { datasource } from "../datasource";
import {
  awaitingAfterDeclines,
  declineLater,
  pendingDeclinesOf,
  resetUploadsForTest,
  sendDeclinesOnPageHide,
  sendPendingDeclines,
  switchUploadsTo,
  undoDecline,
  uploadSnapshot,
  watchCachedMember,
} from "./upload-session";

const A = "00000000-0000-4000-8000-00000000000a";
const B = "00000000-0000-4000-8000-00000000000b";
const ITEM_1 = "00000000-0000-4000-8000-000000000508";
const ITEM_2 = "00000000-0000-4000-8000-000000000512";
const uploads = datasource.uploads!;

let cached: string | undefined;

beforeEach(() => {
  resetUploadsForTest();
  cached = A;
  watchCachedMember(() => cached);
  switchUploadsTo(A);
});

afterEach(() => {
  vi.restoreAllMocks();
  resetUploadsForTest();
});

describe("pressing 'not added'", () => {
  it("sends nothing; 'undo' takes it back", () => {
    const decline = vi.spyOn(uploads, "decline");
    const leave = vi.spyOn(uploads, "declineOnLeave");
    declineLater(A, ITEM_1);
    expect([...uploadSnapshot().pendingDeclines.keys()]).toEqual([ITEM_1]);
    undoDecline(A, ITEM_1);
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
    expect(decline).not.toHaveBeenCalled();
    expect(leave).not.toHaveBeenCalled();
  });

  it("only the member the shared state belongs to can press it", () => {
    declineLater(B, ITEM_1);
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
    declineLater(A, ITEM_1);
    expect(pendingDeclinesOf(uploadSnapshot(), B).size).toBe(0);
    expect(pendingDeclinesOf(uploadSnapshot(), A).size).toBe(1);
  });
});

describe("leaving the upload page inside the site", () => {
  it("sends one normal request with the pressing member's header, then re-reads", async () => {
    const decline = vi.spyOn(uploads, "decline").mockResolvedValue({ kind: "done", data: { items: [] } });
    const afterSent = vi.fn().mockResolvedValue(undefined);
    declineLater(A, ITEM_1);
    declineLater(A, ITEM_2);
    const sending = sendPendingDeclines(afterSent);
    expect(uploadSnapshot().pendingDeclines.get(ITEM_1)).toEqual({ sending: true, sentAt: null });
    await sending;
    expect(decline).toHaveBeenCalledWith([ITEM_1, ITEM_2], A);
    expect(afterSent).toHaveBeenCalledWith(A);
    expect(uploadSnapshot().pendingDeclines.get(ITEM_1)?.sentAt).not.toBeNull();
  });

  it("nothing pending sends nothing; a failed send drops them (they are still waiting on the server)", async () => {
    const decline = vi.spyOn(uploads, "decline").mockResolvedValue({ kind: "failed", status: 500, code: null });
    await sendPendingDeclines(() => Promise.resolve());
    expect(decline).not.toHaveBeenCalled();
    declineLater(A, ITEM_1);
    const afterSent = vi.fn();
    await sendPendingDeclines(afterSent);
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
    expect(afterSent).not.toHaveBeenCalled();
  });

  it("more than 200: sent 200 at a time; each batch keeps its own result, the re-read waits for all and runs once", async () => {
    const ids = Array.from({ length: 201 }, (_, index) => `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`);
    // 第一批（200 項）伺服器拒絕，第二批（1 項）送到。
    const decline = vi
      .spyOn(uploads, "decline")
      .mockImplementation((batch) => Promise.resolve(batch.length === 200 ? { kind: "failed", status: 500, code: null } : { kind: "done", data: { items: [] } }));
    const afterSent = vi.fn().mockResolvedValue(undefined);
    for (const id of ids) declineLater(A, id);
    await sendPendingDeclines(afterSent);
    expect(decline.mock.calls.map(([batch, member]) => [batch.length, member])).toEqual([
      [200, A],
      [1, A],
    ]);
    expect(decline.mock.calls.flatMap(([batch]) => batch)).toEqual(ids);
    const pending = uploadSnapshot().pendingDeclines;
    // 沒送成的那一批拿掉（伺服器上還在等確認，回來可以再按）；送到的那一筆記了時間。
    expect([...pending.keys()]).toEqual([ids[200]]);
    expect(pending.get(ids[200]!)?.sentAt).not.toBeNull();
    expect(afterSent).toHaveBeenCalledTimes(1);
    expect(afterSent).toHaveBeenCalledWith(A);
  });

  it("more than 200: the batch that comes back first is recorded at once, but the re-read waits until the other one is back too", async () => {
    const ids = Array.from({ length: 201 }, (_, index) => `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`);
    // 第二批（1 項）先送到；第一批（200 項）卡住，之後伺服器拒絕。
    let refuse: () => void = () => undefined;
    const held = new Promise<{ kind: "failed"; status: number; code: null }>((resolve) => {
      refuse = () => resolve({ kind: "failed", status: 500, code: null });
    });
    vi.spyOn(uploads, "decline").mockImplementation((batch) => (batch.length === 200 ? held : Promise.resolve({ kind: "done", data: { items: [] } })));
    const afterSent = vi.fn().mockResolvedValue(undefined);
    for (const id of ids) declineLater(A, id);
    const sending = sendPendingDeclines(afterSent);
    await vi.waitFor(() => expect(uploadSnapshot().pendingDeclines.get(ids[200]!)?.sentAt).not.toBeNull());
    // 送到的那一批已經記了時間；另一批還在送、還沒重讀。
    expect(uploadSnapshot().pendingDeclines.get(ids[200]!)?.sending).toBe(false);
    expect(uploadSnapshot().pendingDeclines.get(ids[0]!)).toEqual({ sending: true, sentAt: null });
    expect(afterSent).not.toHaveBeenCalled();
    refuse();
    await sending;
    expect([...uploadSnapshot().pendingDeclines.keys()]).toEqual([ids[200]]);
    expect(afterSent).toHaveBeenCalledTimes(1);
    expect(afterSent).toHaveBeenCalledWith(A);
  });

  it("every batch failed: nothing kept and no re-read", async () => {
    const ids = Array.from({ length: 201 }, (_, index) => `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`);
    const decline = vi.spyOn(uploads, "decline").mockResolvedValue({ kind: "failed", status: 422, code: null });
    const afterSent = vi.fn();
    for (const id of ids) declineLater(A, id);
    await sendPendingDeclines(afterSent);
    expect(decline).toHaveBeenCalledTimes(2);
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
    expect(afterSent).not.toHaveBeenCalled();
  });

  it("during a member swap nothing is sent and the declines are dropped", async () => {
    const decline = vi.spyOn(uploads, "decline");
    declineLater(A, ITEM_1);
    cached = B;
    await sendPendingDeclines(() => Promise.resolve());
    expect(decline).not.toHaveBeenCalled();
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
  });

  it("switching to another member drops A's declines; B's later send never carries A's items", async () => {
    const decline = vi.spyOn(uploads, "decline").mockResolvedValue({ kind: "done", data: { items: [] } });
    declineLater(A, ITEM_1);
    switchUploadsTo(B);
    cached = B;
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
    await sendPendingDeclines(() => Promise.resolve());
    sendDeclinesOnPageHide();
    expect(decline).not.toHaveBeenCalled();
  });

  it("a send that comes back after the member changed does not touch the new member's state", async () => {
    let finish: (value: { kind: "done"; data: { items: [] } }) => void = () => {};
    vi.spyOn(uploads, "decline").mockReturnValue(new Promise((resolve) => (finish = resolve)));
    const afterSent = vi.fn();
    declineLater(A, ITEM_1);
    const sending = sendPendingDeclines(afterSent);
    switchUploadsTo(B);
    finish({ kind: "done", data: { items: [] } });
    await sending;
    expect(uploadSnapshot()).toMatchObject({ memberId: B });
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
    expect(afterSent).not.toHaveBeenCalled();
  });
});

describe("closing the tab, reloading, leaving the site (pagehide)", () => {
  it("sends with keepalive (pressing member), including one still being sent; no undo afterwards", () => {
    vi.spyOn(uploads, "decline").mockReturnValue(new Promise(() => {}));
    const leave = vi.spyOn(uploads, "declineOnLeave").mockImplementation(() => {});
    declineLater(A, ITEM_1);
    void sendPendingDeclines(() => Promise.resolve());
    declineLater(A, ITEM_2);
    sendDeclinesOnPageHide();
    expect(leave).toHaveBeenCalledWith([ITEM_1, ITEM_2], A);
    undoDecline(A, ITEM_2);
    expect(uploadSnapshot().pendingDeclines.get(ITEM_2)?.sentAt).not.toBeNull();
    leave.mockClear();
    sendDeclinesOnPageHide();
    expect(leave).not.toHaveBeenCalled();
  });

  it("sent on pagehide but the server read afterwards still asks for it: pressing 'not added' again works, undo works, leaving sends it", async () => {
    const leave = vi.spyOn(uploads, "declineOnLeave").mockImplementation(() => {});
    const decline = vi.spyOn(uploads, "decline").mockResolvedValue({ kind: "done", data: { items: [] } });
    declineLater(A, ITEM_1);
    sendDeclinesOnPageHide();
    expect(leave).toHaveBeenCalledWith([ITEM_1], A);
    const sentAt = uploadSnapshot().pendingDeclines.get(ITEM_1)?.sentAt;
    expect(sentAt).not.toBeNull();
    // 從上一頁快取還原、重讀之後伺服器那一篇還是要手填書目（keepalive 沒送到）：卡片畫回手填書目，再按「不加入」。
    declineLater(A, ITEM_1);
    expect(uploadSnapshot().pendingDeclines.get(ITEM_1)).toEqual({ sending: false, sentAt: null });
    undoDecline(A, ITEM_1);
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
    declineLater(A, ITEM_1);
    await sendPendingDeclines(() => Promise.resolve());
    expect(decline).toHaveBeenCalledWith([ITEM_1], A);
  });

  it("pressing again while it is still unsent or being sent does not reset it", () => {
    vi.spyOn(uploads, "decline").mockReturnValue(new Promise(() => {}));
    declineLater(A, ITEM_1);
    void sendPendingDeclines(() => Promise.resolve());
    declineLater(A, ITEM_1);
    expect(uploadSnapshot().pendingDeclines.get(ITEM_1)).toEqual({ sending: true, sentAt: null });
  });

  it("during a member swap nothing is sent", () => {
    const leave = vi.spyOn(uploads, "declineOnLeave").mockImplementation(() => {});
    declineLater(A, ITEM_1);
    cached = undefined;
    sendDeclinesOnPageHide();
    expect(leave).not.toHaveBeenCalled();
    expect(uploadSnapshot().pendingDeclines.size).toBe(0);
  });
});

describe("awaitingAfterDeclines (the one count for the upload page and the library)", () => {
  it("takes off declines not sent yet (and being sent)", () => {
    const pending = new Map([
      [ITEM_1, { sending: false, sentAt: null }],
      [ITEM_2, { sending: true, sentAt: null }],
    ]);
    expect(awaitingAfterDeclines(6, 100, pending)).toBe(4);
  });

  it("a sent one is taken off only from a count read before it arrived (never twice)", () => {
    const pending = new Map([[ITEM_1, { sending: false, sentAt: 200 }]]);
    expect(awaitingAfterDeclines(2, 100, pending)).toBe(1);
    expect(awaitingAfterDeclines(1, 300, pending)).toBe(1);
  });

  it("never below 0", () => {
    expect(awaitingAfterDeclines(0, 100, new Map([[ITEM_1, { sending: false, sentAt: null }]]))).toBe(0);
  });
});
