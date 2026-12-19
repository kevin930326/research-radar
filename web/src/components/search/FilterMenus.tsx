import { Popover } from "@base-ui/react/popover";
import { Link } from "@tanstack/react-router";
import { useId, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { PHONE_QUERY, useCloseAcrossBreakpoint } from "../../hooks/use-close-across-breakpoint";
import { TRACKING_START_YEAR } from "../../pages/search-filters";
import { journalValue, topicValue, yearValue, type FilterState } from "./filters";
import { JournalOptions, MatchSwitch, TopicOptions, YearOptions, hasMatchSwitch } from "./FilterLists";
import { Caret } from "./parts";

// 桌機（900px 以上）的三個篩選選單（設計稿 search-no-box.html 的 .chip.f 與 .menu）：期刊、年份、主題。
// 行為用 Base UI Popover（ADR-0010）：一次只開一個（開另一個等於點了外面）、點外面或按 Esc 關掉、焦點回到標籤；
// 視窗縮到手機寬度時關掉（標籤看不到了，審查 S2-4）。
// 標籤的報讀名稱由內容算出（「期刊 MIS Quarterly」），選了什麼也唸得到（審查 S2-2）。
// 底部的「清除」是連到拿掉這個篩選的網址的連結（設計稿）；按了它會不見，焦點先移到選單的第一個選項（審查 S2-3）。
// 有選的時候標籤變暖白底、後面接「· 選了什麼」；期刊與主題有選時選單底部才出現「清除」（年份選單沒有底部）。
// 和設計稿不同的地方（ADR-0037、Kevin 的決定）：
// - 標籤看得到的高度 32px，按鈕本身 44px 高（透明），用負外距讓這一排的高度和設計稿一樣。
// - 選單沒有背景模糊（DESIGN.md「不用毛玻璃」，Kevin 2026-11-16 決定）。設計稿的底色是 92% 不透明＋模糊，後面的字被模糊掉；
//   不模糊時 92% 會讓後面的字透出來，所以底色用完全不透明的頁面底色 background（epic-3l PR E，Kevin 2026-11-27 決定修）。
// - 選單一律在標籤下方展開，下面放不下也不翻到上面或旁邊（設計稿 .menu.fl 固定 top: 40px；
//   翻到旁邊時會蓋住標題與旁邊的標籤，epic-3k 量到、epic-3l PR E 修）。放不下時頁面往下捲得到。
// - 期刊選項只有全名，沒有左邊的縮寫那一欄（Kevin 2026-11-20 決定先顯示全名，縮寫之後補）；
//   標籤上只選一本時寫全名，太長時單行截斷加省略號（設計稿沒有截斷的規則）。

/** 選單上緣離標籤上緣 40px（設計稿 .menu.fl 的 top: 40px）；按鈕比看得到的標籤上下各多 6px。 */
const MENU_TOP = 40;
const TAP_EXTRA = 6;
const CHIP_HEIGHT = 32;

/** 「清除」連到哪裡：路徑與網址參數。 */
export interface ClearTarget {
  to: "/search" | "/papers" | "/library";
  search: object;
}

interface MenuProps {
  label: string;
  value: string | null;
  /** 選單寬度（設計稿：期刊 490、年份與主題 260；示範站的主題 490、兩欄）。 */
  width: "wide" | "narrow";
  /**
   * 期刊與主題有選時底部「清除」連到的網址（找論文是 /search、示範站論文清單是 /papers，加上拿掉這個篩選的條件）；
   * 年份是 null。
   */
  clear: ClearTarget | null;
  /**
   * 主題、方法選單：底部那一列左邊的「任一個／同時符合」（Story 3.20）。只在那一欄選了兩個以上時給（hasMatchSwitch），
   * 給了就照設計稿 filter-match-mode.html 的 .mfoot 排：上下 6px、內容至少 32px 高、置中，「清除」靠右。
   * 沒給（期刊選單、只選一個時）照 search-no-box.html 的底部（上下 10px、靠右；README：其餘版面以那兩張為準，審查 B 的 F8）。
   */
  footerStart?: ReactNode;
  children: ReactNode;
}

/** 一個篩選選單（桌機）：標籤＋下拉的選項；找論文與示範站論文清單共用。 */
export function FilterMenu({ label, value, width, clear, footerStart, children }: MenuProps) {
  const { t } = useTranslation("search");
  const [open, setOpen] = useState(false);
  const labelId = useId();
  const popupRef = useRef<HTMLDivElement>(null);
  // 跨到手機寬度關掉時標籤已經藏起來，焦點改回手機的「篩選」按鈕（同 MobileFilters 的做法；確認審查 N4）。
  const closedByBreakpoint = useRef(false);
  const selected = value !== null;
  useCloseAcrossBreakpoint(open, PHONE_QUERY, () => {
    closedByBreakpoint.current = true;
    setOpen(false);
  });
  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger
        data-filter-chip
        className="group -my-[6px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]"
      >
        <span
          className={`inline-flex h-8 items-center gap-2 rounded-full border px-[14px] text-s13 leading-normal tracking-004 whitespace-nowrap transition-[border-color,color,background-color] duration-200 ${
            selected
              ? "border-text-primary bg-text-primary text-on-button"
              : "border-border text-text-reading group-hover:border-text-primary group-data-[popup-open]:border-text-primary group-data-[popup-open]:text-text-primary"
          }`}
        >
          <span id={labelId}>{label}</span>
          {value === null ? null : (
            // 分隔點和選的值在同一段字裡（設計稿 .vl）；太長時整段單行截斷加省略號。
            <span className="max-w-[240px] min-w-[0px] truncate">
              <i aria-hidden="true" className="pr-[7px] not-italic opacity-55">
                ·
              </i>
              {value}
            </span>
          )}
          <Caret className="transition-transform duration-200 group-data-[popup-open]:rotate-180" />
        </span>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner
          side="bottom"
          align="start"
          sideOffset={MENU_TOP - (CHIP_HEIGHT + TAP_EXTRA)}
          collisionAvoidance={{ side: "none", fallbackAxisSide: "none" }}
          className="z-10"
        >
          <Popover.Popup
            ref={popupRef}
            aria-labelledby={labelId}
            finalFocus={() => {
              // 關閉動畫（0.2 秒）結束時才還焦點。這段時間裡已經點了別的標籤、開了別的選單、或點進標題輸入框，
              // 焦點就留在那裡，不拉回這個標籤：拉回來會把剛開的選單關掉，或焦點停在錯的標籤上（epic-3j 查到的）。
              // Base UI 本來有「焦點已經移到別處就不還」的保護，但 finalFocus 給函式時會跳過它（連回傳 true 也一樣），
              // 所以這裡自己判斷；不要改回 `return true`。
              // 焦點還在這個選單裡、或落在 body（選單一關就不能聚焦，Esc 關掉時焦點會先落到這裡）才照常回到標籤。
              const active = document.activeElement;
              const returnFocus = active === null || active === document.body || popupRef.current?.contains(active) === true;
              if (closedByBreakpoint.current) {
                closedByBreakpoint.current = false;
                // 縮到手機寬度關上的：交給手機版的「篩選」；焦點已經在別處一樣不搶（epic-3n C-4，同 MobileFilters.tsx 的 X7）。
                return returnFocus ? document.querySelector<HTMLElement>("[data-mobile-filter]") : false;
              }
              return returnFocus;
            }}
            className={`box-border max-w-[calc(100vw-40px)] border border-border bg-background leading-normal tracking-0 text-text-primary transition-[opacity,transform] duration-200 data-[ending-style]:-translate-y-1 data-[ending-style]:opacity-0 data-[starting-style]:-translate-y-1 data-[starting-style]:opacity-0 ${
              width === "wide" ? "w-[490px]" : "w-[260px]"
            }`}
          >
            <div className="py-2">{children}</div>
            {clear !== null && selected ? (
              <div
                className={`flex border-t border-hairline px-4 text-s13 ${
                  footerStart === undefined ? "justify-end py-[10px]" : "min-h-[45px] items-center gap-4 py-[6px]"
                }`}
              >
                {footerStart}
                <Link
                  to={clear.to}
                  search={clear.search}
                  replace
                  resetScroll={false}
                  onClick={() => popupRef.current?.querySelector<HTMLElement>("input")?.focus()}
                  className="-my-[13px] ml-auto inline-flex min-h-tap-target min-w-tap-target items-center justify-end text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline"
                >
                  {t("search.filter.clear")}
                </Link>
              </div>
            ) : null}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}

/** 三個篩選選單（桌機）。 */
export function FilterMenus({ state }: { state: FilterState }) {
  const { t } = useTranslation("search");
  const { t: tp } = useTranslation("paper");
  const unclassified = tp("paper.classification.unclassified");
  return (
    <>
      <FilterMenu
        label={t("search.filter.journal")}
        value={journalValue(state, t)}
        width="wide"
        clear={{ to: "/search", search: { ...state.params, journal: undefined, shown: undefined } }}
      >
        <JournalOptions state={state} size="menu" />
      </FilterMenu>
      <FilterMenu label={t("search.filter.year")} value={yearValue(state)} width="narrow" clear={null}>
        <YearOptions state={state} size="menu" startYear={TRACKING_START_YEAR} />
      </FilterMenu>
      <FilterMenu
        label={t("search.filter.topic")}
        value={topicValue(state, t, unclassified)}
        width="narrow"
        clear={{ to: "/search", search: { ...state.params, topic: undefined, topic_match: undefined, shown: undefined } }}
        footerStart={
          hasMatchSwitch(state, "topic") ? <MatchSwitch state={state} field="topic" label={t("search.filter.topic")} size="menu" /> : undefined
        }
      >
        <TopicOptions state={state} size="menu" />
      </FilterMenu>
    </>
  );
}
