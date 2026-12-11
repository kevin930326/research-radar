// 趨勢圖的幾何（Story 9.3、9.4；畫法照設計稿 docs/runs/epic-9c/design/trend_v5.js 的 chart()）：把值換成 SVG 的像素座標。
// 這裡算的是像素，不是要給人看的數字（epic-9d impl1 的解讀：比例與四捨五入只在 web/src/stats/，像素可以在這裡算）；
// 像素不四捨五入。縱軸最上面一條格線的值從候選值清單挑（EXPERIENCE 畫面 5「縱軸」），格線上面再留一成空白；
// 刻度的標籤由畫面用 stats/format.ts 的函式寫（候選值與它的一半都寫死在清單裡，畫面不用除法）。

/** 一個縱軸刻度候選：最上面一條格線的值、中間那條（一半）的值，與兩個標籤要用的格式。 */
export interface TickCandidate {
  top: number;
  half: number;
  /** 占比的標籤：`whole` 用 formatPercent（整數百分比），`tenth` 用 formatPercent1（一位小數）；篇數一律是整數。 */
  topFormat: "whole" | "tenth";
  halfFormat: "whole" | "tenth";
}

/**
 * 占比（0～1 的比例）的候選值：設計稿的 1、2、4、5、10、20、30、40、50、60、80、100（%），最小的一級換成 0.4% 與 0.6%。
 * 設計稿最小一級是 0.5%，它的一半 0.25% 要兩位小數；formatPercent1 只有一位，會寫成「0.3%」，字和格線的位置對不上
 * （審查 P2）。換成一半剛好是一位小數的 0.4%（0.2%）、0.6%（0.3%）：刻度字一定是格線真正的位置。
 */
export const SHARE_TICKS: readonly TickCandidate[] = [
  { top: 0.004, half: 0.002, topFormat: "tenth", halfFormat: "tenth" },
  { top: 0.006, half: 0.003, topFormat: "tenth", halfFormat: "tenth" },
  { top: 0.01, half: 0.005, topFormat: "whole", halfFormat: "tenth" },
  { top: 0.02, half: 0.01, topFormat: "whole", halfFormat: "whole" },
  { top: 0.04, half: 0.02, topFormat: "whole", halfFormat: "whole" },
  { top: 0.05, half: 0.025, topFormat: "whole", halfFormat: "tenth" },
  { top: 0.1, half: 0.05, topFormat: "whole", halfFormat: "whole" },
  { top: 0.2, half: 0.1, topFormat: "whole", halfFormat: "whole" },
  { top: 0.3, half: 0.15, topFormat: "whole", halfFormat: "whole" },
  { top: 0.4, half: 0.2, topFormat: "whole", halfFormat: "whole" },
  { top: 0.5, half: 0.25, topFormat: "whole", halfFormat: "whole" },
  { top: 0.6, half: 0.3, topFormat: "whole", halfFormat: "whole" },
  { top: 0.8, half: 0.4, topFormat: "whole", halfFormat: "whole" },
  { top: 1, half: 0.5, topFormat: "whole", halfFormat: "whole" },
];

/**
 * 篇數的候選值（設計稿：4、10、20、40、50、100、200、400、500、1000）。比 1000 大時用 countTicks 往上接
 * （2、4、5、10 乘 10 的次方：2000、4000、5000、10000…），最大值一定在最上面一條格線以內（審查 P2）。
 */
export const COUNT_TICKS: readonly TickCandidate[] = [
  { top: 4, half: 2, topFormat: "whole", halfFormat: "whole" },
  { top: 10, half: 5, topFormat: "whole", halfFormat: "whole" },
  { top: 20, half: 10, topFormat: "whole", halfFormat: "whole" },
  { top: 40, half: 20, topFormat: "whole", halfFormat: "whole" },
  { top: 50, half: 25, topFormat: "whole", halfFormat: "whole" },
  { top: 100, half: 50, topFormat: "whole", halfFormat: "whole" },
  { top: 200, half: 100, topFormat: "whole", halfFormat: "whole" },
  { top: 400, half: 200, topFormat: "whole", halfFormat: "whole" },
  { top: 500, half: 250, topFormat: "whole", halfFormat: "whole" },
  { top: 1000, half: 500, topFormat: "whole", halfFormat: "whole" },
];

