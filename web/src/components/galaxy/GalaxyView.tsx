import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";

import { AXIS_END, AXIS_START, INSTRUMENT_SIDE, timeAxis, type GalaxyFrame, type PageSize, type StarPositions } from "./frame";
import type { Star, YearRange } from "./galaxy";
import { AXIS_LABEL_COLOR, paintPage, prepareInk, type GalaxyInk } from "./paint";

// 示範站首頁的星系畫面（ADR-0085 決定 6、9）：鋪滿整頁的畫布、掃描線與時間軸、指到星星時的標記。
// 全部疊在文字下面、對螢幕報讀器隱藏（頁面另外有一句替代說明），也不接滑鼠（頁面自己找最近的星）。
// 指到星星時只動標記那一層，不重畫一萬顆星的畫布。

/** 這個瀏覽器能不能用畫布畫。 */
export function canvasSupported(): boolean {
  return document.createElement("canvas").getContext("2d") !== null;
}

/**
 * 頁面的寬高與星系那一塊（上下排時）的中心高度；還沒量到是 null。
 * 用 ResizeObserver：瀏覽器一格畫面最多通知一次，拖著改視窗大小時不會一直重畫。
 */
export function usePageSize(pageRef: RefObject<HTMLElement | null>, slotRef: RefObject<HTMLElement | null>): PageSize | null {
  const [size, setSize] = useState<PageSize | null>(null);
  useEffect(() => {
    const page = pageRef.current;
    if (page === null) return;
    const observer = new ResizeObserver(() => {
      const box = page.getBoundingClientRect();
      const slot = slotRef.current?.getBoundingClientRect();
      const next = {
        width: page.clientWidth,
        height: page.clientHeight,
        slotCenter: slot === undefined ? 0 : slot.top - box.top + slot.height / 2,
      };
      setSize((last) =>
        last !== null && last.width === next.width && last.height === next.height && last.slotCenter === next.slotCenter ? last : next,
      );
    });
    observer.observe(page);
    // 上下排時，星系那一塊上面的東西變高（字型載入、離線提示），它就往下移；視窗比內容高時頁面大小不變，所以也要看它們。
    const slot = slotRef.current;
    for (let block: Element | null = slot; block !== null && block.parentElement !== page; block = block.parentElement) {
      for (let above = block.previousElementSibling; above !== null; above = above.previousElementSibling) observer.observe(above);
    }
    return () => observer.disconnect();
  }, [pageRef, slotRef]);
  return size;
}

interface GalaxyCanvasProps {
  size: PageSize | null;
  /** 還沒有資料、或星系沒有載入時是 null：只畫背景小星。 */
  galaxy: { frame: GalaxyFrame; stars: readonly Star[]; positions: StarPositions } | null;
  /** 畫到一半畫不下去（一開始問得到畫布、之後拿不到）：頁面改用不支援畫布的那條路。 */
  onFailed: () => void;
}

export function GalaxyCanvas({ size, galaxy, onFailed }: GalaxyCanvasProps) {
  const ref = useRef<HTMLCanvasElement>(null);
  // 顏色與光霧一份資料準備一次；改視窗大小只重畫，不重算。
  const ink = useRef<{ stars: readonly Star[]; ink: GalaxyInk } | null>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (canvas === null || size === null) return;
    // 在這裡接住：讓例外出去的話，整頁會換成「載入失敗」，標題與按鈕也不見。
    try {
      if (galaxy !== null && ink.current?.stars !== galaxy.stars) {
        ink.current = { stars: galaxy.stars, ink: prepareInk(canvas, galaxy.stars) };
      }
      paintPage(canvas, size.width, size.height, galaxy === null || ink.current === null ? null : { ...galaxy, ink: ink.current.ink });
    } catch {
      onFailed();
    }
  }, [size, galaxy, onFailed]);
  return <canvas ref={ref} aria-hidden="true" data-galaxy-canvas className="pointer-events-none absolute top-[0px] left-[0px] size-full" />;
}

