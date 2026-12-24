// 星系的畫法（首頁規格 §5.3，照 docs/ux/reference/homepage-prototype.html）：光霧、星星、空心圈、亮星的柔光，
// 加上鋪滿整頁的背景小星與顆粒。停在 §6.7 完成的樣子：不轉、不進場、不閃。畫一次，視窗大小改變才重畫。
// 顏色：暖白、中段、冷藍、暗點、空心圈是設計代幣（--color-data-*，畫的時候從 CSS 讀）；背景小星的藍灰與時間軸年份的灰金
// 沒有代幣，首頁規格 §3.1 寫明星星的顏色不屬於介面代幣，所以照 §5.3、§6.4 的值放在這裡，只有這張圖用。
import { DIM, GLOW_FROM, seededRandom, type Star } from "./galaxy";
import { GALAXY_PLANE, isDrawn, type GalaxyFrame, type StarPositions } from "./frame";

type Rgb = readonly [number, number, number];

const BACKGROUND_STAR: Rgb = [190, 202, 230];
/** 高解析度螢幕最多用兩倍的像素畫。 */
const MAX_PIXEL_RATIO = 2;
/** 顏色分幾段（由內到外）。 */
const COLOR_STEPS = 5;

/** 顏色加不透明度 → 畫布看得懂的字。 */
function paintColor([red, green, blue]: Rgb, alpha = 1): string {
  return `#${[red, green, blue, alpha * 255].map((part) => Math.round(part).toString(16).padStart(2, "0")).join("")}`;
}

/** 時間軸的年份：偏灰的金色（§6.4），設計稿混出來的顏色，沒有代幣。 */
export const AXIS_LABEL_COLOR = paintColor([216, 192, 149]);

/** 設計代幣的顏色（都是不透明的）：讓畫布把 CSS 的寫法換成 #rrggbb。 */
function tokenColor(canvas: HTMLCanvasElement, context: CanvasRenderingContext2D, token: string): Rgb {
  context.fillStyle = getComputedStyle(canvas).getPropertyValue(token).trim();
  const value = String(context.fillStyle);
  return [1, 3, 5].map((at) => Number.parseInt(value.slice(at, at + 2), 16)) as unknown as Rgb;
}

const mix = (from: Rgb, to: Rgb, share: number): Rgb => from.map((part, at) => part + (to[at]! - part) * share) as unknown as Rgb;

/** 畫布的畫筆；拿不到時（例如瀏覽器的畫布記憶體用完）丟例外，GalaxyCanvas 接住、改放靜態星系圖。 */
function context2d(canvas: HTMLCanvasElement): CanvasRenderingContext2D {
  const context = canvas.getContext("2d");
  if (context === null) throw new Error("2d canvas is not available");
  return context;
}

function layer(size: number): { canvas: HTMLCanvasElement; context: CanvasRenderingContext2D } {
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  return { canvas, context: context2d(canvas) };
}

/** 一團柔光：中間亮、邊緣透明。 */
function glow(color: Rgb): HTMLCanvasElement {
  const { canvas, context } = layer(64);
  const gradient = context.createRadialGradient(32, 32, 0, 32, 32, 32);
  gradient.addColorStop(0, paintColor(color));
  gradient.addColorStop(0.25, paintColor(color, 0.5));
  gradient.addColorStop(1, paintColor(color, 0));
  context.fillStyle = gradient;
  context.fillRect(0, 0, 64, 64);
  return canvas;
}

/** 光霧：把每顆星的一小團柔光疊在正面的星系圖上，之後整張壓斜。 */
function haze(stars: readonly Star[], glows: readonly HTMLCanvasElement[], size: number, radius: number, alpha: number): HTMLCanvasElement {
  const { canvas, context } = layer(size);
  context.globalCompositeOperation = "lighter";
  for (const star of stars) {
    const distance = star.distance * size * 0.4;
    context.globalAlpha = alpha * (star.group === DIM ? 0.25 : 1);
    context.drawImage(
      glows[star.tint]!,
      size / 2 + distance * star.cos - radius,
      size / 2 + distance * star.sin - radius,
      radius * 2,
      radius * 2,
    );
  }
  return canvas;
}

/** 星星以外的東西：背景小星（位置是頁面寬高的比例）與顆粒。和資料無關，資料到之前就畫得出來，到了之後也不會跳。 */
function backdrop() {
  const random = seededRandom(300);
  const stars = Array.from({ length: 300 }, () => ({
    x: random(),
    y: random(),
    size: 0.6 + Math.pow(random(), 4) * 1.2,
    alpha: 0.1 + random() * 0.3,
  }));
  const { canvas, context } = layer(128);
  const image = context.createImageData(128, 128);
  for (let at = 0; at < image.data.length; at += 4) {
    const shade = 255 * random();
    image.data.set([shade, shade, shade, 14 * random()], at);
  }
  context.putImageData(image, 0, 0);
  return { stars, grain: canvas };
}

/** 一份資料只要準備一次的東西：每組的顏色、柔光、光霧。 */
export interface GalaxyInk {
  groups: { color: string; stars: number[] }[];
  ringColor: string;
  glows: HTMLCanvasElement[];
  hazes: { canvas: HTMLCanvasElement; alpha: number }[];
}

