// 問答頁只換網址參數時，不再重問「我是誰」（Kevin 2026-12-17 選 B）。
import type { Member } from "../datasource/types";

/**
 * 是不是問答頁的網址。成員版的路由沒有開 caseSensitive（TanStack Router 預設比對網址不分大小寫），尾巴多幾個斜線也比到同一頁，
 * 所以這裡也不分大小寫、容許尾巴的斜線；`/qa/x`、`/qaa` 不算（qa-member.test.ts 的 isQaPath）。member.tsx 的 qaAddress 也用它，兩處不會各寫一套。
 */
export function isQaPath(pathname: string): boolean {
  return /^\/qa\/*$/i.test(pathname);
}

/** 一個網址位置（router 的 ParsedLocation 只需要這兩個欄位）。 */
interface Place {
  pathname: string;
  href: string;
}

/** 已經畫出來的成員版外框登記的：它用的成員，與那一位是在第幾代（memberGeneration）確認的。 */
export interface ShownMember {
  member: Member;
  generation: number;
}

/**
 * 成員版外框（routes/member.tsx 的 appRoute.beforeLoad）這一次可以不問「我是誰」、直接沿用的成員；要照問就是 null。
 * 下面每一個條件都成立才沿用，少一個就照問：
 * (a) 這次換頁之前就在問答頁（上一個已解析的位置，`from`；還沒有就是第一次進來，照問）；
 * (b) 目的地也是問答頁；
 * (c) 網址真的有變（同一個網址再跑一次，例如 `router.invalidate`，照問）；
 * (d) 快取裡有「我是誰」，而且和外框登記的成員（`shown.member`：外框畫出來時用的那一位，也就是 appRoute 上一次確認的成員）是同一位；
 * (e) 沒有正在問的「我是誰」（`checking`：請求在路上，或有進行中的「確認登入的人」：另一個分頁的提示、找論文切回視窗；
 *     409 的換人確認不登記在這裡，它清快取之後由 (f) 擋）：照問。請求在路上時會併進那一個、用它的答案；
 *     只是確認還沒結束、請求已經回來的，會再送一次；
 * (f) 外框登記的世代號和現在的相同（`shown.generation === generation`）。clearMemberQueries 會讓世代號加 1，
 *     所以換人確認、登出、清快取之後的下一次換頁一定照問，直到外框用新確認的成員重新登記。
 *     換人確認的最後是 `router.invalidate`，但看著一筆紀錄時，問答頁會在那之前先把編號從網址拿掉，(c) 擋不住那一次；靠 (f) 擋。
 * 預先載入（preload）照舊問。
 *
 * 為什麼安全：這時頁面沒換，只是問答頁自己改網址（寫上、拿掉看的那一筆的編號，切手機分頁，收下帶來的句子）。
 * 換人與登入過期照舊由問答頁的每一次讀寫擋下：每個請求都帶「預期成員」，後端發現換了人回 409（換人確認先問「我是誰」、清快取，
 * 之後的換頁因為 (f) 都照問）；登入過期回 401（回登入頁）。重新整理、從別頁過來、快取清掉或已經是另一位，都照問。
 */
export function memberToKeep({
  preload,
  checking,
  from,
  to,
  cached,
  shown,
  generation,
}: {
  preload: boolean;
  checking: boolean;
  from: Place | undefined;
  to: Place;
  cached: Member | null | undefined;
  shown: ShownMember | undefined;
  generation: number;
}): Member | null {
  if (preload) return null;
  if (from === undefined || !isQaPath(from.pathname)) return null; // (a)
  if (!isQaPath(to.pathname)) return null; // (b)
  if (from.href === to.href) return null; // (c)
  if (cached == null || shown === undefined || cached.member_id !== shown.member.member_id) return null; // (d)
  if (checking) return null; // (e)
  if (shown.generation !== generation) return null; // (f)
  return cached;
}
