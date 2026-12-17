// 問答頁只換網址參數時，不再重問「我是誰」（Kevin 2026-12-17 選 B）。
import type { Member } from "../datasource/types";

/** 是不是問答頁的網址：路由比對網址不分大小寫，尾巴多幾個斜線也是同一頁。 */
export function isQaPath(pathname: string): boolean {
  return /^\/qa\/*$/i.test(pathname);
}

/** 一個網址位置（router 的 ParsedLocation 只需要這兩個欄位）。 */
interface Place {
  pathname: string;
  href: string;
}

/**
 * 成員版外框（routes/member.tsx 的 appRoute.beforeLoad）這一次可以不問「我是誰」、直接沿用的成員；要照問就是 null。
 * 四個條件都成立才沿用：
 * (a) 這次換頁之前就在問答頁（上一個已解析的位置，`from`；還沒有就是第一次進來，照問）；
 * (b) 目的地也是問答頁；
 * (c) 網址真的有變（`router.invalidate` 是同一個網址再跑一次，用來在換人後重新確認，所以一定要問）；
 * (d) 快取裡有「我是誰」，而且和目前畫面用的成員（appRoute 現在的 context）是同一位。
 * 預先載入（preload）照舊問。
 *
 * 為什麼安全：這時頁面沒換，只是問答頁自己改網址（寫上、拿掉看的那一筆的編號，切手機分頁，收下帶來的句子）。
 * 換人與登入過期照舊由問答頁的每一次讀寫擋下：每個請求都帶「預期成員」，後端發現換了人回 409（整頁換成現在的人，
 * 那一段會清快取再 invalidate，一定照問）；登入過期回 401（回登入頁）。重新整理、從別頁過來、快取清掉或已經是另一位，都照問。
 */
export function memberToKeep({
  preload,
  from,
  to,
  cached,
  shown,
}: {
  preload: boolean;
  from: Place | undefined;
  to: Place;
  cached: Member | null | undefined;
  shown: Member | undefined;
}): Member | null {
  if (preload) return null;
  if (from === undefined || !isQaPath(from.pathname)) return null; // (a)
  if (!isQaPath(to.pathname)) return null; // (b)
  if (from.href === to.href) return null; // (c)
  if (cached == null || shown === undefined || cached.member_id !== shown.member_id) return null; // (d)
  return cached;
}
