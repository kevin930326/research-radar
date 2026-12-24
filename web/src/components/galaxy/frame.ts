// 星系擺在頁面的哪裡、每顆星投影到哪個像素、滑鼠旁邊最近的是哪一顆、時間軸的刻度在哪裡（ADR-0085 數值表）。
// 只算，不碰畫面。座標都是頁面左上角起算的 CSS 像素。
import type { Star, YearRange } from "./galaxy";

/** 版面的四段（視窗寬 1200 以上、900～1199、768～899、767 以下）。後兩段上下排，星系在文字下面自己一塊。 */
export type Tier = "desktop" | "tablet" | "stacked" | "phone";

/** 頁面最寬的框（ADR-0085 決定 7）：視窗更寬時框置中，星系的位置與大小照這個框算，構圖和 1440 一樣。 */
export const FRAME_MAX = 1440;

export interface PageSize {
  width: number;
  height: number;
  /** 上下排時星系那一塊的中心高度；左右並排時不用。 */
  slotCenter: number;
}

/** 星系在頁面上的中心、半徑，與星星大小的倍率。 */
export interface GalaxyFrame {
  cx: number;
  cy: number;
  radius: number;
  starScale: number;
}

export function galaxyFrame(tier: Tier, { width, height, slotCenter }: PageSize): GalaxyFrame {
  const frame = Math.min(width, FRAME_MAX);
  const left = (width - frame) / 2;
  const at = (radius: number, x: number, cy: number, minScale: number): GalaxyFrame => ({
    cx: left + x,
    cy,
    radius,
    starScale: Math.max(minScale, radius / 620),
  });
  if (tier === "desktop") {
    const radius = frame * 0.355;
    // 793＝金色標題的右緣 782＋11；窄於 1440 時星系往右讓開它。
    return at(radius, Math.max(frame * 0.79, 793 + 0.673 * radius), height * 0.475, 0.7);
  }
  if (tier === "tablet") {
    const radius = frame * 0.345;
    // 567＝44 級的金色標題右緣 551＋16。
    return at(radius, Math.max(frame * 0.81, 567 + 0.673 * radius), 164 + 0.56 * radius, 0.5);
  }
  const radius = Math.min(frame * 0.56, 400);
  const gutter = tier === "stacked" ? 48 : 20;
  return at(radius, Math.max(gutter + 0.956 * radius, frame - 0.86 * radius), slotCenter, 0.5);
}

// 星系平面：垂直壓成一半（像從斜上方看），再逆時針轉 17 度。
const TILT = 0.5;
const TURN = (-17 * Math.PI) / 180;
export const GALAXY_PLANE = { tilt: TILT, turn: TURN };

/** 每顆星在頁面上的位置與半徑，和 `stars` 同一個順序。 */
export interface StarPositions {
  x: Float64Array;
  y: Float64Array;
  radius: Float64Array;
}

/** 空心圈最小的半徑與相對實心星的倍率、沒有摘要的小暗點的半徑（首頁規格 §5.3、§5.4）。 */
const RING_MIN = 2.3;
const RING_SCALE = 1.15;
const DIM_RADIUS = 0.6;

export function projectStars(stars: readonly Star[], frame: GalaxyFrame, dimGroup: number): StarPositions {
  const cos = Math.cos(TURN);
  const sin = Math.sin(TURN);
  const x = new Float64Array(stars.length);
  const y = new Float64Array(stars.length);
  const radius = new Float64Array(stars.length);
  stars.forEach((star, at) => {
    const planeX = star.distance * frame.radius * star.cos;
    const planeY = star.distance * frame.radius * star.sin * TILT + star.lift * frame.radius;
    x[at] = frame.cx + planeX * cos - planeY * sin;
    y[at] = frame.cy + planeX * sin + planeY * cos;
    const size = star.ring ? Math.max(RING_MIN, star.radius * RING_SCALE) : star.group === dimGroup ? DIM_RADIUS : star.radius;
    // 靠近看的人的那一側（下方）大一點、遠的那一側小一點。
    radius[at] = size * frame.starScale * (1 + 0.2 * star.sin * Math.min(1, star.distance));
  });
  return { x, y, radius };
}

