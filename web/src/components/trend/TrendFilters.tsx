import { Popover } from "@base-ui/react/popover";
import { useId, useRef, useState, type ReactNode, type RefObject } from "react";
import { useTranslation } from "react-i18next";

import { journalAbbreviation } from "../../pages/CoveragePage";
import { AIS_CORE_JOURNALS } from "../../pages/search-filters";
import { Caret, FilterOption } from "../search/parts";
import { SegButton, Separator, TipParagraph, TrendTip } from "./trend-ui";
import { MISSING } from "./trend-view";

// 趨勢頁的篩選列（EXPERIENCE 畫面 5「篩選列」；設計稿 trend.html 的 .fbar）。
// 桌機一排：期刊按鈕｜占比、原始篇數｜全部論文一起算、各期刊平均＋說明圖示｜靠右 圖、表格。
//   選原始篇數時第三組和它前面的分隔線收起來（在最右邊，其他控制不會移位）。
// 手機兩排：占比、原始篇數……靠右 圖、表格；下一排期刊按鈕與一顆同樣樣式的「全部論文一起算」按鈕（點開兩個選項與三句說明）。
// 「圖」「表格」在載入中、沒有載入成功、一本期刊都沒選時不顯示（設計稿 syncControls）。
//
// 期刊選單和找論文的（components/search/FilterMenus.tsx 的 FilterMenu、FilterLists.tsx 的 JournalOptions）樣子不同到不能共用，另寫：
// - 按鈕上的字是「全部 14 本期刊」「AIS 核心 11 本」「選了 3 本期刊」（找論文是「期刊 · 選了什麼」），沒選滿時暖白底但後面不接值；
// - 選單最上面兩個快選「全部 14 本」「AIS 核心 11 本」，選中的那個暖白底（找論文沒有快選列）；
// - 每本期刊一列左邊是縮寫（DM Mono 13px、78px 寬）、右邊全名（找論文只有全名，Kevin 2026-11-20 決定縮寫之後補）。
// 共用的部分：選項元件 FilterOption、小箭頭 Caret、「AIS 核心 11 本」的名單 AIS_CORE_JOURNALS、期刊縮寫 journalAbbreviation，
// 以及 FilterMenu 的做法（Base UI Popover、看得到 32px 的標籤放在 44px 高的按鈕裡、選單底色用不透明的頁面底色、不翻到上面）。

/** 選單上緣離標籤上緣 40px（設計稿 .menu.fl 的 top: 40px）；按鈕比看得到的標籤上下各多 6px。 */
const MENU_TOP = 40;
const TAP_EXTRA = 6;
const CHIP_HEIGHT = 32;
/** 手機的選單：篩選列下面 8px、350px 寬（設計稿 .pp[data-mobile="1"] .fbar .menu.fl）。 */
const PHONE_MENU_GAP = 8;

export interface FilterValues {
  /** 選的期刊（照設定檔的順序）。 */
  journals: readonly string[];
  /** 全部期刊（顯示名稱的順序）與全名。 */
  allJournals: readonly { key: string; name: string }[];
  count: boolean;
  equal: boolean;
  table: boolean;
  /** 「圖」「表格」要不要顯示。 */
  showView: boolean;
}

export interface FilterActions {
  setJournals: (journals: readonly string[]) => void;
  setCount: (count: boolean) => void;
  setEqual: (equal: boolean) => void;
  setTable: (table: boolean) => void;
}

/** 「全部 14 本」「AIS 核心 11 本」：選的剛好是這一組。 */
function isAis(journals: readonly string[], all: readonly string[]): boolean {
  const ais = AIS_CORE_JOURNALS.filter((key) => all.includes(key));
  return journals.length === ais.length && ais.length > 0 && ais.every((key) => journals.includes(key));
}

