import { Popover } from "@base-ui/react/popover";
import { Fragment, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type FocusEvent, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { journalAbbreviation } from "../../pages/CoveragePage";
import { formatCount, splitTemplate } from "../../pages/paper-format";
import { journalTrends, type JournalTrend, type TopicTrend } from "../../pages/trend-model";
import { formatBaselineCount, formatPercent } from "../../stats/format";
import type { CubeRow, TrendParams } from "../../generated/model";
import type { PairShareYear, TrendPoint, TrendSeries } from "../../stats/trend-types";
import { Caret } from "../search/parts";
import { chartScale, type ChartBox } from "./chart-geometry";
import { PARTIAL_TEXT, TrendChart } from "./TrendChart";
import { ReferenceNote, sentence, type SentenceSlot } from "./TrendParts";
import {
  MISSING,
  PAIR_COUNT_FLOOR,
  PAIR_SHARE_FLOOR,
  axisTick,
  chartValues,
  countTarget,
  everyIndex,
  lastIndexes,
  referenceValues,
  shareText,
  spaced,
  splitPercent,
  type TrendView,
} from "./trend-view";
import {
  LinkText,
  Mono,
  SegButton,
  TREND_BIG_LINK_CLASS,
  TREND_CELL_LINK_CLASS,
  TREND_LINK_CLASS,
  TREND_READOUT_LINE_CLASS,
  TrendMessage,
  useWide,
  useWidth,
} from "./trend-ui";

// 放大看一個主題（EXPERIENCE 畫面 5「主題趨勢：放大看一個主題」；設計稿 trend_v5.js 的 focusBlock()）：
// 上面一列「← 六個主題」與六個主題名稱（手機是標題的下拉按鈕）、標題與讀數、主圖或表格、原始篇數的圖例行、「展開各期刊」。
// 讀數、主圖、表格、展開各期刊（FocusMain）主題交集（PairTab.tsx，Story 9.5）也用同一套：輸入換成組合（FocusSubject）。
// 主圖的資料點與長條不是連結（Kevin 決定）：主圖本身可以聚焦（「AI／資料分析，左右鍵換年份」），左右鍵換年份、讀數跟著換；
// 滑鼠滑到哪一年讀數就換哪一年；在圖上點一下把那一年釘住（和手機一樣），離開圖回到釘住的那一年，沒釘時回到最近一個完整年度
// （規格沒寫桌機點擊，審查 P9：滑鼠要點得到讀數裡那一年的篇數連結）；手機點或拖圖上任何位置選最近的那一年（不會回去）。
// 換主題時讀數回到最近一個完整年度（審查 P14）。

export interface FocusData {
  rows: readonly CubeRow[];
  params: TrendParams;
  asOf: string;
}

/**
 * 放大看的對象：一個主題，或主題交集的一個組合（兩個主題）。組合的原始篇數不畫對照、沒有圖例行與「對照篇數」欄，
 * 縱軸有下限（篇數至少到 10、占比至少到 2%），讀數多第三行（EXPERIENCE 畫面 5「主題交集」第 3、4 點）。
 */
export interface FocusSubject {
  /** 主題代號；組合是兩個代號用逗號接起來（換對象時讀數回到最近一個完整年度用它判斷）。 */
  key: string;
  /** 篇數連結的主題條件：一個主題，或組合的兩個主題（找論文「同時符合」）。 */
  topics: readonly string[];
  /** 名稱（主圖、表格給報讀器的名稱）：主題名稱；組合是「電子商務 與 AI／資料分析」。 */
  name: string;
  /** 照算法算的占比（占比模式畫這條）。 */
  weighted: TrendSeries;
  /** 全部論文一起算（原始篇數模式畫它的篇數；讀數的「占 18.3%」是它的占比）。 */
  pooled: TrendSeries;
  /** 組合：讀數第三行（pairShareOfTopics）與兩個主題的名稱。一個主題是 null。 */
  pair: { shares: PairShareYear[]; names: [string, string] } | null;
}

/** 一個主題的 FocusSubject。 */
export function topicSubject(view: TrendView, entry: TopicTrend): FocusSubject {
  return { key: entry.key, topics: [entry.key], name: view.topicName(entry.key), weighted: entry.weighted, pooled: entry.pooled, pair: null };
}

/** 讀數對著的那一年與報讀器要不要唸（TopicFocus 與主題交集共用）。 */
export interface FocusYear {
  /** 讀數對著的那一年（從 0 數）；null 是不標（沒有符合的論文）。 */
  selected: number | null;
  /** 滑過（hover）、釘住（pinned）的年份換了；null 是清掉。 */
  onSelect: (change: { hover?: number | null; pinned?: number | null }) => void;
  /** 讀數要不要唸（aria-live）：只有鍵盤換年份時唸，滑鼠滑過、手指點時不唸（審查 P10）。 */
  live: boolean;
  onLive: (live: boolean) => void;
}

/**
 * 讀數對著的那一年：滑鼠滑著的（hover）優先，其次是點了釘住的（pinned），都沒有是最近一個完整年度。
 * 換對象（`key`）時兩個都清掉（不論從哪裡換：上面一排、手機的下拉、組合清單、網址；審查 P14）。
 * 選的期刊整段都沒有論文（`noPapers`）時不標年份（State Patterns；審查 P11）。
 */
export function useFocusYear(view: TrendView, key: string, noPapers: boolean): FocusYear {
  const { lastFull } = lastIndexes(view);
  const last = view.model.years.years.length - 1;
  const [pick, setPick] = useState<{ key: string; hover: number | null; pinned: number | null }>({ key, hover: null, pinned: null });
  if (pick.key !== key) setPick({ key, hover: null, pinned: null });
  const chosen = pick.key === key ? (pick.hover ?? pick.pinned) : null;
  const [live, setLive] = useState(false);
  return {
    selected: noPapers ? null : chosen === null ? lastFull : Math.min(chosen, last),
    onSelect: (change) => setPick((now) => ({ ...now, key, ...change })),
    live,
    onLive: setLive,
  };
}

export function TopicFocus({
  view,
  data,
  topic,
  table,
  byJournal,
  onTopic,
  back,
  onByJournal,
}: {
  view: TrendView;
  data: FocusData;
  topic: string;
  table: boolean;
  byJournal: boolean;
  onTopic: (topic: string) => void;
  /** 「← 六個主題」：回到總覽的連結（路由給，網址拿掉放大的主題）。 */
  back: (children: ReactNode, className: string) => ReactNode;
  onByJournal: (open: boolean) => void;
}) {
  const { t } = useTranslation("trend");
  const { model, phone } = view;
  const entry = model.topics.find((item) => item.key === topic) ?? model.topics[0]!;
  const subject = topicSubject(view, entry);
  // 選的期刊整段都沒有論文：「沒有符合的論文」優先，不顯示讀數、不標年份（State Patterns；審查 P11）。
  const noPapers = entry.pooled.reason === "no_papers";
  const year = useFocusYear(view, entry.key, noPapers);
  const titleId = useId();
  const readout = table || noPapers || year.selected === null ? null : <Readout view={view} subject={subject} index={year.selected} live={year.live} placement={phone ? "phone" : "side"} />;
  return (
    <div data-trend-focus={entry.key}>
      {phone ? (
        <BackLink back={back} />
      ) : (
        <div className="flex flex-wrap items-center gap-x-[36px]">
          <BackLink back={back} />
          <div role="group" aria-label={t("trend.focus.switch")} className="flex flex-wrap gap-x-[26px]">
            {model.topics.map((item) => (
              <SegButton key={item.key} height="tall" pressed={item.key === entry.key} onClick={() => onTopic(item.key)}>
                {view.topicName(item.key)}
              </SegButton>
            ))}
          </div>
        </div>
      )}
      {phone ? (
        <>
          <div className="mt-[6px]">
            <TopicTitleMenu view={view} current={entry.key} onTopic={onTopic} titleId={titleId} />
          </div>
          {readout}
        </>
      ) : (
        <div className="mt-[18px] flex items-end justify-between gap-[24px]">
          <div className="min-w-[0px]">
            {/* tabIndex：放大之後焦點移到這裡（TrendPage 的 useMoveFocus；審查 P7）。 */}
            <h2 id={titleId} data-trend-title tabIndex={-1} className={TITLE_CLASS}>
              {subject.name}
            </h2>
          </div>
          {readout}
        </div>
      )}
      <FocusMain view={view} data={data} subject={subject} year={year} noPapers={noPapers} table={table} byJournal={byJournal} onByJournal={onByJournal} titleId={titleId} />
    </div>
  );
}

/**
 * 標題與讀數下面那一段（主題趨勢放大後與主題交集共用）：主圖或表格、原始篇數的圖例行（只有一個主題）、「沒有符合的論文」、
 * 「展開各期刊」與它的表格。
 */
export function FocusMain({
  view,
  data,
  subject,
  year,
  noPapers,
  table,
  byJournal,
  onByJournal,
  titleId,
  swipe = false,
}: {
  view: TrendView;
  data: FocusData;
  subject: FocusSubject;
  year: FocusYear;
  noPapers: boolean;
  table: boolean;
  byJournal: boolean;
  onByJournal: (open: boolean) => void;
  /** 標題的 id（展開各期刊的表格名稱用標題與「展開各期刊」兩段字）。 */
  titleId: string;
  /**
   * 展開各期刊在桌機也用手機的排法（期刊欄固定、年份欄固定寬、左右滑）。主題交集的右欄太窄，照設計稿桌機的平分欄
   * 每格只剩 24～39px，字互相壓到、可點範圍重疊（ADR-0037；B-P1）。
   */
  swipe?: boolean;
}) {
  const { t } = useTranslation("trend");
  const expandId = useId();
  // 對照與它的圖例行只有一個主題的原始篇數有（主題交集沒有，第 125 項）。
  const reference = view.count && subject.pair === null;
  return (
    <>
      {table ? (
        <>
          <div className="mt-[24px] max-w-[820px]">
            <DetailTable view={view} subject={subject} />
          </div>
          {reference ? (
            <div className="mt-[16px] split:mt-[18px]">
              <ReferenceNote view={view} series={subject.pooled} scope="this" table />
            </div>
          ) : null}
        </>
      ) : (
        <>
          <MainChart view={view} subject={subject} year={year} />
          {reference ? (
            <div className="mt-[16px] split:mt-[18px]">
              <ReferenceNote view={view} series={subject.pooled} scope="this" table={false} />
            </div>
          ) : null}
        </>
      )}
      {noPapers ? <TrendMessage text={t("trend.state.noPapers")} tight /> : null}
      <div className="mt-[18px] flex flex-wrap gap-x-[28px] gap-y-[4px]">
        <button
          type="button"
          id={expandId}
          aria-expanded={byJournal}
          onClick={() => onByJournal(!byJournal)}
          className="group -my-[6px] inline-flex min-h-tap-target cursor-pointer items-center bg-transparent p-[0px] text-s13 leading-normal tracking-004 text-text-reading transition-[color] duration-200 hover:text-text-primary aria-expanded:text-text-primary"
        >
          {/* 看得到的 32px（設計稿 button.lk 的 min-height）；按鈕本身 44px（ADR-0037），負外距抵掉多的高度。 */}
          <span className="inline-flex min-h-[32px] items-center gap-[8px]">
            {t("trend.journals.expand")}
            <Caret className="transition-transform duration-200 group-aria-expanded:rotate-180" />
          </span>
        </button>
      </div>
      {byJournal ? <JournalsTable view={view} data={data} subject={subject} labelledBy={`${titleId} ${expandId}`} swipe={swipe} /> : null}
    </>
  );
}

/** 標題（設計稿 H2S：宋體 300、28px（手機 24）、行高 1.35、字距 0.04em）。 */
export const TITLE_CLASS = "m-[0px] font-title-zh text-section-title-zh text-s24 leading-135 tracking-004 text-text-primary split:text-s28";

/** 「← 六個主題」（設計稿 a.back：連結，14px、字距 0.04em、第二層字色，滑過變亮；至少 44 高）。 */
function BackLink({ back }: { back: (children: ReactNode, className: string) => ReactNode }) {
  const { t } = useTranslation("trend");
  return back(
    <>
      <svg width="16" height="8" viewBox="0 0 16 8" fill="none" aria-hidden="true" className="shrink-0 -scale-x-100">
        <path d="M0 4h14M11 1l3 3-3 3" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {t("trend.focus.back")}
    </>,
    "inline-flex min-h-tap-target items-center gap-[8px] text-s14 leading-normal tracking-004 text-text-secondary no-underline transition-[color] duration-250 hover:text-text-primary",
  );
}

/** 手機：主題標題本身是下拉按鈕（設計稿 topicTitle()）：點開列出六個主題（每列 44 高、選中的是金色字），選了就換主題。 */
function TopicTitleMenu({ view, current, onTopic, titleId }: { view: TrendView; current: string; onTopic: (topic: string) => void; titleId: string }) {
  const { t } = useTranslation("trend");
  const [open, setOpen] = useState(false);
  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <h2 id={titleId} className="m-[0px]">
        {/* 放大之後焦點移到這顆按鈕（TrendPage 的 useMoveFocus；審查 P7）。按鈕 44 高、標題字 32.4：多的 11.6 全部在字的上方
            （下面緊接著讀數的大數字連結，審查 P4）；上下外距約 -5.8／5.8 讓外距盒和原本置中時一樣，字的位置不動
            （寫成 1/64px 的倍數：瀏覽器排版的最小單位，量過和置中時的位置完全相同）。 */}
        <Popover.Trigger
          data-trend-title
          className="-mt-[5.8125px] mb-[5.8125px] inline-flex min-h-tap-target cursor-pointer items-end bg-transparent p-[0px] text-left text-text-secondary"
        >
          {/* 標題字與小箭頭包成一列（小箭頭對著標題字置中，和原本一樣）。 */}
          <span className="inline-flex items-center gap-[12px]">
            <span className={TITLE_CLASS}>{view.topicName(current)}</span>
            <Caret />
          </span>
        </Popover.Trigger>
      </h2>
      <Popover.Portal>
        <Popover.Positioner side="bottom" align="start" sideOffset={4} collisionAvoidance={{ side: "none", fallbackAxisSide: "none" }} className="z-10">
          <Popover.Popup aria-label={t("trend.focus.switch")} className="box-border w-[260px] max-w-[calc(100vw-40px)] border border-border bg-background py-2 transition-[opacity,transform] duration-200 data-[ending-style]:-translate-y-1 data-[ending-style]:opacity-0 data-[starting-style]:-translate-y-1 data-[starting-style]:opacity-0">
            {view.model.topics.map((item) => (
              <button
                key={item.key}
                type="button"
                aria-pressed={item.key === current}
                onClick={() => {
                  setOpen(false);
                  onTopic(item.key);
                }}
                className={`flex min-h-tap-target w-full cursor-pointer items-center bg-transparent px-[20px] text-left text-s15 leading-normal tracking-002 transition-[background-color] duration-150 hover:bg-menu-item-hover ${
                  item.key === current ? "text-accent-gold" : "text-text-reading"
                }`}
              >
                {view.topicName(item.key)}
              </button>
            ))}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}

/**
 * 讀數（設計稿 readout()）：第一行年份（金色）與大數字（各期刊平均時後面「14 本期刊平均」）；第二行把分子、分母寫成一句，
 * 篇數是連結（0 篇不是）。對著當年度時年份寫「2026（到 11/12）」；那一年沒有論文時寫「這一年沒有論文」（State Patterns）。
 * 主題交集多第三行「占電子商務論文的 13.3%，占 AI／資料分析論文的 4.0%」（pairShareOfTopics）；一個主題那一年 0 篇
 * （`topic_empty_year`）時那一半寫「那一年沒有電子商務的論文」，不寫 0%。
 * 鍵盤換年份時報讀器唸整段新的讀數（aria-live＋aria-atomic；滑鼠滑過時不唸，審查 P10）。
 * `placement`：`side` 是桌機主題趨勢（標題右邊、兩行靠右）；`below` 是桌機主題交集（標題下面 14px、靠左）；`phone` 是手機（標題下面 10px）。
 */
export function Readout({
  view,
  subject,
  index,
  live,
  placement,
}: {
  view: TrendView;
  subject: FocusSubject;
  index: number;
  live: boolean;
  placement: "side" | "below" | "phone";
}) {
  const { t } = useTranslation("trend");
  const { count, equal } = view;
  const { current } = lastIndexes(view);
  const pooled = subject.pooled.points[index]!;
  const weighted = subject.weighted.points[index]!;
  const yearText = index === current ? t("trend.readout.partialYear", { year: pooled.year, date: view.partial }) : String(pooled.year);
  const unit = t("trend.readout.unit");
  const big = "font-mono text-s24 leading-100 tracking-n001 text-text-primary split:text-s28";
  const small = "font-mono tracking-002 text-text-reading";
  // 0 篇不是連結：等寬字、字色跟著這一行（設計稿 L(0)）。
  const zero = "font-mono tracking-002";
  const link = (topics: readonly string[]) => (text: string) => view.link(countTarget(view, pooled.year, topics), text, `${TREND_LINK_CLASS} ${TREND_READOUT_LINE_CLASS} ${small}`);
  let first: ReactNode;
  let second: ReactNode = null;
  let third: ReactNode = null;
  if (pooled.share === null) {
    first = <span className="text-s14 tracking-002 text-text-secondary">{t("trend.readout.emptyYear")}</span>;
  } else if (count) {
    first = (
      <span>
        {pooled.count === 0 ? (
          <span className={big}>0</span>
        ) : (
          view.link(countTarget(view, pooled.year, subject.topics), <LinkText>{formatCount(pooled.count)}</LinkText>, `${TREND_BIG_LINK_CLASS} ${big}`)
        )}
        <span className="pl-[6px] font-body text-s14 tracking-0 text-text-secondary">{unit}</span>
      </span>
    );
    second = sentence(t("trend.readout.countLine"), unit, {
      total: { text: formatCount(pooled.total), link: pooled.total === 0 ? null : link([]), className: small },
      share: { text: shareText(pooled.share), link: null, className: small },
    });
  } else {
    first = (
      <>
        {/* 外面多一層（設計稿 '<span>'+big+'</span>'）：大數字是行內字，高度和基線才和設計稿一樣。 */}
        <span>
          <span className={big}>{shareText(weighted.share)}</span>
        </span>
        {equal && weighted.journalsAveraged !== null ? (
          <Mono className="text-s12 text-text-secondary">{t("trend.readout.journals", { count: weighted.journalsAveraged })}</Mono>
        ) : null}
      </>
    );
    second = sentence(subject.pair === null ? t("trend.readout.shareLine") : t("trend.readout.pairShareLine"), unit, {
      count: { text: formatCount(pooled.count), link: pooled.count === 0 ? null : link(subject.topics), className: zero },
      total: { text: formatCount(pooled.total), link: pooled.total === 0 ? null : link([]), className: zero },
    });
  }
  const pair = subject.pair;
  const shares = pair?.shares[index];
  if (pair !== null && shares !== undefined && pooled.share !== null) {
    // 算不出來（這個主題那一年 0 篇，topic_empty_year）寫那一句，不寫 0%；比例只用 formatPercent1，寫法同第二行的「占 0.7%」。
    const [left, right] = shares.sides.map((side, at) => {
      const topic: SentenceSlot = { text: spaced(pair.names[at] ?? side.key), link: null, className: null };
      // 看原因代碼（ADR-0011）：這個主題那一年 0 篇才寫「那一年沒有X的論文」；其他算不出來的寫「–」（shareText）。
      return side.reason === "topic_empty_year"
        ? sentence(t("trend.readout.pairSideEmpty"), unit, { topic })
        : sentence(t("trend.readout.pairSide"), unit, { topic, share: { text: shareText(side.share), link: null, className: small } });
    });
    third = splitTemplate(t("trend.readout.pairLine")).map((part, at) =>
      part.slot === null ? part.text : <Fragment key={`side-${at}`}>{part.slot === "first" ? left : right}</Fragment>,
    );
  }
  const layout =
    placement === "phone"
      ? "mt-[10px] gap-[6px]"
      : placement === "below"
        ? "mt-[14px] gap-[12px] desktop:gap-[8px]"
        : "items-end gap-[12px] whitespace-nowrap desktop:gap-[8px]";
  const row = "text-s13 leading-150 tracking-002 text-text-secondary";
  return (
    <div data-trend-readout aria-live={live ? "polite" : "off"} aria-atomic="true" className={`flex flex-col ${layout}`}>
      <div className="flex items-baseline gap-[14px]">
        <Mono className="text-s13 text-accent-gold">{yearText}</Mono>
        {first}
      </div>
      {second === null ? null : <div className={row}>{second}</div>}
      {third === null ? null : (
        <div data-trend-pair-share className={row}>
          {third}
        </div>
      )}
    </div>
  );
}

/**
 * 主圖（設計稿 bigChart()）：桌機 392 高、手機 252 高；一個主題的原始篇數時桌機右邊留 98 寫線尾兩行字。
 * 主題交集：原始篇數不畫對照；縱軸下限是篇數 10、占比 2%（刻度照樣從候選值挑：把下限當成一個值放進去比最大值）。
 */
function MainChart({ view, subject, year }: { view: TrendView; subject: FocusSubject; year: FocusYear }) {
  const { t } = useTranslation("trend");
  const { model, count, phone } = view;
  const { selected, onSelect, onLive } = year;
  const name = subject.name;
  const pair = subject.pair !== null;
  const [ref, width] = useWidth<HTMLDivElement>();
  const series = count ? subject.pooled : subject.weighted;
  const values = chartValues(series, count);
  const references = count && !pair ? referenceValues(subject.pooled) : null;
  const floor = pair ? [count ? PAIR_COUNT_FLOOR : PAIR_SHARE_FLOOR] : [];
  const axis = axisTick([...values, ...(references ?? []), ...floor], count);
  const years = model.years.years;
  const labelled = !phone && count && !pair;
  const box: ChartBox = {
    width,
    height: phone ? 252 : 392,
    left: 46,
    right: labelled ? 98 : phone && count ? 6 : 20,
    top: 16,
    bottom: 46,
  };
  const scale = chartScale(box, years.length, count, axis.tick.top);
  const pressed = useRef(false);
  const indexAt = (event: PointerEvent<HTMLDivElement>) => {
    const svg = event.currentTarget.querySelector("svg");
    if (svg === null) return null;
    const rect = svg.getBoundingClientRect();
    if (rect.width === 0) return null;
    return scale.indexAt(((event.clientX - rect.left) * box.width) / rect.width);
  };
  // 鍵盤換的年份同樣釘住（滑鼠離開圖不會把它換掉）。
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    if (selected === null) return;
    onLive(true);
    onSelect({ hover: null, pinned: Math.max(0, Math.min(years.length - 1, selected + (event.key === "ArrowLeft" ? -1 : 1))) });
  };
  const onFocus = (event: FocusEvent<HTMLDivElement>) => {
    if (event.currentTarget.matches(":focus-visible")) onLive(true);
  };
  return (
    <>
      <div
        ref={ref}
        tabIndex={0}
        role="group"
        aria-label={t("trend.focus.chartName", { topic: name })}
        data-trend-main-chart
        onKeyDown={onKey}
        onFocus={onFocus}
        // 按下（滑鼠點一下、手指點）把那一年釘住；按著拖也是釘住。
        onPointerDown={(event) => {
          pressed.current = true;
          onLive(false);
          const index = indexAt(event);
          if (index !== null) onSelect({ hover: null, pinned: index });
        }}
        onPointerUp={() => {
          pressed.current = false;
        }}
        onPointerCancel={() => {
          pressed.current = false;
        }}
        // 滑鼠沒按著移動是「滑過」：離開圖就不算了；手指沒按著移動不換。
        onPointerMove={(event) => {
          if (event.pointerType !== "mouse" && !pressed.current) return;
          const index = indexAt(event);
          if (index === null) return;
          onLive(false);
          onSelect(pressed.current ? { hover: null, pinned: index } : { hover: index });
        }}
        onPointerLeave={(event) => {
          pressed.current = false;
          if (event.pointerType === "mouse") onSelect({ hover: null });
        }}
        className="mt-[16px] touch-pan-y split:mt-[22px]"
        style={{ minHeight: box.height }}
      >
        {width > 0 ? (
          <TrendChart
            box={box}
            years={years}
            bars={count}
            values={values}
            references={references}
            tick={axis.tick}
            labels={{
              half: axis.half,
              top: axis.top,
              partial: t("trend.axis.partial", { date: view.partial }),
              reference: labelled ? [t("trend.ref.chartLine1"), t("trend.ref.chartLine2", { from: view.baselineSpan[0], to: view.baselineSpan[1] })] : null,
            }}
            yearIndexes={everyIndex(years.length)}
            short={phone}
            small={false}
            selected={selected}
            name={count ? t("trend.card.chartCount", { topic: name }) : t("trend.card.chartShare", { topic: name })}
          />
        ) : null}
      </div>
      {phone ? <p className="mt-[6px] text-s12 leading-160 text-text-tertiary">{t("trend.focus.tapHint")}</p> : null}
    </>
  );
}

