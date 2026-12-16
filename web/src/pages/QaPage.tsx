import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useRef, useState, type Ref } from "react";
import { useTranslation } from "react-i18next";

import { DataDateBar } from "../components/DataDateBar";
import { NewTabNote } from "../components/ExternalArrow";
import { AnswerArea, FindPapersLink, type QaRun } from "../components/qa/AnswerArea";
import { answerSources } from "../components/qa/answer-text";
import { Composer } from "../components/qa/Composer";
import { GO_LINK_CLASS, GO_LINK_TEXT_CLASS, GoArrow, paperFact, type PaperFacts, type QaScope } from "../components/qa/parts";
import { ErrorBar } from "../components/search/ListParts";
import { PaperRowList, SkeletonRows } from "../components/search/PaperRows";
import { CrossIcon, NoticeIcon } from "../components/search/parts";
import type { DisplayNames, PaperList } from "../datasource/types";
import { DESKTOP_QUERY } from "../hooks/use-close-across-breakpoint";
import { useDocumentTitle } from "../hooks/use-document-title";
import { useMediaQuery } from "../hooks/use-media-query";
import { RowsReadAs } from "../routes/library-change";
import { displayNamesQuery, libraryCountQuery, paperListQuery, paperQuery, thisWeekQuery } from "../routes/paper-queries";
import { memberStatusQuery, qaSource } from "../routes/qa-queries";
import { formatCount, splitTemplate } from "./paper-format";
import { closeNote, noteClosed } from "./qa-note";
import { cleanQuestion, organizeQuestion } from "./qa-question";
import { START_ROWS, toApiParams } from "./search-filters";

// 問答（Story 5.4；EXPERIENCE.md 畫面 16、State Patterns「16. 問答」；設計稿 docs/ux/reference/screens/qa.html）：
// - 桌機輸入框在上、回答在下；手機輸入框固定在畫面底部（今天用完、本月用完、文獻庫空的時候在上面，照設計稿）。一次一題，不接著上一題。
// - 送出：輸入框清空並停用，問題變成回答區的標題。回答是串流（datasource/api/qa.ts 讀並檢查每個事件），離開頁面或重新送出時中止。
// - 題數與本月狀態讀 `/api/v1/me/status`；每一題答完帶回的剩餘題數寫回同一份快取。
// - 今天用完（0 題，或送出回 429）：輸入框停用、被擋的那一句留在框裡。
// - 本月用完（`qa_retrieval_only`，或後端回 `retrieval_only`）：不呼叫問答，改用找論文既有的查詢列前幾篇，「到找論文看全部」。
// - 範圍是我的文獻庫：送出時先看文獻庫有沒有論文，空的就不送（「上傳或匯入」等 Story 6.4）。
// - 出處與「可能相關、但沒有摘要」的標題、期刊、年份：一篇一次讀論文頁的資料（paperQuery，同一篇不重複讀）。
// - 任何一個讀取或問答回 401／409 member_changed：照登入過期／發現換人處理（同找論文）。
// 問題與回答只放在這一頁的狀態裡，不寫進網址、不寫進瀏覽器的儲存空間。
// 這一頁的入口（導覽列、帳號選單、使用須知、找論文）與問答紀錄在 Story 5.5。

/** 論文的小資料不常變：5 分鐘內用快取（和找論文清單一樣）。 */
const PAPER_STALE_MS = 5 * 60 * 1000;
const EXAMPLES = ["qa.example.directions", "qa.example.trust", "qa.example.remote"] as const;
/** 視窗夠高，輸入框才固定在底部：太矮（放大 200%、橫放的手機）時會蓋住大半個畫面，就照一般排在最後。 */
const TALL_QUERY = "(min-height: 600px)";

interface QaPageProps {
  /** 這一頁認定的成員（路由的 context）：讀寫都帶它當預期成員（ADR-0055）。 */
  memberId: string;
  /** 換人進行中：成員專屬的資料先不讀。 */
  paused: boolean;
  onSignedOut: () => void;
  onMemberChanged: () => void | Promise<void>;
}

interface Asked {
  question: string;
  scope: QaScope;
}

