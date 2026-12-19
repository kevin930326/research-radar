import type { ReactNode } from "react";

import { BackButton, useBackShown } from "../BackButton";
import { NewTabNote } from "../ExternalArrow";
import { AbstractSection, NoAbstractSection, type NoAbstractReplacement } from "./AbstractSection";
import { citationSource, citationWaiting } from "./citation";
import { CiteBlock } from "./CiteBlock";
import { FullTextBar, FullTextMobile, FullTextRail } from "./FullText";
import { PaperBiblio, classificationHasTags, type BiblioOverride, type ClassificationFixRender } from "./PaperBiblio";
import { ResearchModelSection } from "./ResearchModelSection";
import { ZhSummarySection, type SummaryReportRender } from "./ZhSummarySection";
import type { DisplayNames, FullTextLinks, PaperPageResponse, Provenance } from "../../generated/model";
import { externalUrl } from "../../pages/paper-format";

// 論文頁的版面（EXPERIENCE.md 畫面 8；設計稿 docs/ux/reference/screens/paper.html、paper-ai-failed.html、paper-demo.html）。
// 成員版（pages/PaperPage.tsx，Story 3.8）與示範站（pages/DemoPaperPage.tsx，Story 3.9）共用：
// 成員版才有的區塊（我的文獻庫、找相似論文等）由成員版的頁面用 `member` 放進來，這個檔不 import 它們，示範站的建置才不會帶到
// （「示範站的後端功能：不存在，不顯示入口」；e2e/build-output.spec.ts 檢查）。
// 900px 以上兩欄：主要欄（最寬 760）＋輔助欄（248，靠右、捲動時固定）。899px 以下一欄，
// 「取得全文」在書目與分類下方，「開啟全文」在底部固定列。
// 順序：書目（分類接最後一行）→ 中文重點 → 研究模型 → 原文摘要；沒有摘要時中文重點與原文摘要合成一塊，放在研究模型前面。
// 三個 AI 區塊各自照自己的狀態顯示（同一頁可以各是不同狀態）。
// 「引用」（Story 3.10）在「取得全文」與成員版的「我的文獻庫」後面；手機版在書目下方那一塊的「我的文獻庫」後面。兩站一樣。
// 成員版的「我的 PDF」（Story 6.10）在「引用」後面（輔助欄與手機版都是；設計稿 paper-my-pdf.html）。
// 成員版可以給書目的覆寫（`biblio`）與沒有摘要那一塊的替換內容（`noAbstract`）：Story 6.10 的手填書目用，判斷與字都在成員版那一側
// （components/paper/ManualEntry.tsx）；這個檔兩站共用，只留插槽（TASK「成員才有的東西不進兩站共用的檔」）。
// 期刊的顯示名稱還沒讀到時引用先不能按（citationWaiting）。
// 示範站沒有完整內容的論文（`limited`）：書目與分類之後只有一段說明（或什麼都沒有），沒有中文重點、研究模型、原文摘要；
// 說明在手機版放在「取得全文」上面（設計稿 paper-demo.html「只有書目」的手機版）。
// 頁面最外層把字級、行高、字距設成設計稿 .pp 的樣子（14px、瀏覽器預設行高、沒有字距、主要文字色），
// 區塊只寫和它不一樣的地方。
// 「← 返回」（Kevin 2026-12-10；components/BackButton.tsx）：站內有上一頁時放在主要欄最上面。這一列用負外距把主內容上方的
// 留白從 72 變 64，輔助欄沒有跟著那一列，所以上外距從 32 改 24，位置和設計稿一樣（64＋32）。

type Badged = { state: string; provenance: Provenance | null };

/** 會顯示 AI 標章的區塊：有內容（ready、empty）而且有來歷。 */
function showsBadge(block: Badged, states: readonly string[]): boolean {
  return states.includes(block.state) && block.provenance !== null;
}

/**
 * 這一頁第一個「未經人工核對」的標章在哪一塊（EXPERIENCE.md：每頁第一個標章寫全文）。
 * 順序和畫面一樣：分類（書目最後一行）→ 中文重點 → 研究模型。核對過的標章是「◆ 已核對」，全文移到下一個。
 * `namesLoaded` 是 false（顯示名稱沒讀到）時，分類那一行換成訊息條，標章不在那裡。
 */
export function firstUnverifiedBadge(
  page: PaperPageResponse,
  namesLoaded = true,
): "classification" | "zh_summary" | "research_model" | null {
  const candidates = [
    ["classification", page.classification, ["ready"]],
    ["zh_summary", page.zh_summary, ["ready", "empty"]],
    ["research_model", page.research_model, ["ready", "empty"]],
  ] as const;
  for (const [name, block, states] of candidates) {
    // 分類的標章只在有主題或方法、而且讀到顯示名稱的時候畫得出來（ClassificationLine）。
    const drawn = name !== "classification" || (namesLoaded && classificationHasTags(page.classification));
    if (drawn && showsBadge(block, states) && block.provenance?.human_verified === false) {
      return name;
    }
  }
  return null;
}