/** 當年度的年份格：兩行「2026」「到 11/12」（桌機第二行接在右邊 10px、11px；手機在下一行）。 */
function YearCell({ view, year, current }: { view: TrendView; year: number; current: boolean }) {
  const { t } = useTranslation("trend");
  // 不多包一層（設計稿 partCell() 直接放在格子裡）。
  return (
    <>
      <Mono className="text-s13 text-text-primary">{year}</Mono>
      {current ? (
        view.phone ? (
          <div className="mt-[1px]">
            <Mono className={`${PARTIAL_TEXT} text-text-secondary`}>{t("trend.axis.partial", { date: view.partial })}</Mono>
          </div>
        ) : (
          <span className="pl-[10px]">
            <Mono className="text-s11 text-text-secondary">{t("trend.axis.partial", { date: view.partial })}</Mono>
          </span>
        )
      ) : null}
    </>
  );
}

/**
 * 放大後的表格（設計稿 dataTable()）。占比：年份、占比（各期刊平均時「期刊平均占比」）、篇數、全部論文、全部論文有摘要；
 * 原始篇數：年份、篇數、對照篇數、占比、全部論文、全部論文有摘要；手機是年份、篇數、對照、全部（設計稿手機有對照時拿掉占比）。
 * 對照篇數用 formatBaselineCount，算不出來（含 baseline_all_empty）寫「–」；不是連結、沒有底線。
 * 篇數與全部論文是連結（0 篇寫「0」、不是連結）；空年的占比與有摘要寫「–」；有摘要未滿門檻的格子用次要文字色（Kevin 2026-12-11）。
 */