/** 篇數的候選值，往上接到不小於 `max`（整數乘法，沒有除法；一半也是寫死的倍數）。 */
export function countTicks(max: number): readonly TickCandidate[] {
  const list = [...COUNT_TICKS];
  const steps: readonly [number, number][] = [
    [2, 1],
    [4, 2],
    [5, 2.5],
    [10, 5],
  ];
  for (let decade = 1000; list[list.length - 1]!.top < max && Number.isFinite(decade); decade *= 10) {
    for (const [top, half] of steps) list.push({ top: top * decade, half: half * decade, topFormat: "whole", halfFormat: "whole" });
  }
  return list;
}

/**
 * 最上面一條格線：第一個不小於最大值的候選（設計稿 top()）；最大值是 0（或沒有值）時用最小的那個。
 * 篇數的候選由 countTicks 接到夠大，所以不會比最大的候選還大；占比最大是 100%。
 */
export function pickTick(max: number, candidates: readonly TickCandidate[]): TickCandidate {
  const wanted = max > 0 ? max : candidates[0]!.top;
  return candidates.find((candidate) => candidate.top >= wanted) ?? candidates[candidates.length - 1]!;
}

/** 一張圖的框：整張的寬高與四邊留白（像素）。 */
export interface ChartBox {
  width: number;
  height: number;
  left: number;
  right: number;
  top: number;
  bottom: number;
}

/** 值換成像素的函式（同設計稿 chart() 的 x、y）。 */
export interface ChartScale {
  innerWidth: number;
  innerHeight: number;
  /** 長條圖每一年佔的寬度。 */
  band: number;
  /** 長條寬度（設計稿 bw）。 */
  barWidth: number;
  /** 第 i 年的橫座標：長條圖是那一格的正中間，線圖是平均分布、頭尾貼齊。 */
  x: (index: number) => number;
  /** 值的縱座標：0 在橫軸，`top` 的 1.1 倍在圖的上緣；超過的貼在上緣。 */
  y: (value: number) => number;
  /** 指到（滑鼠、手指）的橫座標換成最近的一年（設計稿 yearAt）。 */
  indexAt: (px: number) => number;
}

export function chartScale(box: ChartBox, years: number, bars: boolean, top: number): ChartScale {
  const innerWidth = box.width - box.left - box.right;
  const innerHeight = box.height - box.top - box.bottom;
  const band = innerWidth / years;
  const ceiling = top * 1.1;
  const last = years - 1;
  const clamp = (index: number) => Math.max(0, Math.min(last, index));
  return {
    innerWidth,
    innerHeight,
    band,
    barWidth: Math.max(3, Math.min(26, band * 0.46)),
    // 線圖只有一年（追蹤起始年就是當年度，ADR-0080 的邊界）時，那一點放在正中間（不能除以 0；審查 P3）。
    x: (index) => (bars ? box.left + band * (index + 0.5) : last === 0 ? box.left + innerWidth / 2 : box.left + (innerWidth * index) / last),
    y: (value) => box.top + innerHeight * (1 - Math.min(value, ceiling) / ceiling),
    indexAt: (px) => (last === 0 ? 0 : clamp(bars ? Math.floor((px - box.left) / band) : Math.round(((px - box.left) / innerWidth) * last))),
  };
}

/**
 * 線圖的路徑：值是 null 的年（空年）不畫點，線在那裡斷開（State Patterns「某一年沒有論文」）。
 * 回傳每一段連續的年（至少兩點才畫得出線；只有一點的段落只有點）。
 */
export function lineRuns(values: readonly (number | null)[], from: number, to: number): number[][] {
  const runs: number[][] = [];
  let run: number[] = [];
  for (let index = from; index <= to; index += 1) {
    if (values[index] === null || values[index] === undefined) {
      if (run.length > 0) runs.push(run);
      run = [];
    } else {
      run.push(index);
    }
  }
  if (run.length > 0) runs.push(run);
  return runs;
}

/** 一段連續年份的 SVG 路徑字串。 */
export function pathOf(run: readonly number[], values: readonly (number | null)[], scale: ChartScale): string {
  return run.map((index, at) => `${at === 0 ? "M" : "L"}${scale.x(index)} ${scale.y(values[index] ?? 0)}`).join("");
}
