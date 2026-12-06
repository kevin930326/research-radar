// 同一個瀏覽器的其他分頁：登出或換人登入之後馬上跟上（完整審查 09-H1；ADR-0055 的 2026-12-06 補記）。
// 用瀏覽器內建的 BroadcastChannel（同一個網站的分頁之間互相喊話的管道）：
// - 送：登出成功（hooks/use-log-out.ts）、登入成功（pages/LoginPage.tsx）各送一則。訊息不帶任何資料（沒有成員 ID、姓名、論文）。
// - 收：成員版的外框（routes/member.tsx 的 AppLayout）掛上時開頻道、卸下時關（單元測試跑在 node，模組載入時不開，免得測試程序收不掉）。
//   收到任何訊息都只當成「身分可能變了」的提示，不讀內容，重新問伺服器「我是誰」（checkMemberAfterHint）。
// - 寫入的保護不變：寫入照樣帶預期成員，後端在那一刻比對（ADR-0055）。這裡只讓畫面早一點換成對的人。
// - 瀏覽器沒有 BroadcastChannel 時安靜略過。示範站沒有成員版的外框、登入頁與帳號選單，建置不會帶到這個檔（e2e/build-output.spec.ts）。
import type { QueryClient } from "@tanstack/react-query";
import { CancelledError, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "@tanstack/react-router";
import { useEffect } from "react";

import type { Member } from "../datasource/types";
import { followMemberChange } from "./library-change";
import { MEMBER_CHANNEL } from "./member-channel";
import {
  clearMemberQueries,
  loadMember,
  meQuery,
  memberGeneration,
  pendingMemberCheck,
  trackMemberCheck,
  type MemberCheckVerdict,
} from "./session";

/** 外框開著的那一個頻道（同一個分頁最多一個）：這個分頁自己送的訊息從它送，自己不會收到。 */
let listening: BroadcastChannel | null = null;

/**
 * 告訴同一個瀏覽器的其他分頁「身分可能變了」。訊息不帶資料（null）。外框開著頻道時從那個頻道送（BroadcastChannel 不會把訊息
 * 送回送出的那一個，所以這個分頁自己的外框不會收到、不會把剛登出的自己當成「登入過期」）；沒開（登入頁）就臨時開一個、送完關掉。
 * 瀏覽器沒有 BroadcastChannel、或送的時候出錯，都安靜略過：只是別的分頁晚一點跟上，寫入照樣有後端擋。
 */
export function announceMemberChange(): void {
  if (typeof BroadcastChannel === "undefined") return;
  try {
    if (listening !== null) {
      listening.postMessage(null);
      return;
    }
    const channel = new BroadcastChannel(MEMBER_CHANNEL);
    try {
      channel.postMessage(null);
    } finally {
      channel.close();
    }
  } catch {
    // 見上面：不擋登入、登出。
  }
}

/**
 * 開始聽其他分頁的提示：收到任何訊息就呼叫 `onHint`（不把訊息內容交出去）。回傳停止聽的函式（關掉頻道）。
 * 瀏覽器沒有 BroadcastChannel 時什麼都不做，回傳的函式也什麼都不做。
 */
export function listenForMemberChange(onHint: () => void): () => void {
  if (typeof BroadcastChannel === "undefined") return () => {};
  let channel: BroadcastChannel;
  try {
    channel = new BroadcastChannel(MEMBER_CHANNEL);
  } catch {
    return () => {};
  }
  channel.onmessage = () => onHint();
  listening = channel;
  return () => {
    channel.onmessage = null;
    channel.close();
    if (listening === channel) listening = null;
  };
}

/**
 * 收到提示之後：重新問一次「我是誰」（loadMember，和每次進頁面一樣；換了人它會先清掉上一位的查詢快取），照既有的流程處理。
 * - 還是同一位：什麼都不動（不清快取、不重讀清單；「已移出＋復原」的暫留列留著）。
 * - 沒有人：清快取、`toLogin`（登入頁帶「登入過期」，和找論文切回視窗確認的 D2 同一個結果）。問的期間別的流程已經清過快取
 *   （世代號變了）就不再回登入頁一次（比照 followMemberChange 的 G2b）。
 * - 換了人：`follow`（既有的「發現換人」流程 followMemberChange：清快取、noteMemberSwap、整頁換成現在的人）。
 * - 問不到（離線、伺服器錯誤）：不動，不登出。問的途中快取已經被清過（loadMember 認出別人之後才失敗）就照換了人處理。
 * 進行中的確認記進 trackMemberCheck：確認還在路上時按的加入、移出先等結果，換了人或沒有人就不送（D1）。登記的時候已經有別的確認
 * 在進行（例如找論文切回視窗的確認）：等著的寫入兩個都等，任一個是換了人就不送（只記一筆的登記會被這一次蓋掉；Codex 審查高 2）。
 * 「我是誰」的答案一定來自收到提示之後才送出的請求（askAfterHint；Codex 審查高 1）。
 * 回傳的 promise 不會 reject（訊息事件那裡沒有人能處理錯誤）。
 */
export async function checkMemberAfterHint(
  queryClient: QueryClient,
  actions: { toLogin: () => Promise<void> | void; follow: () => Promise<void> | void },
): Promise<MemberCheckVerdict> {
  let settle: (verdict: MemberCheckVerdict) => void = () => {};
  const verdict = new Promise<MemberCheckVerdict>((resolve) => (settle = resolve));
  const earlier = pendingMemberCheck(queryClient);
  trackMemberCheck(
    queryClient,
    earlier === undefined ? verdict : Promise.all([earlier, verdict]).then(([before, mine]) => (before === "changed" ? "changed" : mine)),
  );
  const generation = memberGeneration(queryClient);
  let member: Member | null | undefined;
  try {
    member = await askAfterHint(queryClient);
  } catch {
    member = undefined;
  }
  const cleared = memberGeneration(queryClient) !== generation;
  try {
    if (!cleared && member === undefined) {
      settle("unknown");
      return "unknown";
    }
    if (!cleared && member != null) {
      settle("same");
      return "same";
    }
    settle("changed");
    if (member === null) {
      if (!cleared) {
        await clearMemberQueries(queryClient);
        await actions.toLogin();
      }
      return "changed";
    }
    await actions.follow();
    return "changed";
  } catch {
    return "changed";
  } finally {
    // 上面已經有結果時這一行沒有作用；中途丟例外時等著的寫入一律不送。
    settle("changed");
  }
}

/** 被別的確認取消時跟著再問的次數上限（每一次都會併進取消它的那一方新送出的請求；只是不讓它無限輪下去）。 */
const CANCELLED_ASKS = 3;

/** 快取裡「我是誰」的那一筆查詢，與它成功寫入過幾次（比對答案是不是這次問到的）。 */
function meSnapshot(queryClient: QueryClient): { query: unknown; updates: number } {
  const query = queryClient.getQueryCache().find({ queryKey: meQuery.queryKey, exact: true });
  return { query, updates: query?.state.dataUpdateCount ?? 0 };
}

/**
 * 問「我是誰」（loadMember），而且答案一定來自收到提示之後才送出的請求（Codex 審查高 1）：
 * - 收到提示時已經有一個請求在路上（例如換頁時路由的登入檢查問的）：它可能是在別的分頁換人之前送出的，答案可能是舊的。
 *   先等它結束、不採用它的答案（它的呼叫者照自己的流程處理結果），再問一次。
 * - 問的請求被別的確認取消（找論文切回視窗時重新問會先取消路上的請求）：跟著再問一次，會併進取消它的那一方新送出的請求，
 *   不當成「問不到」（Codex 審查高 2）。快取原本有資料時，TanStack Query 取消請求不丟錯，而是把取消之前的資料當答案還回來
 *   （修正確認 F1）；所以不看有沒有丟錯，看快取那一筆這次有沒有真的寫入：同一筆查詢、寫入次數沒變，就是還回來的舊資料。
 *   （認出別人時 loadMember 清掉快取再寫，是新的一筆查詢。別的流程在中間清過快取時，也會被當成新的答案，
 *   但清快取一定讓世代號加 1，checkMemberAfterHint 一律照「換了人」處理，不會因此判成同一位。）
 * 再問到上限還是沒有新的答案、或其他錯誤：丟出（呼叫的一方當成「問不到」）。
 */
async function askAfterHint(queryClient: QueryClient): Promise<Member | null> {
  if (queryClient.getQueryState(meQuery.queryKey)?.fetchStatus === "fetching") {
    try {
      await queryClient.fetchQuery(meQuery);
    } catch {
      // 路上那一個失敗或被取消都不影響：下面重新問。
    }
  }
  for (let asked = 1; ; asked += 1) {
    const before = meSnapshot(queryClient);
    try {
      const { member } = await loadMember(queryClient);
      const after = meSnapshot(queryClient);
      if (after.query !== before.query || after.updates !== before.updates) return member;
    } catch (error) {
      if (!(error instanceof CancelledError)) throw error;
    }
    if (asked >= CANCELLED_ASKS) throw new CancelledError();
  }
}

/** 成員版的外框用：掛上時開始聽其他分頁的提示，卸下時停止（見檔頭）。 */
export function useMemberChangeHints(): void {
  const queryClient = useQueryClient();
  const router = useRouter();
  useEffect(() => {
    const toLogin = async () => {
      await router.navigate({ to: "/login", search: { next: router.state.location.href, expired: true as const }, replace: true });
    };
    return listenForMemberChange(() => {
      void checkMemberAfterHint(queryClient, {
        toLogin,
        follow: () => followMemberChange(queryClient, { toLogin, reload: () => router.invalidate() }),
      });
    });
  }, [queryClient, router]);
}
