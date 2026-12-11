import type { ReactNode } from "react";

import { chartScale, lineRuns, pathOf, type ChartBox, type TickCandidate } from "./chart-geometry";

// 趨勢圖（Story 9.3、9.4）：SVG 自己畫（不裝圖表套件，Kevin 決定）。畫法照設計稿 docs/runs/epic-9c/design/trend_v5.js 的 chart()：
// - 三條格線：0 是髮線色，一半與最上面是格線代幣 data-grid；刻度字在左邊（DM Mono 12px、字距 0.04em、第三層字色），0 寫「0」。
// - 橫軸年份（同樣的字），手機寫「'16」；當年度下面一行 11px 第二層字色的「到 11/12」（線圖靠右對齊在年份右邊 15px，
//   短寫時 11px；長條圖置中）。設計稿 2026-12-12 改成 11px（epic-9d 決定 1，Kevin 決定 B），見下面的 TINY_SIZE。
// - 讀數對著的那一年：年份字變金色；線圖一條 1px 金色直線從圖的上緣到橫軸，長條圖是長條底下一段 3px 的金色橫線。
// - 線圖：完整年度白色實線 1.5px、實心點；最近一個完整年度到當年度是虛線「3 4」，當年度是空心點（底色填、白框）。
//   空年（值是 null）不畫點，線斷開（State Patterns「某一年沒有論文」）。
// - 長條圖：白色長條（不透明度 0.92），當年度只畫虛線外框；空年不畫。每根長條上一條對照的短橫線（底下墊一圈背景色）。
// 圖裡的字用 class 給字級與顏色（ESLint 不准寫死字級與色碼）；字的 fill 用顏色代幣，量字色的工具看的是 color（繼承外層），
// 所以 SVG 的字不另外設 color。

export interface ChartLabels {
  /** 縱軸中間與最上面那條格線的字（stats/format.ts 寫好的）。 */
  half: string;
  top: string;
  /** 當年度年份下面那一行（「到 11/12」）。 */
  partial: string;
  /** 桌機主圖長條圖的線尾兩行（「占比維持在」「2016–2018 時」）；沒有就不寫。 */
  reference: [string, string] | null;
}

export interface TrendChartProps {
  box: ChartBox;
  years: readonly number[];
  /** 長條圖（原始篇數）或線圖（占比）。 */
  bars: boolean;
  /** 每一年的值；null 是空年（不畫）。整個是 null 是載入中（只畫座標軸與格線）。 */
  values: readonly (number | null)[] | null;
  /** 對照值（原始篇數）；null 是不畫對照。 */
  references: readonly (number | null)[] | null;
  tick: TickCandidate;
  labels: ChartLabels;
  /** 要寫年份的年（從 0 數）。 */
  yearIndexes: readonly number[];
  /** 年份寫成「'16」（手機主圖）。 */
  short: boolean;
  /** 小圖：點比較小、對照短橫線比較細。 */
  small: boolean;
  /** 讀數對著的那一年（金色）；null 是不標。 */
  selected: number | null;
  /** 報讀器的名稱（role=img）；沒給時整張圖對報讀器隱藏。 */
  name?: string;
}

const AXIS_TEXT = "font-mono text-s12 tracking-004";
/**
 * 「到 11/12」：設計稿 2026-12-12 改成 11px（epic-9d 決定 1，Kevin 決定 B）。原本設計稿是 10px，
 * DESIGN.md 的字級尺度最小 11px、沒有 10，所以程式一直用 11px，值不用改。
 */
export const TINY_SIZE = "text-s11";
export const PARTIAL_TEXT = `font-mono ${TINY_SIZE} tracking-004`;