export function prepareInk(canvas: HTMLCanvasElement, stars: readonly Star[]): GalaxyInk {
  const { context } = layer(1);
  const token = (name: string) => tokenColor(canvas, context, name);
  const warm = token("--color-data-warm");
  const white = token("--color-data-white");
  const cool = token("--color-data-cool");
  const glows = [warm, white, cool].map(glow);
  const groups = Array.from({ length: COLOR_STEPS }, (_, step) => {
    const at = (step + 0.5) / COLOR_STEPS;
    const color = at < 0.45 ? mix(warm, white, at / 0.45) : mix(white, cool, (at - 0.45) / 0.55);
    return [
      { color: paintColor(color, 0.62), stars: [] as number[] },
      { color: paintColor(color, 0.96), stars: [] as number[] },
    ];
  }).flat();
  groups[DIM] = { color: paintColor(token("--color-data-dim"), 0.5), stars: [] };
  stars.forEach((star, at) => groups[star.group]!.stars.push(at));
  return {
    groups,
    ringColor: paintColor(token("--color-data-ring")),
    glows,
    hazes: [
      { canvas: haze(stars, glows, 140, 7, 0.006), alpha: 0.55 },
      { canvas: haze(stars, glows, 420, 6, 0.032), alpha: 0.7 },
    ],
  };
}

function paintGalaxy(
  context: CanvasRenderingContext2D,
  width: number,
  frame: GalaxyFrame,
  stars: readonly Star[],
  { x, y, radius }: StarPositions,
  ink: GalaxyInk,
): void {
  context.save();
  context.translate(frame.cx, frame.cy);
  context.rotate(GALAXY_PLANE.turn);
  context.scale(1, GALAXY_PLANE.tilt);
  context.globalCompositeOperation = "lighter";
  const half = frame.radius / 0.8;
  for (const { canvas, alpha } of ink.hazes) {
    context.globalAlpha = alpha;
    context.drawImage(canvas, -half, -half, half * 2, half * 2);
  }
  context.restore();

  const visible = (at: number) => isDrawn(x[at]!, width);
  const circle = (at: number, size: number) => {
    context.moveTo(x[at]! + size, y[at]!);
    context.arc(x[at]!, y[at]!, size, 0, 2 * Math.PI);
  };
  // 暗點先畫，在所有亮點的下層。
  for (const group of [DIM, ...Array.from({ length: DIM }, (_, at) => at)]) {
    const { color, stars: members } = ink.groups[group]!;
    context.fillStyle = color;
    context.beginPath();
    for (const at of members) if (visible(at) && !stars[at]!.ring) circle(at, radius[at]!);
    context.fill();
    if (group !== DIM) continue;
    // 空心圈：越靠近中心越淡、越細，不蓋在亮核上。
    context.strokeStyle = ink.ringColor;
    for (const at of members) {
      if (!visible(at) || !stars[at]!.ring) continue;
      const shown = Math.min(1, Math.max(0, (stars[at]!.distance - 0.12) / 0.3));
      context.globalAlpha = 0.78 * (0.12 + 0.88 * shown);
      context.lineWidth = 0.5 + 0.4 * shown;
      context.beginPath();
      circle(at, radius[at]! - 0.4);
      context.stroke();
    }
    context.globalAlpha = 1;
  }
  // 亮星的柔光：大小跟著亮度，不跟著星星本體。
  context.globalCompositeOperation = "lighter";
  stars.forEach((star, at) => {
    if (star.bright <= GLOW_FROM || star.group === DIM || !visible(at)) return;
    const size = radius[at]! * ((0.87 + star.bright * 2.4) / star.radius) * 3.6;
    context.globalAlpha = Math.min(1, 0.34 + 0.18 * Math.sin(star.phase));
    context.drawImage(ink.glows[star.tint]!, x[at]! - size, y[at]! - size, size * 2, size * 2);
  });
  context.globalAlpha = 1;
  context.globalCompositeOperation = "source-over";
}

let sharedBackdrop: ReturnType<typeof backdrop> | null = null;

/** 畫一整張：背景小星、星系（還沒有資料或沒有載入時不給 `galaxy`）、顆粒。`width`、`height` 是頁面的 CSS 像素。 */
export function paintPage(
  canvas: HTMLCanvasElement,
  width: number,
  height: number,
  galaxy: { frame: GalaxyFrame; stars: readonly Star[]; positions: StarPositions; ink: GalaxyInk } | null,
): void {
  const context = context2d(canvas);
  sharedBackdrop ??= backdrop();
  const ratio = Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  for (const star of sharedBackdrop.stars) {
    context.fillStyle = paintColor(BACKGROUND_STAR, star.alpha);
    context.fillRect(star.x * width, star.y * height, star.size, star.size);
  }
  if (galaxy !== null) paintGalaxy(context, width, galaxy.frame, galaxy.stars, galaxy.positions, galaxy.ink);
  const pattern = context.createPattern(sharedBackdrop.grain, "repeat");
  if (pattern !== null) {
    context.fillStyle = pattern;
    context.fillRect(0, 0, width, height);
  }
}
