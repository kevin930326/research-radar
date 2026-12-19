import { Dialog } from "@base-ui/react/dialog";
import { Link } from "@tanstack/react-router";
import { useCallback, useId, useRef, useState, type FocusEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { DESKTOP_QUERY, useCloseAcrossBreakpoint } from "../../hooks/use-close-across-breakpoint";
import { formatCount, splitTemplate } from "../../pages/paper-format";
import { TRACKING_START_YEAR, appliedFilterCount, clearConditions } from "../../pages/search-filters";
import type { ClearTarget } from "./FilterMenus";
import { journalValue, topicValue, yearValue, type FilterState } from "./filters";
import { JournalOptions, MatchSwitch, TopicOptions, YearOptions } from "./FilterLists";
import { Caret, CrossIcon, FilterIcon } from "./parts";

// 手機（899px 以下）的篩選（EXPERIENCE.md 畫面 12 第 8 點、設計稿 search-no-box.html 的 .mfbtn 與 .msw）：
// 篩選收成一個「篩選」按鈕，有套用時按鈕變暖白底並寫套用了幾項。點開是滿版（由下往上滑入，減少動態時直接出現）：
// 期刊、年份、主題三段，一次展開一段、打開時展開第一段「期刊」（設計稿的腳本就是這樣：點開時第一段展開，
// 點另一段標題時其他段收起來），段落標題右邊寫目前選了什麼；最下面固定「看 N 篇」與「清除篩選」。
// 選了立刻套用（和桌機一樣寫進網址），所以「看 N 篇」的 N 就是目前條件的篇數（API 的 total），按了關上。
// 行為用 Base UI Dialog（ADR-0010）：焦點留在裡面、Esc 關上、關上後焦點回到「篩選」。
// 視窗變寬到桌機版時關上（桌機沒有這個畫面），焦點移到桌機的第一個篩選標籤（「篩選」按鈕已經看不到；審查 S2-4）。
// 外殼（FilterSheet）和示範站論文清單（Story 3.14 示範站）共用：段落的選項與「清除篩選」連到哪裡由頁面給。

/** 滿版篩選的一段（可以展開收起）：標題、目前選了什麼、選項。 */
export interface FilterSection {
  key: string;
  label: string;
  value: string | null;
  body: ReactNode;
  /**
   * 這一段展開時放在底部「看 N 篇」上面一行的東西：主題、方法的「任一個／同時符合」（Story 3.20；設計稿
   * filter-match-mode.html 的手機 .mm，固定在底部那一列裡，清單再長也看得到、不會把選項往下推）。
   */
  footer?: ReactNode;
}

interface MobileFiltersProps {
  state: FilterState;
  /** 目前條件的篇數（API 的 total）；還不知道是 null。 */
  total: number | null;
  /** 篩選按鈕右邊、和它排在一起的東西（帶進來的條件標籤、「清除篩選」）。 */
  children?: ReactNode;
}

/** 找論文的手機篩選：期刊、年份、主題三段；「清除篩選」連到只留範圍的網址。 */
export function MobileFilters({ state, total, children }: MobileFiltersProps) {
  const { t } = useTranslation("search");
  const { t: tp } = useTranslation("paper");
  const count = appliedFilterCount(state.params);
  const unclassified = tp("paper.classification.unclassified");
  const sections: FilterSection[] = [
    { key: "journal", label: t("search.filter.journal"), value: journalValue(state, t), body: <JournalOptions state={state} size="sheet" /> },
    {
      key: "year",
      label: t("search.filter.year"),
      value: yearValue(state),
      body: <YearOptions state={state} size="sheet" startYear={TRACKING_START_YEAR} />,
    },
    {
      key: "topic",
      label: t("search.filter.topic"),
      value: topicValue(state, t, unclassified),
      body: <TopicOptions state={state} size="sheet" />,
      footer: <MatchSwitch state={state} field="topic" label={t("search.filter.topic")} size="sheet" />,
    },
  ];
  return (
    <FilterSheet
      count={count}
      total={total}
      sections={sections}
      // 連到「只留範圍」的網址（設計稿是連結）。
      clear={{ to: "/search", search: clearConditions(state.params) }}
    >
      {children}
    </FilterSheet>
  );
}

interface FilterSheetProps {
  /** 有套用幾項（按鈕寫「篩選 · N」；0 是「篩選」）。 */
  count: number;
  /** 目前條件的篇數；還不知道是 null。 */
  total: number | null;
  /** 一段一段的選項（打開時展開第一段）。 */
  sections: FilterSection[];
  /** 各段之後、底部之前的東西（示範站的「有摘要」「有完整內容」）。 */
  extra?: ReactNode;
  /**
   * 底部的「清除篩選」連到哪裡（有套用時才出現）。傳資料、由外殼自己畫連結：傳元件的話，頁面每次重繪都是新的元件，
   * 連結會被拆掉重建，停在上面的焦點會掉（審查 3.14 P2）。
   */
  clear: ClearTarget;
  /** 篩選按鈕右邊、和它排在一起的東西。 */
  children?: ReactNode;
  /** 「篩選」按鈕那一排離上面多遠（找論文 12px；示範站論文清單 14px，設計稿）。 */
  rowMarginClass?: string;
}

/**
 * 全站的鍵盤焦點外框（styles.css 的 `:focus-visible`：`outline: 1px`、`outline-offset: 4px`）往元件外面多畫的寬度。
 * 量「有沒有被蓋住」時把它算進去，捲出來之後外框才不會被固定的那一列切掉（epic-3o SUMMARY 第 5 節第 2 項，Kevin 選 A；
 * 論文頁底部列的 scroll-padding-bottom 也把外框算進去，styles.css 的「再加焦點外框（1px）與外擴（4px）」）。這裡只用在
 * revealFocused 的量法；捲動區的 scroll-padding 不加（見 attachPopup）。改了外框要一起改。
 */
const FOCUS_RING_WIDTH = 1;
const FOCUS_RING_OFFSET = 4;
const FOCUS_RING = FOCUS_RING_WIDTH + FOCUS_RING_OFFSET;

/**
 * 焦點所在的元件（連外框）被固定的頂部（`head`）或底部（`foot`）那一列蓋住多少，捲動區（`popup`）就往回（或往下）捲多少。
 * 焦點移過來時（FilterSheet 的 onFocus）與底部那一列變高時（ResizeObserver）共用。
 * `footGrewBy`：底部那一列剛長高了多少。給了就只管「因為這次長高才被底部蓋住」的那一格（被蓋住的量不超過長高的量）：
 * 使用者自己把焦點捲出畫面、或焦點本來就在別處時不拉回來。
 * `byPointer`：`target` 是剛勾的那一格（不一定是鍵盤焦點），只在底部列長高時用，見 FilterSheet 的 `lastChanged`。
 *   用滑鼠或手指點的時候，有的瀏覽器（Safari、firefox）點勾選框不給焦點、也不先把它捲出來，所以那一格長高之前可能
 *   已經被蓋住幾 px：長高之前還看得到一部分就捲（連外框整格露出來），不受「只捲這次長高蓋住的」限制。
 */
function revealFocused(
  popup: HTMLElement,
  head: HTMLElement,
  foot: HTMLElement,
  target: Element | null,
  footGrewBy?: number,
  byPointer = false,
) {
  // 捲動區自己拿到焦點（例如焦點所在的元件被拆掉時）不算：它的上緣永遠在頂部列底下，量了會白白往上捲。
  // 焦點不在捲動區裡、或在上下那一列裡也不算。
  if (target === null || target === popup || !popup.contains(target) || head.contains(target) || foot.contains(target)) return;
  // 焦點移動時只管鍵盤移過來的焦點：用滑鼠或手指點的時候，瀏覽器（Mac 的 Safari、webkit）在按下那一刻就給焦點，這時一捲，
  // 放開時元件已經不在指頭底下，點擊就落空（epic-3n PR A 在本機 webkit 量到）。點的那一個本來就在看得到的地方。
  // 底部列長高是勾完（放開、change 之後）才發生，不會讓點擊落空，所以剛勾的那一格（byPointer）不看這條。
  if (!byPointer && !target.matches(":focus-visible")) return;
  const box = target.getBoundingClientRect();
  const boxTop = box.top - FOCUS_RING;
  const boxBottom = box.bottom + FOCUS_RING;
  const top = head.getBoundingClientRect().bottom;
  const bottom = foot.getBoundingClientRect().top;
  if (footGrewBy !== undefined) {
    // 「是不是這次長高才蓋住的」看元件本身（外框本來就可能被切掉一點，例如滑鼠點的那一格離底部不到 5px）；
    // 要捲的量連外框一起算。
    const coveredBox = box.bottom - bottom;
    const covered = boxBottom - bottom;
    const eligible = byPointer ? box.top < bottom + footGrewBy - 0.5 : coveredBox <= footGrewBy + 0.5;
    if (covered > 0 && eligible) popup.scrollTop += covered;
    return;
  }
  if (boxTop < top) popup.scrollTop -= top - boxTop;
  else if (boxBottom > bottom) popup.scrollTop += boxBottom - bottom;
}

/**
 * 手機滿版篩選的外殼（找論文與示範站論文清單共用）：「篩選」按鈕、滿版的標題與關閉、一段一段的選項（一次展開一段）、
 * 底部固定的「清除篩選」與「看 N 篇」。每一段的選項與「清除篩選」連到哪裡由使用的頁面給。
 */
export function FilterSheet({ count, total, sections, extra, clear, children, rowMarginClass = "mt-3" }: FilterSheetProps) {
  const { t } = useTranslation("search");
  const firstKey = sections[0]?.key ?? null;
  const [open, setOpen] = useState(false);
  const [section, setSection] = useState<string | null>(firstKey);
  const closedByBreakpoint = useRef(false);
  const popupRef = useRef<HTMLDivElement>(null);
  const headRef = useRef<HTMLDivElement>(null);
  const footRef = useRef<HTMLDivElement>(null);
  // 剛勾（或取消勾）的那一格：捲動區中段（不在頂部、底部那一列裡）的勾選框或單選送出 change 時記下（鍵盤的空白鍵、
  // 滑鼠、手指都會送）。手指點的時候焦點不一定在那一格上（各瀏覽器不同），所以不靠 document.activeElement 認；底部列
  // 長高時用它（attachPopup）。勾了但底部列沒有跟著長高（勾第三個、勾年份等）時不能一直留著，否則之後別的原因讓底部列
  // 長高會量到舊的那一格：React 處理 change 會同步重畫、ResizeObserver 在同一個畫面更新的版面之後回報，所以兩個畫面
  // 更新之後還沒用掉就清掉（只清自己記下的那一筆）。
  const lastChanged = useRef<HTMLInputElement | null>(null);
  // 頂部與底部那一列固定在捲動區的上下兩端；用 Tab 移動時，瀏覽器只把焦點捲進「捲動區」裡，不知道上下各黏著一條，
  // 選項會被捲到它們底下看不到（WCAG 2.4.11、ADR-0037；epic-3l PR E 審查 Y1）。捲動留白（scroll-padding）等於這兩條
  // 實際的高度：量出來的，不是寫死的值（底部那一列有「任一個／同時符合」時會變高），高度變了就重量。
  const attachPopup = useCallback((popup: HTMLDivElement | null) => {
    popupRef.current = popup;
    const head = headRef.current;
    const foot = footRef.current;
    // 單元測試的環境（jsdom）沒有 ResizeObserver。
    if (popup === null || head === null || foot === null || typeof ResizeObserver === "undefined") return;
    let footHeight = foot.offsetHeight;
    const observer = new ResizeObserver(() => {
      // 捲動留白只等於上下兩條的高度，不加外框：瀏覽器用滑鼠或手指給焦點時也照它捲，加了就會在點下去那一刻多捲幾 px
      //（#158 的「點的不捲」；epic-3p 量到滑鼠點離底部 4px 的那一格被捲 1px）。外框只在 revealFocused（只管鍵盤）裡算。
      popup.style.scrollPaddingTop = `${head.offsetHeight}px`;
      popup.style.scrollPaddingBottom = `${foot.offsetHeight}px`;
      // 焦點沒有移動、底部那一列自己變高時（勾到第二個主題，底部多出「任一個／同時符合」那一行），剛勾的那一格可能被蓋住：
      // 用同一套量法再看一次，只捲「這次長高蓋住的」那一截（epic-3n SUMMARY 第 6 節第 2 項）。鍵盤、滑鼠、手指都一樣
      // （epic-3o SUMMARY 第 5 節第 3 項，Kevin 選 A）：剛勾的那一格是 lastChanged（見下面），用完就清掉；沒有、或它
      // 用不上（已經拆掉）時，照舊量鍵盤焦點。
      // 變矮或高度沒變時不量、不捲。
      const grewBy = foot.offsetHeight - footHeight;
      footHeight = foot.offsetHeight;
      const changed = lastChanged.current;
      if (grewBy <= 0) return;
      lastChanged.current = null;
      if (changed !== null && changed.isConnected) revealFocused(popup, head, foot, changed, grewBy, true);
      else revealFocused(popup, head, foot, document.activeElement, grewBy);
    });
    observer.observe(head);
    observer.observe(foot);
    return () => {
      observer.disconnect();
      popupRef.current = null;
    };
  }, []);
  // firefox 只在焦點完全看不到時才照捲動留白捲動：焦點落在上半部（或下半部）一部分被固定那一列蓋住的元件上時，它不捲
  //（epic-3l PR E 的 CI、epic-3n PR A 在 firefox 重現）。所以焦點一進來就自己量：被蓋住多少，捲動區就往回（或往下）捲多少。
  // focus 事件比瀏覽器自己把焦點捲進來還早，所以三種引擎都是這段先捲；瀏覽器接著照捲動留白檢查，已經看得到就不再捲。
  // 只看鍵盤的焦點（見 revealFocused）。
  const keepFocusInView = (event: FocusEvent<HTMLDivElement>) => {
    const head = headRef.current;
    const foot = footRef.current;
    if (head === null || foot === null) return;
    revealFocused(event.currentTarget, head, foot, event.target);
  };
  const bodyId = useId();
  const firstSectionRef = useRef<HTMLButtonElement>(null);
  // 沒有分段的（我的文獻庫只有 extra 裡的單選與勾選框；Story 6.11 審查 T4）：移到面板裡第一個選項。
  const focusFirst = () => (firstSectionRef.current ?? popupRef.current?.querySelector<HTMLElement>("input"))?.focus();
  const footer = sections.find(({ key }) => key === section)?.footer ?? null;
  const changeOpen = (next: boolean) => {
    if (next) setSection(firstKey);
    setOpen(next);
  };
  useCloseAcrossBreakpoint(open, DESKTOP_QUERY, () => {
    closedByBreakpoint.current = true;
    setOpen(false);
  });
  return (
    <Dialog.Root open={open} onOpenChange={changeOpen}>
      <div className={`${rowMarginClass} flex flex-wrap items-center gap-2 split:hidden`}>
        {/* 看得到的按鈕 36px 高（設計稿），按鈕本身 44px（ADR-0037），負外距讓這一排和設計稿一樣高。 */}
        <Dialog.Trigger data-mobile-filter className="group -my-1 inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]">
          <span
            className={`inline-flex h-[36px] items-center gap-[9px] rounded-full border px-4 text-s13 leading-normal tracking-004 transition-[border-color,color,background-color] duration-200 ${
              count > 0 ? "border-text-primary bg-text-primary text-on-button" : "border-border text-text-reading"
            }`}
          >
            <FilterIcon />
            <span>{count > 0 ? t("search.mobile.filterCount", { count }) : t("search.mobile.filter")}</span>
          </span>
        </Dialog.Trigger>
        {children}
      </div>
      <Dialog.Portal>
        <Dialog.Popup
          ref={attachPopup}
          onFocus={keepFocusInView}
          onChangeCapture={(event) => {
            const input = event.target;
            if (!(input instanceof HTMLInputElement) || (input.type !== "checkbox" && input.type !== "radio")) return;
            if (headRef.current?.contains(input) === true || footRef.current?.contains(input) === true) return;
            lastChanged.current = input;
            requestAnimationFrame(() =>
              requestAnimationFrame(() => {
                if (lastChanged.current === input) lastChanged.current = null;
              }),
            );
          }}
          finalFocus={() => {
            // 關閉動畫（0.25 秒）結束時才還焦點。
            // 焦點已經移到別處（關的同時點了或聚焦在別的東西上）就留在那裡，不拉回「篩選」（同 FilterMenus.tsx 的 finalFocus，
            // epic-3j 6-2）。Base UI 本來有這個保護，但 finalFocus 給函式時會跳過它（連回傳 true 也一樣），所以自己判斷；不要改回 `return true`。
            // 焦點還在滿版篩選裡、或落在 body（滿版一關就不能聚焦，Esc 關掉時焦點會先落到這裡）才照常回到「篩選」。
            const active = document.activeElement;
            const returnFocus = active === null || active === document.body || popupRef.current?.contains(active) === true;
            if (closedByBreakpoint.current) {
              closedByBreakpoint.current = false;
              // 變寬到桌機寬度關上的：交給桌機版的第一個篩選標籤；焦點已經在別處一樣不搶（epic-3l C 審查 X7）。
              return returnFocus ? document.querySelector<HTMLElement>("[data-filter-chip]") : false;
            }
            return returnFocus;
          }}
          className="fixed inset-[0px] z-10 overflow-y-auto bg-background leading-normal tracking-0 text-text-primary transition-transform duration-250 data-[ending-style]:translate-y-full data-[starting-style]:translate-y-full split:hidden"
        >
          <div className="mx-auto flex min-h-full w-full max-w-[430px] flex-col">
            {/* 頂部（「篩選」與關閉）固定在上面，捲動時只有中間的選項動（底部那一列本來就固定；epic-3k 量到、epic-3l PR E 修）。
                z-10：選項是 relative，排在後面會畫到固定的頂部上面。 */}
            <div
              ref={headRef}
              className="sticky top-[0px] z-10 flex items-center justify-between border-b border-hairline bg-background py-[10px] pr-2 pl-[20px]"
            >
              <Dialog.Title className="font-title-zh text-section-title-zh text-s22 leading-normal text-text-primary">
                {t("search.mobile.filter")}
              </Dialog.Title>
              <Dialog.Close
                aria-label={t("search.mobile.close")}
                className="flex size-tap-target cursor-pointer items-center justify-center bg-transparent text-text-reading"
              >
                <CrossIcon size={14} />
              </Dialog.Close>
            </div>
            {sections.map(({ key, label, value, body }, index) => {
              const expanded = section === key;
              return (
                <div key={key} data-filter-section={key} className="border-b border-hairline">
                  <button
                    ref={index === 0 ? firstSectionRef : undefined}
                    type="button"
                    aria-expanded={expanded}
                    aria-controls={`${bodyId}-${key}`}
                    onClick={() => setSection(expanded ? null : key)}
                    className="flex h-[56px] w-full cursor-pointer items-center gap-3 bg-transparent px-[20px] text-left text-s16 tracking-004 text-text-primary"
                  >
                    <span>{label}</span>
                    <span className="ml-auto min-w-[0px] truncate text-s13 tracking-004 text-text-reading">{value}</span>
                    <Caret className={`text-text-secondary transition-transform duration-200 ${expanded ? "rotate-180" : ""}`} />
                  </button>
                  <div id={`${bodyId}-${key}`} hidden={!expanded} className="pb-[10px]">
                    {expanded ? body : null}
                  </div>
                </div>
              );
            })}
            {extra}
            <div ref={footRef} className="sticky bottom-[0px] mt-auto border-t border-hairline bg-background">
              {footer}
              <div className="flex items-center justify-between gap-4 px-[20px] py-[14px]">
              {count > 0 ? (
                // 按了它會不見，焦點先移到第一段的標題（審查 S2-3）。
                <Link
                  to={clear.to}
                  search={clear.search}
                  replace
                  resetScroll={false}
                  onClick={focusFirst}
                  data-sheet-clear
                  className="inline-flex min-h-tap-target items-center text-s14 tracking-004 text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline"
                >
                  {t("search.filter.clearAll")}
                </Link>
              ) : null}
              <span />
              <Dialog.Close className="h-12 cursor-pointer rounded-full bg-text-primary px-[28px] text-button tracking-006 text-on-button">
                {total === null
                  ? t("search.results.loading")
                  : // 數字自成一段（設計稿 .mgo 的 span），樣式和前後的字一樣。
                    splitTemplate(t("search.mobile.apply")).map((part, index) =>
                      part.slot === null ? part.text : <span key={index}>{formatCount(total)}</span>,
                    )}
              </Dialog.Close>
            </div>
            </div>
          </div>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
