import { useEffect, useId, useRef, type KeyboardEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { DataDateBar } from "../components/DataDateBar";
import { ErrorBar } from "../components/search/ListParts";
import { COUNT_TICKS, SHARE_TICKS } from "../components/trend/chart-geometry";
import { PairTab } from "../components/trend/PairTab";
import { TopicFocus } from "../components/trend/TopicFocus";
import { TopicOverview } from "../components/trend/TopicOverview";
import { TrendChart } from "../components/trend/TrendChart";
import { TrendFilters } from "../components/trend/TrendFilters";
import { TrendNotes, TrendNotesLoading } from "../components/trend/TrendNotes";
import { everyIndex, sparseIndexes, type TrendView } from "../components/trend/trend-view";
import { usePhone, useWidth, TrendMessage, type CountLink } from "../components/trend/trend-ui";
import type { DisplayNames } from "../datasource/types";
import type { CubeRow, SnapshotRef, TrendParams } from "../generated/model";
import { formatPercent } from "../stats/format";
import { FOCUS_TOPICS } from "./focus-topics";
import { TRACKING_START_YEAR, currentTaipeiYear } from "./search-filters";
import { pairModel, trendModel } from "./trend-model";
import {
  PAIR_TAB,
  canonicalTrendParams,
  countMode,
  focusPairs,
  focusTopic,
  journalParam,
  modeParam,
  pairKeys,
  pairParam,
  selectedJournals,
  type TrendSearch,
} from "./trend-params";

// 趨勢頁（Story 9.3～9.5；EXPERIENCE 畫面 5、State Patterns「5. 趨勢」；設計稿 docs/ux/reference/screens/trend.html 第五版）。
// 路由讀資料（計數方塊、顯示名稱），這裡只吃 props（routes/member.tsx；9.6 接示範站時同一個頁面）。
// 由上到下：資料日期列、「趨勢」、分頁列（「主題趨勢」「主題交集」；爆紅關鍵字 Epic 12）、篩選列、
// 主題趨勢是總覽（六張小圖或總覽表）或放大一個主題，主題交集是組合清單與主圖區（PairTab）、頁尾說明。看的狀態都在網址（trend-params.ts）。
// 換分頁時期刊與算法留著，其他回到那個分頁的預設（占比／原始篇數各分頁自己的預設：主題交集預設原始篇數）。
// 狀態：載入中是篩選列照常、圖的位置是座標軸與格線（沒有線與長條）；沒有載入成功是「沒有載入成功」＋「重新整理」，篩選列留著；
// 一本期刊都沒選是「至少選一本期刊」＋「選回全部 14 本」。

export interface TrendData {
  rows: readonly CubeRow[];
  params: TrendParams;
  snapshot: SnapshotRef;
}

export interface TrendPageProps {
  state: "loading" | "error" | "ready";
  /** 資料日期列用的快照（還不知道時是 null：整列不顯示）。 */
  snapshot: SnapshotRef | null;
  data: TrendData | null;
  /** 主題、期刊的名稱（和計數方塊分開讀：計數方塊還沒到或沒讀成功時，篩選列照樣寫「全部 14 本期刊」）。 */
  names: DisplayNames | null;
  params: TrendSearch;
  /** 換看的狀態（路由換掉網址，不多一筆瀏覽紀錄）。 */
  onUpdate: (next: TrendSearch) => void;
  /** 篇數連結（成員版連到找論文）。 */
  link: CountLink;
  /** 連到這一頁的另一個狀態（「← 六個主題」；換掉這一筆瀏覽紀錄，同 onUpdate）。 */
  stateLink: (next: TrendSearch, children: ReactNode, className: string) => ReactNode;
  onRetry: () => void;
}

/** 資料截止日（YYYY-MM-DD）的「月/日」：「到 11/12」的 11/12（月與日不補 0）。 */
function monthDay(date: string): string {
  const [, month, day] = date.split("-");
  return `${Number(month)}/${Number(day)}`;
}

export function TrendPage({ state, snapshot, data, names, params, onUpdate, link, stateLink, onRetry }: TrendPageProps) {
  const { t } = useTranslation("trend");
  const { t: tc } = useTranslation("common");
  const phone = usePhone();
  const tabId = useId();
  const pairTabId = useId();
  const panelId = useId();
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const titleId = useId();
  const allJournals = names?.journals ?? [];
  const known = allJournals.map((journal) => journal.key);
  const journals = selectedJournals(params, known);
  const topics = FOCUS_TOPICS.filter((key) => names === null || names.topics.some((topic) => topic.key === key));
  const pairTab = params.tab === PAIR_TAB;
  const count = countMode(params);
  const equal = params.weight === "equal" && !count;
  const focus = pairTab ? null : focusTopic(params, topics);
  // 原始篇數時排序與成長一律用全部論文一起算（設計稿；審查 P8）：篩選列在原始篇數時沒有算法那一組，
  // 看不到的 `weight=equal` 不能改變畫面。網址上的 `weight` 照樣留著，切回占比時還原。
  const model =
    state === "ready" && data !== null && names !== null && journals.length > 0
      ? trendModel({ rows: data.rows, params: data.params, asOf: data.snapshot.as_of, journals, topics, weight: equal ? "journal_equal" : "pooled" })
      : null;
  // 主題交集：15 個組合的清單與選的組合（傳進去的順序照六個主題的設定順序；網址上沒寫或不認得時選第一名）。
  const pairs =
    pairTab && model !== null && data !== null
      ? pairModel(
          { rows: data.rows, params: data.params, asOf: data.snapshot.as_of, journals, weight: equal ? "journal_equal" : "pooled" },
          focusPairs(topics),
          pairKeys(params, topics),
        )
      : null;
  // 計數壞掉（stats 丟 RangeError）：整頁當成「沒有載入成功」。
  const shown = state === "ready" && journals.length > 0 && (model === null || (pairTab && pairs === null)) ? "error" : state;
  const noJournals = shown === "ready" && journals.length === 0;
  const table = pairTab || focus === null ? params.view === "table" : params.topic_view === "table";
  const update = (change: Partial<TrendSearch>) => onUpdate({ ...params, ...change });
  // 主題交集清單的第一名（當下期刊篩選後；網址上寫它等於沒寫，審查 Q2）。還沒算出來時是 null。
  const firstPair = pairs?.ranking.entries[0]?.keys ?? null;
  // 對過顯示名稱之後，網址上不認得的期刊與主題、等於第一名的組合拿掉（審查 P5、Q2；換掉這一筆紀錄，不多一筆）。
  const canonical = canonicalTrendParams(params, known, topics, firstPair);
  const stale = (Object.keys(canonical) as (keyof TrendSearch)[]).some((key) => canonical[key] !== params[key]);
  const sent = useRef<string | null>(null);
  useEffect(() => {
    const wanted = JSON.stringify(canonical);
    if (!stale || sent.current === wanted) return;
    sent.current = wanted;
    onUpdate(canonical);
  });
  useMoveFocus(focus, noJournals);
  const view: TrendView | null =
    model === null || data === null || names === null
      ? null
      : {
          model,
          topicName: (key) => names.topics.find((topic) => topic.key === key)?.name ?? key,
          journals,
          allJournals,
          count,
          equal,
          partial: monthDay(model.years.asOfDate),
          phone,
          link,
          baselineSpan: [data.params.tracking_start_year, data.params.tracking_start_year + data.params.baseline_years - 1],
          lowCoverage: data.params.low_coverage_threshold,
        };
  // 顯示骨架（載入中）的條件，和下面主區塊那一串相同：頁尾只顯示警語列。
  const skeleton = shown !== "error" && !noJournals && (shown === "loading" || view === null || data === null);
  // 換分頁：期刊與算法留著，其他（放大、組合、圖或表格、展開各期刊、占比或原始篇數）回到那個分頁的預設（設計稿換分頁時也清掉表格與展開）。
  const switchTab = (pair: boolean) => {
    if (pair !== pairTab) onUpdate({ tab: pair ? PAIR_TAB : undefined, journal: params.journal, weight: params.weight });
  };
  // 分頁的鍵盤（WAI-ARIA 分頁的寫法）：只有選中的分頁在 Tab 的順序裡，左右鍵（與 Home、End）換分頁、焦點跟著過去。
  const onTabKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    // 按著修飾鍵（Alt／Cmd＋左右是瀏覽器的上一頁、下一頁）時不處理，交給瀏覽器（審查 Q6）。
    if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    // 只有兩個分頁：左右鍵都是換到另一個（到頭繞回來）；Home 第一個、End 最後一個。
    const other = pairTab ? 0 : 1;
    const target = event.key === "ArrowRight" || event.key === "ArrowLeft" ? other : event.key === "Home" ? 0 : event.key === "End" ? 1 : null;
    if (target === null) return;
    event.preventDefault();
    switchTab(target === 1);
    tabRefs.current[target]?.focus();
  };
  const tabClass = (selected: boolean) =>
    `-mt-[6px] -mb-px flex min-h-tap-target items-end bg-transparent p-[0px] font-title-zh text-section-title-zh text-s17 leading-normal tracking-004 transition-[color] duration-200 split:-mt-[2px] split:text-s20 split:tracking-006 ${
      selected ? "cursor-default text-text-primary" : "cursor-pointer text-text-secondary hover:text-text-primary"
    }`;
  return (
    <div data-page="trend" data-state={shown} className="text-s14 leading-normal tracking-0 text-text-primary">
      {snapshot === null ? (
        // 還不知道資料日期（載入中、沒有載入成功）：留一行同高的空白，讀到之後下面的內容不會往下跳（設計稿這兩個狀態都有這一列）。
        <div aria-hidden="true" className="font-mono text-s12 leading-normal">
          {" "}
        </div>
      ) : (
        <DataDateBar snapshot={snapshot} />
      )}
      {/* tabIndex：按「選回全部」之後焦點移到這裡（useMoveFocus）。 */}
      <h1 id={titleId} data-page-heading tabIndex={-1} className="mt-[14px] font-title-zh text-page-title-zh text-balance text-text-primary split:mt-[18px]">
        {t("trend.page.title")}
      </h1>
      <div role="tablist" aria-labelledby={titleId} className="mt-[28px] flex gap-x-[24px] border-b border-hairline split:mt-[36px] split:gap-x-[40px]">
        {/* 分頁本身至少 44 高（ADR-0037）：字和金線（畫在裡面那一層）貼在下面，多出來的高度往上長（手機 38→44、桌機 42→44），負的上外距抵掉。 */}
        {[
          { id: tabId, pair: false, label: t("trend.page.topicTab") },
          { id: pairTabId, pair: true, label: t("trend.page.pairTab") },
        ].map((tab, at) => {
          const selected = tab.pair === pairTab;
          return (
            <button
              key={tab.id}
              ref={(element) => {
                tabRefs.current[at] = element;
              }}
              type="button"
              role="tab"
              id={tab.id}
              aria-selected={selected}
              aria-controls={panelId}
              tabIndex={selected ? 0 : -1}
              onClick={() => switchTab(tab.pair)}
              onKeyDown={onTabKey}
              className={tabClass(selected)}
            >
              <span className={`block border-b pb-[13px] transition-[border-color] duration-200 ${selected ? "border-accent-gold" : "border-transparent"}`}>{tab.label}</span>
            </button>
          );
        })}
      </div>
      <div role="tabpanel" id={panelId} aria-labelledby={pairTab ? pairTabId : tabId}>
        <TrendFilters
          phone={phone}
          values={{ journals, allJournals, count, equal, table, showView: shown === "ready" && !noJournals }}
          actions={{
            // 還不知道有哪些期刊時不改（選單在這時候也打不開）。
            setJournals: (next) => {
              if (known.length > 0) update({ journal: journalParam(next, known) });
            },
            setCount: (next) => update({ mode: modeParam(params, next) }),
            setEqual: (next) => update({ weight: next ? "equal" : undefined }),
            setTable: (next) => update(pairTab || focus === null ? { view: next ? "table" : undefined } : { topic_view: next ? "table" : undefined }),
          }}
        />
        <div className="mt-[36px] split:mt-[48px]">
          {shown === "error" ? (
            // 設計稿的訊息條離篩選列 48px（手機也是：這一塊的 36 和訊息條的 48 上下外距合併成 48）。ErrorBar 手機是 36，
            // 這一層和外面那一塊、ErrorBar 的上外距一樣會合併（取最大的那個），所以手機這一層直接寫 48。
            <div className="mt-[48px] split:mt-[0px]">
              <ErrorBar message={tc("states.loadFailed.message")} action={tc("states.loadFailed.action")} onRetry={onRetry} />
            </div>
          ) : noJournals ? (
            <TrendMessage text={t("trend.state.noJournals")} action={t("trend.state.selectAll", { count: known.length })} onAction={() => update({ journal: undefined })} />
          ) : shown === "loading" || view === null || data === null ? (
            <TrendSkeleton phone={phone} count={count} />
          ) : pairTab ? (
            pairs === null ? null : (
              <PairTab
                view={view}
                data={{ rows: data.rows, params: data.params, asOf: data.snapshot.as_of }}
                pairs={pairs}
                table={table}
                byJournal={params.by_journal === true}
                onPair={(keys) => update({ pair: pairParam(keys, firstPair) })}
                onByJournal={(open) => update({ by_journal: open ? true : undefined })}
              />
            )
          ) : focus === null ? (
            <TopicOverview view={view} table={table} onZoom={(topic) => update({ topic, topic_view: undefined, by_journal: undefined })} />
          ) : (
            <TopicFocus
              view={view}
              data={{ rows: data.rows, params: data.params, asOf: data.snapshot.as_of }}
              topic={focus}
              table={table}
              byJournal={params.by_journal === true}
              onTopic={(topic) => update({ topic })}
              back={(children, className) => stateLink({ ...params, topic: undefined, topic_view: undefined, by_journal: undefined }, children, className)}
              onByJournal={(open) => update({ by_journal: open ? true : undefined })}
            />
          )}
        </div>
        {view !== null && names !== null && !noJournals ? (
          <TrendNotes view={view} topicCount={names.topics.length} />
        ) : skeleton ? (
          <TrendNotesLoading />
        ) : null}
      </div>
    </div>
  );
}