export function TrendChart({ box, years, bars, values, references, tick, labels, yearIndexes, short, small, selected, name }: TrendChartProps) {
  const count = years.length;
  const last = count - 1;
  const scale = chartScale(box, count, bars, tick.top);
  const { x, y, innerWidth, innerHeight, band, barWidth } = scale;
  const bottom = box.top + innerHeight;
  const grid: { value: number; label: string; line: string }[] = [
    { value: 0, label: "0", line: "stroke-hairline" },
    { value: tick.half, label: labels.half, line: "stroke-data-grid" },
    { value: tick.top, label: labels.top, line: "stroke-data-grid" },
  ];
  // 年份字的基線在圖底下 20、「到 11/12」再往下 14（設計稿）。小圖各多 2、3px（fix4）：firefox 量 SVG 字的外框是字級的 1.5 倍
  // （12px 是 18 高、11px 是 17 高），照設計稿的距離，縱軸「0」和第一個年份的外框疊 2px、最後一個年份和「到 11/12」疊 3px，
  // 200% 縮放的疊字檢查（a11y-floor）會紅。看得到的字本來就沒有疊到；只挪小圖（主圖不在那條檢查裡，見 fix4-decisions）。
  const labelY = box.height - box.bottom + 20 + (small ? 2 : 0);
  const partialGap = 14 + (small ? 3 : 0);
  const hoverHalf = Math.max(3, Math.min(26, band * 0.46)) / 2 + 3;
  const parts: ReactNode[] = [];
  if (values !== null) {
    if (bars) {
      values.forEach((value, index) => {
        if (value === null) return;
        const top = y(value);
        const height = bottom - top;
        const partial = index === last;
        parts.push(
          partial ? (
            <rect
              key={`bar-${index}`}
              x={x(index) - barWidth / 2 + 0.5}
              y={top + 0.5}
              width={barWidth - 1}
              height={Math.max(1, height - 0.5)}
              fill="none"
              strokeWidth={1}
              strokeDasharray="3 3"
              className="stroke-data-white"
            />
          ) : (
            <rect
              key={`bar-${index}`}
              x={x(index) - barWidth / 2}
              y={top}
              width={barWidth}
              height={Math.max(0.5, height)}
              opacity={0.92}
              className="fill-data-white"
            />
          ),
        );
      });
      if (references !== null) {
        const extra = small ? 2.5 : 4;
        const thickness = small ? 1.5 : 2;
        const ticks: ReactNode[] = [];
        references.forEach((reference, index) => {
          if (reference === null) return;
          const ty = y(reference);
          const x1 = x(index) - barWidth / 2 - extra;
          const x2 = x(index) + barWidth / 2 + extra;
          ticks.push(
            <line key={`under-${index}`} x1={x1} x2={x2} y1={ty} y2={ty} strokeWidth={thickness + 2.5} className="stroke-background" />,
            <line key={`ref-${index}`} x1={x1} x2={x2} y1={ty} y2={ty} strokeWidth={thickness} className="stroke-text-secondary" />,
          );
        });
        parts.push(
          <g key="references" data-chart-references pointerEvents="none" fill="none">
            {ticks}
          </g>,
        );
        const anchor = [...references].reverse().find((reference) => reference !== null);
        if (labels.reference !== null && anchor !== undefined && anchor !== null) {
          const ly = Math.max(box.top + 12, Math.min(box.top + innerHeight - 18, y(anchor) - 3));
          const lx = box.left + innerWidth + 10;
          parts.push(
            <text key="ref-1" x={lx} y={ly} className="fill-text-secondary font-body text-s12 tracking-002">
              {labels.reference[0]}
            </text>,
            <text key="ref-2" x={lx} y={ly + 16} className="fill-text-secondary font-body text-s12 tracking-002">
              {labels.reference[1]}
            </text>,
          );
        }
      }
    } else {
      for (const run of lineRuns(values, 0, last - 1)) {
        if (run.length > 1) {
          parts.push(
            <path key={`line-${run[0]}`} d={pathOf(run, values, scale)} fill="none" strokeWidth={1.5} strokeLinejoin="round" className="stroke-data-white" />,
          );
        }
      }
      if (last > 0 && values[last - 1] !== null && values[last] !== null) {
        parts.push(
          <path key="line-partial" d={pathOf([last - 1, last], values, scale)} fill="none" strokeWidth={1.5} strokeDasharray="3 4" className="stroke-data-white" />,
        );
      }
      const radius = small ? 2 : 2.6;
      values.forEach((value, index) => {
        if (value === null) return;
        parts.push(
          index === last ? (
            <circle key={`dot-${index}`} cx={x(index)} cy={y(value)} r={radius + 0.5} strokeWidth={1.2} className="fill-background stroke-data-white" />
          ) : (
            <circle key={`dot-${index}`} cx={x(index)} cy={y(value)} r={radius} className="fill-data-white" />
          ),
        );
      });
    }
  }
  return (
    <svg
      viewBox={`0 0 ${box.width} ${box.height}`}
      width={box.width}
      height={box.height}
      role={name === undefined ? undefined : "img"}
      aria-label={name}
      aria-hidden={name === undefined ? true : undefined}
      data-trend-chart={bars ? "bars" : "line"}
      className="block h-auto max-w-full overflow-visible"
    >
      {grid.map(({ value, label, line }) => {
        const gy = y(value);
        return (
          <g key={`grid-${value}`}>
            <line x1={box.left} x2={box.left + innerWidth} y1={gy} y2={gy} strokeWidth={1} className={line} />
            <text x={box.left - 9} y={gy + 4} textAnchor="end" className={`${AXIS_TEXT} fill-text-tertiary`}>
              {label}
            </text>
          </g>
        );
      })}
      {yearIndexes.map((index) => (
        <g key={`year-${index}`}>
          <text
            x={x(index)}
            y={labelY}
            textAnchor="middle"
            data-year-label={years[index]}
            className={`${AXIS_TEXT} ${selected === index ? "fill-accent-gold" : "fill-text-tertiary"}`}
          >
            {short ? `'${String(years[index]).slice(2)}` : years[index]}
          </text>
          {index === last ? (
            <text
              x={bars ? x(index) : x(index) + (short ? 11 : 15)}
              y={labelY + partialGap}
              textAnchor={bars ? "middle" : "end"}
              className={`${PARTIAL_TEXT} fill-text-secondary`}
            >
              {labels.partial}
            </text>
          ) : null}
        </g>
      ))}
      {selected === null ? null : bars ? (
        <line
          data-chart-selected
          x1={x(selected) - hoverHalf}
          x2={x(selected) + hoverHalf}
          y1={bottom + 1}
          y2={bottom + 1}
          strokeWidth={3}
          className="stroke-accent-gold"
        />
      ) : (
        <line data-chart-selected x1={x(selected)} x2={x(selected)} y1={box.top} y2={bottom} strokeWidth={1} className="stroke-accent-gold" />
      )}
      {parts}
    </svg>
  );
}
