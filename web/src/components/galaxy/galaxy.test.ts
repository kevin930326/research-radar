// 示範站首頁的星系怎麼從資料算出來（首頁規格 §5、ADR-0085 決定 6）：位置、大小、顏色組、空心圈、投影、最近的星、時間軸。
// 「和設計稿同一個星系」用設計稿內嵌的 9,646 篇（docs/ux/reference/papers-data.js）算，預期值是把設計稿自己的程式拿出來跑一次得到的。
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

import { describe, expect, it } from "vitest";

import { POINT_RADIUS, galaxyFrame, projectStars, starFinder, timeAxis } from "./frame";
import { DIM, RINGS, buildGalaxy, citationsPerYear, type GalaxyData } from "./galaxy";

interface DesignData {
  journals: { short: string; papers: [year: number, hasAbstract: 0 | 1, title: string, citations: number][] }[];
}

// 旋臂的順序（首頁規格 §5.2）；設計稿的資料檔不是照這個順序放的。
const ARMS = ["MISQ", "DSS", "ISR", "JSIS", "JMIS", "TEM", "I&M", "JAIS", "EJIS", "I&O", "ISJ", "PMJ", "JIT", "DATABASE"];

function designData(): GalaxyData {
  const file = fileURLToPath(new URL("../../../../docs/ux/reference/papers-data.js", import.meta.url));
  const context: { window: { RR_PAPERS?: DesignData } } = { window: {} };
  vm.runInNewContext(readFileSync(file, "utf8"), context);
  const papers = ARMS.flatMap((short, arm) =>
    context.window.RR_PAPERS!.journals.find((journal) => journal.short === short)!.papers.map((paper) => ({ arm, paper })),
  );
  return {
    year: papers.map(({ paper }) => paper[0]),
    hasAbstract: papers.map(({ paper }) => paper[1] === 1),
    citedByCount: papers.map(({ paper }) => paper[3]),
    journal: papers.map(({ arm }) => arm),
  };
}

const DESIGN_YEARS = { first: 2016, last: 2025 };

/** 幾篇論文：每一篇給年、期刊、被引用次數、有沒有摘要。 */
function papers(...rows: [year: number | null, journal: number | null, citations?: number | null, hasAbstract?: boolean][]): GalaxyData {
  return {
    year: rows.map(([year]) => year),
    journal: rows.map(([, journal]) => journal),
    citedByCount: rows.map(([, , citations = 0]) => citations),
    hasAbstract: rows.map(([, , , hasAbstract = true]) => hasAbstract),
  };
}

const mean = (values: number[]) => values.reduce((sum, value) => sum + value, 0) / values.length;

