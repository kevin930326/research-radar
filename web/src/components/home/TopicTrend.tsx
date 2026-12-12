import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import { formatCount, splitTemplate } from "../../pages/paper-format";
import type { TrendModel } from "../../pages/trend-model";
import { TrendChart } from "../trend/TrendChart";
import { LinkText, TREND_LINK_LOOK, usePhone, useWidth } from "../trend/trend-ui";
import { axisTick, chartValues, shareText, sparseIndexes } from "../trend/trend-view";

// 系統首頁第二步「看它這幾年的變化」的內容（Story 9.6；EXPERIENCE 畫面 11；設計稿
// docs/ux/reference/screens/home-member-three-step.html，Kevin 2026-12-12 定案）。
// - 數字全部來自趨勢頁同一個模型（pages/trend-model.ts 叫 web/src/stats/ 的函式；全部期刊、全部論文一起算），這裡不算比例。
// - 小趨勢圖用趨勢頁的 TrendChart（小圖的畫法）；縱軸只看這個主題自己的值（和趨勢頁放大那一張同一個 axisTick）。
//   圖不互動（Kevin 2026-12-12）：沒有連結、不能聚焦、滑過與點都沒有反應；要看每一年走「看完整趨勢」。
// - 讀數是最近一個完整年度：占比、「198／1,083 篇」；篇數連到找論文（那個主題、那一年；和趨勢頁同一個數字的連結相同），0 篇不是連結。
//   那一年沒有論文（算不出占比）時只寫「–」，和趨勢頁小圖一樣。
// - 排法：1200px 以上讀數與連結在圖的右邊；1199px 以下讀數排成一列在圖上面，圖下面是當年度那一行與連結。
// - 圖旁邊另有一份只給螢幕報讀器的逐年表格（epics.md Story 9.6 的驗收條件；畫面上看不到），字都是趨勢頁已經有的。

/** 設計稿的圖：桌機 520×168、手機 350×162（四邊留白和趨勢頁小圖一樣）；放不下時照實際寬度畫，字不會跟著縮小。 */
const CHART_HEIGHT = { desktop: 168, phone: 162 } as const;
const CHART_MARGIN = { left: 38, right: 16, top: 8, bottom: 40 } as const;
/** 圖那一欄的寬度：手機最寬 350、桌機最寬 520；1200px 以上固定 520（右邊是讀數）。 */
const CHART_WIDTH_CLASS = "w-full max-w-[350px] split:max-w-[520px] desktop:w-[520px]";
/** 讀數的小字（設計稿 mono(13)）：DM Mono 13px、字距 0.06em、第二層字色。 */
const READING_CLASS = "font-mono text-s13 leading-normal tracking-006 text-text-secondary desktop:block";
/** 當年度那一行的三種寫法，看 trendYears 的同一個結果（和趨勢頁頁尾那一行相同）。 */
const PARTIAL_KEY = {
  included: "home.trend.partialIncluded",
  before_cutoff: "home.trend.partialBeforeCutoff",
  current_year_empty: "home.trend.partialCurrentEmpty",
} as const;