export function QaPage({ memberId, paused, onSignedOut, onMemberChanged }: QaPageProps) {
  const { t } = useTranslation("qa");
  const queryClient = useQueryClient();
  const desktop = useMediaQuery(DESKTOP_QUERY, true);
  const tall = useMediaQuery(TALL_QUERY, true);
  useDocumentTitle(t("qa.page.title"));

  const [text, setText] = useState("");
  const [scope, setScope] = useState<QaScope>("tracked");
  const [run, setRun] = useState<QaRun | null>(null);
  const [libraryEmpty, setLibraryEmpty] = useState<Asked | null>(null);
  const [search, setSearch] = useState<Asked | null>(null);
  const [noteOpen, setNoteOpen] = useState(() => !noteClosed());
  // 送出後才知道今天用完（429）或本月用完（retrieval_only）的時間；之後重讀到的狀態比它新就照狀態（例如過了午夜）。
  const [limitedAt, setLimitedAt] = useState<number | null>(null);
  const [retrievalAt, setRetrievalAt] = useState<number | null>(null);

  const inputRef = useRef<HTMLTextAreaElement>(null);
  const scopeRef = useRef<HTMLButtonElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const noticeRef = useRef<HTMLDivElement>(null);

  const statusOptions = memberStatusQuery(memberId);
  const status = useQuery({ ...statusOptions, enabled: !paused });
  const member = status.data?.kind === "found" ? status.data.status : null;
  const seenSince = (at: number | null) => at !== null && (member === null || status.dataUpdatedAt <= at);
  const month = member?.qa_retrieval_only === true || seenSince(retrievalAt);
  // 兩個都用完時照本月的：找論文不用題數，「明天恢復」也不對。
  const limited = !month && (member?.remaining_questions === 0 || seenSince(limitedAt));

  const names = useQuery(displayNamesQuery);
  const namesData = names.data?.kind === "found" ? names.data.names : null;
  const week = useQuery(thisWeekQuery);
  const found = useQuery({
    ...paperListQuery(queryClient, toApiParams({ q: search?.question, ...scopeParam(search?.scope ?? "tracked") }), START_ROWS, memberId),
    enabled: month && search !== null && !paused,
  });

  // 出處與沒有摘要的那幾篇：一篇一個查詢，同一篇只有一個（論文頁也用同一份快取）。
  const paperIds = useMemo(() => [...new Set(run === null ? [] : runPapers(run))], [run]);
  const papers = useQueries({
    queries: paperIds.map((id) => ({ ...paperQuery(id, memberId), enabled: !paused, staleTime: PAPER_STALE_MS })),
  });
  const facts: PaperFacts = new Map(paperIds.map((id, index) => [id, paperFact(papers[index]?.data, papers[index]?.isError === true)]));

  // --- 登入過期與換人（同找論文）------------------------------------------------------------------
  const notified = useRef(false);
  const signOut = useCallback(() => {
    if (notified.current) return;
    notified.current = true;
    onSignedOut();
  }, [onSignedOut]);
  const reads = [status, names, week, found, ...papers];
  const signedOut = reads.some((query) => query.data?.kind === "signedOut");
  useEffect(() => {
    if (signedOut) signOut();
  }, [signedOut, signOut]);
  // 每一份 409 的結果只處理一次；哪一份用查詢與結果的時間認（同 SearchPage）。
  const memberChanged = reads
    .map((query, index) => (query.data?.kind === "memberChanged" ? `${index}:${query.dataUpdatedAt}` : ""))
    .filter((id) => id !== "")
    .join(" ");
  const followed = useRef(new Set<string>());
  useEffect(() => {
    const fresh = memberChanged.split(" ").filter((id) => id !== "" && !followed.current.has(id));
    if (fresh.length === 0) return;
    for (const id of fresh) followed.current.add(id);
    void onMemberChanged();
  }, [memberChanged, onMemberChanged]);

  // --- 送出 --------------------------------------------------------------------------------------
  const asking = useRef<AbortController | null>(null);
  useEffect(() => () => asking.current?.abort(), []);
  const busy = run?.state.kind === "asking";

  const focusInput = () => inputRef.current?.focus();

  /** 還沒真的開始就停下：這一句放回輸入框。 */
  const putBack = (asked: Asked) => {
    setRun(null);
    setText(asked.question);
  };

  const ask = async (question: string, askScope: QaScope) => {
    const asked: Asked = { question: cleanQuestion(question), scope: askScope };
    if (asked.question === "") {
      focusInput();
      return;
    }
    asking.current?.abort();
    setLibraryEmpty(null);
    if (limited) {
      // 已經知道今天用完（例如按了舊回答的「重試」）：不送，這一句放進輸入框。
      putBack(asked);
      return;
    }
    if (month) {
      putBack(asked);
      setSearch(asked);
      return;
    }
    const controller = new AbortController();
    asking.current = controller;
    const current = () => !controller.signal.aborted;
    const started: Omit<QaRun, "state"> = { ...asked, askedAt: new Date().toISOString() };
    setText("");
    setRun({ ...started, state: { kind: "asking", progress: { phase: "searching", segments: [] } } });

    if (asked.scope === "personal") {
      const count = await queryClient.fetchQuery(libraryCountQuery(memberId)).catch(() => null);
      if (!current()) return;
      if (count?.kind === "signedOut") return signOut();
      if (count?.kind === "memberChanged") return void onMemberChanged();
      if (count?.kind === "found" && count.total === 0) {
        putBack(asked);
        setLibraryEmpty(asked);
        return;
      }
      // 篇數讀不到：照常送出，範圍裡沒有論文時後端會回找不到。
    }

    const outcome = await qaSource().ask(asked, {
      expectedMemberId: memberId,
      signal: controller.signal,
      onProgress: (progress) => {
        if (current()) setRun({ ...started, state: { kind: "asking", progress } });
      },
    });
    if (!current() || outcome.kind === "aborted") return;
    switch (outcome.kind) {
      case "signedOut":
        signOut();
        return;
      case "memberChanged":
        void onMemberChanged();
        return;
      case "limited":
        putBack(asked);
        setLimitedAt(Date.now());
        // 那一行要寫每天幾題：狀態還沒讀到才重讀。
        if (member === null) void status.refetch();
        return;
      case "failed":
        setRun({ ...started, state: { kind: "failed" } });
        // 沒完成的不扣題數，但別的分頁可能用掉了：重讀一次。
        void status.refetch();
        return;
      case "done": {
        const { answer, no_abstract: noAbstract, remaining_questions: remaining } = outcome.result;
        if (answer.route === "retrieval_only") {
          putBack(asked);
          setRetrievalAt(Date.now());
          setSearch(asked);
          return;
        }
        setRun({ ...started, state: { kind: "done", answer, noAbstract } });
        if (remaining === null) {
          void status.refetch();
        } else {
          queryClient.setQueryData(statusOptions.queryKey, (data) =>
            data?.kind === "found" ? { ...data, status: { ...data.status, remaining_questions: remaining } } : data,
          );
        }
      }
    }
  };

  // 送出後焦點移到回答區的標題（輸入框停用了，焦點不會掉到頁面最上面）。
  const askedAt = run?.askedAt;
  useEffect(() => {
    if (askedAt !== undefined) headingRef.current?.focus();
  }, [askedAt]);
  // 送出後被擋下（文獻庫是空的、今天用完、後端說本月用完）：標題不見了，焦點改到說明原因的那一句。
  useEffect(() => {
    if (libraryEmpty !== null || limitedAt !== null || retrievalAt !== null) noticeRef.current?.focus();
  }, [libraryEmpty, limitedAt, retrievalAt]);
  // 「換一個範圍再問」「找論文」之類把字放回輸入框後，焦點移到範圍選擇。
  const changeScope = (question: string) => {
    setText(question);
    scopeRef.current?.focus();
  };

  if (signedOut) return null;

  const fresh = run === null && libraryEmpty === null && !limited && !month;
  // 手機：輸入框固定在底部；今天用完、本月用完、文獻庫空的在上面（設計稿）。
  const docked = !desktop && !limited && !month && libraryEmpty === null;
  const composer = (
    <Composer
      inputRef={inputRef}
      scopeRef={scopeRef}
      text={text}
      onText={setText}
      scope={scope}
      onScope={(next) => {
        setScope(next);
        setLibraryEmpty(null);
      }}
      remaining={limited || month ? null : (member?.remaining_questions ?? null)}
      disabled={busy || limited}
      findOnly={month}
      compact={!desktop}
      onSubmit={() => void ask(text, scope)}
    />
  );
  const blocked = cleanQuestion(text);

  return (
    <div data-page="qa" className="flex flex-1 flex-col text-s14 leading-normal tracking-0 text-text-primary">
      {month ? <MonthBar noticeRef={noticeRef} /> : null}
      <DataDateBar snapshot={(found.data?.kind === "found" ? found.data.list.snapshot : null) ?? (week.data?.kind === "found" ? week.data.list.snapshot : null)} />
      <h1 className="mt-[14px] font-title-zh text-page-title-zh text-text-primary split:mt-[18px]">{t("qa.page.title")}</h1>
      <p className="mt-[10px] max-w-reading-width leading-180 text-text-secondary split:mt-[14px] split:text-s15">{t("qa.page.intro")}</p>
      <div className={`max-w-reading-width ${docked ? "pb-6 max-split:[&_a]:scroll-mb-[220px] max-split:[&_button]:scroll-mb-[220px]" : ""}`}>
        {fresh && noteOpen ? (
          <FirstNote
            onClose={() => {
              closeNote();
              setNoteOpen(false);
              focusInput();
            }}
          />
        ) : null}
        {docked ? null : <div className={fresh && noteOpen ? "mt-[20px]" : "mt-8"}>{composer}</div>}
        {limited && member !== null ? (
          <div ref={noticeRef} tabIndex={-1} role="status" data-state="limited" className="mt-4 flex flex-wrap items-center gap-x-[20px] gap-y-[6px] text-s15 leading-180 text-text-reading">
            <span>{t("qa.limit.message", { count: member.daily_question_limit })}</span>
            {blocked === "" ? null : <FindPapersLink question={blocked} scope={scope} />}
          </div>
        ) : null}
        {fresh ? <Examples onPick={(question) => { setText(question); focusInput(); }} /> : null}
        {libraryEmpty !== null ? (
          <LibraryEmpty
            noticeRef={noticeRef}
            onAskAll={() => {
              setScope("tracked");
              void ask(text, "tracked");
            }}
          />
        ) : null}
        {run === null ? null : (
          <AnswerArea
            key={run.askedAt}
            run={run}
            headingRef={headingRef}
            facts={facts}
            names={namesData}
            onRetry={() => void ask(run.question, run.scope)}
            onChangeScope={() => changeScope(run.question)}
            onOrganize={() => void ask(organizeQuestion(t("qa.research.prefix"), run.question), run.scope)}
            first={docked}
          />
        )}
        {month && search !== null ? (
          <RowsReadAs.Provider value={found.data?.kind === "found" ? found.data.readAs : undefined}>
            <FoundPapers
              asked={search}
              list={found.data?.kind === "found" ? found.data.list : null}
              failed={found.isError && found.data === undefined}
              names={namesData}
              onRetry={() => void found.refetch()}
            />
          </RowsReadAs.Provider>
        ) : null}
      </div>
      {docked ? (
        <div
          data-qa-dock
          className={`-mx-gutter-mobile mt-auto -mb-16 border-t border-hairline bg-background px-gutter-mobile pt-3 pb-4 tablet:-mx-gutter-tablet tablet:px-gutter-tablet ${tall ? "sticky bottom-[0px] z-10" : ""}`}
        >
          {composer}
        </div>
      ) : null}
      <NewTabNote />
    </div>
  );
}

