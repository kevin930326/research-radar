import { useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type DragEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { AiLabel } from "../components/AiBadge";
import { AiText } from "../components/AiText";
import { DataDateBar } from "../components/DataDateBar";
import { TopicTrend, TopicTrendSkeleton } from "../components/home/TopicTrend";
import { NewTabNote } from "../components/ExternalArrow";
import { PaperTitle } from "../components/PaperText";
import { LibraryToggle, Meta, OpenFullText, RowTitle } from "../components/search/PaperRows";
import { SearchBox } from "../components/search/SearchBox";
import { NoticeIcon } from "../components/search/parts";
import type { CubeResult, DisplayNames, DisplayNamesResult, LibraryListResult, PaperListResult } from "../datasource/types";
import type { PaperRow } from "../generated/model";
import { useDesktop } from "../hooks/use-desktop";
import { RowsReadAs } from "../routes/library-change";
import { cubeQuery, displayNamesQuery, homeLibraryQuery, paperListQuery, thisWeekQuery } from "../routes/paper-queries";
import { carryFiles, droppedFiles } from "../routes/upload-session";
import { coverageTable } from "../stats/coverage";
import { journalAbbreviation } from "./CoveragePage";
import { FOCUS_TOPICS as HOME_TOPICS } from "./focus-topics";
import { externalUrl, formatCount } from "./paper-format";
import { trendModel } from "./trend-model";

// 系統首頁：三步版（Story 4.5 的兩步版，加上 Story 9.6 接回來的第二步；EXPERIENCE.md 畫面 11、State Patterns「11. 系統首頁」；
// 設計稿 docs/ux/reference/screens/home-member-three-step.html，Kevin 2026-12-12 定案，以 2026-12-10 的兩步版為底；
// 決定以 epic-4h TASK「Kevin 2026-12-02 的決定」、home-fix-1210 與 epic-9f TASK「Kevin 已經決定的事」為準）。
// - 排版（2026-12-10）：三個兩欄區塊 900px 以上左欄 220、間距 40（資料現況左欄的日期列不換行）；第三步每篇論文 1200px 以上
//   文字最寬 600、右邊 168 的動作欄（間距 48，兩個動作上下疊、靠右）；期刊 · 年份和找論文、我的文獻庫同一種排法。
// - 畫面上沒有大標題：只給螢幕報讀器的 h1「系統首頁」（決定第 10 點），四個區塊的標題是 h2。
// - 找論文：搜尋框與三個例句（SearchBox 的首頁樣子），送出與按例句都到 /search?q=…；不等任何資料就可以用。空著送出不動。
// - 還沒有題目？從這裡開始（三步）：
//   第一步六個領域（決定第 7 點，順序照設計稿；名稱用顯示名稱），一次一個、再點一次取消。沒選時第二、三步只有標題、暗一階。
//   第二步「看它這幾年的變化」（2026-12-12；components/home/TopicTrend.tsx）：那個領域的小趨勢圖、最近一個完整年度的讀數、
//   當年度那一行、「看完整趨勢」。用「資料現況」同一份計數方塊（和趨勢頁同一個 cubeQuery），不多發請求；數字由趨勢頁同一個模型算。
//   計數方塊讀不到或沒有快照時，這一步與「資料現況」各自顯示訊息條、一起恢復；只有主題的篇數對不上時只有這一步顯示；不是成員專屬的資料，換人時不變骨架。
//   第三步：那個領域有摘要的論文前 5 篇（GET /api/v1/papers?topic=X&has_abstract=true）。每篇：標題、期刊全名 · 年份、
//   「AI 整理」＋中文重點的研究問題（論文列的 summary_research_question；沒有的那一篇不畫這一行，決定第 2 點）、
//   「加入我的文獻庫」「開啟全文」。研究問題是模型產生的文字：只經 AiText（行內，只留粗體）顯示。
//   沒有論文：「這個領域最近沒有有摘要的論文」＋「到找論文看這個領域全部的論文」（/search?topic=X；決定第 5 點）。
// - 我的文獻庫：篇數（連到 /library）、最近加入的 3 篇（期刊縮寫 · 年份）、「看全部」。空的只有一句（決定第 3 點，沒有上傳區）。
//   文獻庫有論文時這一區排在「還沒有題目？」上面（決定第 4 點）；還沒讀到篇數時照空的排（先放「還沒有題目？」）。
//   排在哪裡在第一次讀到文獻庫時定下，停留期間不換位置；在第三步加入或移出之後，這一區的篇數與最近加入重讀（審查 O-H1）。
// - 資料現況：資料日期列（EXPERIENCE「資料日期列」：首頁的日期不是連結）；收錄、有摘要、本週新增三個讀數。
//   只有第一個快照（本週新增的篇數等於收錄、而且收錄大於 0）時不畫本週新增：桌機那一格的位置空著、手機少一列（Kevin 2026-12-10）。
//   收錄不是連結；有摘要連到 /search?has_abstract=true、本週新增連到 /search?this_week=true；0 篇不是連結（決定第 5、6 點）。
//   篇數用計數方塊（/cube，和資料涵蓋範圍同一份）與「本週新增」的清單總篇數，不另開首頁專用的端點。
// - 每個區塊各自載入、各自出錯：載入中是那一區自己的骨架，錯誤只有那一區顯示「沒有載入成功」＋「重新整理」。
// - 任何一個 API 回 401：照登入過期處理（路由清快取、回登入頁）；成員專屬的讀取回 409：照「發現換人」處理（ADR-0055）。
//   換人進行中（paused）或這一頁看過成員專屬的讀取回 409（到重新掛上為止）：「我的文獻庫」與第三步都畫骨架，不留上一位的資料
//   （ADR-0055「讀取 409 期間清單是骨架」；審查 G-s1-H、D 補審 #1）。
// - 文獻庫是空的時：一句「你的文獻庫還沒有論文。」＋上傳區（Story 6.11；EXPERIENCE.md 畫面 11 第 3 點、決定第 182～184 項）。
//   按了到上傳頁；拖 PDF 上去也到上傳頁，帶著已選的 PDF（carryFiles，記下是哪一位帶的），停在「已選 N 個 PDF」。首頁不開始上傳、
//   不做下載聲明；帶過去的 PDF 只在記憶體裡（upload-session.ts）。這一頁只有成員版有（示範站的首頁是另一頁，DemoHomePage.tsx）。
// 關係排行表照 AR-67 不放；問答在導覽列（Story 5.5），設計稿的首頁沒有它的入口。

/** 第三步最多幾篇（EXPERIENCE.md 畫面 11）。 */
export const HOME_TOPIC_ROWS = 5;

/**
 * 每個區塊外框：桌機左欄是標題（捲動時停在上方）、右欄是內容；900px 以上左欄一律 220、間距 40；899px 以下上下排（設計稿）。
 * 220 是當初為了快照編號（「資料截至 2026-11-12 · #12」不換行要 207px）留的寬度；編號 2026-12-10 拿掉，寬度照設計稿維持。原本 1232px 以上的 300／64 拿掉（Kevin 2026-12-10）。
 */
const SECTION_CLASS =
  "border-t border-hairline pt-[30px] split:grid split:grid-cols-[220px_minmax(0,1fr)] split:items-start split:gap-x-[40px] split:pt-[44px]";
const HEADING_CLASS = "font-title-zh text-section-title-zh leading-150 text-text-primary max-split:text-s21";
const BAR_CLASS = "max-w-full bg-hairline";
/** 「找論文」那一區只給螢幕報讀器的 h2 的 id（區塊用它當名稱）。 */
const SEARCH_HEADING_ID = "home-search-heading";
/**
 * 數字的連結（設計稿 a.num：字色不變；常駐 1px 細底線，平常是主要文字色的 38%，滑過或鍵盤聚焦變成主要文字色，
 * 0.2 秒過場；Kevin 2026-12-10 全站規則）。看得到的是數字，可點範圍至少 44×44（ADR-0037），負外距抵掉。
 */
const NUMBER_LINK_CLASS =
  "-mx-[12px] -my-[4px] inline-block min-w-tap-target px-[12px] py-[4px] text-text-primary underline decoration-text-primary/38 decoration-1 underline-offset-[6px] transition-[text-decoration-color] duration-200 hover:decoration-text-primary focus-visible:decoration-text-primary max-split:-my-[10px] max-split:py-[10px]";
/**
 * 文獻庫的篇數（設計稿 a.num：DM Mono 15px、暖白；底線同 NUMBER_LINK_CLASS）。可點範圍至少 44×44（ADR-0037），負外距抵掉。
 * 高度明寫最小 44（min-h-tap-target）：DM Mono 載入後 12＋行高＋12 本來就是 44，字型還沒載完時只有 41，不能靠行高撐。
 * 代價：字型還沒載完的那一下，這一列會比原本高 3px（換來至少 44 的可點範圍）；字型載入後畫面不變。
 */
const COUNT_LINK_CLASS =
  "-mx-[14px] -my-[12px] inline-block min-h-tap-target min-w-tap-target px-[14px] py-[12px] font-mono text-s15 leading-normal tracking-002 text-text-primary underline decoration-text-primary/38 decoration-1 underline-offset-[6px] transition-[text-decoration-color] duration-200 hover:decoration-text-primary focus-visible:decoration-text-primary";
/** 金色的文字連結（設計稿 .pp a：金色、滑過有底線）。可點範圍至少 44px 高（ADR-0037），負外距抵掉。 */
const GOLD_LINK_CLASS = "text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline";

interface HomePageProps {
  /** 這一頁認定的成員（路由的 context）：成員專屬的讀取都帶它當預期成員（ADR-0055）。 */
  memberId: string;
  /** 換人進行中（路由還沒換成新的人）：成員專屬的資料先不讀（同找論文）。 */
  paused?: boolean;
  /** 搜尋框送出、按例句（到找論文）。 */
  onSearch: (query: string) => void;
  /** 任何一個 API 回 401。 */
  onSignedOut: () => void;
  /** 成員專屬的讀取回 409 member_changed（ADR-0055）。 */
  onMemberChanged: () => void | Promise<void>;
}

export function HomePage({ memberId, paused = false, onSearch, onSignedOut, onMemberChanged }: HomePageProps) {
  const { t } = useTranslation("home");
  const { t: ts } = useTranslation("search");
  const queryClient = useQueryClient();
  const [topic, setTopic] = useState<string | null>(null);
  const names = useQuery(displayNamesQuery);
  const library = useQuery({ ...homeLibraryQuery(memberId), enabled: !paused });
  const topicList = useQuery({
    ...paperListQuery(queryClient, { topic: [topic ?? ""], has_abstract: true }, HOME_TOPIC_ROWS, memberId),
    enabled: topic !== null && !paused,
  });
  const cube = useQuery(cubeQuery);
  const thisWeek = useQuery(thisWeekQuery);

  const signedOut = [names.data, library.data, topicList.data, cube.data, thisWeek.data].some((data) => data?.kind === "signedOut");
  // 只通知一次（同找論文：換到登入頁的途中還會再畫幾次）。
  const notified = useRef(false);
  useEffect(() => {
    if (!signedOut || notified.current) return;
    notified.current = true;
    onSignedOut();
  }, [signedOut, onSignedOut]);
  // 成員專屬的讀取回 409：每一份結果只處理一次（同找論文，用查詢名稱與結果的時間認）。
  const memberChanged = (
    [
      ["library", library],
      ["topic", topicList],
    ] as const
  )
    .filter(([, query]) => query.data?.kind === "memberChanged")
    .map(([name, query]) => `${name}:${query.dataUpdatedAt}`)
    .join(" ");
  const followed = useRef(new Set<string>());
  useEffect(() => {
    const fresh = memberChanged.split(" ").filter((id) => id !== "" && !followed.current.has(id));
    if (fresh.length === 0) return;
    for (const id of fresh) followed.current.add(id);
    void onMemberChanged();
  }, [memberChanged, onMemberChanged]);

  // 換人進行中，或成員專屬的讀取回過 409（路由還沒換成新的人重新掛上）：成員專屬的區塊畫骨架（ADR-0055）。
  // 看過一次 409 就記住，直到這一頁因 key 重新掛上（換人流程做完一定會 noteMemberSwap 或回登入頁）：只看目前訂閱的查詢的話，
  // 「我是誰」回來之前取消或換領域，第三步的查詢換了鍵、沒有 409，快取裡上一位的「我的文獻庫」會又出現（D 補審 #1）。
  const [sawMemberChanged, setSawMemberChanged] = useState(false);
  if (!sawMemberChanged && memberChanged !== "") setSawMemberChanged(true);
  const switching = paused || sawMemberChanged || memberChanged !== "";
  const libraryData = !switching && library.data?.kind === "found" ? library.data.list : null;
  // 文獻庫有論文：「我的文獻庫」排在「還沒有題目？」上面（決定第 4 點）。第一次讀到時定下，之後加入、移出、重讀都不換位置
  // （審查 O-H1；換了人是整頁重新掛上，會重新定）。還沒讀到時照空的排。
  const [libraryFirstAtStart, setLibraryFirstAtStart] = useState<boolean | null>(null);
  if (libraryFirstAtStart === null && libraryData !== null) setLibraryFirstAtStart(libraryData.total > 0);
  const libraryFirst = libraryFirstAtStart ?? false;

  if (signedOut) return null;

  const start = (
    <StartBlock
      key="start"
      names={names}
      topic={topic}
      cube={cube}
      list={topicList}
      switching={switching}
      onTopic={(key) => setTopic((current) => (current === key ? null : key))}
    />
  );
  const mine = <LibraryBlock key="library" query={library} switching={switching} memberId={memberId} />;
  return (
    <div data-page="home" className="mt-2 flex flex-col gap-12 text-s14 leading-normal tracking-0 text-text-primary split:mt-4 split:gap-16">
      {/* 整頁的 h1 放在最外層，不放在「找論文」那一區裡（審查 O-L4）。 */}
      <h1 data-page-heading className="sr-only">
        {t("home.page.title")}
      </h1>
      {/* 「找論文」這一區的第二層標題只給螢幕報讀器，畫面不變（Story 4.5「區塊標題從第二層開始」；Kevin 2026-12-04 決定 B 乙）。 */}
      <section data-home-block="search" aria-labelledby={SEARCH_HEADING_ID}>
        <h2 id={SEARCH_HEADING_ID} className="sr-only">
          {ts("search.page.title")}
        </h2>
        <SearchBox
          variant="home"
          query={undefined}
          examples
          onSearch={(query) => {
            if (query !== undefined) onSearch(query);
          }}
        />
      </section>
      {libraryFirst ? [mine, start] : [start, mine]}
      <DataBlock cube={cube} thisWeek={thisWeek} />
      <NewTabNote />
    </div>
  );
}

/**
 * 區塊外框與左欄的標題（桌機左欄捲動時停在上方）。`aside` 是標題下面那一行（文獻庫的篇數、資料日期列）：
 * 900px 以上不換行（資料日期列在 220 的左欄裡放得下一行；Kevin 2026-12-10。2026-12-10 排版那次沒有改 DataDateBar 元件）。
 */
function Block({ name, title, aside, children }: { name: string; title: ReactNode; aside?: ReactNode; children: ReactNode }) {
  return (
    <section data-home-block={name} className={SECTION_CLASS}>
      <div className="split:sticky split:top-8">
        <h2 className={HEADING_CLASS}>{title}</h2>
        {aside === undefined ? null : <div className="mt-[10px] split:mt-[14px] split:whitespace-nowrap">{aside}</div>}
      </div>
      <div className="mt-[18px] min-w-[0px] split:mt-[0px]">{children}</div>
    </section>
  );
}

/** 這一區沒有載入成功（設計稿 .liberr：16px 字、旁邊 34px 高的「重新整理」）。按鈕本身 44px（ADR-0037），負外距抵掉。 */
function BlockError({ onRetry }: { onRetry: () => void }) {
  const { t } = useTranslation("common");
  return (
    <div role="alert" data-state="error" className="flex flex-wrap items-center gap-3">
      <span className="flex text-danger">
        <NoticeIcon />
      </span>
      <p className="text-s16 leading-170 text-text-primary">{t("states.loadFailed.message")}</p>
      <button type="button" onClick={onRetry} className="group -my-[5px] ml-[6px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]">
        <span className="inline-flex h-[34px] items-center rounded-full border border-border px-[18px] text-s13 tracking-006 text-text-primary transition-[border-color] duration-250 group-hover:border-text-primary">
          {t("states.loadFailed.action")}
        </span>
      </button>
    </div>
  );
}

/** 載入中的骨架（髮線色的長條、不閃動）。`bars` 是每一條的［寬度, 上外距］（px，設計稿 .sk）。 */
function Skeleton({ bars }: { bars: readonly (readonly [number, number])[] }) {
  return (
    <div data-state="loading" aria-busy="true">
      {bars.map(([width, top], index) => (
        <div key={index} aria-hidden="true" style={{ width: `${width}px`, marginTop: `${top}px` }} className={`h-[14px] ${BAR_CLASS}`} />
      ))}
    </div>
  );
}

/** 重讀失敗的查詢。只有「重新整理」會呼叫（訊息條只在沒有資料的讀取失敗、「我的文獻庫」的任何讀取失敗、或計數方塊算不出時出現）。 */
function retry(queries: readonly UseQueryResult<unknown>[]) {
  for (const query of queries) {
    if (query.isError) void query.refetch();
  }
}

// --- 還沒有題目？從這裡開始 ---------------------------------------------------------------------------

function StartBlock({
  names,
  topic,
  cube,
  list,
  switching,
  onTopic,
}: {
  names: UseQueryResult<DisplayNamesResult>;
  topic: string | null;
  /** 第二步用的計數方塊（和「資料現況」同一份）。 */
  cube: UseQueryResult<CubeResult>;
  list: UseQueryResult<PaperListResult>;
  /** 換人進行中：第三步畫骨架（ADR-0055）。 */
  switching: boolean;
  onTopic: (key: string) => void;
}) {
  const { t } = useTranslation("home");
  const namesData = names.data?.kind === "found" ? names.data.names : null;
  let body: ReactNode;
  if (names.isError && namesData === null) {
    body = <BlockError onRetry={() => retry([names])} />;
  } else if (namesData === null) {
    body = <Skeleton bars={START_SKELETON} />;
  } else {
    body = (
      <>
        <Step number={1} title={t("home.start.pick")} dim={false} first>
          <div className="mt-4 flex flex-wrap gap-[10px] split:pl-[40px]">
            {HOME_TOPICS.map((key) => (
              <TopicChip
                key={key}
                topicKey={key}
                label={namesData.topics.find((entry) => entry.key === key)?.name ?? key}
                pressed={topic === key}
                onPress={() => onTopic(key)}
              />
            ))}
          </div>
        </Step>
        <Step number={2} title={t("home.start.trend")} dim={topic === null} first={false}>
          {topic === null ? null : (
            // 換領域時淡入（設計稿 .fade：0.25 秒）：換領域就是換一個元素。減少動態時 styles.css 全站關掉動畫。
            <div key={topic} className="mt-[18px] animate-[match-fade_250ms_ease-out] split:pl-[40px]">
              <TrendStep topic={topic} cube={cube} names={namesData} />
            </div>
          )}
        </Step>
        <Step number={3} title={t("home.start.read")} dim={topic === null} first={false}>
          {topic === null ? null : (
            <div data-topic-rows={topic} className="mt-[6px] split:pl-[40px]">
              <TopicRows topic={topic} list={list} names={namesData} switching={switching} />
            </div>
          )}
        </Step>
      </>
    );
  }
  return (
    <Block
      name="start"
      title={
        <>
          {t("home.start.titleLead")}
          <br className="max-split:hidden" />
          {t("home.start.titleRest")}
        </>
      }
    >
      {body}
    </Block>
  );
}

/** 「還沒有題目？」載入中（設計稿 .sk 的兩條）。 */
const START_SKELETON = [
  [280, 20],
  [420, 22],
] as const;

/** 一步：大的襯線編號＋標題（設計稿 .step）。第一步上面沒有髮線、沒有上內距。`dim`：還沒選領域時第二、三步暗一階。 */
function Step({ number, title, dim, first, children }: { number: number; title: string; dim: boolean; first: boolean; children: ReactNode }) {
  return (
    <div
      data-step={number}
      data-dim={dim || undefined}
      className={`pb-6 split:pb-[28px] ${first ? "" : "border-t border-hairline pt-[20px] split:pt-[22px]"}`}
    >
      <div className="flex items-baseline">
        <span aria-hidden="true" className={`w-[30px] shrink-0 font-display text-s24 leading-100 split:w-[40px] split:text-s26 ${dim ? "text-text-tertiary" : "text-text-secondary"}`}>
          {number}
        </span>
        <span className={`text-s17 leading-160 tracking-004 split:text-s18 ${dim ? "text-text-tertiary" : "text-text-primary"}`}>{title}</span>
      </div>
      {children}
    </div>
  );
}

/** 領域標籤（設計稿 .chip.f.tchip：38px 高、選了是暖白底深色字）。按鈕本身 44px（ADR-0037），負外距抵掉。 */
function TopicChip({ topicKey, label, pressed, onPress }: { topicKey: string; label: string; pressed: boolean; onPress: () => void }) {
  return (
    <button
      type="button"
      data-topic={topicKey}
      aria-pressed={pressed}
      onClick={onPress}
      className="group -my-[3px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]"
    >
      <span
        className={`inline-flex h-[38px] items-center rounded-full border px-4 text-s14 leading-normal tracking-004 whitespace-nowrap transition-[border-color,color,background-color] duration-200 ${
          pressed ? "border-text-primary bg-text-primary text-on-button" : "border-border bg-transparent text-text-reading group-hover:border-text-primary"
        }`}
      >
        {label}
      </span>
    </button>
  );
}

/**
 * 第二步的內容：計數方塊還沒到是骨架；讀不到、沒有快照、或計數壞掉（trendModel 回 null，和趨勢頁同一個判斷）是訊息條，
 * 「重新整理」只重讀計數方塊（和「資料現況」同一個查詢，兩塊一起恢復）。
 * 全部期刊、全部論文一起算：和趨勢頁打開時的預設一樣，同一份計數方塊算出來的數字也一樣。
 */
function TrendStep({ topic, cube, names }: { topic: string; cube: UseQueryResult<CubeResult>; names: DisplayNames }) {
  const data = cube.data?.kind === "found" ? cube.data.cube : null;
  const trend = useMemo(
    () =>
      data === null || data.snapshot === null
        ? null
        : trendModel({
            rows: data.rows,
            params: data.params,
            asOf: data.snapshot.as_of,
            journals: names.journals.map((journal) => journal.key),
            topics: [topic],
            weight: "pooled",
          }),
    [data, names, topic],
  );
  if (data === null && !cube.isError) return <TopicTrendSkeleton />;
  // 沒有快照、計數對不上時讀取本身是成功的，重讀期間按鈕還在：連按只送一個請求（同資料涵蓋範圍，routes/member.tsx）。
  if (trend === null) return <BlockError onRetry={() => void cube.refetch({ cancelRefetch: false })} />;
  return <TopicTrend topic={topic} name={names.topics.find((entry) => entry.key === topic)?.name ?? topic} trend={trend} />;
}

function TopicRows({
  topic,
  list,
  names,
  switching,
}: {
  topic: string;
  list: UseQueryResult<PaperListResult>;
  names: DisplayNames;
  switching: boolean;
}) {
  const { t } = useTranslation("home");
  if (switching) return <Skeleton bars={START_SKELETON} />;
  const found = list.data?.kind === "found" ? list.data.list : null;
  if (list.isError && found === null) {
    return (
      <div className="pt-[18px]">
        <BlockError onRetry={() => retry([list])} />
      </div>
    );
  }
  if (found === null) {
    return <Skeleton bars={START_SKELETON} />;
  }
  if (found.items.length === 0) {
    return (
      <div data-topic-none className="pt-[18px] text-s16 leading-180 tracking-002 text-text-reading">
        {/* 句子直接放在區塊裡、連結另起一行（同設計稿 .tp-none 的結構）。 */}
        {t("home.topic.none")}
        <div className="mt-[6px]">
          <Link
            to="/search"
            search={{ topic }}
            className={`-my-[6px] inline-flex min-h-tap-target items-center text-s14 leading-180 tracking-004 ${GOLD_LINK_CLASS}`}
          >
            <span>{t("home.topic.toSearch")}</span>
          </Link>
        </div>
      </div>
    );
  }
  return (
    // 列上的加入／移出帶「這份清單是用誰的身分讀的」（ADR-0055；同找論文）。
    <RowsReadAs.Provider value={list.data?.kind === "found" ? list.data.readAs : undefined}>
      <ul data-paper-rows>
        {found.items.slice(0, HOME_TOPIC_ROWS).map((row, index) => (
          <TopicRow key={row.id} row={row} names={names} first={index === 0} />
        ))}
      </ul>
    </RowsReadAs.Provider>
  );
}

/**
 * 第三步的一篇（設計稿 .prow）：標題、期刊全名 · 年份、「AI 整理」＋研究問題（有才畫）；「加入我的文獻庫」「開啟全文」。
 * 1200px 以上兩欄（設計稿 2026-12-10 版；Kevin 同一天定案）：文字最寬 600、右邊動作欄寬 168、間距 48；兩個動作上下疊放、靠右，
 * 「加入」在上、「開啟全文」在下，看得到的框之間 10px、頂端對齊標題。兩個可點範圍各 44px 高（ADR-0037；負外距各抵掉 5px），
 * 間距 10 時剛好相鄰、不重疊。沒有 DOI 的只有一顆；按了加入是「● 已加入＋移出」，整塊靠右，「移出」的框右緣與字的右緣
 * 都對齊「開啟全文」的右緣（LibraryToggle 的 homeStack；Kevin 2026-12-10）。
 * 1199px 以下維持原樣：動作在文字下面一行、靠左（設計稿也在 1199／1200 換排法，和 desktop 斷點一致）。
 */
function TopicRow({ row, names, first }: { row: PaperRow; names: DisplayNames; first: boolean }) {
  const doiUrl = externalUrl(row.doi_url);
  const question = row.summary_research_question;
  return (
    <li
      data-paper-row={row.id}
      className={`group py-[22px] split:py-6 desktop:flex desktop:items-start desktop:justify-between desktop:gap-12 ${first ? "" : "border-t border-hairline"}`}
    >
      <div className="min-w-[0px] desktop:max-w-[600px] desktop:flex-1">
        <RowTitle id={row.id} title={row.title} />
        {/* 期刊 · 年份和找論文、我的文獻庫同一種排法（Meta 預設：各行長度平均、「· 年份」綁在一起；Kevin 2026-12-10）。 */}
        <Meta row={row} names={names} noAbstract={false} />
        {typeof question !== "string" || question.trim() === "" ? null : (
          // 手機上下排時「AI 整理」不拉成整列寬（設計稿；審查 O-L2）；很長的英文字或網址在任何地方都可以斷，不撐出橫向捲動（審查 O-L1）。
          <div
            data-research-question
            className="mt-[10px] flex min-w-[0px] flex-col items-start gap-[2px] [overflow-wrap:anywhere] split:flex-row split:items-baseline split:gap-3"
          >
            <AiLabel />
            <AiText inline text={question} className="text-s16 leading-170 text-text-reading" />
          </div>
        )}
      </div>
      <div className="mt-[14px] flex items-center gap-[20px] split:mt-3 split:w-rail-width split:shrink-0 split:pt-px desktop:mt-[0px] desktop:w-[168px] desktop:flex-col desktop:items-end desktop:gap-[10px]">
        <LibraryToggle row={row} homeStack />
        {doiUrl === null ? null : <OpenFullText href={doiUrl} />}
      </div>
    </li>
  );
}

// --- 我的文獻庫 -------------------------------------------------------------------------------------

function LibraryBlock({ query, switching, memberId }: { query: UseQueryResult<LibraryListResult>; switching: boolean; memberId: string }) {
  const { t } = useTranslation("home");
  const data = !switching && query.data?.kind === "found" ? query.data.list : null;
  let body: ReactNode;
  // 標題下面那一行（篇數）：設計稿在文獻庫是空的、載入中、出錯時也留著那一行的外距（只是沒有字）。
  let aside: ReactNode = null;
  if (switching) {
    // 換人進行中：不顯示上一位的篇數與論文（ADR-0055）。
    body = <Skeleton bars={LIBRARY_SKELETON} />;
  } else if (query.isError) {
    // 讀取失敗，包含加入或移出之後的重讀失敗（react-query 還留著上一次的資料）：不留舊的篇數與最近加入，顯示訊息條讓人重讀這一區（D 補審 #4）。
    body = <BlockError onRetry={() => retry([query])} />;
  } else if (data === null) {
    body = <Skeleton bars={LIBRARY_SKELETON} />;
  } else if (data.total === 0) {
    body = (
      <div>
        <p data-library-empty className="text-s15 leading-180 tracking-002 text-text-reading split:text-s16">
          {t("home.library.empty")}
        </p>
        <HomeDrop memberId={memberId} />
      </div>
    );
  } else {
    aside = (
      <span data-library-count>
        {/* 字放在裡面的 span：連結的可點範圍比字大（負外距抵掉），量重疊時量的是字（同資料涵蓋範圍的讀數）。 */}
        <Link to="/library" className={COUNT_LINK_CLASS}>
          <span>{formatCount(data.total)}</span>
        </Link>
        <span className="pl-[6px] text-s14 text-text-secondary">{t("home.library.unit")}</span>
      </span>
    );
    body = (
      <div>
        <div className="flex items-baseline justify-between gap-4 pb-3">
          <span className="font-mono text-s13 tracking-006 text-text-secondary">{t("home.library.recent")}</span>
          <Link
            to="/library"
            data-library-all
            className={`-mx-2 -my-[12px] inline-flex min-h-tap-target items-center px-2 text-s14 leading-normal tracking-004 ${GOLD_LINK_CLASS}`}
          >
            <span>{t("home.library.seeAll")}</span>
          </Link>
        </div>
        <ul data-library-recent className="border-b border-hairline">
          {data.items.slice(0, 3).map((item) => (
            <RecentRow key={item.paper.id} row={item.paper} />
          ))}
        </ul>
      </div>
    );
  }
  return (
    <Block name="library" title={t("home.library.title")} aside={aside}>
      {body}
    </Block>
  );
}

/**
 * 文獻庫是空的時的上傳區（設計稿 home-member-three-step.html「文獻庫：空的」的 .drop：上 18、滿寬、上下 34 左右 24、虛線細框、
 * 閱讀字色 16px／1.7／0.02em、置中；滑過時框與字變主要字色）。它是換頁，所以是連結（同決定 10）。
 * 拖 PDF 上去時：不在首頁上傳，帶著這幾份到上傳頁（carryFiles 綁這一位；上傳頁的勾選框照預設不勾，要按「開始」才傳）。
 * 拖著經過時和滑過同一個樣子（設計稿沒有畫拖著經過的樣子，列進決定紀錄）。字直接放在連結裡（照設計稿；桌機與手機的字
 * 用 useDesktop 換，不放兩個藏起來的 span）。
 * 讀拖進來的東西是非同步的（資料夾一層一層打開）：只認最後一次拖放，讀完時這一塊已經不在（離開首頁、文獻庫不再是空的）就不帶、
 * 不換頁（同上傳頁的上傳區；審查 T2）。讀失敗時也不帶、不換頁（EXPERIENCE 沒有這種情況的句子，不寫字，列成已知限制）。
 */
function HomeDrop({ memberId }: { memberId: string }) {
  const { t } = useTranslation("home");
  const navigate = useNavigate();
  const [over, setOver] = useState(false);
  const desktop = useDesktop();
  // 第幾次拖放；卸載時也加一，之前那幾次讀完時就不算數。卸載時在畫面移除的同一刻加（layout effect 的清理和移除 DOM
  // 同步；一般 effect 的清理可能晚一點，中間讀完的那一次會帶檔換頁；審查 U3）。
  const drops = useRef(0);
  useLayoutEffect(() => {
    const current = drops;
    return () => {
      current.current += 1;
    };
  }, []);
  const carrying = (event: DragEvent) => event.dataTransfer.types.includes("Files");
  return (
    <div className="mt-[18px]">
      <Link
        to="/upload"
        data-home-drop
        data-over={over || undefined}
        onDragOver={(event) => {
          if (!carrying(event)) return;
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          if (!carrying(event)) return;
          event.preventDefault();
          setOver(false);
          drops.current += 1;
          const drop = drops.current;
          void droppedFiles(event.dataTransfer).then(
            (files) => {
              if (drop !== drops.current || files.length === 0) return;
              carryFiles(memberId, files);
              void navigate({ to: "/upload" });
            },
            () => undefined,
          );
        }}
        className="box-border block w-full border border-dashed border-border bg-transparent px-6 py-[34px] text-center text-s16 leading-170 tracking-002 text-text-reading no-underline transition-[border-color,color] duration-200 hover:border-text-primary hover:text-text-primary data-over:border-text-primary data-over:text-text-primary"
      >
        {desktop ? t("home.library.drop") : t("home.library.dropMobile")}
      </Link>
    </div>
  );
}

/** 「我的文獻庫」載入中（設計稿 .sk 的三條）。 */
const LIBRARY_SKELETON = [
  [360, 6],
  [300, 22],
  [330, 22],
] as const;

/**
 * 最近加入的一篇（設計稿：19px 標題連到論文頁、下面「JMIS · 2025」）。標題連結是行內的、寬度就是字的寬度（設計稿；審查 O-L2）；
 * 可點範圍上下各補 10px（ADR-0037）：行內元素的上下內距不撐開行高，不用負外距抵。
 */
function RecentRow({ row }: { row: PaperRow }) {
  const meta = [row.journal === null ? null : journalAbbreviation(row.journal), row.publication_year === null ? null : String(row.publication_year)]
    .filter((part) => part !== null)
    .join(" · ");
  return (
    <li data-library-row={row.id} className="border-t border-hairline py-[14px]">
      <PaperTitle as="h3" size="row" wrap="pretty" className="leading-135 max-split:text-s18 split:text-s19">
        <Link
          to="/papers/$paperId"
          params={{ paperId: row.id }}
          className="py-[10px] text-text-primary no-underline decoration-1 underline-offset-[5px] hover:underline"
        >
          <span>{row.title}</span>
        </Link>
      </PaperTitle>
      {/* 設計稿：外層照頁面的 14px 行高，裡面 12px 的字（這一行的高度和設計稿一樣）。 */}
      {meta === "" ? null : (
        <p className="mt-[6px]">
          <span className="font-mono text-s12 tracking-006 text-text-secondary">{meta}</span>
        </p>
      )}
    </li>
  );
}

// --- 資料現況 ---------------------------------------------------------------------------------------

/**
 * 只有第一個快照時，桌機第三格的位置空著：用 dl 的 ::after 佔位（盒子和第三個讀數格在 900px 以上的那幾個 class 一樣：
 * 最小寬 160、平分剩下的寬度、左邊 1px 框線＋28 內距），所以另外兩格的位置與寬度和三格都在時一樣。偽元素沒有內容、看不到
 * （invisible），不在無障礙樹裡、Tab 也停不到；dl 底下只有兩組 dt／dd，不另外放空的 div（HTML 規範；審查 Codex、agy、Opus 都提）。
 * 899px 以下沒有這個偽元素，只有兩列。改讀數格在 900px 以上的盒子時，這裡要一起改（e2e 比對兩格的位置與寬度）。
 */
const EMPTY_THIRD_READING_CLASS =
  "split:after:block split:after:min-w-[160px] split:after:flex-1 split:after:border-l split:after:pt-[2px] split:after:pb-2 split:after:pl-[28px] split:after:invisible";

function DataBlock({
  cube,
  thisWeek,
}: {
  cube: UseQueryResult<CubeResult>;
  thisWeek: UseQueryResult<PaperListResult>;
}) {
  const { t } = useTranslation("home");
  const cubeData = cube.data?.kind === "found" ? cube.data.cube : null;
  const weekData = thisWeek.data?.kind === "found" ? thisWeek.data.list : null;
  const snapshot = cubeData?.snapshot ?? weekData?.snapshot ?? null;
  // 計數方塊的數字算不出來（計數壞掉、快照還沒發佈）時當成沒有載入成功（同資料涵蓋範圍）。
  let totals: { total: number; withAbstract: number } | null = null;
  let broken = false;
  if (cubeData !== null) {
    if (cubeData.snapshot === null) {
      broken = true;
    } else {
      try {
        totals = coverageTable(cubeData.rows, cubeData.params, [], cubeData.snapshot.as_of);
      } catch (error) {
        if (!(error instanceof RangeError)) throw error;
        broken = true;
      }
    }
  }
  // 「本週新增」讀取時不帶成員（只用篇數），不會回 409；這裡不處理換人（審查 O-L3：原本的 memberChanged 判斷是死碼，拿掉）。
  const failed = broken || (cube.isError && cubeData === null) || (thisWeek.isError && weekData === null);
  let body: ReactNode;
  if (failed) {
    // 計數方塊讀到了、但算不出數字（broken）：讀取本身是成功的，照資料涵蓋範圍直接重讀計數方塊；一起失敗的本週新增也重讀（審查 O-M1）。
    body = (
      <BlockError
        onRetry={() => {
          // 連按只送一個請求（同第二步的「重新整理」）。
          if (broken) void cube.refetch({ cancelRefetch: false });
          retry(broken ? [thisWeek] : [cube, thisWeek]);
        }}
      />
    );
  } else if (totals === null || weekData === null) {
    body = (
      <div data-state="loading" aria-busy="true" className="flex gap-12">
        {[0, 1, 2].map((index) => (
          <div key={index} aria-hidden="true" className={`mt-4 h-[30px] w-[120px] ${BAR_CLASS}`} />
        ))}
      </div>
    );
  } else {
    // 只有第一個快照（Kevin 2026-12-10）：本週新增的篇數等於收錄、而且收錄大於 0 → 不畫本週新增。只用這兩個已經讀到的數字判斷。
    // 本週新增是 0（收錄大於 0）照舊畫「0」、不是連結（決定第 5 點）。
    const firstSnapshot = totals.total > 0 && weekData.total === totals.total;
    const readings: { key: string; label: string; value: number; link?: "has_abstract" | "this_week" }[] = [
      { key: "total", label: t("home.data.total"), value: totals.total },
      { key: "withAbstract", label: t("home.data.withAbstract"), value: totals.withAbstract, link: "has_abstract" },
      ...(firstSnapshot ? [] : [{ key: "thisWeek", label: t("home.data.thisWeek"), value: weekData.total, link: "this_week" as const }]),
    ];
    body = (
      <dl
        data-readings
        className={`border-b border-hairline split:flex split:flex-wrap split:gap-y-4 split:border-b-0 ${firstSnapshot ? EMPTY_THIRD_READING_CLASS : ""}`}
      >
        {readings.map(({ key, label, value, link }, at) => {
          const number = <span data-reading-number>{formatCount(value)}</span>;
          return (
            <div
              key={key}
              data-reading={key}
              className={`flex items-baseline justify-between gap-4 border-t border-hairline py-[14px] split:block split:min-w-[160px] split:flex-1 split:border-t-0 split:pt-[2px] split:pb-2 ${
                at > 0 ? "split:border-l split:pl-[28px]" : ""
              }`}
            >
              <dt className="text-s15 tracking-004 text-text-reading split:text-s14 split:tracking-006 split:text-text-secondary">{label}</dt>
              <dd className="font-mono text-s24 leading-100 text-text-primary split:mt-[14px] split:text-s36 split:tracking-n001">
                {link === undefined || value === 0 ? (
                  number
                ) : (
                  <Link to="/search" search={link === "has_abstract" ? { has_abstract: true } : { this_week: true }} className={NUMBER_LINK_CLASS}>
                    {number}
                  </Link>
                )}
                <span className="pl-2 font-body text-s14 tracking-004 text-text-secondary">{t("home.data.unit")}</span>
              </dd>
            </div>
          );
        })}
      </dl>
    );
  }
  return (
    <Block name="data" title={t("home.data.title")} aside={<DataDateBar snapshot={snapshot} linked={false} />}>
      {body}
    </Block>
  );
}