/**
 * 按了會讓自己不見的東西之後，焦點移到新畫面上一定在的地方（審查 P7；同找論文「焦點移到頁面標題」的做法）：
 * 放大一個主題 → 主題標題；「← 六個主題」→ 原本那個主題的小圖按鈕（表格時是主題名稱）；「選回全部」→ 頁面標題「趨勢」。
 * 只在焦點已經掉了（落在 body）時才移：頁面一打開、或焦點還在別的控制上（例如換主題的按鈕）時不動。
 */
function useMoveFocus(focus: string | null, noJournals: boolean) {
  const previous = useRef({ focus, noJournals });
  useEffect(() => {
    const before = previous.current;
    previous.current = { focus, noJournals };
    const active = document.activeElement;
    if (active !== null && active !== document.body) return;
    let target: HTMLElement | null = null;
    if (focus !== null && before.focus !== focus) {
      target = document.querySelector<HTMLElement>("[data-trend-title]");
    } else if (focus === null && before.focus !== null) {
      const key = CSS.escape(before.focus);
      target = document.querySelector<HTMLElement>(`[data-trend-card="${key}"] button[data-zoom], [data-trend-table="overview"] [data-topic="${key}"] button`);
    } else if (!noJournals && before.noJournals) {
      target = document.querySelector<HTMLElement>("h1[data-page-heading]");
    }
    target?.focus();
  });
}