/** 找論文的 API 參數：所有追蹤期刊是預設，不放。 */
function scopeParam(scope: QaScope): { scope?: "lab" | "personal" } {
  return scope === "tracked" ? {} : { scope };
}

/** 這一題要讀資料的論文：出處，加上答完（或找不到）時的「可能相關、但沒有摘要」。計數題與研究問題不顯示那一塊，不讀。 */
function runPapers(run: QaRun): string[] {
  if (run.state.kind === "asking") return answerSources(run.state.progress.segments).map((source) => source.paperId);
  if (run.state.kind === "failed") return [];
  const { answer, noAbstract } = run.state;
  if (answer.route !== "answer" && answer.route !== "not_found") return [];
  return [...answerSources(answer.segments).map((source) => source.paperId), ...noAbstract.map((item) => item.paper_id)];
}

/** 本月用完的訊息條（設計稿：頁面最上面、有框、金色圖示）。 */
function MonthBar({ noticeRef }: { noticeRef: Ref<HTMLDivElement> }) {
  const { t } = useTranslation("qa");
  return (
    <div ref={noticeRef} tabIndex={-1} role="status" data-state="month" className="mb-8 flex max-w-reading-width items-start gap-3 border border-border px-[18px] py-[14px]">
      <span className="flex text-accent-gold">
        <NoticeIcon className="mt-[7px]" />
      </span>
      <p className="text-s15 leading-180 text-text-primary">{t("qa.month.message")}</p>
    </div>
  );
}

