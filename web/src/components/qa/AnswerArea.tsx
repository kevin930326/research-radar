import { Link } from "@tanstack/react-router";
import { useRef, useState, type ReactNode, type Ref } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";

import type { DisplayNames, QaProgress } from "../../datasource/types";
import type { QaAnswer, QaNoAbstractItem } from "../../generated/model";
import { AiBadge } from "../AiBadge";
import { badgeProvenance } from "../paper/parts";
import { ErrorBar } from "../search/ListParts";
import { NoticeIcon } from "../search/parts";
import { answerSources } from "./answer-text";
import { AnswerText } from "./AnswerText";
import { NoAbstractList, SourceList } from "./PaperLists";
import { GO_LINK_CLASS, GO_LINK_TEXT_CLASS, GoArrow, taipeiMinute, type PaperFacts, type QaScope } from "./parts";

// 回答區（Story 5.4；EXPERIENCE.md 畫面 16 第 3～5 點、State Patterns「16. 問答」；設計稿 qa.html 的 .ans）：
// 標題是問題、下面一行「範圍 · 時間」（回答時右邊是 AI 標章全文），再下面照這一題走到哪裡顯示：
// 正在找／正在整理 → 回答（本文、出處、複製引用、可能相關但沒有摘要）｜找不到｜計數題｜研究問題｜沒有完成。
// 報讀器的通知不在這裡：QaPage 有一塊一直都在、看不見的 role="status"，只念短句（runAnnouncement），不逐字念回答。

/** 一題：問了什麼、走到哪裡。紀錄裡的一筆也用它（`askedAt` 是當時的時間）。 */
export interface QaRun {
  question: string;
  scope: QaScope;
  /** 送出的時間（ISO 8601 UTC）。 */
  askedAt: string;
  state:
    | { kind: "asking"; progress: QaProgress }
    | { kind: "done"; answer: QaAnswer; noAbstract: QaNoAbstractItem[] }
    | { kind: "failed" }
    // 從紀錄打開（Story 5.5）：還在讀當時的回答、讀不到（例如在別的分頁刪掉了）。這兩種還不知道當時的範圍，`scope` 不顯示；
    // 從網址進來、清單裡也還沒有這一筆時，`question` 與 `askedAt` 是空字串，不畫。
    | { kind: "opening" }
    | { kind: "unreadable" };
}

/** 報讀器要念的那一句：走到哪一步，或最後是什麼結果。回答本文不念（使用者自己往下讀）。 */
export function runAnnouncement(state: QaRun["state"], scopeName: string, t: TFunction<"qa">): string {
  if (state.kind === "asking") return t(`qa.status.${state.progress.phase}`);
  if (state.kind === "failed") return t("qa.failed.message");
  if (state.kind !== "done") return "";
  switch (state.answer.route) {
    case "not_found":
      return t("qa.notFound.message", { scope: scopeName });
    case "count_redirect":
      return t("qa.count.message");
    case "research_question":
      return t("qa.research.message");
    default:
      return t("qa.status.done");
  }
}

interface AnswerAreaProps {
  run: QaRun;
  /** 問題那個標題：送出後焦點移到這裡。還沒有問題的字時（從網址進來、清單還沒讀到）沒有標題，是整塊。 */
  headingRef: Ref<HTMLHeadingElement>;
  facts: PaperFacts;
  names: DisplayNames | null;
  onRetry: () => void;
  /** 紀錄讀不到時的「重新整理」。 */
  onReload: () => void;
  /** 「換一個範圍再問」。 */
  onChangeScope: () => void;
  /** 「整理這個方向已有的研究（附出處）」。 */
  onOrganize: () => void;
  /** 另一題還在問（這時候看的是紀錄）：會送出或要用輸入框的按鈕先停用，不然會中止那一題。 */
  busy: boolean;
  /** 直接接在頁首說明下面（手機：輸入框在底部），不畫上面那條線。 */
  first: boolean;
}