function DetailTable({ view, subject }: { view: TrendView; subject: FocusSubject }) {
  const { t } = useTranslation("trend");
  const { model, count, equal, phone } = view;
  const { current } = lastIndexes(view);
  const shareHead = equal ? (phone ? t("trend.detail.equalShareShort") : t("trend.detail.equalShare")) : t("trend.detail.share");
  const totalHead = phone ? t("trend.detail.allShort") : t("trend.detail.allPapers");
  type Column = { head: string; cell: (point: TrendPoint, weighted: TrendPoint, index: number) => ReactNode };
  const mono = (text: string, color: string) => <Mono className={`text-s13 ${color}`}>{text}</Mono>;
  // 篇數連結的行高也固定（leading-130：13px 的字一行 16.9，連結 44.9 高）：normal 跟著字型變，沒有 DM Mono 的電腦（CI 的 Linux）
  // 一行 17～18、連結 45～46 高，和固定 43 的列距一比就蓋到 3px（fix4）。字在格子裡的位置照樣對齊基線，看得到的字不動。
  const linkCell = (value: number, year: number, topics: readonly string[]) =>
    value === 0
      ? mono("0", "text-text-tertiary")
      : view.link(countTarget(view, year, topics), <LinkText>{formatCount(value)}</LinkText>, `${TREND_CELL_LINK_CLASS} -my-[14px] py-[14px] font-mono text-s13 leading-130 tracking-004 text-text-primary`);
  const papers: Column = { head: t("trend.detail.papers"), cell: (point) => linkCell(point.count, point.year, subject.topics) };
  const total: Column = { head: totalHead, cell: (point) => linkCell(point.total, point.year, []) };
  const share: Column = {
    head: count ? t("trend.detail.share") : shareHead,
    cell: (point, weighted) => {
      const value = count ? point.share : weighted.share;
      return mono(shareText(value), value === null ? "text-text-tertiary" : count ? "text-text-reading" : "text-text-primary");
    },
  };
  const abstracts: Column = {
    head: t("trend.detail.withAbstract"),
    cell: (_point, _weighted, index) => {
      const ratio = model.coverage[index]?.ratio ?? null;
      if (ratio === null) return mono(MISSING, "text-text-tertiary");
      return mono(formatPercent(ratio) ?? MISSING, ratio < view.lowCoverage ? "text-text-secondary" : "text-text-reading");
    },
  };
  const baseline: Column = {
    head: phone ? t("trend.detail.baselineShort") : t("trend.detail.baseline"),
    cell: (point) => {
      const text = formatBaselineCount(point.baseline);
      return text === null ? mono(MISSING, "text-text-tertiary") : mono(text, "text-text-secondary");
    },
  };
  // 主題交集的原始篇數沒有「對照篇數」欄（第 125 項）：設計稿 dataTable() 沒有對照時手機也留占比。
  const countColumns = subject.pair === null ? (phone ? [papers, baseline, total] : [papers, baseline, share, total, abstracts]) : phone ? [papers, share, total] : [papers, share, total, abstracts];
  const columns: Column[] = count ? countColumns : phone ? [share, papers, total] : [share, papers, total, abstracts];
  const grid: CSSProperties = { gridTemplateColumns: `${phone ? "64px" : "132px"} repeat(${columns.length}, 1fr)` };
  const head = (text: string, left = false) => (
    <div role="columnheader" className={left ? "text-left" : "text-right"}>
      <Mono className="text-s12 text-text-tertiary">{text}</Mono>
    </div>
  );
  return (
    <div role="table" aria-label={subject.name} data-trend-table="detail" className="border-b border-hairline">
      <div role="row" className="grid gap-x-[16px] pb-[10px]" style={grid}>
        {head(t("trend.detail.year"), true)}
        {/* 欄頭直接放在列裡（不多包一層；審查 P15）。 */}
        {columns.map((column) => (
          <Fragment key={column.head}>{head(column.head)}</Fragment>
        ))}
      </div>
      {/* 列高固定 43（設計稿：髮線 1＋上下 11＋一行 20，20 是蘋方 14px 的 normal 行高）：沒有蘋方的電腦（CI 的 Linux）一行只有 16～17，
          列距變 39～40，上下兩列 44 高的篇數連結就蓋到 5px（CI 失敗；決定 D1 只容許 2px，fix4）。手機當年度那一列兩行，照樣撐高。 */}
      {subject.pooled.points.map((point, index) => (
        <div role="row" key={point.year} className="grid min-h-[43px] items-baseline gap-x-[16px] border-t border-hairline py-[11px]" style={grid}>
          <div role="rowheader">
            <YearCell view={view} year={point.year} current={index === current} />
          </div>
          {columns.map((column) => (
            <div role="cell" key={column.head} className="text-right">
              {column.cell(point, subject.weighted.points[index]!, index)}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

/**
 * 展開各期刊左右滑時的欄寬（版面像素，不是字級；DESIGN.md 的尺度沒有這幾個值）。期刊欄 108、當年度那一欄 64：設計稿手機的寬度，
 * 手機與桌機一樣（固定的期刊欄寬也是捲動留白 `scroll-pl-[108px]`）。
 */
const SWIPE_JOURNAL_COLUMN = 108;
const SWIPE_CURRENT_COLUMN = 64;
/**
 * 手機的年份欄：設計稿手機的 58。扣掉右內距 8 還有 50：44 寬的篇數連結離自己那一格的左緣 6、和左邊那一格的連結隔 14。
 */
const SWIPE_YEAR_COLUMN_PHONE = 58;
/**
 * 主題交集桌機的年份欄（epic-9d 決定 8 D，Kevin 2026-12-12）：108＋10×53＋64＝702。53 是右欄 704（1280 寬以上）放得下的最大整數
 * （54 要 712）。扣掉右內距 8 還有 45：44 寬的篇數連結離自己那一格的左緣 1、和左邊那一格的連結隔 9，不重疊（ADR-0037）。
 * 實際量到（epic-9e，chromium 900～1600 每 1px）：1118～1231、1278 以上放得下；900～1117、1232～1277（右欄 656～701）放不下、左右滑。
 * 這是頁面捲軸不佔寬度時的數字；捲軸佔寬度的電腦右欄少約 15，照實際量的退回左右滑。
 */
const SWIPE_YEAR_COLUMN_DESKTOP = 53;
/**
 * 鍵盤焦點框往外伸的寬度再多 1：ADR-0037 的焦點框是 1px 外框＋外擴 4px（styles.css 的 :focus-visible），共 5。
 * 主題交集桌機用鍵盤走到框裡的篇數連結時，連結左右各留這麼多，焦點框不被固定的期刊欄蓋住、不被框的左右緣切掉（審查 T1）。
 */
const FOCUS_RING_ROOM = 6;
/**
 * 主題交集桌機要滑時，第一個年份欄（最早那一年）多出來的寬：53＋5＝58，篇數連結離期刊欄 1＋5＝6（FOCUS_RING_ROOM），
 * 捲到最左時焦點框也不被期刊欄蓋住（和手機的 58 一樣）。只在要滑時加：放得下時期刊欄不固定（不蓋東西），焦點框伸進期刊欄的右內距
 * （12，沒有字），不用加；加了 1280 寬就放不下了。打開時捲到最右，看得到的部分和不加時一樣。
 */
const SWIPE_FIRST_YEAR_ROOM = 5;

/** 左右滑的框停在最右（還能捲的距離 ≤1px；縮放時 scrollLeft 可能有小數）。 */
function atRightEnd(element: HTMLElement): boolean {
  return element.scrollWidth - element.clientWidth - element.scrollLeft <= 1;
}

/** 程式捲完（或量完）時框的寬與捲動位置：晚一個畫面才到的 scroll 事件拿來比，分出是不是程式自己那一下（確認審查 D1）。 */
function placeOf(element: HTMLElement): { width: number; left: number } {
  return { width: element.clientWidth, left: element.scrollLeft };
}

/**
 * 展開各期刊（設計稿 journalsTable()）：每本選的期刊一列（縮寫與全名），每一年一格。占比時兩行（上面占比、下面篇數連結），
 * 原始篇數一行篇數連結；那本期刊那一年有論文但這個主題 0 篇寫暗一階的「0」，那一年沒有論文寫「–」；
 * 有摘要不到一半的格子前面一個空心小圈（次要文字色）。手機（與主題交集的桌機，`swipe`）：期刊固定在左邊、年份欄固定寬、
 * 左右滑；一打開捲到最右邊（看得到當年度；主題交集的桌機也是，epic-9d 決定 8 D）。主題交集的桌機年份欄比手機窄
 * （SWIPE_YEAR_COLUMN_DESKTOP），放得下（1118～1231、1278 寬以上，量到的區間見那個常數的註解）就不用滑。
 * 桌機的左右滑只在真的放不下時才有：「左右滑看其他年份」、捲軸、框本身可以用鍵盤聚焦（Tab 停一下、左右鍵捲；
 * 名稱同表格）；放得下時都沒有（審查 Q3）。手機照 PR 1：一定有那一行字、不顯示捲軸、框不另外聚焦。
 * 捲動留白左邊等於期刊欄寬：用 Tab 走到左邊的格子時，瀏覽器把它捲到期刊欄右邊，不會被固定的期刊欄蓋住（審查 Q4）。
 */
function JournalsTable({
  view,
  data,
  subject,
  labelledBy,
  swipe: swipeWanted,
}: {
  view: TrendView;
  data: FocusData;
  subject: FocusSubject;
  labelledBy: string;
  swipe: boolean;
}) {
  const { t } = useTranslation("trend");
  const { model, count, phone } = view;
  const swipe = phone || swipeWanted;
  const wide = useWide();
  const years = model.years.years;
  const { current } = lastIndexes(view);
  const yearColumn = phone ? SWIPE_YEAR_COLUMN_PHONE : SWIPE_YEAR_COLUMN_DESKTOP;
  // 讀數換年份時不重算（審查 P16）。選的期刊、對象的主題每次重畫是新的陣列，用接起來的字當依據。
  const picked = view.journals.join(",");
  const key = subject.key;
  const topics = subject.topics.join(",");
  const rows = useMemo(() => {
    const [first, second] = topics.split(",");
    return journalTrends(
      { rows: data.rows, params: data.params, asOf: data.asOf, journals: picked.split(",") },
      second === undefined ? first! : [first!, second],
    );
  }, [data.rows, data.params, data.asOf, picked, topics]);
  const scrollRef = useRef<HTMLDivElement>(null);
  // 左右滑的框放不下表格（要滑才看得到全部）：框的寬度變了就重量。表格要的寬照欄寬算（不量表格）：要滑時第一個年份欄會多
  // SWIPE_FIRST_YEAR_ROOM，量表格的話加寬之後就永遠「放不下」。
  const need = SWIPE_JOURNAL_COLUMN + (years.length - 1) * yearColumn + SWIPE_CURRENT_COLUMN;
  const [overflow, setOverflow] = useState(false);
  // 主題交集的桌機：框現在停在最右嗎（差 ≤1px；放得下時沒得捲，也算在最右）。讀者捲動（滑鼠、鍵盤、焦點捲動）時更新；
  // 框的寬度變了（改視窗大小）時，改之前停在最右就留在最右（看得到當年度），讀者自己捲離最右的不動（審查 C1：用拖的改窄，
  // 寬度一格一格變，只在「放得下 → 放不下」那一刻捲的話，之後每一格都停在原位、右邊越切越多）。
  // 捲動事件要到下一個畫面才送出：程式自己捲到最右之後，下一個畫面框的寬可能已經又變了（拖視窗時每個畫面都是新的寬），
  // 那時用新的寬算會以為「離開最右」，之後就不跟了、右邊越切越多（確認審查 D1）。所以程式每次捲完（與量完）記下那時框的寬與
  // 捲動位置（placed）：scroll 事件到的時候框的寬和記下的不同、位置卻和記下的一樣，是程式自己那一下的事件（讀者沒動），
  // 不更新 atEnd，等 ResizeObserver 照改寬之前的 atEnd 處理。位置不一樣就是讀者捲過（或改寬時瀏覽器把位置夾到最右），照常更新：
  // 讀者捲完馬上改視窗大小，事件晚到時寬已經變了，也要算讀者捲走（fix1 那一條測試就是這樣）。
  // 不用「自己捲時記一個旗標、跳過下一個 scroll 事件」：已經在最右時再捲不會有 scroll 事件，旗標會留著、吃掉讀者下一次捲動。
  const atEnd = useRef(true);
  const placed = useRef({ width: -1, left: -1 });
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element === null) return undefined;
    const follow = swipe && !phone;
    const measure = () => {
      setOverflow(need > element.clientWidth);
      if (!follow) return;
      if (atEnd.current) element.scrollLeft = element.scrollWidth;
      atEnd.current = atRightEnd(element);
      placed.current = placeOf(element);
    };
    const onScroll = () => {
      const mark = placed.current;
      if (element.clientWidth !== mark.width && element.scrollLeft === mark.left) return;
      atEnd.current = atRightEnd(element);
    };
    measure();
    if (follow) element.addEventListener("scroll", onScroll, { passive: true });
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(element);
    return () => {
      observer?.disconnect();
      if (follow) element.removeEventListener("scroll", onScroll);
    };
  }, [swipe, phone, key, need]);
  // 一打開（換主題或組合、換成左右滑的版面）時捲到最右邊（看得到當年度）；之後重畫（例如讀數換年份）不動（審查 P6）。
  // 主題交集的桌機也是（epic-9d 決定 8 D；原本停在最左）。捲出去的格子在固定的期刊欄下面：期刊欄是 sticky（有定位）、有底色，
  // 畫在沒有定位的格子上面，點不到（epic-9e 故意改壞 M11：和 z-[2] 無關）；用 Tab 走到那裡時，捲動留白（期刊欄寬）與
  // onCellFocus 把它捲到期刊欄右邊（審查 Q4、T1）。放得下時沒有可以捲的，停在 0。
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element === null) return;
    element.scrollLeft = element.scrollWidth;
    atEnd.current = true;
    placed.current = placeOf(element);
  }, [phone, swipe, key]);
  // 主題交集的桌機從放得下變成放不下（例如把視窗改窄）的那一刻，也捲到最右（審查 T2）。改寬度時的「留在最右」（atEnd）
  // 在重畫之前就捲了，但變成放不下之後第一個年份欄才多 SWIPE_FIRST_YEAR_ROOM，要在重畫後再捲一次。放得下時一定算在最右，
  // 所以這一刻一律捲；讀者捲離最右之後視窗再變（一直放不下）不動，見 atEnd。放不下 → 放得下時瀏覽器自己回到 0。
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element === null || !overflow || !swipe || phone) return;
    element.scrollLeft = element.scrollWidth;
    atEnd.current = true;
    placed.current = placeOf(element);
  }, [overflow, swipe, phone]);
  if (rows === null) return null;
  // 桌機的框真的要滑時才能聚焦（Tab 停一下、左右鍵捲；axe scrollable-region-focusable、WCAG 2.1.1）。
  const focusable = swipe && !phone && overflow;
  const anyLow = rows.some((row) => row.coverage.cells.some((cell) => cell.low));
  const grid: CSSProperties = {
    // 900–1199（審查 P13）：期刊欄 160（全名照樣一行、太長截斷）、當年度那一欄 1.2 倍寬，「100.0」加小圈與「到 11/12」
    // 不壓到隔壁、不超出表格；1200 以上照設計稿。
    // 左右滑：期刊欄 108、年份欄（手機 58、主題交集的桌機 53）、當年度那一欄 64（常數的註解）。
    // 主題交集桌機要滑時，第一個年份欄多 SWIPE_FIRST_YEAR_ROOM（常數的註解）。
    gridTemplateColumns: swipe
      ? `${SWIPE_JOURNAL_COLUMN}px ${years.slice(0, -1).map((_, index) => `${index === 0 && focusable ? yearColumn + SWIPE_FIRST_YEAR_ROOM : yearColumn}px `).join("")}${SWIPE_CURRENT_COLUMN}px`
      : wide
        ? `300px repeat(${years.length}, minmax(0, 1fr))`
        : `160px ${years.length > 1 ? `repeat(${years.length - 1}, minmax(0, 1fr)) ` : ""}minmax(0, 1.2fr)`,
  };
  const gap = swipe ? "" : "gap-x-[8px]";
  // 框本身聚焦時左右鍵一次捲一個年份欄（yearColumn）、Home／End 捲到頭尾：WebKit 不會用方向鍵捲聚焦的框（fix6 實測），自己捲，
  // 三種引擎一樣。焦點在框裡的連結上、或按著修飾鍵時不處理。
  const onScrollKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
    const element = event.currentTarget;
    const left =
      event.key === "ArrowRight" ? element.scrollLeft + yearColumn : event.key === "ArrowLeft" ? element.scrollLeft - yearColumn : event.key === "Home" ? 0 : event.key === "End" ? element.scrollWidth : null;
    if (left === null) return;
    event.preventDefault();
    element.scrollLeft = left;
  };
  // 主題交集桌機要滑時，用鍵盤走到框裡的篇數連結：連結左右各留 FOCUS_RING_ROOM，捲到固定的期刊欄右邊、框的右緣左邊，
  // 焦點框整個看得到（審查 T1）。捲動留白只管整個被蓋住的：一半被蓋住的格子瀏覽器當成看得到、不捲（打開捲到最右之後，
  // 左邊那一格常常這樣；epic-9e 在 chromium 實測），右邊也只捲到連結本身。
  // 只管鍵盤（:focus-visible）：滑鼠按下去就捲的話，放開時指標下面換了別的東西，點不到。手機與放得下時不掛（審查 T7）。
  const onCellFocus = (event: FocusEvent<HTMLDivElement>) => {
    const element = event.currentTarget;
    const target = event.target;
    if (target === element || !target.matches(":focus-visible")) return;
    const frame = element.getBoundingClientRect();
    const box = target.getBoundingClientRect();
    const hidden = frame.left + SWIPE_JOURNAL_COLUMN + FOCUS_RING_ROOM - box.left;
    const past = box.right + FOCUS_RING_ROOM - (frame.left + element.clientWidth);
    if (hidden > 0) element.scrollLeft -= hidden;
    else if (past > 0) element.scrollLeft += past;
  };
  // 期刊欄固定在左邊（蓋住捲出去的格子）只在真的要滑時：放得下時沒有東西會捲到它下面，不固定、不疊在上面，
  // 最早那一年的焦點框伸進期刊欄的右內距也看得到（審查 T1）。底色和頁面一樣，看得到的樣子不變。
  const covering = phone || overflow;
  const stick = swipe ? `self-stretch border-r border-hairline ${covering ? "sticky left-[0px] z-[2] bg-background" : ""}` : "";
  const pad = swipe ? "pr-[8px]" : "";
  const name = (key: string) => view.allJournals.find((journal) => journal.key === key)?.name ?? key;
  const table = (
    // 名稱用標題與「展開各期刊」兩段看得到的字（和放大後的表格分得出來；審查 P15）。
    <div role="table" aria-labelledby={labelledBy} data-trend-table="journals" className={`border-b border-hairline ${swipe ? "w-max" : ""}`}>
      <div role="row" className={`grid items-end pb-[10px] ${gap}`} style={grid}>
        {/* 左上角看不到字，給報讀器的名稱「期刊」（審查 P15）。 */}
        <div role="columnheader" aria-label={t("trend.journals.head")} className={stick} />
        {years.map((year, index) => (
          <div role="columnheader" key={year} className={`text-right leading-130 whitespace-nowrap ${pad}`}>
            <Mono className={`text-s12 ${index === current ? "text-text-secondary" : "text-text-tertiary"}`}>{year}</Mono>
            {index === current ? (
              <div>
                <Mono className={`${PARTIAL_TEXT} text-text-secondary`}>{t("trend.axis.partial", { date: view.partial })}</Mono>
              </div>
            ) : null}
          </div>
        ))}
      </div>
      {rows.map((row) => (
        <div role="row" key={row.journal} data-journal={row.journal} className={`grid items-start border-t border-hairline ${gap}`} style={grid}>
          <div role="rowheader" className={`min-w-[0px] py-[10px] pr-[12px] ${stick}`}>
            <Mono className="text-s12 text-text-reading">{journalAbbreviation(row.journal)}</Mono>
            <div
              title={name(row.journal)}
              className={`mt-[2px] text-s11 leading-140 text-text-tertiary ${swipe ? "line-clamp-2 break-words" : "truncate"}`}
            >
              {name(row.journal)}
            </div>
          </div>
          {row.series.points.map((point, index) => (
            <div role="cell" key={point.year} className={`py-[10px] text-right leading-140 whitespace-nowrap ${pad}`}>
              <JournalCell view={view} row={row} point={point} index={index} current={index === current} topics={subject.topics} />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
  return (
    <div data-trend-journals className="mt-[20px]">
      <div className="mb-[14px] flex flex-wrap gap-x-[28px] gap-y-[6px] text-s13 leading-160 text-text-secondary">
        {count ? null : <span>{t("trend.journals.legendShare")}</span>}
        <span>{t("trend.journals.legendEmpty")}</span>
        {anyLow ? (
          <span className="inline-flex items-center gap-[8px]">
            <span aria-hidden="true" className="box-border size-[6px] rounded-full border border-text-secondary" />
            {t("trend.journals.legendLow")}
          </span>
        ) : null}
      </div>
      {swipe ? (
        <>
          {phone || overflow ? <p className="mb-[8px] text-s12 leading-160 text-text-tertiary">{t("trend.table.swipe")}</p> : null}
          {/* 桌機要滑時：框可以聚焦（名稱同表格：標題與「展開各期刊」）、顯示捲軸。手機照 PR 1（捲軸藏起來、框不另外聚焦）。
              捲動留白左邊 108 是期刊欄寬（SWIPE_JOURNAL_COLUMN，gridTemplateColumns 的第一欄；Tailwind 的類別要寫死）。 */}
          <div
            ref={scrollRef}
            data-trend-scroll
            tabIndex={focusable ? 0 : undefined}
            role={focusable ? "region" : undefined}
            aria-labelledby={focusable ? labelledBy : undefined}
            onKeyDown={focusable ? onScrollKey : undefined}
            onFocus={focusable ? onCellFocus : undefined}
            className={`overflow-x-auto scroll-pl-[108px] ${phone ? "[scrollbar-width:none] [&::-webkit-scrollbar]:hidden" : ""}`}
          >
            {table}
          </div>
        </>
      ) : (
        table
      )}
    </div>
  );
}

function JournalCell({
  view,
  row,
  point,
  index,
  current,
  topics,
}: {
  view: TrendView;
  row: JournalTrend;
  point: TrendPoint;
  index: number;
  current: boolean;
  topics: readonly string[];
}) {
  const { t } = useTranslation("trend");
  if (point.total === 0) return <Mono className="text-s12 text-text-tertiary">{MISSING}</Mono>;
  const low = row.coverage.cells[index]?.low === true;
  const mark = low ? (
    <span role="img" aria-label={t("trend.journals.low")} className="mr-[5px] box-border inline-block size-[6px] rounded-full border border-text-secondary align-[1px]" />
  ) : null;
  if (point.count === 0) {
    return (
      <>
        {mark}
        <Mono className="text-s12 text-text-tertiary">0</Mono>
      </>
    );
  }
  const color = current ? "text-text-secondary" : "text-text-reading";
  const target = countTarget(view, point.year, topics, [row.journal]);
  if (view.count) {
    // 小圈放進連結裡（照原本的行內對齊）：連結的盒子往左撐到 44，小圈在外面會被推開。
    return view.link(
      target,
      <>
        {mark}
        <LinkText>{formatCount(point.count)}</LinkText>
      </>,
      `${TREND_CELL_LINK_CLASS} -my-[14px] py-[14px] font-mono text-s12 tracking-002 ${color}`,
    );
  }
  const [number] = splitPercent(shareText(point.share));
  return (
    <>
      {mark}
      <Mono className={`text-s12 ${color}`}>{number}</Mono>
      <div className="mt-[1px]">{view.link(target, <LinkText>{formatCount(point.count)}</LinkText>, `${TREND_CELL_LINK_CLASS} -my-[15px] py-[15px] font-mono text-s11 tracking-002 text-text-secondary`)}</div>
    </>
  );
}