/** 選的領域的小趨勢圖、讀數、當年度那一行與「看完整趨勢」。`trend` 是只放這一個主題的 trendModel。 */
export function TopicTrend({ topic, name, trend }: { topic: string; name: string; trend: TrendModel }) {
  const { t } = useTranslation("home");
  const { t: tt } = useTranslation("trend");
  const phone = usePhone();
  const [chartRef, width] = useWidth<HTMLDivElement>();
  const { years, asOfDate, currentYear, currentYearStatus } = trend.years;
  const series = trend.topics[0]!.pooled;
  const values = chartValues(series, false);
  const axis = axisTick(values, false);
  const [month, day] = asOfDate.split("-").slice(1).map(Number);
  const date = `${month}/${day}`;
  const height = phone ? CHART_HEIGHT.phone : CHART_HEIGHT.desktop;
  // 最近一個完整年度（和趨勢頁 lastIndexes 一樣是當年度的前一年；年份軸只有一年時就是那一年）。
  const full = series.points[Math.max(0, years.length - 2)]!;
  return (
    <div
      data-home-trend={topic}
      className="grid grid-cols-[minmax(0,1fr)] max-split:max-w-[350px] desktop:grid-cols-[auto_minmax(200px,1fr)] desktop:grid-rows-[auto_1fr] desktop:gap-x-[56px]"
    >
      <div data-home-trend-reading className="flex flex-wrap items-baseline gap-x-[14px] gap-y-[6px] desktop:col-start-2 desktop:row-start-1 desktop:block desktop:pt-[6px]">
        <span className={READING_CLASS}>{t("home.trend.share", { year: full.year })}</span>
        <span className={`font-mono text-s26 leading-100 tracking-n001 desktop:my-[12px] desktop:block desktop:text-s32 ${full.share === null ? "text-text-tertiary" : "text-text-primary"}`}>
          {shareText(full.share)}
        </span>
        {full.share === null ? null : (
          <span data-home-trend-papers className={READING_CLASS}>
            {splitTemplate(t("home.trend.papers")).map(({ text, slot }, at) => {
              if (slot === "total") return formatCount(full.total);
              if (slot !== "count") return text;
              return full.count === 0 ? (
                formatCount(0)
              ) : (
                // 可點範圍至少 44×44（ADR-0037），負外距抵掉；下緣離「看完整趨勢」的可點範圍至少 1px。
                // 手機左邊只推 14（右邊補成 22）：寬度 320 時這一段會折到第二行、貼齊左緣，焦點外框（往外 5px）才不會超出畫面。
                <Link
                  key={at}
                  to="/search"
                  search={{ from: full.year, to: full.year, topic }}
                  className={`${TREND_LINK_LOOK} -mx-[18px] -mt-[17px] -mb-[11px] inline-block min-h-tap-target min-w-tap-target px-[18px] pt-[17px] pb-[11px] text-text-reading max-split:-mr-[22px] max-split:-ml-[14px] max-split:pr-[22px] max-split:pl-[14px]`}
                >
                  <LinkText>{formatCount(full.count)}</LinkText>
                </Link>
              );
            })}
          </span>
        )}
      </div>
      <div className={`mt-4 desktop:col-start-1 desktop:row-span-2 desktop:row-start-1 desktop:mt-[0px] ${CHART_WIDTH_CLASS}`}>
        <div ref={chartRef} style={{ minHeight: height }}>
          {width > 0 ? (
            <TrendChart
              box={{ width, height, ...CHART_MARGIN }}
              years={years}
              bars={false}
              values={values}
              references={null}
              tick={axis.tick}
              labels={{ half: axis.half, top: axis.top, partial: tt("trend.axis.partial", { date }), reference: null }}
              yearIndexes={sparseIndexes(years.length)}
              short={false}
              small
              selected={null}
              name={tt("trend.card.chartShare", { topic: name })}
            />
          ) : null}
        </div>
        {/* 緊接在圖後面：圖唸出名稱，接著就是它的逐年數字，表格不再唸一次同樣的名稱。
            外面包一層：表格自己不能縮成 1×1（表格的寬度照內容撐）。 */}
        <div className="sr-only">
          <table data-home-trend-table>
            <thead>
              <tr>
                <th scope="col">{tt("trend.detail.year")}</th>
                <th scope="col">{tt("trend.detail.share")}</th>
                <th scope="col">{tt("trend.detail.papers")}</th>
                <th scope="col">{tt("trend.detail.allPapers")}</th>
              </tr>
            </thead>
            <tbody>
              {series.points.map((point) => (
                <tr key={point.year}>
                  <th scope="row">{point.year === currentYear ? tt("trend.readout.partialYear", { year: point.year, date }) : point.year}</th>
                  {point.share === null ? (
                    <td colSpan={3}>{tt("trend.readout.emptyYear")}</td>
                  ) : (
                    <>
                      <td>{shareText(point.share)}</td>
                      <td>{formatCount(point.count)}</td>
                      <td>{formatCount(point.total)}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p data-home-trend-partial className="mt-3 text-s13 leading-160 text-balance text-text-secondary">
          {t(PARTIAL_KEY[currentYearStatus], { year: currentYear, month, day })}
        </p>
      </div>
      <div className="mt-2 desktop:col-start-2 desktop:row-start-2 desktop:mt-[18px]">
        {/* 看得到的 32px 高（設計稿），連結本身 44px（ADR-0037），負外距抵掉。 */}
        <Link
          to="/trend"
          search={{ topic }}
          data-home-trend-all
          className="-my-[6px] inline-flex min-h-tap-target items-center text-s14 leading-normal tracking-004 text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline"
        >
          <span>{t("home.trend.seeAll")}</span>
        </Link>
      </div>
    </div>
  );
}

/** 載入中（設計稿「第二步的圖：載入中」）：一條 220×14 的長條，下面是和圖一樣大的淡色方塊。 */
export function TopicTrendSkeleton() {
  return (
    <div data-state="loading" aria-busy="true">
      <div aria-hidden="true" className="mt-1 h-[14px] w-[220px] max-w-full bg-hairline" />
      {/* 設計稿的底色是主要文字色的 6%：代幣裡就是 menu-item-hover 這個值。 */}
      <div aria-hidden="true" className={`mt-[20px] h-[162px] bg-menu-item-hover split:h-[168px] ${CHART_WIDTH_CLASS}`} />
    </div>
  );
}
