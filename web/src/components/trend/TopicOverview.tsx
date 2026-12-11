import { useLayoutEffect, useRef, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { formatCount } from "../../pages/paper-format";
import type { TopicTrend } from "../../pages/trend-model";
import { formatPoints } from "../../stats/format";
import { PARTIAL_TEXT, TINY_SIZE, TrendChart } from "./TrendChart";
import { GrowthTip, ReferenceNote } from "./TrendParts";
import {
  MISSING,
  axisTick,
  chartValues,
  countTarget,
  lastIndexes,
  referenceValues,
  shareText,
  sparseIndexes,
  splitPercent,
  type TrendView,
} from "./trend-view";
import { LinkText, Mono, TREND_CELL_LINK_CLASS, TREND_LINK_CLASS, TrendMessage, useWide, useWidth } from "./trend-ui";

// 主題趨勢的總覽（EXPERIENCE 畫面 5「主題趨勢：總覽」；設計稿 trend_v5.js 的 topicTab() 沒有放大時）：
// 說明句、排序行（＋「成長怎麼算」）、原始篇數時的圖例行、六張小圖或總覽表。
// 小圖照成長由多到少排（growthRanking 的順序）；桌機一排 3 張、視窗寬度不到 1200 時 2 張（Kevin 決定斷點用 1200，
// 用 ADR-0010 的 desktop 斷點，量的是視窗寬度、和 TASK 的測試「1199 寬 2 欄、1200 寬 3 欄」一致；設計稿的 1139 不照做），手機 1 張。

export function TopicOverview({
  view,
  table,
  onZoom,
}: {
  view: TrendView;
  table: boolean;
  onZoom: (topic: string) => void;
}) {
  const { t } = useTranslation("trend");
  const { model, count, equal } = view;
  const first = model.topics[0];
  const caption = count ? t("trend.overview.captionCount") : equal ? t("trend.overview.captionEqual") : t("trend.overview.captionPooled");
  const noPapers = first !== undefined && first.pooled.reason === "no_papers";
  return (
    <div data-trend-overview>
      <p className="text-s14 leading-170 tracking-002 text-text-reading">{caption}</p>
      <SortLine view={view} />
      {count && !table && first !== undefined ? (
        <div className="mt-[10px]">
          <ReferenceNote view={view} series={first.pooled} scope="each" table={false} />
        </div>
      ) : null}
      <div className="mt-[24px] split:mt-[32px]">
        {table ? <OverviewTable view={view} onZoom={onZoom} /> : <SmallMultiples view={view} onZoom={onZoom} />}
      </div>
      {noPapers ? <TrendMessage text={t("trend.state.noPapers")} tight /> : null}
    </div>
  );
}

/** 排序行：「照成長排列：2024–2026 的平均占比，比 2021–2023 多幾個百分點」＋「成長怎麼算」。 */
function SortLine({ view }: { view: TrendView }) {
  const { t } = useTranslation("trend");
  const growth = view.model.topics[0]?.growth;
  if (growth === undefined) return null;
  const { later, earlier } = growth;
  const years = {
    laterFrom: later.years[0],
    laterTo: later.years[later.years.length - 1],
    earlierFrom: earlier.years[0],
    earlierTo: earlier.years[earlier.years.length - 1],
  };
  // 說明圖示和句子的最後一個字綁在一起，不會單獨掉到下一行（例：500px 寬的原始篇數，句子剛好排滿一行）。
  const chars = Array.from(view.count ? t("trend.overview.sortCount", years) : t("trend.overview.sortShare", years));
  const last = chars.pop() ?? "";
  return (
    <p className="mt-[6px] text-s13 leading-170 tracking-002 text-text-secondary">
      {chars.join("")}
      <span className="whitespace-nowrap">
        {last}
        <span className="-mt-[4px] -mb-[2px] ml-[6px] inline-flex align-middle">
          <GrowthTip view={view} reach="up" />
        </span>
      </span>
    </p>
  );
}

/** 成長的字（「+6.7」）與顏色：正的用主要文字色，0 與負的用次要文字色；算不出來是「–」。 */
function growthText(entry: TopicTrend): { text: string; positive: boolean } {
  const text = formatPoints(entry.growth.growth) ?? MISSING;
  return { text, positive: text.startsWith("+") };
}

function SmallMultiples({ view, onZoom }: { view: TrendView; onZoom: (topic: string) => void }) {
  const { model, count } = view;
  const values = model.topics.map((entry) => chartValues(count ? entry.pooled : entry.weighted, count));
  const references = model.topics.map((entry) => (count ? referenceValues(entry.pooled) : null));
  // 六張共用縱軸（設計稿：全部的值與對照值一起挑刻度）。
  const all = [...values.flat(), ...references.flatMap((list) => list ?? [])];
  const axis = axisTick(all, count);
  return (
    <div data-trend-grid className="grid grid-cols-1 gap-[36px] split:grid-cols-2 split:gap-x-[48px] split:gap-y-[52px] desktop:grid-cols-3">
      {model.topics.map((entry, at) => (
        <SmallCard key={entry.key} view={view} entry={entry} values={values[at]!} references={references[at]!} axis={axis} onZoom={onZoom} />
      ))}
    </div>
  );
}

function SmallCard({
  view,
  entry,
  values,
  references,
  axis,
  onZoom,
}: {
  view: TrendView;
  entry: TopicTrend;
  values: (number | null)[];
  references: (number | null)[] | null;
  axis: ReturnType<typeof axisTick>;
  onZoom: (topic: string) => void;
}) {
  const { t } = useTranslation("trend");
  const { model, count, phone } = view;
  const name = view.topicName(entry.key);
  const growth = growthText(entry);
  const { lastFull } = lastIndexes(view);
  const point = (count ? entry.pooled : entry.weighted).points[lastFull];
  const year = model.years.years[lastFull]!;
  const [chartRef, width] = useWidth<HTMLDivElement>();
  const height = phone ? 162 : 168;
  let value: ReactNode;
  if (point === undefined || point.share === null) {
    value = <Mono className="text-s13 text-text-tertiary">{MISSING}</Mono>;
  } else if (!count) {
    value = <Mono className="text-s13 text-text-reading">{shareText(point.share)}</Mono>;
  } else if (point.count === 0) {
    value = <Mono className="text-s13 text-text-tertiary">{t("trend.card.papers", { count: "0" })}</Mono>;
  } else {
    value = view.link(
      countTarget(view, year, [entry.key]),
      <LinkText>{t("trend.card.papers", { count: formatCount(point.count) })}</LinkText>,
      // 高度：上 2px、下 24px（和上面的按鈕在兩行中間分開，不重疊；審查 P4）。下緣伸進圖上面的留白（圖點了也是放大）。
      `${TREND_LINK_CLASS} -mt-[2px] pt-[2px] -mb-[24px] pb-[24px] font-mono text-s13 tracking-002 text-text-reading`,
    );
  }
  return (
    <div data-trend-card={entry.key} className="group/card min-w-[0px]">
      {/* 按鈕本身至少 44 高（ADR-0037）：上 20px、下 2px 內距、同樣大小的負外距抵掉，看得到的那一行位置不變。
          下面隔 4px 是篇數連結（原始篇數時），在兩行中間分開，不重疊（審查 P4）。 */}
      <button
        type="button"
        data-zoom
        onClick={() => onZoom(entry.key)}
        className="peer -mt-[20px] -mb-[2px] block min-h-tap-target w-full cursor-pointer bg-transparent px-[0px] pt-[20px] pb-[2px] text-left"
      >
        <span className="flex items-baseline justify-between gap-[12px]">
          <span className="text-s16 leading-normal tracking-002 text-text-primary">
            <span className="decoration-1 underline-offset-[5px] group-has-[[data-zoom]:hover]/card:underline group-has-[[data-zoom]:focus-visible]/card:underline">
              {name}
            </span>
            <span
              aria-hidden="true"
              className="pl-[8px] text-text-tertiary transition-[color] duration-200 group-has-[[data-zoom]:hover]/card:text-text-primary group-has-[[data-zoom]:focus-visible]/card:text-text-primary"
            >
              ›
            </span>
          </span>
          <span className="whitespace-nowrap">
            <Mono className={`text-s13 ${growth.positive ? "text-text-primary" : "text-text-secondary"}`}>{growth.text}</Mono>
            <span className="pl-[5px] text-s12 text-text-tertiary">{t("trend.growth.unit")}</span>
          </span>
        </span>
        {/* 按鈕的名稱用看得到的字（主題、成長），後面補「放大看」只給報讀器（axe label-content-name-mismatch）。 */}
        <span className="sr-only">{t("trend.card.zoomHint")}</span>
      </button>
      <div className="mt-[4px] flex items-baseline gap-[8px] leading-normal">
        <Mono className="text-s12 text-text-tertiary">{year}</Mono>
        {value}
      </div>
      {/* 圖點了一樣放大（設計稿 .sm.smc）；鍵盤用上面的按鈕，圖不另外聚焦。 */}
      <div ref={chartRef} data-zoom onClick={() => onZoom(entry.key)} className="mt-[12px] cursor-pointer" style={{ minHeight: height }}>
        {width > 0 ? (
          <TrendChart
            box={{ width, height, left: 38, right: 16, top: 8, bottom: 40 }}
            years={model.years.years}
            bars={count}
            values={values}
            references={references}
            tick={axis.tick}
            labels={{ half: axis.half, top: axis.top, partial: t("trend.axis.partial", { date: view.partial }), reference: null }}
            yearIndexes={sparseIndexes(model.years.years.length)}
            short={false}
            small
            selected={null}
            name={count ? t("trend.card.chartCount", { topic: name }) : t("trend.card.chartShare", { topic: name })}
          />
        ) : null}
      </div>
    </div>
  );
}

/**
 * 總覽表（設計稿 overTable()）：一列一個主題、一欄一年，最後一欄是成長；最下面一列「全部論文」「（篇）」，上面一條比較亮的線。
 * 當年度那一欄左邊一條直的虛線，欄頭兩行「2026」「到 11/12」。手機：主題名稱固定在左邊、年份左右滑，一打開捲到最右邊。
 */
function OverviewTable({ view, onZoom }: { view: TrendView; onZoom: (topic: string) => void }) {
  const { t } = useTranslation("trend");
  const { model, count, phone } = view;
  const wide = useWide();
  const years = model.years.years;
  const { current } = lastIndexes(view);
  const scrollRef = useRef<HTMLDivElement>(null);
  // 一打開（或換成手機的版面）時捲到最右邊；之後重畫不動，使用者滑過去的位置留著（審查 P6）。
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element !== null) element.scrollLeft = element.scrollWidth;
  }, [phone]);
  // 900–1199（審查 P13）：主題欄最少 112、成長欄 84、當年度那一欄 1.3 倍寬、格子右邊留 8、虛線離左邊 2（同手機），
  // 「到 11/12」與格子的字不會跨過虛線或壓到前一年；1200 以上照設計稿。
  const earlier = years.length > 1 ? `repeat(${years.length - 1}, minmax(0, 1fr)) ` : "";
  const columns: CSSProperties = {
    gridTemplateColumns: phone
      ? `112px ${years.length > 1 ? `repeat(${years.length - 1}, 54px) ` : ""}62px 76px`
      : wide
        ? `minmax(148px, 1.7fr) repeat(${years.length}, minmax(0, 1fr)) 108px`
        : `minmax(112px, 1.4fr) ${earlier}minmax(0, 1.3fr) 84px`,
  };
  const size = phone ? "text-s12" : "text-s13";
  const pad = wide && !phone ? "pr-[12px]" : "pr-[8px]";
  const stick = phone ? "sticky left-[0px] z-[2] border-r border-hairline bg-background" : "";
  const dash = (index: number) =>
    index === current ? (
      <span aria-hidden="true" className={`absolute top-[0px] bottom-[0px] border-l border-dashed border-border ${wide && !phone ? "left-[9px]" : "left-[2px]"}`} />
    ) : null;
  const cell = `relative flex items-center justify-end self-stretch ${pad}`;
  const totals = model.topics[0]?.pooled.points ?? [];
  const twoLines = (a: string, b: string | null) => (
    <span className="flex flex-col items-end leading-135 whitespace-nowrap">
      <Mono className="text-s12 text-text-secondary">{a}</Mono>
      {b === null ? null : <Mono className={`${PARTIAL_TEXT} text-text-secondary`}>{b}</Mono>}
    </span>
  );
  const body = (
    <div
      role="table"
      aria-label={count ? t("trend.table.nameCount") : t("trend.table.nameShare")}
      data-trend-table="overview"
      className={`border-b border-hairline ${phone ? "w-max" : ""}`}
    >
      <div role="row" className="grid items-end" style={columns}>
        <div role="columnheader" className={`flex items-end self-stretch pb-[10px] ${stick}`}>
          <Mono className="text-s12 text-text-secondary">{t("trend.table.topic")}</Mono>
        </div>
        {years.map((year, index) => (
          <div role="columnheader" key={year} className={`${cell} items-end pb-[10px]`}>
            {dash(index)}
            {twoLines(String(year), index === current ? t("trend.axis.partial", { date: view.partial }) : null)}
          </div>
        ))}
        <div role="columnheader" className="flex items-end justify-end pb-[10px]">
          {twoLines(count ? t("trend.table.shareGrowth") : t("trend.table.growth"), t("trend.growth.unit"))}
        </div>
      </div>
      {model.topics.map((entry) => {
        const name = view.topicName(entry.key);
        const series = count ? entry.pooled : entry.weighted;
        const growth = growthText(entry);
        return (
          <div role="row" key={entry.key} data-topic={entry.key} className="grid min-h-[47px] items-center border-t border-hairline" style={columns}>
            <div role="rowheader" className={`flex items-center self-stretch ${stick}`}>
              <button
                type="button"
                aria-label={t("trend.card.zoom", { topic: name })}
                onClick={() => onZoom(entry.key)}
                className={`group min-h-tap-target min-w-tap-target cursor-pointer bg-transparent p-[0px] text-left leading-140 tracking-002 whitespace-nowrap text-text-primary ${phone ? "text-s13" : "text-s14"}`}
              >
                <span className="decoration-1 underline-offset-[5px] group-hover:underline group-focus-visible:underline">{name}</span>
                <span
                  aria-hidden="true"
                  className={`text-text-tertiary transition-[color] duration-200 group-hover:text-text-primary group-focus-visible:text-text-primary ${phone ? "pl-[5px]" : "pl-[8px]"}`}
                >
                  ›
                </span>
              </button>
            </div>
            {series.points.map((point, index) => (
              <div role="cell" key={point.year} className={cell}>
                {dash(index)}
                <OverviewCell view={view} topic={entry.key} point={point} current={index === current} size={size} />
              </div>
            ))}
            <div role="cell" className="text-right">
              <Mono className={`text-s13 ${growth.positive ? "text-text-primary" : "text-text-secondary"}`}>{growth.text}</Mono>
            </div>
          </div>
        );
      })}
      <div role="row" className="grid min-h-[47px] items-center border-t border-border" style={columns}>
        <div role="rowheader" className={`flex items-center self-stretch tracking-002 text-text-secondary ${phone ? "text-s13" : "text-s14"} ${stick}`}>
          {t("trend.table.allPapers")}
          <span className="text-text-tertiary">{t("trend.table.papersUnit")}</span>
        </div>
        {totals.map((point, index) => (
          <div role="cell" key={point.year} className={cell}>
            {dash(index)}
            {point.total === 0 ? (
              <Mono className={`${size} text-text-tertiary`}>0</Mono>
            ) : (
              view.link(countTarget(view, point.year, []), <LinkText>{formatCount(point.total)}</LinkText>, `${TREND_CELL_LINK_CLASS} -my-[14px] py-[14px] font-mono ${size} tracking-002 text-text-secondary`)
            )}
          </div>
        ))}
        <div role="cell" />
      </div>
    </div>
  );
  if (!phone) return body;
  return (
    <>
      <p className="mb-[8px] text-s12 leading-160 text-text-tertiary">{t("trend.table.swipe")}</p>
      <div ref={scrollRef} data-trend-scroll className="overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {body}
      </div>
    </>
  );
}

