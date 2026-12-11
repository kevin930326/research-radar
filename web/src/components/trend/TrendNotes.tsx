import { useTranslation } from "react-i18next";

import { formatCount } from "../../pages/paper-format";
import { formatPercent } from "../../stats/format";
import { NoticeIcon } from "../search/parts";
import { MISSING, lastIndexes, type TrendView } from "./trend-view";

// 頁尾說明（EXPERIENCE 畫面 5「頁尾說明」；設計稿 trend_v5.js 的 noteLines()）：圖的下面固定幾行，一直看得到。
// 1. 未滿一年的那一行（三種寫法；爆紅關鍵字 Epic 12 之前沒有，後兩句只寫到「不列入成長排名」）。
// 2. 有出版年比當年度晚的論文時「另有 N 篇出版年是 2027，還沒列入」（laterPapers；0 篇不顯示）。
// 3. 警語列（前面一個說明圖示）。
// 4. 「這裡只列 19 個主題裡的 6 個……」（axisTotals）。
// 5. 「沒有摘要的論文只靠標題分主題……有摘要的比例：2016 年 53%、2025 年 79%」（coverageByYear；算不出來寫「–」）。

export function TrendNotes({ view, topicCount }: { view: TrendView; topicCount: number }) {
  const { t } = useTranslation("trend");
  const { model } = view;
  const { currentYear, currentYearStatus, asOfDate, years } = model.years;
  const [, month, day] = asOfDate.split("-");
  const date = { year: currentYear, month: Number(month), day: Number(day) };
  const partial =
    currentYearStatus === "included"
      ? t("trend.notes.partialIncluded", date)
      : currentYearStatus === "before_cutoff"
        ? t("trend.notes.partialBeforeCutoff", date)
        : t("trend.notes.partialCurrentEmpty", date);
  const { later, axis, coverage } = model;
  const { lastFull } = lastIndexes(view);
  const ratio = (index: number) => formatPercent(coverage[index]?.ratio ?? null) ?? MISSING;
  const strong = "text-s14 leading-170 text-text-reading";
  const quiet = "text-s13 leading-160 text-text-tertiary";
  return (
    <div data-trend-notes className="mt-[40px] flex max-w-reading-width flex-col gap-[8px] split:mt-[56px]">
      <p className={strong}>{partial}</p>
      {later === null ? null : (
        <p data-trend-later className={strong}>
          {later.latestYear > later.earliestYear
            ? t("trend.notes.laterMore", { count: formatCount(later.count), year: later.earliestYear })
            : t("trend.notes.laterOne", { count: formatCount(later.count), year: later.earliestYear })}
        </p>
      )}
      <div className={`flex items-start gap-[9px] ${quiet}`}>
        <span className="mt-[3px] flex">
          <NoticeIcon />
        </span>
        <p>{t("trend.notes.caution")}</p>
      </div>
      <p className={quiet}>
        {t("trend.notes.scope", {
          all: topicCount,
          shown: model.topics.length,
          from: axis.fromYear,
          to: axis.toYear,
          total: formatCount(axis.total),
          unclassified: formatCount(axis.unclassified),
        })}
      </p>
      <p className={quiet}>
        {t("trend.notes.abstracts", { firstYear: years[0], firstRatio: ratio(0), lastYear: years[lastFull], lastRatio: ratio(lastFull) })}
      </p>
    </div>
  );
}
