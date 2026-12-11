import { Popover } from "@base-ui/react/popover";
import { useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { journalAbbreviation } from "../../pages/CoveragePage";
import { formatCount } from "../../pages/paper-format";
import { journalTrends, type JournalTrend, type TopicTrend } from "../../pages/trend-model";
import { formatBaselineCount, formatPercent } from "../../stats/format";
import type { CubeRow, TrendParams } from "../../generated/model";
import type { TrendPoint } from "../../stats/trend-types";
import { Caret } from "../search/parts";
import { chartScale, type ChartBox } from "./chart-geometry";
import { PARTIAL_TEXT, TrendChart } from "./TrendChart";
import { ReferenceNote, sentence } from "./TrendParts";
import {
  MISSING,
  axisTick,
  chartValues,
  countTarget,
  everyIndex,
  lastIndexes,
  referenceValues,
  shareText,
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
  TrendMessage,
  useWidth,
} from "./trend-ui";

// 放大看一個主題（EXPERIENCE 畫面 5「主題趨勢：放大看一個主題」；設計稿 trend_v5.js 的 focusBlock()）：
// 上面一列「← 六個主題」與六個主題名稱（手機是標題的下拉按鈕）、標題與讀數、主圖或表格、原始篇數的圖例行、「展開各期刊」。
// 主圖的資料點與長條不是連結（Kevin 決定）：主圖本身可以聚焦（「AI／資料分析，左右鍵換年份」），左右鍵換年份、讀數跟著換；
// 滑鼠滑到哪一年讀數就換哪一年，離開圖回到最近一個完整年度；手機點或拖圖上任何位置選最近的那一年（不會回去）。

export interface FocusData {
  rows: readonly CubeRow[];
  params: TrendParams;
  asOf: string;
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
  const { model, count, phone } = view;
  const entry = model.topics.find((item) => item.key === topic) ?? model.topics[0]!;
  const name = view.topicName(entry.key);
  const { lastFull } = lastIndexes(view);
  // 讀數對著的那一年：換主題就回到最近一個完整年度（記住是哪個主題的）。
  const [hover, setHover] = useState<{ topic: string; index: number } | null>(null);
  const selected = hover !== null && hover.topic === entry.key ? hover.index : lastFull;
  const noPapers = entry.pooled.reason === "no_papers";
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
            <TopicTitleMenu view={view} current={entry.key} onTopic={onTopic} />
          </div>
          {table ? null : <Readout view={view} entry={entry} index={selected} />}
        </>
      ) : (
        <div className="mt-[18px] flex items-end justify-between gap-[24px]">
          <div className="min-w-[0px]">
            <h2 className={TITLE_CLASS}>{name}</h2>
          </div>
          {table ? null : <Readout view={view} entry={entry} index={selected} />}
        </div>
      )}
      {table ? (
        <>
          <div className="mt-[24px] max-w-[820px]">
            <DetailTable view={view} entry={entry} />
          </div>
          {count ? (
            <div className="mt-[16px] split:mt-[18px]">
              <ReferenceNote view={view} series={entry.pooled} scope="this" table />
            </div>
          ) : null}
        </>
      ) : (
        <>
          <MainChart view={view} entry={entry} name={name} selected={selected} onSelect={(index) => setHover(index === null ? null : { topic: entry.key, index })} />
          {count ? (
            <div className="mt-[16px] split:mt-[18px]">
              <ReferenceNote view={view} series={entry.pooled} scope="this" table={false} />
            </div>
          ) : null}
        </>
      )}
      {noPapers ? <TrendMessage text={t("trend.state.noPapers")} tight /> : null}
      <div className="mt-[18px] flex flex-wrap gap-x-[28px] gap-y-[4px]">
        <button
          type="button"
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
      {byJournal ? <JournalsTable view={view} data={data} topic={entry.key} /> : null}
    </div>
  );
}

