import { useTranslation } from "react-i18next";

import type { PaperPageResponse } from "../../generated/model";
import { InfoPopover } from "../InfoPopover";

// 論文頁成員版書目最上面的狀態標記（Story 6.10；EXPERIENCE.md 畫面 8 第 1 點「狀態標記（有的才顯示）」、State Patterns「8. 論文頁」）：
// - 自己手填的書目：「使用者輸入」「未經 OpenAlex 驗證」「只有你看得到」三個（設計稿 paper-my-pdf.html「手填的書目」的 .stag）。
// - 追蹤範圍外的論文：「追蹤範圍外」，可以點，說明框一句「不在 14 本追蹤期刊或 2016 年以前，不計入趨勢與關係排行表」。
//   設計稿沒有這個標記：字照 EXPERIENCE.md，樣子照同一頁的 .stag（PR 7 決定紀錄）。
// - 「只有你看得到」「全實驗室看得到」（匯入的追蹤範圍外論文）：API 沒有給是誰分享的，這一輪不放（列給 Kevin 決定）。
// 只有成員版有（PaperPage 經 PaperLayout 的 `member.badges` 放進來）。

/** 設計稿 .stag：22px 高、1px 框、直角、DM Mono 12px、字距 0.04em、閱讀色（和上傳頁表格的標記同一個樣子）。 */
const TAG_CLASS =
  "inline-flex h-[22px] items-center border border-border px-2 font-mono text-s12 leading-normal tracking-004 whitespace-nowrap text-text-reading";

/** 這一篇要不要放狀態標記（沒有就不畫那一行）。 */
export function hasPaperBadges(page: PaperPageResponse): boolean {
  return page.is_my_manual_entry === true || (page.paper.origin !== "manual" && !page.paper.in_scope);
}

export function PaperBadges({ page }: { page: PaperPageResponse }) {
  const { t } = useTranslation("paper");
  if (page.is_my_manual_entry === true) {
    return (
      <>
        <span data-paper-badge="manual" className={TAG_CLASS}>
          {t("paper.badge.manual")}
        </span>
        <span data-paper-badge="unverified" className={TAG_CLASS}>
          {t("paper.badge.unverified")}
        </span>
        <span data-paper-badge="only-you" className={TAG_CLASS}>
          {t("paper.badge.onlyYou")}
        </span>
      </>
    );
  }
  if (page.paper.origin !== "manual" && !page.paper.in_scope) {
    // 看得到的標記 22px 高，按鈕本身 44px（ADR-0037），上下負外距抵掉。
    return (
      <InfoPopover
        triggerClassName="-my-[11px]"
        trigger={
          <span data-paper-badge="out-of-scope" className={TAG_CLASS}>
            {t("paper.badge.outOfScope")}
          </span>
        }
      >
        {t("paper.badge.outOfScopeInfo")}
      </InfoPopover>
    );
  }
  return null;
}