export function AnswerArea({ run, headingRef, facts, names, onRetry, onReload, onChangeScope, onOrganize, busy, first }: AnswerAreaProps) {
  const { t } = useTranslation("qa");
  const { t: ts } = useTranslation("search");
  const { t: tc } = useTranslation("common");
  const { state } = run;
  const answer = state.kind === "done" ? state.answer : null;
  const segments = state.kind === "asking" ? state.progress.segments : (answer?.segments ?? []);
  const sources = answerSources(segments);
  const minute = taipeiMinute(run.askedAt);
  const scopeName = ts(`search.scope.${run.scope}`);
  const scopeKnown = state.kind !== "opening" && state.kind !== "unreadable";
  const listRef = useRef<HTMLDivElement>(null);
  const [hit, setHit] = useState<{ paperId: string; token: number } | null>(null);

  const goToSource = (paperId: string) => {
    const row = [...(listRef.current?.querySelectorAll<HTMLElement>("[data-qa-source]") ?? [])].find((item) => item.dataset.qaSource === paperId);
    row?.focus();
    setHit((current) => ({ paperId, token: (current?.token ?? 0) + 1 }));
  };

  const answered = answer?.route === "answer";
  const titled = run.question !== "";
  // 標題畫出來之後整塊照樣能聚焦：馬上拿掉的話，正在整塊上的焦點會掉（QaPage 會把它移到標題）。
  const [wasUntitled] = useState(!titled);
  return (
    <section ref={titled ? undefined : headingRef} tabIndex={wasUntitled ? -1 : undefined} data-qa-run={state.kind} data-qa-route={answer?.route} className={first ? "mt-[28px]" : "mt-[44px] border-t border-hairline pt-[36px]"}>
      {titled ? (
        <h2
          ref={headingRef}
          tabIndex={-1}
          data-qa-question
          className="font-title-zh text-section-title-zh text-s21 leading-150 tracking-003 text-pretty wrap-break-word text-text-primary split:text-s24"
        >
          {run.question}
        </h2>
      ) : null}
      <div className="mt-[10px] flex flex-wrap items-center justify-between gap-x-4 gap-y-[6px] leading-normal">
        <span data-qa-meta className="font-mono text-s12 leading-170 tracking-006 text-text-secondary">
          {[...(scopeKnown ? [scopeName] : []), ...(minute === null ? [] : [minute])].join(" · ")}
        </span>
        {answered ? <AiBadge provenance={badgeProvenance(answer.provenance)} first triggerClassName="-my-[15px]" /> : null}
      </div>

      <div>
        {segments.length > 0 ? <AnswerText segments={segments} onCite={goToSource} /> : null}
        {state.kind === "asking" ? (
          <div data-qa-status={state.progress.phase} className="mt-6 flex items-center gap-[10px] text-s15 leading-normal text-text-secondary">
            <span aria-hidden="true" className="size-[5px] shrink-0 rounded-full bg-accent-gold" />
            <span>{t(`qa.status.${state.progress.phase}`)}</span>
          </div>
        ) : null}
        {state.kind === "failed" ? <Failed onRetry={onRetry} /> : null}
        {state.kind === "opening" ? <Opening /> : null}
        {state.kind === "unreadable" ? <ErrorBar message={tc("states.loadFailed.message")} action={tc("states.loadFailed.action")} onRetry={onReload} /> : null}
        {answer?.route === "not_found" ? <NotFoundAnswer run={run} scopeName={scopeName} busy={busy} onChangeScope={onChangeScope} /> : null}
        {answer?.route === "count_redirect" ? <CountAnswer topicKey={answer.topic_key ?? null} names={names} /> : null}
        {answer?.route === "research_question" ? <ResearchAnswer busy={busy} onOrganize={onOrganize} /> : null}
      </div>

      <div ref={listRef}>
        {sources.length > 0 ? <SourceList sources={sources} facts={facts} names={names} hit={hit} complete={answered} dropped={answer?.dropped_citations ?? 0} /> : null}
      </div>
      {state.kind === "done" && (answered || answer?.route === "not_found") ? (
        <NoAbstractList items={state.noAbstract} facts={facts} names={names} className={answered ? "mt-[40px]" : "mt-[36px]"} />
      ) : null}
      {answered ? <p data-qa-single className="mt-[28px] text-s14 leading-170 text-text-tertiary">{t("qa.answer.single")}</p> : null}
    </section>
  );
}

/** 正在讀紀錄裡的回答：幾行灰底（同其他頁的骨架）。 */
function Opening() {
  return (
    <div aria-busy="true" data-state="loading" className="mt-6">
      <div aria-hidden="true" className="flex flex-col gap-3">
        <div className="h-4 w-full bg-hairline" />
        <div className="h-4 w-full bg-hairline" />
        <div className="h-4 w-[60%] bg-hairline" />
      </div>
    </div>
  );
}

/** 找不到、計數題、研究問題的那一句（17px、行高 1.9、最寬 700px）。 */
function Sentence({ children }: { children: ReactNode }) {
  return <p className="mt-6 max-w-[700px] text-s17 leading-190 text-text-primary">{children}</p>;
}