export function TrendFilters({ values, actions, phone }: { values: FilterValues; actions: FilterActions; phone: boolean }) {
  const { t } = useTranslation("trend");
  const barRef = useRef<HTMLDivElement>(null);
  // 手機第一排的按鈕多的高度往上長（下面隔 6px 是第二排；審查 P4）。
  const row = phone ? "up" : "row";
  const mode = (
    <div className={`flex flex-wrap gap-x-[22px] ${phone ? "flex-auto" : ""}`}>
      <SegButton height={row} pressed={!values.count} onClick={() => actions.setCount(false)}>
        {t("trend.mode.share")}
      </SegButton>
      <SegButton height={row} pressed={values.count} onClick={() => actions.setCount(true)}>
        {t("trend.mode.count")}
      </SegButton>
    </div>
  );
  const view = values.showView ? (
    <div role="group" aria-label={t("trend.view.label")} className="ml-auto flex gap-x-[6px]">
      <SegButton wide height={row} pressed={!values.table} onClick={() => actions.setTable(false)}>
        {t("trend.view.chart")}
      </SegButton>
      <SegButton wide height={row} pressed={values.table} onClick={() => actions.setTable(true)}>
        {t("trend.view.table")}
      </SegButton>
    </div>
  ) : null;
  const tips = (
    <>
      <TipParagraph first>{t("trend.weight.tipPooled")}</TipParagraph>
      <TipParagraph>{t("trend.weight.tipEqual")}</TipParagraph>
      <TipParagraph>{t("trend.weight.tipDiffer")}</TipParagraph>
    </>
  );
  if (phone) {
    return (
      <div ref={barRef} data-trend-filters className="relative mt-[20px] flex flex-wrap items-center gap-x-[20px] gap-y-[6px]">
        {mode}
        {view}
        <JournalMenu values={values} actions={actions} anchor={barRef} />
        {values.count ? null : (
          <Menu label={values.equal ? t("trend.weight.equal") : t("trend.weight.pooled")} filled={false} anchor={barRef} width={350}>
            {(close) => (
              <>
                <div className="py-2">
                  {([false, true] as const).map((equal) => (
                    <FilterOption
                      key={String(equal)}
                      type="radio"
                      name="trend-weight"
                      checked={values.equal === equal}
                      onChange={() => {
                        actions.setEqual(equal);
                        close();
                      }}
                      size="menu"
                      label={equal ? t("trend.weight.equal") : t("trend.weight.pooled")}
                    />
                  ))}
                  <div className="mt-[6px] border-t border-hairline px-[20px] pt-[12px] pb-[8px] text-s13 leading-175 tracking-002 text-text-secondary">{tips}</div>
                </div>
              </>
            )}
          </Menu>
        )}
      </div>
    );
  }
  return (
    <div ref={barRef} data-trend-filters className="mt-[26px] flex flex-wrap items-center gap-x-[24px] gap-y-[10px]">
      <JournalMenu values={values} actions={actions} anchor={null} />
      <Separator />
      {mode}
      {values.count ? null : (
        <>
          <Separator />
          <div className="flex flex-wrap items-center gap-x-[22px]">
            <SegButton pressed={!values.equal} onClick={() => actions.setEqual(false)}>
              {t("trend.weight.pooled")}
            </SegButton>
            <SegButton pressed={values.equal} onClick={() => actions.setEqual(true)}>
              {t("trend.weight.equal")}
            </SegButton>
            {/* 可點範圍往右撐（左邊緊接著「各期刊平均」，不重疊；審查 P4）。 */}
            <span className="-ml-[14px] inline-flex">
              <TrendTip label={t("trend.weight.tipLabel")} width={340} reach="right">
                {tips}
              </TrendTip>
            </span>
          </div>
        </>
      )}
      {view}
    </div>
  );
}

