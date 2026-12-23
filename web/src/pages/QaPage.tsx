import { useInfiniteQuery, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState, type Ref } from "react";
import { useTranslation } from "react-i18next";

import { UploadEntry } from "../components/UploadEntry";
import { DataDateBar } from "../components/DataDateBar";
import { NewTabNote } from "../components/ExternalArrow";
import { AnswerArea, FindPapersLink, runAnnouncement, type QaRun } from "../components/qa/AnswerArea";
import { answerSources } from "../components/qa/answer-text";
import { Composer } from "../components/qa/Composer";
import { History } from "../components/qa/History";
import { GO_LINK_CLASS, GO_LINK_TEXT_CLASS, GoArrow, NO_ABSTRACT_MAX, paperFact, type PaperFacts, type QaScope } from "../components/qa/parts";
import { ErrorBar } from "../components/search/ListParts";
import { PaperRowList, SkeletonRows } from "../components/search/PaperRows";
import { CrossIcon, NoticeIcon } from "../components/search/parts";
import type { DisplayNames, PaperList } from "../datasource/types";
import type { MemberStatus, QaHistoryEntry, QaHistoryItem } from "../generated/model";
import { DESKTOP_QUERY } from "../hooks/use-close-across-breakpoint";
import { useDocumentTitle } from "../hooks/use-document-title";
import { useMediaQuery } from "../hooks/use-media-query";
import { RowsReadAs } from "../routes/library-change";
import { displayNamesQuery, libraryCountQuery, paperListQuery, paperQuery, thisWeekQuery } from "../routes/paper-queries";
import { dropQaRecords, memberStatusQuery, qaHistoryQuery, qaRecordQuery, qaSource } from "../routes/qa-queries";
import { formatCount, splitTemplate } from "./paper-format";
import { closeNote, noteClosed } from "./qa-note";
import { carriedQuestion, cleanQuestion, organizeQuestion } from "./qa-question";
import { START_ROWS, toApiParams } from "./search-filters";

// 問答（Story 5.4；EXPERIENCE.md 畫面 16、State Patterns「16. 問答」；設計稿 docs/ux/reference/screens/qa.html）：
// - 桌機輸入框在上、回答在下；手機輸入框固定在畫面底部（今天用完、本月用完、文獻庫空的時候在上面，照設計稿）。一次一題，不接著上一題。
// - 送出：輸入框清空並停用，問題變成回答區的標題。回答是串流（datasource/api/qa.ts 讀並檢查每個事件），離開頁面或重新送出時中止。
// - 題數與本月狀態讀 `/api/v1/me/status`；每一題答完帶回的剩餘題數寫回同一份快取。
// - 今天用完（0 題，或送出回 429）：輸入框停用、被擋的那一句留在框裡。
// - 本月用完（`qa_retrieval_only`，或後端回 `retrieval_only`）：不呼叫問答，改用找論文既有的查詢列前幾篇，「到找論文看全部」。
// - 範圍是我的文獻庫：送出時先看文獻庫有沒有論文，空的就不送，顯示「還沒有論文」＋「上傳或匯入」（Story 6.11）＋「改問所有追蹤期刊」。
// - 出處與「可能相關、但沒有摘要」的標題、期刊、年份：一篇一次讀論文頁的資料（paperQuery，同一篇不重複讀）。
// - 任何一個讀取或問答回 401／409 member_changed：照登入過期／發現換人處理（同找論文）。
// 網址的 `entry`（Kevin 2026-12-16 決定）：回答區現在畫的那一筆紀錄的編號；問題與回答的文字不進網址，編號也不寫進瀏覽器的儲存空間。
// - 頁面的狀態決定畫面，網址跟著改（點開一筆、答完認出是哪一筆就寫上；其他時候拿掉）。寫網址不重畫回答區。
// - 進來時網址就有，或按上一頁、下一頁換到另一筆：照網址讀那一筆。
// 我的問答紀錄（Story 5.5；components/qa/History.tsx）：
// - 桌機在右欄；手機是「提問／紀錄」兩個分頁，現在在哪一個寫在網址（`?tab=history`，帳號選單與使用須知直接連過來；桌機不看它）。
// - 點一筆：回答區換成當時的回答（`viewing`）；送出新的一題、或刪掉這一筆就離開。正在問的那一題不中止，答完照樣進紀錄。
// - 問完一題重讀清單；刪除都帶預期成員，401／409 照其他讀寫處理。
// 找論文的「把這句話帶到問答」（`?q=…&scope=…`）：進來時放進輸入框與範圍、不送出，接著從網址拿掉。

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
  /** 手機現在看的是「紀錄」分頁。 */
  historyTab: boolean;
  onHistoryTab: (history: boolean) => void;
  /** 從找論文帶過來的一句話與範圍；收下之後叫 `onCarried`（把它從網址拿掉）。 */
  carried: Asked | null;
  onCarried: () => void;
  /** 網址現在的樣子；正要離開這一頁時是 null。 */
  address: QaAddress | null;
  /** 一進來就照網址打開那一筆（在這一頁上換了人時不要：那是上一位的）。 */
  openAddress: boolean;
  /** 最近一次換到別步是按上一頁、下一頁（不是按連結）。 */
  walkedBack: () => boolean;
  /** 把網址的 `entry` 改成這一筆（null 是拿掉）。`step`：照哪一步的網址決定的，已經換了就不寫。 */
  onEntry: (entry: string | null, step: number) => void;
}

export interface QaAddress {
  /** 瀏覽紀錄的第幾步：按連結、上一頁、下一頁會變，頁面自己改網址（replace）不變。 */
  step: number;
  entry: string | null;
}

