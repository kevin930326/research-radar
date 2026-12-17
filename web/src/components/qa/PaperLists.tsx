import { Link } from "@tanstack/react-router";
import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { DisplayNames } from "../../datasource/types";
import type { QaNoAbstractItem } from "../../generated/model";
import { formatCount } from "../../pages/paper-format";
import { PaperTitle } from "../PaperText";
import { citationSource, citationWaiting, formatApa } from "../paper/citation";
import { COPIED_MS } from "../paper/CiteBlock";
import { NoteLine } from "../paper/parts";
import { sourceAnchor } from "./AnswerText";
import { journalAndYear, NO_ABSTRACT_MAX, type PaperFact, type PaperFacts } from "./parts";

// 回答下面的兩份論文清單（Story 5.4；設計稿 qa.html 的 .srcs、.noabs）：
// - 出處：回答用到的論文，照回答裡第一次出現的順序（也就是畫面上的編號 1、2、3…，answerSources）排、同一篇只列一次，下面是「複製引用」（APA，和論文頁同一個格式函式；沒有「複製回答」）。
// - 「可能相關、但沒有摘要」：系統沒讀到這幾篇的內容，不算依據——沒有編號、不進「複製引用」（docs/ux/reference/README.md
//   「2026-12-12 問答：可能相關、但沒有摘要」）。
// 標題、期刊、年份用論文頁的讀取（一篇一次，同一篇不重複讀；QaPage 的 facts）。還在讀是骨架；讀不到的那一列寫既有的
// 「沒有載入成功」，不擋其他列。論文標題是外部資料，只當純文字。

const HEADING_CLASS = "font-title-zh text-section-title-zh text-s20 text-text-primary";
const COUNT_CLASS = "font-mono text-s13 tracking-006 text-text-secondary";

function ListHeading({ id, title, count }: { id: string; title: string; count: string }) {
  return (
    <div className="flex items-baseline gap-[14px] pb-[6px] leading-normal">
      <h3 id={id} className={HEADING_CLASS}>
        {title}
      </h3>
      <span className={COUNT_CLASS}>{count}</span>
    </div>
  );
}

/** 標題（連到論文頁）＋下面一行小字；還在讀是骨架，讀不到是「沒有載入成功」。 */
function PaperFactBlock({ fact, meta }: { fact: PaperFact; meta: (found: Extract<PaperFact, { state: "found" }>) => string[] }) {
  const { t: tc } = useTranslation("common");
  if (fact.state === "loading") {
    return (
      <div data-state="loading" aria-hidden="true" className="flex flex-col gap-[10px] py-[5px]">
        <div className="h-[15px] w-[320px] max-w-full bg-hairline" />
        <div className="h-[10px] w-[96px] bg-hairline" />
      </div>
    );
  }
  if (fact.state === "failed") {
    return <p data-state="error" className="text-s14 leading-170 text-text-secondary">{tc("states.loadFailed.message")}</p>;
  }
  const { paper } = fact.page;
  const line = meta(fact).join(" · ");
  return (
    <>
      {/* 標題一行只有 25px 高：上下各補 10px 透明的可點範圍（ADR-0037），負外距抵掉；字在裡面那一層。 */}
      <PaperTitle as="p" size="row" wrap="pretty" className="text-s18 split:text-s19">
        <Link
          to="/papers/$paperId"
          params={{ paperId: paper.id }}
          className="-my-[11px] block py-[11px] text-text-primary no-underline decoration-1 underline-offset-[5px] hover:underline"
        >
          <span className="block">{paper.title}</span>
        </Link>
      </PaperTitle>
      {line === "" ? null : <div className="mt-[6px] font-mono text-s12 leading-170 tracking-006 text-text-secondary">{line}</div>}
    </>
  );
}

/** 按了編號跳過來的那一列：金色的底從左邊淡出（設計稿 rrhit，2 秒）。減少動態時沒有過場、什麼都不畫（焦點外框照樣在）。 */
function HitFlash() {
  return (
    <span aria-hidden="true" data-qa-hit className="pointer-events-none absolute inset-y-[0px] right-[0px] -left-4">
      <span className="absolute inset-[0px] bg-linear-to-r from-accent-gold to-transparent to-88% opacity-0 transition-opacity duration-2000 starting:opacity-15" />
      <span className="absolute inset-y-4 left-[0px] w-px bg-accent-gold opacity-0 transition-opacity duration-2000 starting:opacity-100" />
    </span>
  );
}