/** 掃描線（停住的）與時間軸：畫在以星系為中心的正方形裡。沒有年份範圍時只有掃描線。 */
export function GalaxyInstruments({ frame, years }: { frame: GalaxyFrame; years: YearRange | null }) {
  const box = { left: frame.cx, top: frame.cy, width: frame.radius * INSTRUMENT_SIDE };
  return (
    <>
      <div
        aria-hidden="true"
        data-galaxy-scan
        className="pointer-events-none absolute aspect-square"
        style={{ ...box, transform: "translate(-50%, -50%) rotate(-17deg) scaleY(0.5)" }}
      >
        <span
          className="absolute inset-[0px] rounded-full opacity-11 [mask-image:radial-gradient(closest-side,var(--color-background),--alpha(var(--color-background)/45%)_55%,transparent_94%)]"
          style={{ backgroundImage: "conic-gradient(transparent 338deg, var(--color-accent-gold) 360deg)" }}
        />
        <span className="absolute top-[4%] left-1/2 -ml-px h-[46%] w-[2px] bg-linear-to-t/srgb from-accent-gold via-accent-gold/40 via-55% to-transparent opacity-70" />
      </div>
      {years === null ? null : (
        <div
          aria-hidden="true"
          data-galaxy-axis
          className="pointer-events-none absolute aspect-square"
          style={{ ...box, transform: "translate(-50%, -50%)" }}
        >
          <AxisLines years={years} />
        </div>
      )}
    </>
  );
}

function AxisLines({ years }: { years: YearRange }): ReactNode {
  const { ticks, labels } = timeAxis(years);
  const line = `M${AXIS_START.x} ${AXIS_START.y} L${AXIS_END.x} ${AXIS_END.y}`;
  return (
    <>
      <svg viewBox="0 0 1000 1000" fill="none" className="absolute inset-[0px] size-full overflow-visible">
        {/* 深色的底線把金色的線從星星裡隔出來。 */}
        <path d={line} strokeWidth="4" strokeLinecap="round" vectorEffect="non-scaling-stroke" className="stroke-background/40" />
        <path d={line} strokeWidth="1" vectorEffect="non-scaling-stroke" className="stroke-accent-gold/50" />
        <path
          d={ticks.map(({ x, y, dx, dy }) => `M${x.toFixed(1)} ${y.toFixed(1)} l${dx} ${dy}`).join(" ")}
          strokeWidth="1"
          vectorEffect="non-scaling-stroke"
          className="stroke-accent-gold/68"
        />
        <circle cx={AXIS_START.x} cy={AXIS_START.y} r="3.4" strokeWidth="1" vectorEffect="non-scaling-stroke" className="fill-background/50 stroke-accent-gold/75" />
      </svg>
      {labels.map(({ year, left, top }) => (
        <span
          key={year}
          className="absolute font-mono text-s11 tracking-012 [text-shadow:0_0_6px_var(--color-background),0_0_3px_var(--color-background),0_0_2px_var(--color-background)]"
          style={{ left: `${left}%`, top: `${top}%`, color: AXIS_LABEL_COLOR }}
        >
          {year}
        </span>
      ))}
    </>
  );
}

/** 指到的那一顆：白點、金色瞄準圈，旁邊「期刊簡稱 · 年份」；靠近頁面右緣時標籤改到左邊。 */
export function StarMarker({ x, y, radius, pageWidth, label }: { x: number; y: number; radius: number; pageWidth: number; label: string }) {
  const tag = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const element = tag.current;
    if (element === null) return;
    const width = element.offsetWidth;
    element.style.left = `${x + 24 + width > pageWidth - 8 ? x - 24 - width : x + 24}px`;
  }, [x, pageWidth, label]);
  return (
    <div aria-hidden="true" data-star-marker className="pointer-events-none absolute top-[0px] left-[0px]">
      <svg width="36" height="36" viewBox="-18 -18 36 36" fill="none" className="absolute max-w-none" style={{ left: x - 18, top: y - 18 }}>
        <circle r={Math.max(1.6, radius + 0.8)} className="fill-data-white" />
        <path d="M10 0A10 10 0 1 1 -10 0A10 10 0 1 1 10 0M-17 0h5M12 0h5M0 -17v5M0 12v5" strokeWidth="1" className="stroke-accent-gold" />
      </svg>
      <span
        ref={tag}
        className="absolute flex h-[20px] items-center border border-text-primary/28 bg-background/82 px-[7px] font-mono text-s11 leading-normal whitespace-nowrap text-text-primary"
        style={{ top: y - 10 }}
      >
        {label}
      </span>
    </div>
  );
}
