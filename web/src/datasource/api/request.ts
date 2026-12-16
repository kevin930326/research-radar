// 成員版的請求共用的幾樣：API 的基底路徑、預期成員的標頭（ADR-0055）。只有這一層（api/）用；示範站的建置不會載入。

/** 後端 API 的基底路徑（Conventions「API」）。 */
export const API_BASE = "/api/v1";

/** 加入、移出、復原、問答與成員專屬的讀取帶「這個分頁以為的成員」的請求標頭（和後端 `EXPECTED_MEMBER_HEADER` 同名；ADR-0055）。 */
export const EXPECTED_MEMBER_HEADER = "X-Radar-Expected-Member";

/** 給了預期成員就帶上標頭（標頭只在這裡加：讀取與寫入共用）；沒給就是空的選項（不帶）。 */
export function expecting(expectedMemberId: string | undefined): { headers?: Record<string, string> } {
  return expectedMemberId === undefined ? {} : { headers: { [EXPECTED_MEMBER_HEADER]: expectedMemberId } };
}

/** 後端說帶的預期成員和現在登入的人不同（409 `member_changed`）。其他 409 不算。 */
export function memberChanged(response: { status: number; data: unknown }): boolean {
  return response.status === 409 && (response.data as { code?: unknown } | null)?.code === "member_changed";
}