function JournalMenu({ values, actions, anchor }: { values: FilterValues; actions: FilterActions; anchor: RefObject<HTMLDivElement | null> | null }) {
  const { t } = useTranslation("trend");
  const all = values.allJournals.map((journal) => journal.key);
  const total = all.length;
  const selected = values.journals;
  const ais = isAis(selected, all);
  const aisCount = AIS_CORE_JOURNALS.filter((key) => all.includes(key)).length;
  // 還不知道有哪些期刊（名稱還沒讀到或沒讀成功）：本數寫「–」，選單先不能打開（算不出來的值不寫 0）。
  const unknown = total === 0;
  const label = unknown
    ? t("trend.journal.all", { count: MISSING })
    : selected.length === total
      ? t("trend.journal.all", { count: total })
      : ais
        ? t("trend.journal.ais", { count: aisCount })
        : t("trend.journal.some", { count: selected.length });
  const toggle = (key: string) =>
    actions.setJournals(selected.includes(key) ? selected.filter((item) => item !== key) : all.filter((item) => item === key || selected.includes(item)));
  return (
    <Menu label={label} filled={!unknown && selected.length !== total} disabled={unknown} anchor={anchor} width={anchor === null ? 490 : 350}>
      {() => (
        <div className="py-2">
          <div className="mb-[4px] flex flex-wrap gap-[8px] border-b border-hairline px-4 pt-[4px] pb-[10px]">
            <QuickChip on={selected.length === total} onClick={() => actions.setJournals(all)}>
              {t("trend.journal.quickAll", { count: total })}
            </QuickChip>
            <QuickChip on={ais} onClick={() => actions.setJournals(all.filter((key) => AIS_CORE_JOURNALS.includes(key)))}>
              {t("trend.journal.ais", { count: aisCount })}
            </QuickChip>
          </div>
          {values.allJournals.map((journal) => (
            <FilterOption
              key={journal.key}
              type="checkbox"
              name="trend-journal"
              checked={selected.includes(journal.key)}
              onChange={() => toggle(journal.key)}
              size="menu"
              label={<span className="inline-block w-[78px] flex-none font-mono text-s13">{journalAbbreviation(journal.key)}</span>}
              detail={journal.name}
            />
          ))}
        </div>
      )}
    </Menu>
  );
}

/** 選單裡的快選（設計稿 .chip.qk：28px 高、13px、字距 0.04em；選中的暖白底）。按鈕本身 44px 高，負外距抵掉。 */
function QuickChip({ on, onClick, children }: { on: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" aria-pressed={on} onClick={onClick} className="group -my-[8px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]">
      <span
        className={`inline-flex h-[28px] items-center rounded-full border px-[14px] text-s13 leading-normal tracking-004 whitespace-nowrap transition-[border-color,color,background-color] duration-200 ${
          on ? "border-text-primary bg-text-primary text-on-button" : "border-border text-text-reading group-hover:border-text-primary"
        }`}
      >
        {children}
      </span>
    </button>
  );
}

/**
 * 篩選列的一個選單（設計稿 .chip.f 與 .menu.fl）：標籤看得到 32px（按鈕 44px，負外距抵掉）；`filled` 時暖白底。
 * 桌機在標籤下方展開（上緣離標籤上緣 40px）；手機（`anchor` 是篩選列）在篩選列下面 8px、靠左，350px 寬。
 * 點外面或按 Esc 關掉、焦點回到標籤（Base UI Popover）。
 */
function Menu({
  label,
  filled,
  disabled = false,
  anchor,
  width,
  children,
}: {
  label: string;
  filled: boolean;
  disabled?: boolean;
  anchor: RefObject<HTMLDivElement | null> | null;
  width: number;
  children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const labelId = useId();
  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger
        data-filter-chip
        disabled={disabled}
        className="group -my-[6px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] disabled:cursor-default"
      >
        <span
          className={`inline-flex h-8 items-center gap-2 rounded-full border px-[14px] text-s13 leading-normal tracking-004 whitespace-nowrap transition-[border-color,color,background-color] duration-200 ${
            filled
              ? "border-text-primary bg-text-primary text-on-button"
              : "border-border text-text-reading group-hover:border-text-primary group-data-[popup-open]:border-text-primary group-data-[popup-open]:text-text-primary"
          }`}
        >
          <span id={labelId}>{label}</span>
          <Caret className="transition-transform duration-200 group-data-[popup-open]:rotate-180" />
        </span>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner
          side="bottom"
          align="start"
          anchor={anchor ?? undefined}
          sideOffset={anchor === null ? MENU_TOP - (CHIP_HEIGHT + TAP_EXTRA) : PHONE_MENU_GAP}
          collisionAvoidance={{ side: "none", fallbackAxisSide: "none" }}
          className="z-10"
        >
          <Popover.Popup
            aria-labelledby={labelId}
            style={{ width }}
            className="box-border max-w-[calc(100vw-40px)] border border-border bg-background leading-normal tracking-0 text-text-primary transition-[opacity,transform] duration-200 data-[ending-style]:-translate-y-1 data-[ending-style]:opacity-0 data-[starting-style]:-translate-y-1 data-[starting-style]:opacity-0"
          >
            {children(() => setOpen(false))}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}