/**
 * 載入中（設計稿 skeleton()）：一條 150×14 的髮線色長條，下面是座標軸與格線（線與長條還沒畫）；報讀器的名稱「載入中」。
 * 還沒讀到資料，年份軸用追蹤起始年到今年（台北），「到 11/12」不知道日期所以不寫（impl1-decisions）。
 */
function TrendSkeleton({ phone, count }: { phone: boolean; count: boolean }) {
  const { t } = useTranslation("trend");
  const [ref, width] = useWidth<HTMLDivElement>();
  const years: number[] = [];
  for (let year = TRACKING_START_YEAR; year <= currentTaipeiYear(); year += 1) years.push(year);
  const tick = (count ? COUNT_TICKS : SHARE_TICKS).find((candidate) => candidate.top === (count ? 20 : 0.2))!;
  const label = (value: number) => (count ? String(value) : (formatPercent(value) ?? ""));
  const height = phone ? 240 : 360;
  return (
    <div role="status" aria-label={t("trend.state.loading")} data-trend-skeleton>
      <div className="flex h-[32px] items-center split:h-[38px]">
        <div className="h-[14px] w-[150px] max-w-full bg-hairline" />
      </div>
      <div ref={ref} className="mt-[22px]" style={{ minHeight: height }}>
        {width > 0 ? (
          <TrendChart
            box={{ width: Math.min(width, 1088), height, left: 46, right: 20, top: 16, bottom: 34 }}
            years={years}
            bars={count}
            values={null}
            references={null}
            tick={tick}
            labels={{ half: label(tick.half), top: label(tick.top), partial: "", reference: null }}
            yearIndexes={phone ? sparseIndexes(years.length) : everyIndex(years.length)}
            short={false}
            small={false}
            selected={null}
          />
        ) : null}
      </div>
    </div>
  );
}