/** 回答區正在看的一筆紀錄。 */
interface Viewed {
  id: string;
  /** 從清單點開的那一列；從網址進來的是 null（問題的字到清單裡找）。 */
  item: QaHistoryItem | null;
  /** 從網址進來的：讀不到（404）時回到還沒問過的樣子，不顯示錯誤。 */
  fromAddress: boolean;
}

interface Asked {
  question: string;
  scope: QaScope;
}

export function QaPage({ memberId, paused, onSignedOut, onMemberChanged, historyTab, onHistoryTab, carried, onCarried, address, openAddress, walkedBack, onEntry }: QaPageProps) {
  const { t } = useTranslation("qa");
  const { t: ts } = useTranslation("search");
  const queryClient = useQueryClient();
  const desktop = useMediaQuery(DESKTOP_QUERY, true);
  const tall = useMediaQuery(TALL_QUERY, true);
  useDocumentTitle(t("qa.page.title"));

  const [text, setText] = useState(() => carriedQuestion(carried?.question ?? ""));
  const [scope, setScope] = useState<QaScope>(carried?.scope ?? "tracked");
  const [run, setRun] = useState<QaRun | null>(null);
  const [libraryEmpty, setLibraryEmpty] = useState<Asked | null>(null);
  const [search, setSearch] = useState<Asked | null>(null);
  const [noteOpen, setNoteOpen] = useState(() => !noteClosed());
  // 送出後才知道今天用完（429）或本月用完（retrieval_only），而我的狀態還沒讀到：先記在這裡，讀到之後一律照我的狀態。
  const [told, setTold] = useState<"limited" | "month" | null>(null);

  // 回答區正在看的紀錄；送出這一題時清單裡已經有的（用來認出剛問完的是哪一筆）。
  const [viewing, setViewing] = useState<Viewed | null>(() =>
    openAddress && address !== null && address.entry !== null ? { id: address.entry, item: null, fromAddress: true } : null,
  );
  const [before, setBefore] = useState<ReadonlySet<string>>(new Set());
  // 哪一題答完之後清單重讀過了；`stale`：那一次沒讀到時手上還是舊的那份第一頁，要等它換掉（讀到了是 null）。
  // `fresh`：那一次真的向後端讀到了（見 readHistory）。
  const [reread, setReread] = useState<{ askedAt: string; stale: unknown; fresh: boolean } | null>(null);

  const inputRef = useRef<HTMLTextAreaElement>(null);
  const scopeRef = useRef<HTMLButtonElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const noticeRef = useRef<HTMLDivElement>(null);

  const statusOptions = memberStatusQuery(memberId);
  const status = useQuery({ ...statusOptions, enabled: !paused });
  const member = status.data?.kind === "found" ? status.data.status : null;
  const used = member === null ? told : usedUp(member);
  const month = used === "month";
  const limited = used === "limited";

  const names = useQuery(displayNamesQuery);
  const namesData = names.data?.kind === "found" ? names.data.names : null;
  const week = useQuery(thisWeekQuery);
  const found = useQuery({
    ...paperListQuery(queryClient, toApiParams({ q: search?.question, ...scopeParam(search?.scope ?? "tracked") }), START_ROWS, memberId),
    enabled: month && search !== null && !paused,
  });

  // 手機的「紀錄」分頁。桌機兩邊都看得到，不看網址。
  const onRecords = !desktop && historyTab;
  const history = useInfiniteQuery({ ...qaHistoryQuery(memberId), enabled: !paused });
  const pages = history.data?.pages ?? [];
  const historyPages = pages.flatMap((page) => (page.kind === "found" ? [page.page] : []));
  const listed = historyPages.flatMap((page) => page.items);
  const historyTotal = historyPages.at(-1)?.total ?? 0;
  const record = useQuery({ ...qaRecordQuery(viewing?.id ?? "", memberId), enabled: viewing !== null && !paused });
  // 剛問完的是清單裡的哪一筆：同一句話、而且送出時還不在清單裡的（後端的回答沒有帶紀錄的 ID）。清單還沒重讀到就是 null，讀到了自己對上。
  // 只照答完之後重讀的那一份認：之前的清單裡沒有它，以前問過同一句的話會認成舊的那一筆。認出來就記住：別的分頁又問了同一句也不換。
  // 符合的不只一筆（同一位在別的分頁也問了同一句，在這一次重讀之前存好）：認不出是哪一筆，記成 null，網址不寫編號、
  // 那一筆的快取也不寫，畫面照舊是這一題的回答。清單的每一筆沒有範圍（後端的 QaHistoryItem 只有編號、問題、路由、時間），
  // 範圍不同的也一樣分不出來，所以一律只看是不是唯一的一筆（Codex 審查 6）。
  // 候選只看清單裡排在「送出時已經有的」最新一筆前面的（清單新到舊，剛問的一定比送出時已經有的都新）：問的途中按「再載入」，
  // 後面幾頁的舊同一句不算進來。
  // 答完之後真的向後端重讀到了（`fresh`）卻一筆都沒有：後端在送 done 之前就存好了，讀到了卻沒有，代表認不出
  // （例如送出之前發出的清單被拖到這一題存好之後才讀，剛問的這一筆被算成送出時已經有的），也記成 null，之後清單多出一筆
  // 沒見過的同一句（再載入、別的分頁又問一次）也不認（Opus 確認審查 2）。
  const [known, setKnown] = useState<{ askedAt: string; id: string | null } | null>(null);
  const answered = run?.state.kind === "done" ? run : null;
  const newestBefore = listed.findIndex((item) => before.has(item.id));
  const candidates =
    answered === null || known?.askedAt === answered.askedAt || reread?.askedAt !== answered.askedAt || pages[0] === reread.stale ? null
    : listed.slice(0, newestBefore < 0 ? undefined : newestBefore).filter((item) => item.question === answered.question);
  const askedRecord =
    answered === null ? null
    : known?.askedAt === answered.askedAt ? known.id
    : candidates?.length === 1 ? candidates[0]!.id
    : null;
  if (answered !== null && candidates !== null && (candidates.length > 0 || reread?.fresh === true)) setKnown({ askedAt: answered.askedAt, id: askedRecord });
  // 手上的回答就是那一筆的內容：先放進這一位的查詢快取，從論文頁回來馬上畫得出來（捲動位置才對），接著照樣重讀。
  const entryNow = answered === null || askedRecord === null ? null : (listed.find((item) => item.id === askedRecord) ?? null);
  useEffect(() => {
    if (answered === null || answered.state.kind !== "done" || entryNow === null) return;
    const { question, scope: askedScope, state } = answered;
    queryClient.setQueryData(qaRecordQuery(entryNow.id, memberId).queryKey, (data) =>
      data ?? { kind: "found" as const, entry: { id: entryNow.id, question, scope: askedScope, created_at: entryNow.created_at, answer: state.answer, no_abstract: state.noAbstract } },
    );
  }, [queryClient, memberId, answered, entryNow]);
  const recordGone = record.data?.kind === "notFound";
  // 從網址進來的讀不到（404）：當成沒有在看，回到還沒問過的樣子。
  const viewed = viewing !== null && !(recordGone && viewing.fromAddress) ? viewing : null;
  const viewedNow = useRef<Viewed | null>(null);
  useEffect(() => {
    viewedNow.current = viewed;
  }, [viewed]);
  // 回答區畫的那一題：正在看的紀錄優先，沒有就是剛問的。
  const shown =
    viewed === null ? run
    : recordRun(viewed.item ?? listed.find((item) => item.id === viewed.id) ?? null, record.data?.kind === "found" ? record.data.entry : null, record.isError || recordGone);
  /** 回答區現在畫的是哪一筆紀錄（網址的 `entry` 跟著它）；讀不到的不算。 */
  const shownEntry = viewed === null ? askedRecord : recordGone ? null : viewed.id;

  // 出處與沒有摘要的那幾篇：一篇一個查詢，同一篇只有一個（論文頁也用同一份快取）。
  const paperIds = [...new Set(shown === null ? [] : runPapers(shown))];
  const papers = useQueries({
    queries: paperIds.map((id) => ({ ...paperQuery(id, memberId), enabled: !paused, staleTime: PAPER_STALE_MS })),
  });
  const facts: PaperFacts = new Map(paperIds.map((id, index) => [id, paperFact(papers[index]?.data, papers[index]?.isError === true)]));

  // --- 登入過期與換人（同找論文）------------------------------------------------------------------
  const notified = useRef(false);
  // 送出一題要等很久才知道登入過期或換了人：叫最新的那一份，登入後回來的網址才是現在的。
  const leave = useRef({ onSignedOut, onMemberChanged });
  useEffect(() => {
    leave.current = { onSignedOut, onMemberChanged };
  }, [onSignedOut, onMemberChanged]);
  // 停掉這一題之後就不再讀那幾篇論文，409／401 的結果也跟著不見：另外記住還在確認，確認完才解除。
  const [checking, setChecking] = useState(false);
  const signOut = useCallback(() => {
    if (notified.current) return;
    notified.current = true;
    setChecking(true);
    leave.current.onSignedOut();
  }, []);
  const followMember = useCallback(async () => {
    setChecking(true);
    await leave.current.onMemberChanged();
    // 走到這裡而沒有重新掛上：還是同一位。
    if (!notified.current) setChecking(false);
  }, []);
  const historyRefused = pages.find((page) => page.kind !== "found");
  const reads = [status, names, week, found, record, { data: historyRefused, dataUpdatedAt: history.dataUpdatedAt }, ...papers];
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
  // 換人確認中（或登入過期）：上一位的問題與回答先藏起來、不能送出，還在讀的串流馬上停。
  const switching = paused || checking || signedOut || memberChanged !== "";
  useEffect(() => {
    const fresh = memberChanged.split(" ").filter((id) => id !== "" && !followed.current.has(id));
    if (fresh.length === 0) return;
    for (const id of fresh) followed.current.add(id);
    void followMember();
  }, [memberChanged, followMember]);

  // --- 送出 --------------------------------------------------------------------------------------
  const asking = useRef<AbortController | null>(null);
  useEffect(() => () => asking.current?.abort(), []);
  useEffect(() => {
    if (switching) asking.current?.abort();
  }, [switching]);
  const busy = run?.state.kind === "asking";
  /** 被擋下、換了畫面：下一次畫好之後把焦點移到說明那一句。 */
  const wantNotice = useRef(false);

  const focusInput = () => inputRef.current?.focus();

  // --- 我的問答紀錄 ------------------------------------------------------------------------------
  const wantHeading = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const { refetch: refetchHistory, fetchNextPage } = history;
  /**
   * 這一頁讀清單的動作排隊做，一次一個；切回視窗那種自動重讀正在路上的話也先等它。後來的讀取會取消前一次：
   * 「再載入」會蓋掉剛問完的重讀，別的重讀會讓「全部刪除」以為筆數讀好了。
   */
  const reading = useRef<Promise<unknown>>(Promise.resolve());
  const inTurn = useCallback(
    <T,>(read: () => Promise<T>): Promise<T> => {
      const turn = reading.current.then(async () => {
        if (queryClient.isFetching({ queryKey: qaHistoryQuery(memberId).queryKey, exact: true }) > 0) await refetchHistory({ cancelRefetch: false });
        return read();
      });
      reading.current = turn.catch(() => undefined);
      return turn;
    },
    [queryClient, memberId, refetchHistory],
  );
  /**
   * 從第一頁重讀（問完一題：後端在送 done 之前就存好了；打開「全部刪除」：筆數要是最新的）。`read`：讀到了。
   * `fresh`：手上這一份真的是這一次（或之後）向後端讀到的。被取消（刪除時會先停掉清單的讀取）時查詢會退回讀之前的那一份，
   * 看起來一樣是讀到了，但那一份可能是送出這一題之前發出的。送出之前發出的讀取在這一次開始之前都等過了（`inTurn`），
   * 所以這一次開始之後、不是手動寫進去的那一次「讀到了」，一定是之後才發出的。
   */
  const readHistory = useCallback(
    () =>
      inTurn(async () => {
        const cache = queryClient.getQueryCache();
        const query = cache.find({ queryKey: qaHistoryQuery(memberId).queryKey, exact: true });
        let fresh = false;
        const stop = cache.subscribe((event) => {
          if (event.type === "updated" && event.query === query && event.action.type === "success" && event.action.manual !== true) fresh = true;
        });
        const { data, isSuccess } = await refetchHistory().finally(stop);
        const read = isSuccess && data.pages.every((page) => page.kind === "found");
        return { read, fresh: read && fresh };
      }),
    [inTurn, queryClient, memberId, refetchHistory],
  );
  const rereadHistory = useCallback(() => readHistory().then(({ read }) => read), [readHistory]);
  const [loadingMore, setLoadingMore] = useState(false);
  const loadMore = async () => {
    setLoadingMore(true);
    const { data } = await inTurn(() => fetchNextPage());
    // 每一頁的總數不一樣：別的分頁多了或刪了幾筆，前面幾頁是舊的，整份重讀。
    if (new Set(data?.pages.map((page) => (page.kind === "found" ? page.page.total : null))).size > 1) await rereadHistory();
    setLoadingMore(false);
  };

  /** 回答區換成這一筆；null 是回到還沒問過的樣子。 */
  const show = (next: Viewed | null) => {
    setViewing(next);
    setLibraryEmpty(null);
    setSearch(null);
    // 沒有完成的那一題不在紀錄裡：那一句放回空的輸入框，才不會不見。
    if (run?.state.kind === "failed" && text === "") {
      setText(run.question);
      setScope(run.scope);
    }
    // 答完的那一題已經在紀錄裡；還在問的留著，讓它問完。
    setRun((current) => (current?.state.kind === "asking" ? current : null));
  };

  const openRecord = (item: QaHistoryItem) => {
    // 已經打開的那一筆：什麼都沒變，只把焦點移過去。
    if (viewed?.id === item.id && !onRecords) {
      headingRef.current?.focus();
      return;
    }
    show({ id: item.id, item, fromAddress: false });
    wantHeading.current = true;
    if (historyTab) onHistoryTab(false);
  };

  // 讀不到（別的分頁刪掉了）：清單也舊了，重讀。
  useEffect(() => {
    if (recordGone) void rereadHistory();
  }, [recordGone, rereadHistory]);

  // 網址的 `entry` 跟著回答區。只有瀏覽紀錄換了一步（上一頁、下一頁、站內連結）時反過來，回答區照那一步的網址：
  // 記著另一筆就換成那一筆；沒有記的話，走過的那幾步（上一頁、下一頁）是空白頁，新的一步（再按一次導覽列的「問答」）畫面照舊、補上編號。
  // 離開這一頁、確認是誰的時候都不寫。
  const seenStep = useRef(address?.step);
  // 這次掛上之後，用現在這一位的身分解除過停讀沒有：有過就輪到這一位自己的編號了。
  const settled = useRef(false);
  const matchAddress = useEffectEvent(() => {
    if (!switching) settled.current = true;
    // 在這一頁上換了人（因此重新掛上）、還沒問到現在是誰：網址上的是上一位的編號，馬上拿掉（不讀任何資料）。等問到了才拿，
    // 路由會為了那一次改網址再多問一次「我是誰」。換完之後這一位自己登出、過期時不拿：登入後要回得到他正在看的那一筆。
    if (address !== null && paused && !openAddress && !checking && !settled.current) onEntry(null, address.step);
    if (address === null || switching) return;
    const moved = address.step !== seenStep.current;
    seenStep.current = address.step;
    if (moved && address.entry !== null && address.entry !== shownEntry) show({ id: address.entry, item: null, fromAddress: true });
    else if (moved && walkedBack() && address.entry === null) show(null);
    else onEntry(shownEntry, address.step);
  });
  // 也看 `viewing`：照網址換過去的那一筆早就知道不在了（404 在快取裡）時，`shownEntry` 前後都是 null，編號還是要拿掉。
  useEffect(() => matchAddress(), [address, viewing, shownEntry, switching]);

  /** 刪一筆（或全部：null）。刪好了回 true；沒刪成回 false，清單不動。 */
  const deletingNow = useRef(false);
  const [deleting, setDeleting] = useState(false);
  const deleteRecords = async (recordId: string | null): Promise<boolean> => {
    // 一次只刪一件（手機切分頁時清單會重建，所以記在這裡）。
    if (deletingNow.current) return false;
    deletingNow.current = true;
    setDeleting(true);
    // 按下的時候剛問完的那一題：等的時候又問了別題的話，新的回答不動。
    const goneRun = run?.state.kind === "done" && (recordId === null || recordId === askedRecord) ? run.askedAt : null;
    const source = qaSource();
    const result = await (recordId === null ? source.deleteHistory(memberId) : source.deleteRecord(recordId, memberId)).catch(() => null);
    // 回來時已經換了人或離開這一頁：只更新這一位的快取（鍵帶著成員），畫面不動。
    if (result?.kind === "done") await dropQaRecords(queryClient, memberId, recordId);
    if (!mounted.current) return false;
    deletingNow.current = false;
    setDeleting(false);
    if (result?.kind === "signedOut") signOut();
    if (result?.kind === "memberChanged") void followMember();
    if (result?.kind !== "done") return false;
    // 正在看的（或剛問完的）就是刪掉的：回答區回到還沒問過的樣子。還在問的、沒有完成的那一題不動。
    setViewing((current) => (recordId === null || current?.id === recordId ? null : current));
    if (goneRun !== null) setRun((current) => (current?.askedAt === goneRun ? null : current));
    // 等「全部刪除」的時候才答完的那一題：它的紀錄可能也刪掉了，照重讀的清單再認一次。手上那一份清單已經換成空的，
    // 不能當成「重讀到了卻沒有」（後端可能在存好它之前就刪完了），等下一次讀到再認。
    if (recordId === null) {
      setKnown(null);
      setReread((current) => (current === null ? current : { ...current, fresh: false }));
    }
    return true;
  };

  /** 沒有真的開始就停下：這一句和它的範圍放回輸入框，焦點移到說明。本月用完的順便拿去找論文。 */
  const putBack = (asked: Asked, why: "limited" | "month" | "library") => {
    setRun(null);
    setViewing(null);
    setText(asked.question);
    setScope(asked.scope);
    if (why === "month") setSearch(asked);
    if (why === "library") setLibraryEmpty(asked);
    wantNotice.current = true;
  };

  /** 後端剛說的狀態寫回我的狀態：先停掉還在路上的舊讀取（比較晚回來會蓋掉新的）；本來就沒讀到的，再讀一次。 */
  const settleStatus = async (change: Partial<MemberStatus>, signal: AbortSignal) => {
    await queryClient.cancelQueries({ queryKey: statusOptions.queryKey });
    // 等的時候換了人或離開了：什麼都不寫。
    if (signal.aborted) return;
    const known = queryClient.setQueryData(statusOptions.queryKey, (data) =>
      data?.kind === "found" ? { ...data, status: { ...data.status, ...change } } : data,
    );
    if (known?.kind !== "found") void status.refetch();
  };

  /** 送出一題。`typed`：輸入框裡的那一句（送出後清空）；「重試」「整理這個方向…」不動使用者正在打的字。 */
  const ask = async (question: string, askScope: QaScope, typed: boolean) => {
    if (switching) return;
    const asked: Asked = { question: cleanQuestion(question), scope: askScope };
    setLibraryEmpty(null);
    if (asked.question === "") {
      focusInput();
      return;
    }
    asking.current?.abort();
    setViewing(null);
    if (month && typed) {
      // 輸入框與按鈕都還在，焦點不動；額度用完之前的那一題收掉，結果才不會排在舊回答下面。
      setRun(null);
      setText(asked.question);
      setSearch(asked);
      return;
    }
    if (used !== null) {
      putBack(asked, used);
      return;
    }
    const controller = new AbortController();
    asking.current = controller;
    const started: Omit<QaRun, "state"> = { ...asked, askedAt: new Date().toISOString() };
    const stillOn = () => {
      if (!controller.signal.aborted) return true;
      // 被換人的確認停掉、而最後還是同一位（沒有重新掛上）：留著問題讓使用者重試。重新送出、離開頁面的不管。
      if (asking.current === controller) setRun({ ...started, state: { kind: "failed" } });
      return false;
    };
    if (typed) setText("");
    const listedBefore = new Set(listed.map((item) => item.id));
    setBefore(listedBefore);
    // 送出時清單正在讀：那一次是送出之前發出的，讀到的也都是以前的紀錄（同一句的舊紀錄、上一次沒送完卻存好的那一筆），一起算進去。
    // 否則同一句話有兩筆沒見過的，會認不出是哪一筆。
    if (queryClient.isFetching({ queryKey: qaHistoryQuery(memberId).queryKey, exact: true }) > 0) {
      void refetchHistory({ cancelRefetch: false }).then(({ data }) => {
        const ids = (data?.pages ?? []).flatMap((page) => (page.kind === "found" ? page.page.items.map((item) => item.id) : []));
        setBefore((current) => (current === listedBefore ? new Set([...listedBefore, ...ids]) : current));
      });
    }
    setRun({ ...started, state: { kind: "asking", progress: { phase: "searching", segments: [] } } });

    if (asked.scope === "personal") {
      // networkMode：離線時馬上失敗，不要等連線恢復才自己送出去。
      const count = await queryClient.fetchQuery({ ...libraryCountQuery(memberId), networkMode: "always" }).catch(() => null);
      if (!stillOn()) return;
      if (count?.kind === "signedOut") return signOut();
      if (count?.kind === "memberChanged") return void followMember();
      if (count?.kind === "found" && count.total === 0) {
        putBack(asked, "library");
        return;
      }
      // 篇數讀不到：照常送出，範圍裡沒有論文時後端會回找不到。
    }
    // 剛打開就送出、或等篇數的時候狀態變了：照最新的那一份決定要不要問（讀不到就照常送，後端也會擋）。
    // 離線時頁面自己的那一次讀取停在等連線：不跟著等，免得恢復連線才自己送出去。
    const offline = status.fetchStatus === "paused";
    const latest = offline ? null : await queryClient.fetchQuery({ ...statusOptions, staleTime: Infinity, networkMode: "always" }).catch(() => null);
    if (!stillOn()) return;
    if (latest?.kind === "signedOut") return signOut();
    if (latest?.kind === "memberChanged") return void followMember();
    const usedNow = latest?.kind === "found" ? usedUp(latest.status) : null;
    if (usedNow !== null) {
      putBack(asked, usedNow);
      return;
    }

    const outcome = await qaSource().ask(asked, {
      expectedMemberId: memberId,
      signal: controller.signal,
      onProgress: (progress) => {
        if (!controller.signal.aborted) setRun({ ...started, state: { kind: "asking", progress } });
      },
    });
    if (!stillOn()) return;
    switch (outcome.kind) {
      case "signedOut":
        setRun(null);
        signOut();
        return;
      case "memberChanged":
        setRun({ ...started, state: { kind: "failed" } });
        void followMember();
        return;
      case "limited":
        await settleStatus({ remaining_questions: 0 }, controller.signal);
        if (!stillOn()) return;
        setTold("limited");
        putBack(asked, "limited");
        return;
      case "aborted":
      case "failed":
        setRun({ ...started, state: { kind: "failed" } });
        // 正在看紀錄的話換回這一題，才看得到「重試」。
        setViewing(null);
        // 串流在存好之後才斷掉的也可能進了紀錄。
        void rereadHistory();
        // 沒完成的不扣題數，但別的分頁可能用掉了：重讀一次。
        void status.refetch();
        return;
      case "done": {
        const { answer, no_abstract: noAbstract, remaining_questions: remaining } = outcome.result;
        if (answer.route === "retrieval_only") {
          await settleStatus({ qa_retrieval_only: true }, controller.signal);
          if (!stillOn()) return;
          setTold("month");
          putBack(asked, "month");
          return;
        }
        // 正在看紀錄時問完的：畫面不換，它在清單最上面。
        setRun(viewedNow.current === null ? { ...started, state: { kind: "done", answer, noAbstract } } : null);
        void readHistory().then(({ read, fresh }) =>
          setReread({ askedAt: started.askedAt, stale: read ? null : queryClient.getQueryData(qaHistoryQuery(memberId).queryKey)?.pages[0], fresh }),
        );
        if (remaining === null) void status.refetch();
        else void settleStatus({ remaining_questions: remaining }, controller.signal);
      }
    }
  };

  // 送出後焦點移到回答區的標題（輸入框停用了，焦點不會掉到頁面最上面）。
  const askedAt = run?.askedAt;
  useEffect(() => {
    if (askedAt !== undefined) headingRef.current?.focus();
  }, [askedAt]);
  // 回答換成別的畫面（沒有完成、找不到…）時半截回答與出處整塊拿掉：焦點剛好在裡面的話會掉，移回標題（畫面不捲動）。
  // 正常答完什麼都沒拿掉，不動焦點（使用者可能自己點了空白處）。
  const ended = run !== null && (run.state.kind === "failed" || (run.state.kind === "done" && run.state.answer.route !== "answer")) ? run.state : null;
  useEffect(() => {
    if (ended !== null && (document.activeElement === null || document.activeElement === document.body)) {
      headingRef.current?.focus({ preventScroll: true });
    }
  }, [ended]);
  // 從紀錄打開：焦點移到那一題的標題（手機要等換回「提問」分頁才畫出來，所以每次都看）。
  useEffect(() => {
    if (!wantHeading.current || onRecords || headingRef.current === null) return;
    wantHeading.current = false;
    headingRef.current.focus();
  });
  // 還沒有標題時按了「重新整理」，焦點先放在整塊；標題畫出來就接過去。
  const lastHeading = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const last = lastHeading.current;
    lastHeading.current = headingRef.current;
    if (last !== null && last !== headingRef.current && document.activeElement === last) headingRef.current?.focus();
  });
  // 焦點在回答區裡，而回答區換成別筆（上一頁、下一頁）或不見了（重新整理後才知道那一筆不在了）：接到新的標題，沒有標題就到輸入框。
  const inAnswer = useRef<Element | null>(null);
  const nothingRun = run === null;
  useEffect(() => {
    if (inAnswer.current === null || inAnswer.current.isConnected || document.activeElement !== document.body) return;
    inAnswer.current = null;
    (headingRef.current ?? inputRef.current)?.focus({ preventScroll: true });
  }, [viewed, nothingRun]);
  // 找論文帶過來的那句話在第一次畫的時候就放進輸入框了：從網址拿掉，重新整理或按上一頁不會再帶一次。
  const hasCarried = carried !== null;
  useEffect(() => {
    if (hasCarried) onCarried();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 只看有沒有帶東西來
  }, [hasCarried]);
  // 「換一個範圍再問」「找論文」之類把字放回輸入框後，焦點移到範圍選擇。
  const changeScope = (question: string) => {
    setText(question);
    scopeRef.current?.focus();
  };

  // 手機：輸入框固定在底部；今天用完、本月用完、文獻庫空的在上面（設計稿）。
  const docked = !desktop && !onRecords && !limited && !month && libraryEmpty === null;
  // 換位置時輸入框整塊重畫：焦點原本在輸入框或範圍上的，放回同一個地方。
  const held = useRef<"input" | "scope" | null>(null);
  useEffect(() => {
    if (document.activeElement !== document.body) return;
    if (held.current === "input") inputRef.current?.focus();
    if (held.current === "scope") scopeRef.current?.focus();
  }, [docked]);
  // 被擋下（文獻庫是空的、今天用完、本月用完）：標題不見了，焦點改到說明原因的那一句。說明可能晚一點才畫出來，所以每次都看。
  useEffect(() => {
    if (!wantNotice.current || noticeRef.current === null) return;
    wantNotice.current = false;
    noticeRef.current.focus();
  });

  if (signedOut) return null;

  const fresh = shown === null && libraryEmpty === null && !limited && !month;
  const composer = (
    <Composer
      inputRef={inputRef}
      scopeRef={scopeRef}
      text={switching ? "" : text}
      onText={setText}
      scope={scope}
      onScope={(next) => {
        setScope(next);
        setLibraryEmpty(null);
      }}
      remaining={limited || month ? null : (member?.remaining_questions ?? null)}
      disabled={busy || limited || switching}
      findOnly={month}
      compact={!desktop}
      onSubmit={() => void ask(text, scope, true)}
      onHold={(part) => {
        held.current = part;
      }}
    />
  );
  const blocked = switching ? "" : cleanQuestion(text);
  const foundList = month && search !== null && found.data?.kind === "found" ? found.data.list : null;
  // 還在問的那一題優先；看紀錄時念那一筆讀好了。
  const spoken = busy ? run : shown;
  const announcement =
    switching ? ""
    : spoken !== null ? runAnnouncement(spoken.state, ts(`search.scope.${spoken.scope}`), t)
    : foundList !== null && foundList.total > 0 ? ts("search.results.found", { count: formatCount(foundList.total) })
    : "";

  // 換人確認中不露出上一位的紀錄；刪光了目前讀到的、後面還有時等重讀，不寫「還沒有紀錄」。
  const records = switching || history.data === undefined || (listed.length === 0 && history.hasNextPage) ? null : listed;
  const historyPanel = (
    <History
      items={records}
      total={historyTotal}
      failed={history.isError && !switching}
      onRetry={() => void rereadHistory()}
      currentId={viewed?.id ?? askedRecord}
      onOpen={openRecord}
      hasMore={history.hasNextPage}
      loadingMore={loadingMore}
      moreFailed={history.isFetchNextPageError}
      onMore={() => void loadMore()}
      deleting={deleting}
      onDelete={(item) => deleteRecords(item.id)}
      onDeleteAll={() => deleteRecords(null)}
      onAskDeleteAll={rereadHistory}
    />
  );

  return (
    <div data-page="qa" className="flex flex-1 flex-col text-s14 leading-normal tracking-0 text-text-primary split:flex-row split:items-start split:justify-between split:gap-[40px]">
      <div className="flex min-w-[0px] flex-1 flex-col split:max-w-reading-width">
      {/* 給報讀器的一句話：一直都在頁面上（換題時不重建，念得到第一句）。 */}
      <p role="status" data-qa-announce className="sr-only">
        {announcement}
      </p>
      {month ? <MonthBar noticeRef={noticeRef} /> : null}
      <DataDateBar snapshot={(found.data?.kind === "found" ? found.data.list.snapshot : null) ?? (week.data?.kind === "found" ? week.data.list.snapshot : null)} />
      <h1 className="mt-[14px] font-title-zh text-page-title-zh text-text-primary split:mt-[18px]">{t("qa.page.title")}</h1>
      <p className="mt-[10px] max-w-reading-width leading-180 text-text-secondary split:mt-[14px] split:text-s15">{t("qa.page.intro")}</p>
      {desktop ? null : <Tabs history={historyTab} total={records === null ? 0 : historyTotal} onChange={onHistoryTab} />}
      {onRecords ? <div className="mt-[28px]">{historyPanel}</div> : null}
      <div
        hidden={onRecords}
        onFocus={(event) => {
          inAnswer.current = event.target.closest("[data-qa-run]") === null ? null : event.target;
        }}
        className={`max-w-reading-width ${docked ? "pb-6 max-split:[&_a]:scroll-mb-[220px] max-split:[&_button]:scroll-mb-[220px] max-split:[&_li]:scroll-mb-[220px]" : ""}`}>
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
        {limited ? (
          <div ref={noticeRef} tabIndex={-1} role="status" data-state="limited" className="mt-4 flex flex-wrap items-center gap-x-[20px] gap-y-[6px] text-s15 leading-180 text-text-reading">
            {/* 每天幾題還沒讀到時沒有那一句，先放出路。 */}
            {member === null ? null : <span>{t("qa.limit.message", { count: member.daily_question_limit })}</span>}
            {blocked === "" ? null : <FindPapersLink question={blocked} scope={scope} />}
          </div>
        ) : null}
        {fresh ? <Examples onPick={(question) => { setText(question); focusInput(); }} /> : null}
        {libraryEmpty !== null ? (
          <LibraryEmpty
            noticeRef={noticeRef}
            onAskAll={() => {
              setScope("tracked");
              void ask(text, "tracked", true);
            }}
          />
        ) : null}
        {shown === null || switching ? null : (
          <AnswerArea
            key={viewed?.id ?? shown.askedAt}
            run={shown}
            headingRef={headingRef}
            facts={facts}
            names={namesData}
            onRetry={() => void ask(shown.question, shown.scope, false)}
            onReload={() => {
              // 按鈕會換成骨架：焦點先移到標題。
              headingRef.current?.focus();
              void record.refetch();
            }}
            busy={busy}
            onChangeScope={() => changeScope(shown.question)}
            onOrganize={() => void ask(organizeQuestion(t("qa.research.prefix"), shown.question), shown.scope, false)}
            first={docked}
          />
        )}
        {month && search !== null && !switching ? (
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
      {/* 設計稿的 248px 是字的寬度，另外加 32px 內距與 1px 髮線。 */}
      {desktop ? (
        <aside aria-labelledby="qa-history-heading" className="sticky top-8 mt-8 w-[281px] shrink-0 border-l border-hairline pl-8">
          <h2 id="qa-history-heading" className="mb-[14px] font-mono text-s13 leading-normal tracking-008 text-text-secondary">
            {t("qa.history.heading")}
          </h2>
          {historyPanel}
        </aside>
      ) : null}
    </div>
  );
}

/**
 * 紀錄裡的一筆變成回答區的一題；還沒讀到時只有問題與時間（範圍要讀到才知道，這時候不顯示）。
 * 從網址進來、清單裡也還沒有這一筆（`item` 是 null）：連問題與時間都還不知道，留空字串、不畫。
 */
function recordRun(item: QaHistoryItem | null, entry: QaHistoryEntry | null, unreadable: boolean): QaRun {
  if (entry !== null) {
    return { question: entry.question, scope: entry.scope, askedAt: entry.created_at, state: { kind: "done", answer: entry.answer, noAbstract: entry.no_abstract } };
  }
  return { question: item?.question ?? "", scope: "tracked", askedAt: item?.created_at ?? "", state: { kind: unreadable ? "unreadable" : "opening" } };
}

/** 手機的「提問／紀錄 N」（設計稿 .tabs）：看得到的 40px 高，按鈕 44px（ADR-0037）。沒有紀錄（或還沒讀到）時不寫 0。 */
function Tabs({ history, total, onChange }: { history: boolean; total: number; onChange: (history: boolean) => void }) {
  const { t } = useTranslation("qa");
  const tab = (on: boolean, label: string, count: number, next: boolean) => (
    <button
      type="button"
      data-qa-tab={next ? "history" : "ask"}
      aria-pressed={on}
      onClick={() => onChange(next)}
      className={`-mx-[7px] -my-[2px] inline-flex h-tap-target min-w-tap-target cursor-pointer items-center gap-2 bg-transparent px-[7px] py-[0px] text-s15 leading-normal tracking-004 ${on ? "text-text-primary" : "text-text-secondary"}`}
    >
      <span className={`border-b py-[6px] ${on ? "border-accent-gold" : "border-transparent"}`}>{label}</span>
      {count > 0 ? <span className="font-mono text-s12 tracking-006 text-text-secondary">{formatCount(count)}</span> : null}
    </button>
  );
  return (
    <div role="group" aria-label={t("qa.page.title")} data-qa-tabs className="mt-[20px] flex gap-[28px] border-b border-hairline">
      {tab(!history, t("qa.history.ask"), 0, false)}
      {tab(history, t("qa.history.tab"), total, true)}
    </div>
  );
}

/** 找論文的 API 參數：所有追蹤期刊是預設，不放。 */
function scopeParam(scope: QaScope): { scope?: "lab" | "personal" } {
  return scope === "tracked" ? {} : { scope };
}

/** 題數是不是用完了：本月的先算（找論文不用題數，「明天恢復」也不對），再看今天的。 */
function usedUp(status: MemberStatus): "month" | "limited" | null {
  if (status.qa_retrieval_only) return "month";
  return status.remaining_questions === 0 ? "limited" : null;
}

/** 這一題要讀資料的論文：出處，加上答完（或找不到）時的「可能相關、但沒有摘要」。計數題與研究問題不顯示那一塊，不讀。 */
function runPapers(run: QaRun): string[] {
  if (run.state.kind === "asking") return answerSources(run.state.progress.segments).map((source) => source.paperId);
  if (run.state.kind !== "done") return [];
  const { answer, noAbstract } = run.state;
  if (answer.route !== "answer" && answer.route !== "not_found") return [];
  return [...answerSources(answer.segments).map((source) => source.paperId), ...noAbstract.slice(0, NO_ABSTRACT_MAX).map((item) => item.paper_id)];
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

/** 範圍是我的文獻庫、但文獻庫是空的：「還沒有論文」＋「上傳或匯入」（到上傳頁，Story 6.11；決定第 189 項）＋「改問所有追蹤期刊」。 */
function LibraryEmpty({ noticeRef, onAskAll }: { noticeRef: Ref<HTMLDivElement>; onAskAll: () => void }) {
  const { t } = useTranslation("qa");
  return (
    <div ref={noticeRef} tabIndex={-1} role="status" data-state="library-empty" className="mt-[44px] flex items-start gap-[14px]">
      <span className="flex text-text-secondary">
        <NoticeIcon className="mt-[7px]" />
      </span>
      <div>
        <p className="text-s17 leading-170 text-text-primary">{t("qa.library.empty")}</p>
        {/* 設計稿 qa.html .libempty：上 16、兩個一排（間距 12px 24px）。 */}
        <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-3">
          <UploadEntry label={t("qa.library.upload")} />
          <button type="button" data-qa-ask-all onClick={onAskAll} className={GO_LINK_CLASS}>
            <span className="inline-flex min-h-[36px] items-center text-s14 tracking-004 decoration-1 underline-offset-4 group-hover:underline">
              {t("qa.library.tracked")}
            </span>
          </button>
        </div>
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
