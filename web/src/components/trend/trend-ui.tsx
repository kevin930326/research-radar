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

/** 1200px 以上（ADR-0010 的 desktop 斷點）。 */
const WIDE_QUERY = "(min-width: 1200px)";

/**
 * 1200px 以上（桌機寬的版面）。900–1199 的表格欄寬另外排（審查 P13：「到 11/12」與格子的字不壓到隔壁）；
 * 跨過斷點時重新渲染。不能量寬度（單元測試）時當寬的。
 */
export function useWide(): boolean {
  const subscribe = useCallback((onChange: () => void) => {
    if (!canMatchMedia()) return () => {};
    const query = window.matchMedia(WIDE_QUERY);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  const read = () => !canMatchMedia() || window.matchMedia(WIDE_QUERY).matches;
  return useSyncExternalStore(subscribe, read, () => true);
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
 * 滑過或鍵盤聚焦變成主要文字色，0.2 秒漸變。字色由用的地方給。
 */
export const TREND_LINK_LOOK =
  "group/link underline decoration-text-primary/38 decoration-1 underline-offset-[6px] transition-[text-decoration-color] duration-200 hover:decoration-text-primary focus-visible:decoration-text-primary";

/**
 * 連結的盒子都是行內塊、至少 44×44（ADR-0037；量的是盒子本身）。高度：上下內距加上同樣大小的負外距（用的地方給，
 * `py-[N] -my-[N]`，N 讓「一行的高度＋2N」至少 44），外距盒剛好是原本那一行的高度、基線就是字的基線，行距與字的位置不變；
 * min-h-tap-target 只在字型還沒載完、行高比較矮時補足。
 *
 * 字另外包一層 LinkText（行內塊）：設計稿比對量的是有字的那一層，包起來之後它的大小、位置和原本的行內連結相同；
 * 底線畫在它自己身上（行內塊不會接到外層連結的底線，所以不會畫兩條），滑過或聚焦跟著連結變亮。連結本身的底線設定照舊。
 * 句子中間的連結不包（比對只看行內連結的樣式；字直接在連結裡）。
 */
export const TREND_LINK_TEXT_CLASS =
  "inline-block underline decoration-text-primary/38 decoration-1 underline-offset-[6px] transition-[text-decoration-color] duration-200 group-hover/link:decoration-text-primary group-focus-visible/link:decoration-text-primary";

export function LinkText({ children }: { children: ReactNode }) {
  return <span className={TREND_LINK_TEXT_CLASS}>{children}</span>;
}

/**
 * 句子裡、小圖右上的篇數連結（小圖的字用 LinkText 包）：寬度用左右各 8px 內距撐（「5 篇」29px＋16＝45），
 * 同樣大小的負外距抵掉，前後的字不動；min-w-tap-target 是保底（字型比較窄、撐不到 44 時才有作用；審查 P4）。
 * 高度見上面（用的地方給上下的內距與負外距；上下不一定一樣多：和上一行、下一行的可點範圍不能重疊，審查 P4）。
 */
export const TREND_LINK_CLASS = `${TREND_LINK_LOOK} inline-block min-h-tap-target min-w-tap-target -mx-[8px] px-[8px]`;

/**
 * 讀數的大數字（原始篇數；字用 LinkText 包。桌機 28px、手機 24px，行高 1）：寬度用左右各 16px 內距撐（一位數 24px 約 14px＋32＝46），
 * 負外距抵掉。高度多的部分大多往上長，下緣停在和第二行之間的一半（第二行的篇數連結從那裡往下長；兩個不重疊，審查 P4）：
 * 手機 24＋15.8125（上）＋4.1875（下）；桌機 28＋12＋4（1200 以上兩行間隔 8），900–1199 間隔 12 所以 28＋10＋6。
 * 手機上面的主題標題按鈕在標題字的上方補高度（TopicTitleMenu），往上 15.8125 剛好到標題字的下緣，不會碰到它。
 */
export const TREND_BIG_LINK_CLASS = `${TREND_LINK_LOOK} inline-block min-h-tap-target min-w-tap-target -mx-[16px] px-[16px] -mt-[15.8125px] pt-[15.8125px] -mb-[4.1875px] pb-[4.1875px] split:-mt-[10px] split:pt-[10px] split:-mb-[6px] split:pb-[6px] desktop:-mt-[12px] desktop:pt-[12px] desktop:-mb-[4px] desktop:pb-[4px]`;

/**
 * 讀數第二行的篇數連結的高度（接在 TREND_LINK_CLASS 後面）：從和第一行之間的一半往下長（見 TREND_BIG_LINK_CLASS）。
 * 字高 19.5：手機上 2.8125、下 21.6875（1/64px 的倍數，見 TopicTitleMenu）；900–1199 上 6、下 18.5；1200 以上上 4、下 20.5。手機的下緣會伸進主圖上面 5.7px 的留白
 * （主圖點了是選年份；版面不能動，擠不下，列在 fix3-decisions）。
 */
export const TREND_READOUT_LINE_CLASS =
  "-mt-[2.8125px] pt-[2.8125px] -mb-[21.6875px] pb-[21.6875px] split:-mt-[6px] split:pt-[6px] split:-mb-[18.5px] split:pb-[18.5px] desktop:-mt-[4px] desktop:pt-[4px] desktop:-mb-[20.5px] desktop:pb-[20.5px]";

/**
 * 表格格子裡靠右的篇數連結（字用 LinkText 包）：盒子至少 44 寬，字靠右（仍貼在原本的右緣），從字往左撐。左外距 -44px：
 * 在這一行裡只佔「字寬 − 44」（不到 44 時是 0），格子比 44 窄（桌機 900–1199 的展開各期刊約 39px）也不會把字往右擠，
 * 盒子往左多出來的部分落在欄與欄的間隔裡。這一行裡不能再放別的東西（「覆蓋率低」的小圈要放進連結裡）。
 * 高度見上面（用的地方給 `py-[N] -my-[N]`）。
 */
export const TREND_CELL_LINK_CLASS = `${TREND_LINK_LOOK} -ml-[44px] inline-block min-h-tap-target min-w-tap-target text-right`;

/**
 * 篇數連到找論文的條件：選的期刊（全部時是 null）、年份（頭尾；一年時兩個一樣，主題交集清單是最近三年）、
 * 主題（全部論文時是空的；主題交集是兩個主題，找論文要「同時符合」，Story 3.20）。
 */
export interface CountTarget {
  journals: readonly string[] | null;
  from: number;
  to: number;
  topics: readonly string[];
}

/**
 * 篇數連結（路由給：成員版連到找論文）。0 篇不叫這個（不是連結）。
 * `name`：給螢幕報讀器的名稱（看得到的字放在最前面；主題交集清單的「19 篇 電子商務 與 AI／資料分析」，審查 Q5）；省略是連結裡的字。
 */
export type CountLink = (target: CountTarget, children: ReactNode, className: string, name?: string) => ReactNode;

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
 * 說明圖示的可點範圍往哪裡撐到 44px（看得到的 22px 圓位置都不動）：`around` 四邊各 11px；`up` 往上 22px、左右各 11px
 * （下面緊接著別的可點的東西，例如小圖的按鈕）；`right` 往右 22px、上下各 11px（左邊緊接著「各期刊平均」）。審查 P4。
 */
export type TipReach = "around" | "up" | "right";

const TIP_REACH: Record<TipReach, string> = {
  around: "-m-[11px] items-center justify-center",
  up: "-mx-[11px] -mt-[22px] -mb-[0px] items-end justify-center",
  right: "-my-[11px] -ml-[0px] -mr-[22px] items-center justify-start",
};

/**
 * 說明圖示＋說明框（設計稿 .ib 與 .tip.fl）：圖示 22px 圓、第二層字色，滑過或打開時變亮、底色淡白；可點範圍往外撐到 44px（TipReach）。
 * 說明框 13px、行高 1.75、字距 0.02em、閱讀字色，內距 14／16，框線 border；滑過、點一下、Enter／空白鍵打開，
 * 再點一下、點別處、按 Esc 關掉（EXPERIENCE「為什麼要對照」的說明）。底色用不透明的頁面底色（同 InfoPopover 的理由）。
 * 位置照設計稿：圖示下緣往下 8px（框的上緣離圖示上緣 30px）、往左 16px；放不下時 Base UI 往內推，不撐出橫向捲軸。
 */
export function TrendTip({
  label,
  width,
  align = "start",
  reach = "around",
  children,
}: {
  label: string;
  /** 說明框的寬度（設計稿：桌機 300 或 340、手機 260 或 280）。 */
  width: number;
  align?: "start" | "end";
  reach?: TipReach;
  children: ReactNode;
}) {
  const triggerId = useId();
  // 說明框照看得到的 22px 圓定位（按鈕本身是 44×44，四邊各多 11px）。
  const iconRef = useRef<HTMLSpanElement>(null);
  return (
    <Popover.Root>
      {/* 按鈕本身 44×44（ADR-0037，量的是盒子本身），負外距抵掉多出來的 22px，外距盒仍是 22px，版面不動；看得到的圓在裡面。 */}
      <Popover.Trigger
        id={triggerId}
        aria-label={label}
        openOnHover
        delay={TIP_DELAY_MS}
        data-trend-tip
        className={`group ${TIP_REACH[reach]} inline-flex size-tap-target shrink-0 cursor-pointer bg-transparent p-[0px] text-text-secondary transition-[color] duration-200 hover:text-text-primary data-[popup-open]:text-text-primary`}
      >
        <span
          ref={iconRef}
          className="inline-flex size-[22px] items-center justify-center rounded-full transition-[background-color] duration-200 group-hover:bg-clear-button-hover group-data-[popup-open]:bg-clear-button-hover"
        >
          <InfoIcon />
        </span>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner anchor={iconRef} side="bottom" align={align} sideOffset={8} alignOffset={align === "start" ? -16 : -8} collisionPadding={16} className="z-10">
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
 * 看得到的 32px 高，按鈕本身 44px（ADR-0037），負外距抵掉。`wide` 是「圖」「表格」：至少 44 寬、字靠右；
 * 其他的左右各 8px 內距、同樣大小的負外距抵掉（「占比」29px＋16＝45），按鈕之間的間距不變；min-w-tap-target 是保底（審查 P4）。
 * `up`：多的 12px 全部往上長（手機篩選列第一排：下面隔 6px 就是第二排的按鈕，往下長會蓋到它，審查 P4）。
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
  /** `row` 是篩選列（看得到的 32px）；`up` 同 `row` 但多的高度往上長；`tall` 是放大後的換主題（44px，設計稿 style="height: 44px"）。 */
  height?: "row" | "up" | "tall";
  children: ReactNode;
}) {
  const reach = height === "row" ? "-my-[6px] items-center" : height === "up" ? "-mt-[12.5px] mb-[0.5px] items-end" : "items-center";
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      className={`group inline-flex h-tap-target min-w-tap-target cursor-pointer bg-transparent py-[0px] text-s14 leading-normal tracking-004 whitespace-nowrap transition-[color] duration-200 hover:text-text-primary ${reach} ${
        wide ? "justify-end px-[0px]" : "-mx-[8px] justify-center px-[8px]"
      } ${pressed ? "text-text-primary" : "text-text-secondary"}`}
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
