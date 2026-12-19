// 「不加入」一次最多送幾項（後端 `UploadDeclineBody` 的 maxItems，MAX_DECLINE_ITEMS）。站內離開時的一般請求
// （routes/upload-session.ts 的 sendPendingDeclines）和關頁時的 keepalive（datasource/api/uploads.ts 的 declineOnLeave）
// 都照這裡分批（Story 6.9；PR 6 第一輪修正 I2）。
export const DECLINE_LIMIT = 200;

/** 依序切成每批最多 DECLINE_LIMIT 項。 */
export function declineBatches(itemIds: readonly string[]): string[][] {
  const batches: string[][] = [];
  for (let start = 0; start < itemIds.length; start += DECLINE_LIMIT) batches.push(itemIds.slice(start, start + DECLINE_LIMIT));
  return batches;
}
