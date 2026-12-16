// 問答畫面共用的小東西（Story 5.4；設計稿 docs/ux/reference/screens/qa.html）：連結的樣子、箭頭、時間、論文小資料。
import type { PaperResult, DisplayNames } from "../../datasource/types";
import type { PaperPageResponse, QaHistoryEntryScope } from "../../generated/model";
import { journalName } from "../paper/citation";
import { taipeiDate } from "../taipei-date";

export type QaScope = QaHistoryEntryScope;
/** 範圍的順序（設計稿）；字用找論文那一組（search.scope.*，同一組字）。 */
export const QA_SCOPES: readonly QaScope[] = ["tracked", "lab", "personal"];

/** 「可能相關、但沒有摘要」最多列幾篇（設計稿；後端也只給 5 篇）。多的不列、也不讀它們的資料。 */
export const NO_ABSTRACT_MAX = 5;

/** 站內連結後面的箭頭（設計稿 16×8，離字 8px）。 */
export function GoArrow() {
  return (
    <svg width="16" height="8" viewBox="0 0 16 8" fill="none" aria-hidden="true" className="ml-2 shrink-0">
      <path d="M0 4h14M11 1l3 3-3 3" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/**
 * 回答區的金色連結（設計稿 15px、字距 0.03em、看得到的高度 36px）。連結或按鈕本身 44px 高（ADR-0037），上下負外距抵掉；
 * 字放在裡面那一層（GO_LINK_TEXT_CLASS），上下兩個連結的字才不會疊在一起。
 */
export const GO_LINK_CLASS =
  "group -my-1 inline-flex min-h-tap-target min-w-tap-target cursor-pointer items-center bg-transparent p-[0px] text-left text-accent-gold no-underline disabled:cursor-default disabled:text-text-tertiary";
export const GO_LINK_TEXT_CLASS =
  "inline-flex min-h-[36px] items-center text-s15 tracking-003 decoration-1 underline-offset-4 group-hover:underline group-disabled:no-underline";

const TIME = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** UTC 的 ISO 時間 → 台北的 `YYYY-MM-DD HH:mm`；看不懂的時間回 null（同 taipeiDate）。 */
export function taipeiMinute(iso: string): string | null {
  const date = taipeiDate(iso);
  return date === null ? null : `${date} ${TIME.format(new Date(iso))}`;
}

/** 一篇論文的小資料（標題、期刊、年份）讀到哪裡了：出處清單與「可能相關、但沒有摘要」共用，同一篇只讀一次。 */
export type PaperFact = { state: "loading" } | { state: "failed" } | { state: "found"; page: PaperPageResponse };
export type PaperFacts = ReadonlyMap<string, PaperFact>;

export function paperFact(data: PaperResult | undefined, isError: boolean): PaperFact {
  if (data?.kind === "found") return { state: "found", page: data.page };
  // 404（看不到、被刪了）和讀取失敗都只影響這一列；401、409 由頁面處理，那一下先當成還在讀。
  return isError || data?.kind === "notFound" ? { state: "failed" } : { state: "loading" };
}

/** 「期刊全名 · 年份」（期刊先顯示全名，EXPERIENCE.md 決定第 92 項）；沒有的那一段不寫。 */
export function journalAndYear(page: PaperPageResponse, names: DisplayNames | null): string[] {
  const journal = journalName(page.paper.journal, names);
  const year = page.paper.publication_year;
  return [...(journal === null ? [] : [journal]), ...(year === null ? [] : [String(year)])];
}