function OverviewCell({
  view,
  topic,
  point,
  current,
  size,
}: {
  view: TrendView;
  topic: string;
  point: TopicTrend["pooled"]["points"][number];
  current: boolean;
  size: string;
}) {
  if (point.share === null) return <Mono className={`${size} text-text-tertiary`}>{MISSING}</Mono>;
  const color = current ? "text-text-secondary" : "text-text-reading";
  if (view.count) {
    if (point.count === 0) return <Mono className={`${size} text-text-tertiary`}>0</Mono>;
    return view.link(countTarget(view, point.year, [topic]), <LinkText>{formatCount(point.count)}</LinkText>, `${TREND_CELL_LINK_CLASS} -my-[14px] py-[14px] font-mono ${size} tracking-002 ${color}`);
  }
  const [number, percent] = splitPercent(shareText(point.share));
  return (
    <span>
      <Mono className={`${size} ${color}`}>{number}</Mono>
      {/* 小一號的「%」：設計稿是數字的字級減 2、最小 11（桌機 11、手機 11；設計稿 2026-12-12 改成 11px（epic-9d 決定 1，Kevin 決定 B），見 TrendChart 的 TINY_SIZE）。 */}
      <span className={`font-mono tracking-0 text-text-tertiary ${view.phone ? TINY_SIZE : "text-s11"}`}>{percent}</span>
    </span>
  );
}