/** 標題（設計稿 H2S：宋體 300、28px（手機 24）、行高 1.35、字距 0.04em）。 */
const TITLE_CLASS = "m-[0px] font-title-zh text-section-title-zh text-s24 leading-135 tracking-004 text-text-primary split:text-s28";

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
function TopicTitleMenu({ view, current, onTopic }: { view: TrendView; current: string; onTopic: (topic: string) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <h2 className="m-[0px]">
        <Popover.Trigger className="inline-flex min-h-tap-target cursor-pointer items-center gap-[12px] bg-transparent p-[0px] text-left text-text-secondary">
          <span className={TITLE_CLASS}>{view.topicName(current)}</span>
          <Caret />
        </Popover.Trigger>
      </h2>
      <Popover.Portal>
        <Popover.Positioner side="bottom" align="start" sideOffset={4} collisionAvoidance={{ side: "none", fallbackAxisSide: "none" }} className="z-10">
          <Popover.Popup className="box-border w-[260px] max-w-[calc(100vw-40px)] border border-border bg-background py-2 transition-[opacity,transform] duration-200 data-[ending-style]:-translate-y-1 data-[ending-style]:opacity-0 data-[starting-style]:-translate-y-1 data-[starting-style]:opacity-0">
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
 * 換年份時報讀器唸新的讀數（aria-live）。
 */
function Readout({ view, entry, index }: { view: TrendView; entry: TopicTrend; index: number }) {
  const { t } = useTranslation("trend");
  const { count, equal, phone } = view;
  const { current } = lastIndexes(view);
  const pooled = entry.pooled.points[index]!;
  const weighted = entry.weighted.points[index]!;
  const yearText = index === current ? t("trend.readout.partialYear", { year: pooled.year, date: view.partial }) : String(pooled.year);
  const unit = t("trend.readout.unit");
  const big = "font-mono text-s24 leading-100 tracking-n001 text-text-primary split:text-s28";
  const small = "font-mono tracking-002 text-text-reading";
  // 0 篇不是連結：等寬字、字色跟著這一行（設計稿 L(0)）。
  const zero = "font-mono tracking-002";
  const link = (topic: string | null) => (text: string) => view.link(countTarget(view, pooled.year, topic), text, `${TREND_LINK_CLASS} -my-[13px] py-[13px] ${small}`);
  let first: ReactNode;
  let second: ReactNode = null;
  if (pooled.share === null) {
    first = <span className="text-s14 tracking-002 text-text-secondary">{t("trend.readout.emptyYear")}</span>;
  } else if (count) {
    first = (
      <span>
        {pooled.count === 0 ? (
          <span className={big}>0</span>
        ) : (
          view.link(countTarget(view, pooled.year, entry.key), <LinkText>{formatCount(pooled.count)}</LinkText>, `${TREND_BIG_LINK_CLASS} ${big}`)
        )}
        <span className="pl-[6px] font-body text-s14 tracking-0 text-text-secondary">{unit}</span>
      </span>
    );
    second = sentence(t("trend.readout.countLine"), unit, {
      total: { text: formatCount(pooled.total), link: pooled.total === 0 ? null : link(null), className: small },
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
    second = sentence(t("trend.readout.shareLine"), unit, {
      count: { text: formatCount(pooled.count), link: pooled.count === 0 ? null : link(entry.key), className: zero },
      total: { text: formatCount(pooled.total), link: pooled.total === 0 ? null : link(null), className: zero },
    });
  }
  return (
    <div
      data-trend-readout
      aria-live="polite"
      className={`flex flex-col ${phone ? "mt-[10px] gap-[6px]" : "items-end gap-[12px] whitespace-nowrap desktop:gap-[8px]"}`}
    >
      <div className="flex items-baseline gap-[14px]">
        <Mono className="text-s13 text-accent-gold">{yearText}</Mono>
        {first}
      </div>
      {second === null ? null : <div className="text-s13 leading-150 tracking-002 text-text-secondary">{second}</div>}
    </div>
  );
}

/** 主圖（設計稿 bigChart()）：桌機 392 高、手機 252 高；原始篇數時桌機右邊留 98 寫線尾兩行字。 */
function MainChart({
  view,
  entry,
  name,
  selected,
  onSelect,
}: {
  view: TrendView;
  entry: TopicTrend;
  name: string;
  selected: number;
  onSelect: (index: number | null) => void;
}) {
  const { t } = useTranslation("trend");
  const { model, count, phone } = view;
  const [ref, width] = useWidth<HTMLDivElement>();
  const series = count ? entry.pooled : entry.weighted;
  const values = chartValues(series, count);
  const references = count ? referenceValues(entry.pooled) : null;
  const axis = axisTick([...values, ...(references ?? [])], count);
  const years = model.years.years;
  const labelled = !phone && count;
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
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    onSelect(Math.max(0, Math.min(years.length - 1, selected + (event.key === "ArrowLeft" ? -1 : 1))));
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
        onPointerDown={(event) => {
          pressed.current = true;
          const index = indexAt(event);
          if (index !== null) onSelect(index);
        }}
        onPointerUp={() => {
          pressed.current = false;
        }}
        onPointerMove={(event) => {
          if (event.pointerType !== "mouse" && !pressed.current) return;
          const index = indexAt(event);
          if (index !== null) onSelect(index);
        }}
        onPointerLeave={(event) => {
          pressed.current = false;
          if (event.pointerType === "mouse") onSelect(null);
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
function DetailTable({ view, entry }: { view: TrendView; entry: TopicTrend }) {
  const { t } = useTranslation("trend");
  const { model, count, equal, phone } = view;
  const { current } = lastIndexes(view);
  const shareHead = equal ? (phone ? t("trend.detail.equalShareShort") : t("trend.detail.equalShare")) : t("trend.detail.share");
  const totalHead = phone ? t("trend.detail.allShort") : t("trend.detail.allPapers");
  type Column = { head: string; cell: (point: TrendPoint, weighted: TrendPoint, index: number) => ReactNode };
  const mono = (text: string, color: string) => <Mono className={`text-s13 ${color}`}>{text}</Mono>;
  const linkCell = (value: number, year: number, topic: string | null) =>
    value === 0 ? mono("0", "text-text-tertiary") : view.link(countTarget(view, year, topic), <LinkText>{formatCount(value)}</LinkText>, `${TREND_CELL_LINK_CLASS} -my-[14px] py-[14px] font-mono text-s13 tracking-004 text-text-primary`);
  const papers: Column = { head: t("trend.detail.papers"), cell: (point) => linkCell(point.count, point.year, entry.key) };
  const total: Column = { head: totalHead, cell: (point) => linkCell(point.total, point.year, null) };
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
  const columns: Column[] = count ? (phone ? [papers, baseline, total] : [papers, baseline, share, total, abstracts]) : phone ? [share, papers, total] : [share, papers, total, abstracts];
  const grid: CSSProperties = { gridTemplateColumns: `${phone ? "64px" : "132px"} repeat(${columns.length}, 1fr)` };
  const head = (text: string, left = false) => (
    <div role="columnheader" className={left ? "text-left" : "text-right"}>
      <Mono className="text-s12 text-text-tertiary">{text}</Mono>
    </div>
  );
  return (
    <div role="table" aria-label={view.topicName(entry.key)} data-trend-table="detail" className="border-b border-hairline">
      <div role="row" className="grid gap-x-[16px] pb-[10px]" style={grid}>
        {head(t("trend.detail.year"), true)}
        {columns.map((column) => (
          <div key={column.head} className="contents">
            {head(column.head)}
          </div>
        ))}
      </div>
      {entry.pooled.points.map((point, index) => (
        <div role="row" key={point.year} className="grid items-baseline gap-x-[16px] border-t border-hairline py-[11px]" style={grid}>
          <div role="rowheader">
            <YearCell view={view} year={point.year} current={index === current} />
          </div>
          {columns.map((column) => (
            <div role="cell" key={column.head} className="text-right">
              {column.cell(point, entry.weighted.points[index]!, index)}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

/**
 * 展開各期刊（設計稿 journalsTable()）：每本選的期刊一列（縮寫與全名），每一年一格。占比時兩行（上面占比、下面篇數連結），
 * 原始篇數一行篇數連結；那本期刊那一年有論文但這個主題 0 篇寫暗一階的「0」，那一年沒有論文寫「–」；
 * 有摘要不到一半的格子前面一個空心小圈（次要文字色）。手機：期刊固定在左邊、年份左右滑，一打開捲到最右邊。
 */
function JournalsTable({ view, data, topic }: { view: TrendView; data: FocusData; topic: string }) {
  const { t } = useTranslation("trend");
  const { model, count, phone } = view;
  const years = model.years.years;
  const { current } = lastIndexes(view);
  const rows = journalTrends({ rows: data.rows, params: data.params, asOf: data.asOf, journals: view.journals }, topic);
  const scrollRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element !== null) element.scrollLeft = element.scrollWidth;
  });
  if (rows === null) return null;
  const anyLow = rows.some((row) => row.coverage.cells.some((cell) => cell.low));
  const grid: CSSProperties = {
    gridTemplateColumns: phone ? `108px repeat(${years.length - 1}, 58px) 64px` : `300px repeat(${years.length}, minmax(0, 1fr))`,
  };
  const gap = phone ? "" : "gap-x-[8px]";
  const stick = phone ? "sticky left-[0px] z-[2] self-stretch border-r border-hairline bg-background" : "";
  const pad = phone ? "pr-[8px]" : "";
  const name = (key: string) => view.allJournals.find((journal) => journal.key === key)?.name ?? key;
  const table = (
    <div role="table" aria-label={view.topicName(topic)} data-trend-table="journals" className={`border-b border-hairline ${phone ? "w-max" : ""}`}>
      <div role="row" className={`grid items-end pb-[10px] ${gap}`} style={grid}>
        <div role="columnheader" className={stick} />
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
              className={`mt-[2px] text-s11 leading-140 text-text-tertiary ${phone ? "line-clamp-2 break-words" : "truncate"}`}
            >
              {name(row.journal)}
            </div>
          </div>
          {row.series.points.map((point, index) => (
            <div role="cell" key={point.year} className={`py-[10px] text-right leading-140 whitespace-nowrap ${pad}`}>
              <JournalCell view={view} row={row} point={point} index={index} current={index === current} topic={topic} />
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
      {phone ? (
        <>
          <p className="mb-[8px] text-s12 leading-160 text-text-tertiary">{t("trend.table.swipe")}</p>
          <div ref={scrollRef} data-trend-scroll className="overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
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
  topic,
}: {
  view: TrendView;
  row: JournalTrend;
  point: TrendPoint;
  index: number;
  current: boolean;
  topic: string;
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
  const target = countTarget(view, point.year, topic, [row.journal]);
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