/** 中心超出頁面左右緣這麼多以內的星還是畫（露得出一點邊），再遠就不畫。 */
const EDGE = 6;

/** 這顆星畫不畫。畫圖與找星共用這一個判斷：沒有畫出來的星也指不到。 */
export function isDrawn(x: number, pageWidth: number): boolean {
  return x >= -EDGE && x <= pageWidth + EDGE;
}

/** 滑鼠離星星多近才算指到（首頁規格 §7.1）。 */
export const POINT_RADIUS = 14;

/** 找「離這一點最近、而且在 14px 以內的星」的函式；沒有就回 null，只找畫出來的星。先照 14px 的格子分好，每次只看旁邊九格。 */
export function starFinder({ x, y }: StarPositions, pageWidth: number): (px: number, py: number) => number | null {
  const cell = (value: number) => Math.floor(value / POINT_RADIUS);
  const key = (column: number, row: number) => column * 100_003 + row;
  const cells = new Map<number, number[]>();
  x.forEach((value, at) => {
    if (!isDrawn(value, pageWidth)) return;
    const where = key(cell(value), cell(y[at]!));
    const found = cells.get(where);
    if (found === undefined) cells.set(where, [at]);
    else found.push(at);
  });
  return (px, py) => {
    let nearest: number | null = null;
    let best = POINT_RADIUS * POINT_RADIUS;
    for (let column = cell(px) - 1; column <= cell(px) + 1; column += 1) {
      for (let row = cell(py) - 1; row <= cell(py) + 1; row += 1) {
        for (const at of cells.get(key(column, row)) ?? []) {
          const distance = (x[at]! - px) ** 2 + (y[at]! - py) ** 2;
          if (distance < best) {
            best = distance;
            nearest = at;
          }
        }
      }
    }
    return nearest;
  };
}

/** 掃描線與時間軸畫在一個正方形裡，邊長是星系半徑的幾倍；靜態星系圖也是。 */
export const INSTRUMENT_SIDE = 76.8 / 35.5;
export const STATIC_IMAGE_SIDE = 2.7;

/** 時間軸在正方形裡的座標（邊長當成 1000）：從中心往左下的一條線。 */
export const AXIS_START = { x: 500, y: 500 };
export const AXIS_END = { x: 57.9, y: 635 };

export interface TimeAxis {
  /** 刻度：從線上往下的一小段；有年份的比較長。 */
  ticks: { x: number; y: number; dx: number; dy: number }[];
  /** 年份：左上角在正方形的百分之幾。 */
  labels: { year: number; left: number; top: number }[];
}

/**
 * 時間軸的刻度與年份：一年一格，第一個刻度（中心）是最早的一年，最後一格的外緣也有一個刻度。
 * 標三個年份：最早、中間、最晚（只有一、兩年時重複的不標）。2016～2025 時和設計稿的位置相同。
 */
export function timeAxis({ first, last }: YearRange): TimeAxis {
  const rings = last - first + 1;
  const point = (ring: number) => ({
    x: AXIS_START.x + ((AXIS_END.x - AXIS_START.x) * ring) / rings,
    y: AXIS_START.y + ((AXIS_END.y - AXIS_START.y) * ring) / rings,
  });
  const named = [
    { ring: 0, right: 0.6, down: 3.2 },
    { ring: Math.floor((rings - 1) / 2), right: 1.08, down: 1.6 },
    { ring: rings - 1, right: 0.99, down: 1.65 },
  ].filter(({ ring }, at, all) => all.findIndex((other) => other.ring === ring) === at);
  const major = new Set(named.map(({ ring }) => ring));
  return {
    ticks: Array.from({ length: rings + 1 }, (_, ring) => ({
      ...point(ring),
      ...(major.has(ring) ? { dx: 3.5, dy: 11.5 } : { dx: 2, dy: 6.7 }),
    })),
    labels: named.map(({ ring, right, down }) => {
      const { x, y } = point(ring);
      return { year: first + ring, left: x / 10 + right, top: y / 10 + down };
    }),
  };
}
