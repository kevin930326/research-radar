import { useTranslation } from "react-i18next";

import type { PaperPageResponse } from "../../generated/model";
import type { NoAbstractReplacement } from "./AbstractSection";
import type { BiblioOverride } from "./PaperBiblio";

// 論文頁成員版的手填書目（Story 6.10；EXPERIENCE.md State Patterns「8. 論文頁」「空的：手動輸入書目的論文」；設計稿
// paper-my-pdf.html「手填的書目」）。只有成員版有：PaperPage 經 PaperLayout 的 `member.biblio`、`member.noAbstract` 放進去，
// 兩站共用的 PaperLayout、PaperBiblio、AbstractSection 只留插槽（TASK「成員才有的東西不進兩站共用的檔」；第一輪修正 P5）。
// 示範站不 import 這個檔（e2e/build-output-my-pdf.spec.ts）。
// - 書目：沒有資料日期列；期刊的位置是填的出處（`manual_entry.venue`）；DOI 是填的文字、不是連結（沒有驗證過，API 也不給連結，
//   ManualEntryResponse）；沒有「被引用」與「有摘要」那一行。
// - 沒有摘要那一塊：標題「中文重點」、訊息條「手填的書目沒有摘要，也沒有中文重點」，沒有「到出版社頁面」。

/** 填的 DOI（只是文字）。 */
function ManualDoi({ doi }: { doi: string }) {
  const { t } = useTranslation("paper");
  return (
    <div data-manual-doi className="mt-[20px] font-mono text-s13 tracking-004 text-text-secondary">
      <span className="mr-2 text-text-tertiary">{t("paper.biblio.doi")}</span>
      {doi}
    </div>
  );
}

/** 手填書目（`origin` 是 manual）的書目覆寫與沒有摘要那一塊的替換內容；不是手填書目回空的。 */
export function useManualEntrySlots(page: PaperPageResponse): { biblio?: BiblioOverride; noAbstract?: NoAbstractReplacement } {
  const { t } = useTranslation("paper");
  if (page.paper.origin !== "manual") return {};
  const doi = page.manual_entry?.doi ?? null;
  return {
    biblio: { venue: page.manual_entry?.venue ?? null, details: doi === null ? null : <ManualDoi doi={doi} /> },
    noAbstract: { heading: t("paper.summary.heading"), message: t("paper.manualEntry.noAbstract") },
  };
}