/** 這一頁的全文連結（網址只收 http(s)；不合格的當作沒有）。 */
export function paperLinks(page: PaperPageResponse): FullTextLinks {
  return {
    doi_url: externalUrl(page.full_text_links.doi_url),
    open_access_url: externalUrl(page.full_text_links.open_access_url),
  };
}

/** 成員版才有的區塊（我的文獻庫 Story 3.17、修正分類 Story 3.11、回報錯誤 Story 3.12）：手機版書目下方、底部固定列、輔助欄。 */
export interface MemberSlots {
  mobile: ReactNode;
  bar: ReactNode;
  rail: ReactNode;
  /** 修正分類（Story 3.11）：分類那一塊交給它畫（見 ClassificationRowParts）；沒給就照原本的樣子。 */
  classificationFix?: ClassificationFixRender;
  /** 回報錯誤（Story 3.12）：中文重點是 ready 時那一塊交給它排（見 ZhSummaryParts）；沒給就照原本的樣子。 */
  summaryReport?: SummaryReportRender;
  /** 找相似論文（Story 4.3）：主要欄最後（原文摘要之後；沒有摘要時在研究模型之後）；沒給就沒有。 */
  similar?: ReactNode;
  /** 書目最上面的狀態標記（Story 6.10：使用者輸入、未經 OpenAlex 驗證、只有你看得到、追蹤範圍外）；沒給就沒有。 */
  badges?: ReactNode;
  /** 我的 PDF（Story 6.10）：輔助欄「引用」後面、手機版書目下方那一塊的「引用」後面；沒給就沒有。 */
  pdfRail?: ReactNode;
  pdfMobile?: ReactNode;
  /** 書目的覆寫（Story 6.10）；沒給就照論文的資料。 */
  biblio?: BiblioOverride;
  /** 沒有摘要那一塊的替換內容（Story 6.10）；沒給就照一般的說法。 */
  noAbstract?: NoAbstractReplacement;
}

/** 示範站沒有完整內容的論文（Story 3.9）。 */
export interface LimitedContent {
  /** 書目與分類之後的說明（「示範站只有書目」）；null 是什麼都不放。 */
  notice: ReactNode | null;
  /** 「有摘要」「沒有摘要」標記：null 不顯示（見 PaperBiblio）。 */
  abstractMark: boolean | null;
}

interface PaperLayoutProps {
  page: PaperPageResponse;
  /** 期刊、主題、方法的顯示名稱；沒有讀到是 null（只有分類那一行顯示訊息條與「重試」，其他照常）。 */
  names: DisplayNames | null;
  /** 顯示名稱沒有讀到時，按「重試」要做的事。 */
  onRetryNames?: () => void;
  /** 成員版才有的區塊；示範站不給。 */
  member?: MemberSlots;
  /** 示範站沒有完整內容的論文；有完整內容的與成員版不給。 */
  limited?: LimitedContent;
}

export function PaperLayout({ page, names, onRetryNames, member, limited }: PaperLayoutProps) {
  const first = firstUnverifiedBadge(page, names !== null);
  const links = paperLinks(page);
  const fullTextMobile = <FullTextMobile links={links} />;
  const citation = citationSource(page, names);
  const citationWait = citationWaiting(page, names);
  const back = useBackShown();
  return (
    <article
      data-page="paper"
      className="text-s14 leading-normal tracking-0 text-text-primary split:flex split:items-start split:justify-between split:gap-12"
    >
      <div className="min-w-[0px] split:max-w-reading-width split:flex-1">
        <BackButton />
        <PaperBiblio
          page={page}
          names={names}
          onRetryNames={onRetryNames}
          firstBadge={first === "classification"}
          abstractMark={limited?.abstractMark}
          classificationFix={member?.classificationFix}
          badges={member?.badges}
          override={member?.biblio}
        />
        {limited === undefined ? (
          <>
            <div className="split:hidden">
              {fullTextMobile}
              {member?.mobile}
              <CiteBlock source={citation} waiting={citationWait} mobile />
              {member?.pdfMobile}
            </div>
            {page.abstract === null ? <NoAbstractSection doiUrl={links.doi_url} replacement={member?.noAbstract} /> : null}
            <ZhSummarySection block={page.zh_summary} firstBadge={first === "zh_summary"} report={member?.summaryReport} />
            <ResearchModelSection block={page.research_model} firstBadge={first === "research_model"} />
            {page.abstract === null ? null : <AbstractSection abstract={page.abstract} />}
            {member?.similar}
          </>
        ) : (
          <>
            {limited.notice}
            <div className="split:hidden">
              {fullTextMobile}
              <CiteBlock source={citation} waiting={citationWait} mobile />
            </div>
          </>
        )}
        <FullTextBar links={links} extra={member?.bar} />
      </div>
      {/* 輔助欄：內容寬 248、左邊內距 32、髮線（設計稿的寬度不含內距）。 */}
      <aside className={`sticky top-8 ${back ? "mt-6" : "mt-8"} hidden box-content w-rail-width shrink-0 self-start border-l border-hairline pl-8 split:block`}>
        <FullTextRail links={links} />
        {member?.rail}
        <CiteBlock source={citation} waiting={citationWait} />
        {member?.pdfRail}
      </aside>
      <NewTabNote />
    </article>
  );
}