export function SourceList({
  sources,
  facts,
  names,
  hit,
  complete,
  dropped,
}: {
  sources: readonly { number: number; paperId: string }[];
  facts: PaperFacts;
  names: DisplayNames | null;
  /** 最近一次按編號跳到哪一篇（每次按一個新的 token，同一篇再按會再閃一次）。 */
  hit: { paperId: string; token: number } | null;
  /** 回答完成了：才放「複製引用」。 */
  complete: boolean;
  /** 沒通過驗證、已經拿掉的出處有幾個（0 不寫）。 */
  dropped: number;
}) {
  const { t } = useTranslation("qa");
  return (
    <section aria-labelledby="qa-sources" data-qa-sources className="mt-[36px]">
      <ListHeading id="qa-sources" title={t("qa.answer.sources")} count={t("qa.answer.sourceCount", { count: sources.length })} />
      <ol className="border-y border-hairline">
        {sources.map(({ number, paperId }, index) => (
          <li
            key={paperId}
            id={sourceAnchor(number)}
            tabIndex={-1}
            data-qa-source={paperId}
            className={`relative flex gap-[6px] py-4 split:gap-[10px] ${index > 0 ? "border-t border-hairline" : ""}`}
          >
            {hit?.paperId === paperId ? <HitFlash key={hit.token} /> : null}
            <span className="w-[28px] shrink-0 pt-1 font-mono text-s12 leading-normal text-accent-gold">{`[${number}]`}</span>
            <div className="min-w-[0px] flex-1">
              <PaperFactBlock fact={facts.get(paperId) ?? { state: "loading" }} meta={({ page }) => journalAndYear(page, names)} />
            </div>
          </li>
        ))}
      </ol>
      {complete && dropped > 0 ? (
        <NoteLine note="qa-dropped" className="mt-4">
          {t("qa.answer.dropped", { count: dropped })}
        </NoteLine>
      ) : null}
      {complete ? <CopyCitations papers={sources.map(({ paperId }) => facts.get(paperId) ?? { state: "loading" })} names={names} /> : null}
    </section>
  );
}

/**
 * 「複製引用」：讀得到資料的那幾篇的 APA 引用與連結，一篇一段、和出處清單同一個順序（照回答裡第一次出現的順序）。還在讀、期刊名稱還沒讀到時不能按（同論文頁的引用）；
 * 一篇都讀不到就不放。成功後字換成「已複製」2 秒；剪貼簿不能用時什麼都不顯示（同論文頁）。
 */
function CopyCitations({ papers, names }: { papers: PaperFact[]; names: DisplayNames | null }): ReactNode {
  const { t } = useTranslation("qa");
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return undefined;
    const timer = window.setTimeout(() => setCopied(false), COPIED_MS);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const loading = papers.some((fact) => fact.state === "loading");
  const pages = papers.flatMap((fact) => (fact.state === "found" ? [fact.page] : []));
  if (!loading && pages.length === 0) return null;
  const waiting = loading || pages.some((page) => citationWaiting(page, names));
  const copy = async () => {
    if (copied) return;
    try {
      await navigator.clipboard.writeText(pages.map((page) => formatApa(citationSource(page, names))).join("\n"));
      setCopied(true);
    } catch {
      // 剪貼簿不能用：什麼都不顯示（論文頁的引用也是這樣）。
    }
  };
  return (
    // 看得到的高度 40px（設計稿），按鈕本身 44px（ADR-0037），負外距抵掉；手機滿寬。
    <button
      type="button"
      data-qa-copy
      aria-live="polite"
      aria-disabled={copied ? "true" : undefined}
      disabled={waiting}
      onClick={() => void copy()}
      className="group mt-[18px] -mb-[2px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] disabled:cursor-default aria-disabled:cursor-default max-split:w-full"
    >
      <span className="inline-flex h-[40px] items-center justify-center rounded-full border border-border px-[22px] text-button text-s14 tracking-006 text-text-primary transition-[border-color] duration-250 group-enabled:group-hover:border-text-primary max-split:w-full">
        {copied ? t("qa.answer.copied") : t("qa.answer.copy")}
      </span>
    </button>
  );
}

export function NoAbstractList({
  items,
  facts,
  names,
  className,
}: {
  items: readonly QaNoAbstractItem[];
  facts: PaperFacts;
  names: DisplayNames | null;
  className: string;
}) {
  const { t } = useTranslation("qa");
  const shown = items.slice(0, NO_ABSTRACT_MAX);
  if (shown.length === 0) return null;
  return (
    <section aria-labelledby="qa-no-abstract" data-qa-no-abstract className={className}>
      <ListHeading id="qa-no-abstract" title={t("qa.noAbstract.heading")} count={t("qa.noAbstract.count", { count: shown.length })} />
      <ul className="border-y border-hairline">
        {shown.map((item, index) => (
          <li key={item.paper_id} data-qa-no-abstract-paper={item.paper_id} className={`py-4 ${index > 0 ? "border-t border-hairline" : ""}`}>
            <PaperFactBlock
              fact={facts.get(item.paper_id) ?? { state: "loading" }}
              meta={({ page }) => [
                ...journalAndYear(page, names),
                ...(item.cited_by_count === null ? [] : [t("qa.noAbstract.cited", { count: formatCount(item.cited_by_count) })]),
              ]}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}
