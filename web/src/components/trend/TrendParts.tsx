import { Fragment, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { formatCount, splitTemplate } from "../../pages/paper-format";
import type { TrendSeries } from "../../stats/trend-types";
import { allSelected, lastIndexes, type TrendView } from "./trend-view";
import { TipParagraph, TrendTip, type TipReach } from "./trend-ui";

// 趨勢頁幾個區塊共用的說明：「成長怎麼算」、原始篇數的圖例行與「為什麼要對照」（EXPERIENCE 畫面 5「對照」）、
// 句子裡的篇數連結。

/**
 * 「成長怎麼算」（排序行後面的說明圖示）：照當年度的狀態三種寫法；兩組年份裡有空年時，每個空年多一句
 * 「2021 年沒有論文，不算進平均」（State Patterns「某一年沒有論文」；兩個以上時一年一句，見 impl1-decisions）。
 */
export function GrowthTip({ view, reach }: { view: TrendView; reach?: TipReach }) {
  const { t } = useTranslation("trend");
  const entry = view.model.topics[0];
  if (entry === undefined) return null;
  const { later, earlier } = entry.growth;
  const { currentYear, currentYearStatus, asOfDate } = view.model.years;
  const [, month, day] = asOfDate.split("-");
  const values = {
    window: later.years.length,
    laterFrom: later.years[0],
    laterTo: later.years[later.years.length - 1],
    earlierFrom: earlier.years[0],
    earlierTo: earlier.years[earlier.years.length - 1],
    year: currentYear,
    month: Number(month),
    day: Number(day),
  };
  const main =
    currentYearStatus === "included"
      ? t("trend.growth.tipIncluded", values)
      : currentYearStatus === "before_cutoff"
        ? t("trend.growth.tipBeforeCutoff", values)
        : t("trend.growth.tipCurrentEmpty", values);
  const skipped = [...earlier.years, ...later.years].filter((year) => !earlier.usedYears.includes(year) && !later.usedYears.includes(year));
  return (
    <TrendTip label={t("trend.growth.tipLabel")} width={view.phone ? 260 : 300} align={view.phone ? "end" : "start"} reach={reach}>
      <TipParagraph first>{main}</TipParagraph>
      {skipped.map((year) => (
        <TipParagraph key={year}>{t("trend.growth.notAveraged", { years: year })}</TipParagraph>
      ))}
    </TrendTip>
  );
}

/** 原始篇數的圖例小圖（設計稿 REFSW：一根長條加一條橫線）。 */
function ReferenceSwatch() {
  return (
    <svg width="20" height="14" viewBox="0 0 20 14" fill="none" aria-hidden="true" className="shrink-0">
      <rect x="6" y="1" width="8" height="13" opacity={0.92} className="fill-data-white" />
      <path d="M1 6H19" strokeWidth="5" className="stroke-background" />
      <path d="M1 6H19" strokeWidth="2" className="stroke-text-secondary" />
    </svg>
  );
}

/**
 * 原始篇數的圖例行（設計稿 refNote()／refNoteTable()）：圖時「一根長條加一條橫線」＋「占比維持在 2016–2018 的平均時，會有的篇數」，
 * 表格時「對照篇數：……」；後面「為什麼要對照」與說明圖示。最早三年都沒有論文（baseline_all_empty）時改成
 * 「最早三年沒有論文，沒有對照」，不顯示「為什麼要對照」（State Patterns）。
 */
export function ReferenceNote({ view, series, scope, table }: { view: TrendView; series: TrendSeries; scope: "each" | "this"; table: boolean }) {
  const { t } = useTranslation("trend");
  const [from, to] = view.baselineSpan;
  const row = "flex flex-wrap items-center gap-x-[10px] gap-y-[4px] text-s13 leading-160 text-text-secondary";
  if (series.baselineReason !== null) {
    return (
      <div data-trend-reference className={row}>
        <span>{t("trend.ref.none")}</span>
      </div>
    );
  }
  return (
    <div data-trend-reference className={row}>
      {table ? null : <ReferenceSwatch />}
      <span>{table ? t("trend.ref.tableLegend", { from, to }) : t("trend.ref.legend", { from, to })}</span>
      <span className={table || !view.phone ? "ml-[8px]" : ""}>
        <WhyTip view={view} series={series} scope={scope} table={table} />
      </span>
    </div>
  );
}

/** 「為什麼要對照」三段（EXPERIENCE 畫面 5「對照」的換字規則）。 */
function WhyTip({ view, series, scope, table }: { view: TrendView; series: TrendSeries; scope: "each" | "this"; table: boolean }) {
  const { t } = useTranslation("trend");
  const [from, to] = view.baselineSpan;
  const { lastFull } = lastIndexes(view);
  const first = series.points[0];
  const recent = series.points[lastFull];
  const totals = {
    count: view.journals.length,
    firstYear: first?.year,
    firstTotal: formatCount(first?.total ?? 0),
    lastYear: recent?.year,
    lastTotal: formatCount(recent?.total ?? 0),
  };
  const line = table ? t("trend.ref.lineTable", { from, to }) : scope === "each" ? t("trend.ref.lineEach", { from, to }) : t("trend.ref.lineThis", { from, to });
  const skipped: number[] = [];
  for (let year = from; year <= to; year += 1) if (year < view.model.years.currentYear && !series.baselineYears.includes(year)) skipped.push(year);
  return (
    <span className="inline-flex items-center gap-[4px] whitespace-nowrap">
      <span>{t("trend.ref.why")}</span>
      {/* 總覽的圖例行下面緊接著小圖的按鈕：可點範圍往上撐（審查 P4）。 */}
      <TrendTip label={t("trend.ref.why")} width={view.phone ? 280 : 340} reach={scope === "each" ? "up" : "around"}>
        <TipParagraph first>{allSelected(view) ? t("trend.ref.totalsAll", totals) : t("trend.ref.totalsSome", totals)}</TipParagraph>
        <TipParagraph>{line}</TipParagraph>
        <TipParagraph>{table ? t("trend.ref.higherTable") : t("trend.ref.higher")}</TipParagraph>
        {skipped.map((year) => (
          <TipParagraph key={year}>{t("trend.growth.notAveraged", { years: year })}</TipParagraph>
        ))}
      </TrendTip>
    </span>
  );
}

/** 句子裡的一個佔位符：字、連結（null 是不是連結）、不是連結時的樣子（null 是直接接在句子裡，不另外包一層）。 */
export interface SentenceSlot {
  text: string;
  link: ((text: string) => ReactNode) | null;
  className: string | null;
}

/**
 * 句子裡的篇數連結：`{{x}}` 換成連結或一段等寬字；後面緊接「 篇」時把「 篇」也包進去（設計稿 cnt(num(n)+' 篇')）。
 * `unit` 是「篇」（i18n 給，程式裡不寫中文）。
 */
export function sentence(template: string, unit: string, slots: Record<string, SentenceSlot>): ReactNode[] {
  const parts = splitTemplate(template);
  const out: ReactNode[] = [];
  const suffix = ` ${unit}`;
  for (let at = 0; at < parts.length; at += 1) {
    const part = parts[at]!;
    const slot = part.slot === null ? undefined : slots[part.slot];
    if (slot === undefined) {
      out.push(part.text);
      continue;
    }
    const next = parts[at + 1];
    const joined = next !== undefined && next.slot === null && next.text.startsWith(suffix);
    if (joined) parts[at + 1] = { text: next.text.slice(suffix.length), slot: null };
    const text = joined ? slot.text + suffix : slot.text;
    // 連結直接放在句子裡（不再包一層）：和設計稿一樣是句子中間的行內連結。
    out.push(
      slot.link !== null ? (
        <Fragment key={`slot-${at}`}>{slot.link(text)}</Fragment>
      ) : slot.className === null ? (
        text
      ) : (
        <span key={`slot-${at}`} className={slot.className}>
          {text}
        </span>
      ),
    );
  }
  return out;
}
