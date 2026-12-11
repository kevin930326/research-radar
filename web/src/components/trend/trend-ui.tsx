import { Popover } from "@base-ui/react/popover";
import { useCallback, useId, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode, type RefObject } from "react";

import { PHONE_QUERY } from "../../hooks/use-close-across-breakpoint";
import { NoticeIcon } from "../search/parts";

// 趨勢頁（Story 9.3、9.4）共用的小零件：手機寬度的判斷、量容器寬度、說明圖示與說明框、兩選一的按鈕、訊息條、篇數連結的樣子。
// 樣子照設計稿 docs/ux/reference/screens/trend.html 的 <style>（.ib、.tip、.seg、.vsg、a.cnt）與 trend_v5.js 的 msg()。

/** 有沒有 matchMedia（單元測試的 jsdom 沒有）。 */
function canMatchMedia(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function";
}

/**
 * 899px 以下（手機的版面：設計稿的 data-mobile="1"）。圖的高度、橫軸寫法、篩選列兩排都跟著它；跨過斷點時重新渲染。
 * 不能量寬度（單元測試）時當桌機。
 */
export function usePhone(): boolean {
  const subscribe = useCallback((onChange: () => void) => {
    if (!canMatchMedia()) return () => {};
    const query = window.matchMedia(PHONE_QUERY);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  const read = () => canMatchMedia() && window.matchMedia(PHONE_QUERY).matches;
  return useSyncExternalStore(subscribe, read, () => false);
}

/**
 * 量一個容器的寬度（像素，不四捨五入）：圖照容器的實際寬度畫，視窗窄的時候字不會跟著縮小（設計稿 trend_v5.js 的 fit()）。
 * 還沒量到（第一次畫、沒有 ResizeObserver 的單元測試）是 0。
 */
export function useWidth<T extends HTMLElement>(): [RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const element = ref.current;
    if (element === null) return undefined;
    setWidth(element.getBoundingClientRect().width);
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(() => setWidth(element.getBoundingClientRect().width));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/**
 * 篇數連結的樣子（EXPERIENCE Interaction Primitives「數字是連結」，全站規則）：常駐 1px 細底線，主要文字色的 38%，離字 6px；
 * 滑過或鍵盤聚焦變成主要文字色，0.2 秒漸變。字色由用的地方給。可點範圍至少 44×44（ADR-0037）：
 * 用看不見的 ::after 往外撐（設計稿 a.cnt::after），版面不動。
 */
export const TREND_LINK_CLASS =
  "relative underline decoration-text-primary/38 decoration-1 underline-offset-[6px] transition-[text-decoration-color] duration-200 hover:decoration-text-primary focus-visible:decoration-text-primary after:absolute after:-inset-x-[8px] after:-inset-y-[14px]";

/** 篇數連到找論文的條件：選的期刊（全部時是 null）、一年、主題（全部論文時是 null）。 */
export interface CountTarget {
  journals: readonly string[] | null;
  year: number;
  topic: string | null;
}

/** 篇數連結（路由給：成員版連到找論文）。0 篇不叫這個（不是連結）。 */
export type CountLink = (target: CountTarget, children: ReactNode, className: string) => ReactNode;

/** 說明圖示（設計稿 K.INFO：13px 空心圓加 i）。 */
export function InfoIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 13 13" fill="none" aria-hidden="true" className="shrink-0">
      <circle cx="6.5" cy="6.5" r="5.6" stroke="currentColor" strokeWidth="0.9" />
      <path d="M6.5 5.8v3.4" stroke="currentColor" strokeWidth="1" strokeLinecap="round" />
      <circle cx="6.5" cy="3.9" r="0.65" fill="currentColor" />
    </svg>
  );
}

/** 滑過多久才出現說明框（設計稿 .hastip:hover 的 .25s）。 */
const TIP_DELAY_MS = 250;

/**
 * 說明圖示＋說明框（設計稿 .ib 與 .tip.fl）：圖示 22px 圓、第二層字色，滑過或打開時變亮、底色淡白；可點範圍往外撐到 44px。
 * 說明框 13px、行高 1.75、字距 0.02em、閱讀字色，內距 14／16，框線 border；滑過、點一下、Enter／空白鍵打開，
 * 再點一下、點別處、按 Esc 關掉（EXPERIENCE「為什麼要對照」的說明）。底色用不透明的頁面底色（同 InfoPopover 的理由）。
 * 位置照設計稿：圖示下緣往下 8px（框的上緣離圖示上緣 30px）、往左 16px；放不下時 Base UI 往內推，不撐出橫向捲軸。
 */
export function TrendTip({
  label,
  width,
  align = "start",
  children,
}: {
  label: string;
  /** 說明框的寬度（設計稿：桌機 300 或 340、手機 260 或 280）。 */
  width: number;
  align?: "start" | "end";
  children: ReactNode;
}) {
  const triggerId = useId();
  return (
    <Popover.Root>
      <Popover.Trigger
        id={triggerId}
        aria-label={label}
        openOnHover
        delay={TIP_DELAY_MS}
        data-trend-tip
        className="relative inline-flex size-[22px] shrink-0 cursor-pointer items-center justify-center rounded-full bg-transparent p-[0px] text-text-secondary transition-[color,background-color] duration-200 after:absolute after:-inset-[11px] hover:bg-clear-button-hover hover:text-text-primary data-[popup-open]:bg-clear-button-hover data-[popup-open]:text-text-primary"
      >
        <InfoIcon />
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner side="bottom" align={align} sideOffset={8} alignOffset={align === "start" ? -16 : -8} collisionPadding={16} className="z-10">
          <Popover.Popup
            aria-labelledby={triggerId}
            style={{ width }}
            className="box-border max-w-[calc(100vw-32px)] border border-border bg-background px-[16px] py-[14px] text-left font-body text-s13 leading-175 tracking-002 whitespace-normal text-text-reading transition-[opacity,transform] duration-200 data-[ending-style]:-translate-y-1 data-[ending-style]:opacity-0 data-[starting-style]:-translate-y-1 data-[starting-style]:opacity-0"
          >
            {children}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}

/** 說明框裡的一段（第二段起上面空 8px，設計稿 span display:block; margin-top:8px）。 */
export function TipParagraph({ first = false, children }: { first?: boolean; children: ReactNode }) {
  return <span className={first ? "block" : "mt-[8px] block"}>{children}</span>;
}

/**
 * 兩選一的按鈕（設計稿 .seg 與 .vsg）：14px、字距 0.04em，平常第二層字色，滑過或選中變亮，選中的字下面一條金色底線（字的上下 5px）。
 * 看得到的 32px 高，按鈕本身 44px（ADR-0037），負外距抵掉。`wide` 是「圖」「表格」：至少 44 寬、字靠右。
 */
export function SegButton({
  pressed,
  onClick,
  wide = false,
  height = "row",
  children,
}: {
  pressed: boolean;
  onClick: () => void;
  wide?: boolean;
  /** `row` 是篩選列（看得到的 32px）；`tall` 是放大後的換主題（44px，設計稿 style="height: 44px"）。 */
  height?: "row" | "tall";
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      className={`group inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] text-s14 leading-normal tracking-004 whitespace-nowrap transition-[color] duration-200 hover:text-text-primary ${
        height === "row" ? "-my-[6px]" : ""
      } ${wide ? "min-w-tap-target justify-end" : ""} ${pressed ? "text-text-primary" : "text-text-secondary"}`}
    >
      <span className={`border-b py-[5px] transition-[border-color] duration-200 ${pressed ? "border-accent-gold" : "border-transparent"}`}>{children}</span>
    </button>
  );
}

/** 篩選列的分隔線（設計稿 .sep：1×18、框線色）。 */
export function Separator() {
  return <span aria-hidden="true" className="h-[18px] w-px shrink-0 bg-border" />;
}

/**
 * 訊息條（設計稿 trend_v5.js 的 msg()：上面 48px、最寬 760、間隔 14；13px 圖示第二層字色；17px、行高 1.7 的主要文字色；
 * 後面可以接一顆 36px 高的膠囊按鈕）。錯誤用 ListParts 的 ErrorBar（紅色圖示、role=alert），這裡是「至少選一本期刊」「沒有符合的論文」。
 */
export function TrendMessage({ text, action, onAction, tight = false }: { text: string; action?: string; onAction?: () => void; tight?: boolean }) {
  return (
    <div role="status" className={`${tight ? "mt-[20px]" : "mt-[48px]"} flex max-w-reading-width flex-wrap items-center gap-[14px]`}>
      <span className="flex text-text-secondary">
        <NoticeIcon />
      </span>
      <p className="text-s17 leading-170 text-text-primary">{text}</p>
      {action === undefined || onAction === undefined ? null : (
        <div className="ml-[10px]">
          {/* 看得到的按鈕 36px 高（設計稿），按鈕本身 44px（ADR-0037），負外距抵掉。 */}
          <button type="button" onClick={onAction} className="group -my-1 inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]">
            <span className="inline-flex h-[36px] items-center rounded-full border border-border px-[20px] text-s14 tracking-006 text-text-primary transition-[border-color] duration-250 group-hover:border-text-primary">
              {action}
            </span>
          </button>
        </div>
      )}
    </div>
  );
}

/** 等寬數字（DM Mono）：設計稿 mono() 的字距 0.04em。 */
export function Mono({ className, children }: { className: string; children: ReactNode }) {
  return <span className={`font-mono tracking-004 ${className}`}>{children}</span>;
}