/** 第一次進來的三句說明（State Patterns「16. 問答」的「空的：第一次進來」）。 */
function FirstNote({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation("qa");
  return (
    <div data-qa-note className="mt-6 flex items-start gap-[14px] border border-hairline px-[18px] py-4 split:mt-8">
      <div className="min-w-[0px] flex-1 leading-180 text-text-reading">
        <p>{t("qa.note.text")}</p>
        {/* 看得到的是一行字；連結本身 44px 高（ADR-0037），負外距抵掉。 */}
        <Link to="/notice" data-qa-note-link className="group -mt-2 -mb-[10px] flex min-h-tap-target w-fit items-center text-accent-gold no-underline">
          <span className="decoration-1 underline-offset-4 group-hover:underline">{t("qa.note.link")}</span>
        </Link>
      </div>
      {/* 看得到的圓 32px，按鈕 44px，負外距抵掉。 */}
      <button
        type="button"
        data-qa-note-close
        aria-label={t("qa.note.close")}
        onClick={onClose}
        className="group -mt-3 -mr-[14px] -mb-[6px] -ml-[6px] inline-flex size-tap-target shrink-0 cursor-pointer items-center justify-center bg-transparent p-[0px] text-text-secondary hover:text-text-primary"
      >
        <span className="inline-flex size-[32px] items-center justify-center rounded-full group-hover:bg-clear-button-hover">
          <CrossIcon size={9} />
        </span>
      </button>
    </div>
  );
}

/** 三個例題：點了只把字放進輸入框，不送出（EXPERIENCE.md 決定第 169 項）。 */
function Examples({ onPick }: { onPick: (question: string) => void }) {
  const { t } = useTranslation("qa");
  return (
    <div data-qa-examples className="mt-[28px] split:mt-[36px]">
      <div className="pb-3 font-mono text-s13 tracking-006 text-text-secondary">{t("qa.example.label")}</div>
      <div className="border-b border-hairline">
        {EXAMPLES.map((key) => (
          <button
            key={key}
            type="button"
            data-qa-example
            onClick={() => onPick(t(key))}
            className="block w-full cursor-pointer border-t border-hairline bg-transparent px-[0px] py-[14px] text-left text-s16 leading-160 text-text-reading transition-[color] duration-200 hover:text-text-primary"
          >
            {t(key)}
          </button>
        ))}
      </div>
    </div>
  );
}

/** 範圍是我的文獻庫、但文獻庫是空的：「還沒有論文」＋「改問所有追蹤期刊」（「上傳或匯入」等 Story 6.4）。 */
function LibraryEmpty({ noticeRef, onAskAll }: { noticeRef: Ref<HTMLDivElement>; onAskAll: () => void }) {
  const { t } = useTranslation("qa");
  return (
    <div ref={noticeRef} tabIndex={-1} role="status" data-state="library-empty" className="mt-[44px] flex items-start gap-[14px]">
      <span className="flex text-text-secondary">
        <NoticeIcon className="mt-[7px]" />
      </span>
      <div>
        <p className="text-s17 leading-170 text-text-primary">{t("qa.library.empty")}</p>
        <button type="button" data-qa-ask-all onClick={onAskAll} className={`${GO_LINK_CLASS} mt-3`}>
          <span className="inline-flex min-h-[36px] items-center text-s14 tracking-004 decoration-1 underline-offset-4 group-hover:underline">
            {t("qa.library.tracked")}
          </span>
        </button>
      </div>
    </div>
  );
}

/** 本月用完時的找論文結果：前幾篇（既有的論文列）＋「到找論文看全部」。 */
function FoundPapers({
  asked,
  list,
  failed,
  names,
  onRetry,
}: {
  asked: Asked;
  list: PaperList | null;
  failed: boolean;
  names: DisplayNames | null;
  onRetry: () => void;
}) {
  const { t } = useTranslation("qa");
  const { t: ts } = useTranslation("search");
  const { t: tc } = useTranslation("common");
  if (failed) {
    return <ErrorBar message={tc("states.loadFailed.message")} action={tc("states.loadFailed.action")} onRetry={onRetry} />;
  }
  if (list === null) return <SkeletonRows label={ts("search.results.searching")} />;
  if (list.total === 0) {
    return (
      <div role="status" data-state="none" className="mt-[44px] flex items-start gap-[14px]">
        <span className="flex text-text-secondary">
          <NoticeIcon className="mt-[7px]" />
        </span>
        <p className="text-s17 leading-170 text-text-primary">{ts("search.none.message")}</p>
      </div>
    );
  }
  return (
    <section data-qa-found>
      <div className="mt-[44px] flex flex-wrap items-baseline justify-between gap-4">
        <h2 data-result-count className="text-s16 text-text-reading">
          {splitTemplate(ts("search.results.found")).map((part, index) =>
            part.slot === null ? part.text : <span key={index} className="font-mono text-text-primary">{formatCount(list.total)}</span>,
          )}
        </h2>
        <Link to="/search" search={{ q: asked.question, ...scopeParam(asked.scope) }} data-qa-see-all className={GO_LINK_CLASS}>
          <span className={GO_LINK_TEXT_CLASS}>
            {t("qa.month.all")}
            <GoArrow />
          </span>
        </Link>
      </div>
      <PaperRowList rows={list.items.slice(0, START_ROWS)} names={names} />
    </section>
  );
}