/** 找不到：一句話＋兩個連結，都不送出新的一題（EXPERIENCE.md 決定第 169 項）。 */
function NotFoundAnswer({ run, scopeName, busy, onChangeScope }: { run: QaRun; scopeName: string; busy: boolean; onChangeScope: () => void }) {
  const { t } = useTranslation("qa");
  return (
    <div data-state="not-found">
      <Sentence>{t("qa.notFound.message", { scope: scopeName })}</Sentence>
      <div className="mt-[14px] flex flex-col items-start gap-[2px]">
        <FindPapersLink question={run.question} scope={run.scope} />
        <button type="button" data-qa-change-scope disabled={busy} onClick={onChangeScope} className={GO_LINK_CLASS}>
          <span className={GO_LINK_TEXT_CLASS}>{t("qa.notFound.scope")}</span>
        </button>
      </div>
    </div>
  );
}

/** 「用這句話找論文」：到找論文頁，帶那句話與同一個範圍（找不到、今天用完）。 */
export function FindPapersLink({ question, scope }: { question: string; scope: QaScope }) {
  const { t } = useTranslation("qa");
  return (
    <Link to="/search" search={{ q: question, ...(scope === "tracked" ? {} : { scope }) }} data-qa-find-papers className={GO_LINK_CLASS}>
      <span className={GO_LINK_TEXT_CLASS}>
        {t("qa.notFound.search")}
        <GoArrow />
      </span>
    </Link>
  );
}

function FreeNote({ className = "" }: { className?: string }) {
  const { t } = useTranslation("qa");
  return <span className={`font-mono text-s12 leading-normal tracking-006 text-text-tertiary ${className}`}>{t("qa.count.free")}</span>;
}

/**
 * 計數題：導去趨勢頁（EXPERIENCE.md 決定第 168 項）。主題 key 是後端驗過、在分類表裡的；名稱用顯示名稱那一份，
 * 找不到（或還沒讀到）就當成沒有主題，連到趨勢總覽。
 */
function CountAnswer({ topicKey, names }: { topicKey: string | null; names: DisplayNames | null }) {
  const { t } = useTranslation("qa");
  const topic = topicKey === null ? undefined : names?.topics.find((entry) => entry.key === topicKey);
  // 主題名稱是英文字母或數字結尾（ERP）時，和後面的中文隔一個空白（設計稿）。
  const label = topic === undefined ? t("qa.count.all") : t("qa.count.topic", { topic: /[a-z0-9]$/i.test(topic.name) ? `${topic.name} ` : topic.name });
  return (
    <div data-state="count">
      <Sentence>{t("qa.count.message")}</Sentence>
      <div className="mt-[14px] flex flex-col items-start">
        <Link to="/trend" search={topic === undefined ? {} : { topic: topic.key }} data-qa-trend className={GO_LINK_CLASS}>
          <span className={GO_LINK_TEXT_CLASS}>
            {label}
            <GoArrow />
          </span>
        </Link>
      </div>
      <FreeNote className="mt-[14px] block" />
    </div>
  );
}

/** 研究問題：只放第一個連結（AR-67；第二個連結的目的地還沒做）。按了直接送出（EXPERIENCE.md 決定第 170 項）。 */
function ResearchAnswer({ busy, onOrganize }: { busy: boolean; onOrganize: () => void }) {
  const { t } = useTranslation("qa");
  return (
    <div data-state="research">
      <Sentence>{t("qa.research.message")}</Sentence>
      <div className="mt-[14px] flex flex-col items-start">
        <button type="button" data-qa-organize disabled={busy} onClick={onOrganize} className={GO_LINK_CLASS}>
          <span className={GO_LINK_TEXT_CLASS}>{t("qa.research.organize")}</span>
        </button>
      </div>
    </div>
  );
}

/** 「這一題沒有完成」＋「重試」＋「不扣題數」（設計稿 .errbar；樣子同 ListParts 的 ErrorBar）。 */
function Failed({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation("qa");
  return (
    <div data-state="error" className="mt-6 flex flex-wrap items-center gap-x-[14px] gap-y-[10px]">
      <span className="flex text-danger">
        <NoticeIcon />
      </span>
      <p className="text-s17 leading-170 text-text-primary">{t("qa.failed.message")}</p>
      <button type="button" data-qa-retry onClick={onRetry} className="group -my-1 ml-[10px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]">
        <span className="inline-flex h-[36px] items-center rounded-full border border-border px-[20px] text-s14 tracking-006 text-text-primary transition-[border-color] duration-250 group-hover:border-text-primary">
          {t("qa.failed.retry")}
        </span>
      </button>
      <FreeNote />
    </div>
  );
}