describe("buildGalaxy", () => {
  it("draws the same galaxy as the design from the design's data", () => {
    const stars = buildGalaxy(designData(), 14, DESIGN_YEARS, 2026);
    expect(stars).toHaveLength(9646);
    const expected: [number, Record<string, number>][] = [
      [0, { distance: 0.021494616102839675, cos: 0.8798747876607157, sin: 0.4752055955468227, lift: -0.0016867554322065887, radius: 0.7410605432374515, phase: 1.8558312076888979, tint: 0 }],
      [701, { distance: 0.9546527814748744, cos: -0.8758199198593009, sin: -0.4826380299744808, lift: -0.008540399679252346, radius: 0.9054005569705313, phase: 5.897770141633227, tint: 2, group: DIM }],
      [9645, { distance: 0.9419012714256564, cos: -0.9632220758934141, sin: 0.26870659186477336, lift: -0.006511989548363348, radius: 0.7097107609371937, phase: 4.036703011700884, tint: 2 }],
    ];
    for (const [at, values] of expected) {
      for (const [field, value] of Object.entries(values)) expect(stars[at]![field as "distance"], `${at} ${field}`).toBeCloseTo(value, 9);
    }
    expect(stars.flatMap((star, at) => (star.ring ? [at] : []))).toEqual([
      626, 858, 1292, 1396, 1796, 2882, 2885, 2907, 2910, 2913, 2930, 2957, 6154, 6186, 6194, 6198, 6234, 6329, 6449, 6510, 6570, 6612, 6613, 6659, 6783,
      6834, 6925, 8169, 8171, 8202,
    ]);
    const groups = Array.from({ length: DIM + 1 }, (_, group) => stars.filter((star) => star.group === group).length);
    expect(groups).toEqual([401, 419, 575, 527, 766, 844, 825, 817, 897, 870, 2705]);
  });

  it("gives the same stars every time for the same data", () => {
    const data = papers([2016, 0, 3], [2017, 1, 9], [2018, 1, 0, false], [2018, 0, 5]);
    expect(buildGalaxy(data, 2, { first: 2016, last: 2018 }, 2026)).toEqual(buildGalaxy(data, 2, { first: 2016, last: 2018 }, 2026));
  });

  it("puts one ring per year of the data, however many years there are", () => {
    // 每年 200 篇：第 k 年的平均距離在第 k 圈的中間（隨機偏移的平均接近 0）。
    for (const [first, last] of [[2016, 2025], [2016, 2026], [2022, 2025]] as const) {
      const count = last - first + 1;
      const data = papers(...Array.from({ length: count * 200 }, (_, at): [number, number] => [first + (at % count), 0]));
      const stars = buildGalaxy(data, 1, { first, last }, 2026);
      for (let ring = 1; ring < count; ring += 1) {
        const distances = stars.filter((star) => data.year[star.row] === first + ring).map((star) => star.distance);
        expect(Math.abs(mean(distances) - (ring + 0.5) / count), `${first + ring} of ${first}-${last}`).toBeLessThan(0.25 / count);
      }
    }
  });

  it("follows the journal order around the center", () => {
    // 四本一樣多的期刊：旋臂的中線依序相差四分之一圈。圈數一樣時捲度很接近，所以比同一年的平均方向。
    const data = papers(...Array.from({ length: 2000 }, (_, at): [number, number] => [2020, at % 4]));
    const stars = buildGalaxy(data, 4, { first: 2020, last: 2020 }, 2026);
    const direction = (journal: number, near: number) => {
      const arm = stars.filter((star) => data.journal[star.row] === journal && Math.abs(star.distance - near) < 0.05);
      return Math.atan2(mean(arm.map((star) => star.sin)), mean(arm.map((star) => star.cos)));
    };
    for (let journal = 0; journal < 4; journal += 1) {
      const turn = direction((journal + 1) % 4, 0.5) - direction(journal, 0.5);
      const quarter = ((turn % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
      expect(Math.abs(quarter - Math.PI / 2), `journal ${journal}`).toBeLessThan(0.6);
    }
  });

  it("does not draw papers that have no year or no journal", () => {
    const stars = buildGalaxy(papers([2016, 0], [null, 0], [2017, null], [2017, 1]), 2, { first: 2016, last: 2017 }, 2026);
    expect(stars.map((star) => star.row)).toEqual([0, 3]);
  });

  it("copes with no papers, one paper, and a single year", () => {
    expect(buildGalaxy(papers(), 14, DESIGN_YEARS, 2026)).toEqual([]);
    expect(buildGalaxy(papers(), 0, DESIGN_YEARS, 2026)).toEqual([]);
    const single = buildGalaxy(papers([2026, 0, 4], [2026, 1, 2]), 14, { first: 2026, last: 2026 }, 2026);
    expect(single).toHaveLength(2);
    for (const star of single) for (const value of [star.distance, star.cos, star.sin, star.radius, star.bright]) expect(Number.isFinite(value)).toBe(true);
  });

  it("sizes stars by citations per year, not by total citations", () => {
    // 100 次分 10 年是一年 10 次，比 30 次分 1 年（一年 30 次）小。
    const data = papers([2016, 0, 100], [2025, 0, 30], [2025, 0, 1]);
    const [old, recent, few] = buildGalaxy(data, 1, DESIGN_YEARS, 2026);
    expect(recent!.radius).toBeGreaterThan(old!.radius);
    expect(old!.radius).toBeGreaterThan(few!.radius);
  });

  it("gives papers with the same citations per year the same size", () => {
    const stars = buildGalaxy(papers([2020, 0, 6], [2020, 0, 6], [2023, 0, 3], [2020, 0, 0]), 1, { first: 2020, last: 2023 }, 2026);
    expect(new Set(stars.slice(0, 3).map((star) => star.radius)).size).toBe(1);
    expect(stars[3]!.radius).toBeLessThan(stars[0]!.radius);
  });

  it("treats a missing citation count as the smallest size, and never rings papers nobody cited", () => {
    const stars = buildGalaxy(papers([2020, 0, null, false], [2020, 0, 0, false], [2020, 0, 5, false]), 1, { first: 2020, last: 2020 }, 2026);
    expect(stars[0]!.radius).toBe(stars[1]!.radius);
    expect(stars.map((star) => star.ring)).toEqual([false, false, true]);
  });

  it("rings only the most cited papers without an abstract", () => {
    const data = papers(...Array.from({ length: 80 }, (_, at): [number, number, number, boolean] => [2020, 0, at + 1, at % 2 === 0]));
    const ringed = buildGalaxy(data, 1, { first: 2020, last: 2020 }, 2026).filter((star) => star.ring);
    expect(ringed).toHaveLength(RINGS);
    // 沒有摘要的是奇數列（40 篇）；最多被引用的 30 篇是第 21 列以後。
    expect(ringed.every((star) => star.row % 2 === 1 && star.row >= 21)).toBe(true);
  });
});

describe("citationsPerYear", () => {
  it("divides by the years since publication, at least one", () => {
    const data = papers([2019, 0, 70], [2026, 0, 3], [2020, 0, null], [null, 0, 8]);
    expect([0, 1, 2, 3].map((row) => citationsPerYear(data, row, 2026))).toEqual([10, 3, null, null]);
  });
});

describe("galaxyFrame", () => {
  const frame = (tier: Parameters<typeof galaxyFrame>[0], width: number, height = 960, slotCenter = 0) => {
    const { cx, cy, radius, starScale } = galaxyFrame(tier, { width, height, slotCenter });
    return [Math.round(cx), Math.round(cy), Math.round(radius), Math.round(starScale * 1000) / 1000];
  };

  it("places the galaxy as the numbers in ADR-0085", () => {
    expect(frame("desktop", 1440)).toEqual([1138, 456, 511, 0.825]);
    expect(frame("tablet", 1000)).toEqual([810, 357, 345, 0.556]);
    expect(frame("phone", 500, 1141, 536)).toEqual([288, 536, 280, 0.5]);
    // 窄於 1440、980：往右讓開金色標題。768～899 的左邊留白是 48，半徑最大 400。
    expect(frame("desktop", 1200)).toEqual([1080, 456, 426, 0.7]);
    expect(frame("tablet", 900)).toEqual([776, 338, 311, 0.501]);
    expect(frame("stacked", 768, 1200, 600)).toEqual([430, 600, 400, 0.645]);
    expect(frame("stacked", 899, 1200, 600)).toEqual([555, 600, 400, 0.645]);
  });

  it("keeps the 1440 composition in wider windows, centered with the text", () => {
    for (const width of [1728, 1920, 2560]) {
      const wide = galaxyFrame("desktop", { width, height: 960, slotCenter: 0 });
      const base = galaxyFrame("desktop", { width: 1440, height: 960, slotCenter: 0 });
      expect(wide).toEqual({ ...base, cx: base.cx + (width - 1440) / 2 });
    }
  });
});

describe("starFinder", () => {
  const at = (...points: [number, number][]) => {
    const x = Float64Array.from(points.map(([value]) => value));
    const y = Float64Array.from(points.map(([, value]) => value));
    return starFinder({ x, y, radius: new Float64Array(points.length) }, 400);
  };

  it("finds the nearest star within 14px and nothing further away", () => {
    const find = at([100, 100], [108, 100], [300, 40]);
    expect(find(101, 100)).toBe(0);
    expect(find(105, 100)).toBe(1);
    expect(find(100 - POINT_RADIUS + 0.1, 100)).toBe(0);
    expect(find(100 - POINT_RADIUS, 100)).toBeNull();
    expect(find(200, 100)).toBeNull();
    expect(at()(0, 0)).toBeNull();
  });

  it("does not find a star that is not drawn because it is past the edge of the page", () => {
    // 頁面寬 400：中心超出右緣 8px 的星沒有畫出來，滑鼠在右緣內 2px（離它 10px）也指不到；超出 5px 的有畫。左緣一樣。
    expect(at([408, 100])(398, 100)).toBeNull();
    expect(at([405, 100])(398, 100)).toBe(0);
    expect(at([-8, 100])(2, 100)).toBeNull();
    expect(at([-5, 100])(2, 100)).toBe(0);
    // 旁邊有一顆畫得出來、比較遠的：指到的是那一顆。
    expect(at([408, 100], [387, 100])(398, 100)).toBe(1);
  });

  it("agrees with checking every star, also next to cell borders and the edges of the page", () => {
    const stars = buildGalaxy(papers(...Array.from({ length: 600 }, (_, row): [number, number] => [2016 + (row % 10), row % 3])), 3, DESIGN_YEARS, 2026);
    const positions = projectStars(stars, { cx: 60, cy: 80, radius: 200, starScale: 1 }, DIM);
    const pageWidth = 200;
    const find = starFinder(positions, pageWidth);
    for (let px = -140; px < 260; px += 7) {
      for (let py = -40; py < 200; py += 7) {
        const distances = [...positions.x].map((x, star) => (x < -6 || x > pageWidth + 6 ? Infinity : Math.hypot(x - px, positions.y[star]! - py)));
        const nearest = Math.min(...distances);
        const found = find(px, py);
        expect(found === null ? null : distances[found], `${px},${py}`).toBe(nearest < POINT_RADIUS ? nearest : null);
      }
    }
  });
});

describe("timeAxis", () => {
  const round = (value: number) => Math.round(value * 10) / 10;

  it("matches the design's ticks and labels for 2016 to 2025", () => {
    const { ticks, labels } = timeAxis(DESIGN_YEARS);
    // 設計稿 home-demo.html 時間軸的 <path> 與三個年份的 left／top。
    expect(ticks.map(({ x, y }) => [round(x), round(y)])).toEqual([
      [500, 500], [455.8, 513.5], [411.6, 527], [367.4, 540.5], [323.2, 554], [279, 567.5], [234.7, 581], [190.5, 594.5], [146.3, 608], [102.1, 621.5], [57.9, 635],
    ]);
    expect(ticks.map(({ dx }) => dx)).toEqual([3.5, 2, 2, 2, 3.5, 2, 2, 2, 2, 3.5, 2]);
    expect(labels.map(({ year, left, top }) => [year, round(left), round(top)])).toEqual([[2016, 50.6, 53.2], [2020, 33.4, 57], [2025, 11.2, 63.8]]);
  });

  it("follows the years of the data", () => {
    const labels = (first: number, last: number) => timeAxis({ first, last }).labels.map(({ year }) => year);
    expect(labels(2016, 2026)).toEqual([2016, 2021, 2026]);
    expect(timeAxis({ first: 2016, last: 2026 }).ticks).toHaveLength(12);
    expect(labels(2022, 2025)).toEqual([2022, 2023, 2025]);
  });

  it("does not repeat a year when there are only one or two", () => {
    expect(timeAxis({ first: 2026, last: 2026 }).labels.map(({ year }) => year)).toEqual([2026]);
    expect(timeAxis({ first: 2025, last: 2026 }).labels.map(({ year }) => year)).toEqual([2025, 2026]);
  });
});
