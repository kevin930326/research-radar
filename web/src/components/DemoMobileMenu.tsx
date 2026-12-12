import { Dialog } from "@base-ui/react/dialog";
import { useRef, type ReactNode, type RefObject } from "react";
import { useTranslation } from "react-i18next";

import { DESKTOP_QUERY, useCloseAcrossBreakpoint } from "../hooks/use-close-across-breakpoint";
import { HEADER_CLASS } from "./Brand";
import { MenuNavLinks, type MenuNavLink } from "./MenuNavLinks";

// 示範站手機（899px 以下）的滿版選單（2026-12-12 Kevin 決定 3：沿用成員版滿版選單的樣子，只放導覽連結那一塊，
// 沒有帳號那一塊；不加新字、沒有新的設計稿）。字只用成員版已經有的「選單」「關閉選單」（nav.menu.open／close）。
// 行為照成員版（MobileMenu.tsx）：Base UI Dialog（ADR-0010），焦點留在選單裡、「關閉選單」與 Esc 關上、關上後回到「選單」按鈕；
// 選單打開時頁面本身藏起來（routes/demo.tsx 的外框）；跨過 900px 斷點時自動關上。
// 上方和導覽列同一個外框（品牌＋範圍標示「示範站」），「關閉選單」才會在「選單」按鈕原本的位置。
// 不 import 成員版的 nav-links.ts（有 /library）與登出（有成員版的 API）：示範站的建置不能有（e2e/build-output.spec.ts）。

// 兩個圖示與按鈕的樣子和 MobileMenu.tsx 相同。不從那裡 import：那個檔帶著 nav-links.ts 與登出，
// 而且這一輪 MobileMenu.tsx 只准抽出導覽連結那一塊（epic-9e TASK）。
function MenuIcon() {
  return (
    <svg width="20" height="14" viewBox="0 0 20 14" fill="none" aria-hidden="true">
      <path d="M0 1h20M0 7h20M0 13h20" stroke="currentColor" strokeWidth="1" />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="none" aria-hidden="true">
      <path d="M2 2l14 14M16 2L2 16" stroke="currentColor" strokeWidth="1" />
    </svg>
  );
}

/** 「選單」「關閉選單」按鈕：44×44、右邊往外推 10px（圖示和頁面右緣對齊；papers-demo.html 手機版）。 */
const ICON_BUTTON_CLASS = "-mr-[10px] flex size-tap-target cursor-pointer items-center justify-center text-text-primary";

interface DemoMobileMenuProps {
  /** 選單上方的品牌與範圍標示（DemoHeader.tsx 的 DemoBrand；點了要關上選單）。 */
  brand: ReactNode;
  links: readonly MenuNavLink[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** 桌機導覽列：選單打開時視窗變寬到桌機版，選單關上、焦點移到這裡的目前頁連結（沒有目前頁時是第一個連結）。 */
  desktopNavRef: RefObject<HTMLElement | null>;
}

export function DemoMobileMenu({ brand, links, open, onOpenChange, desktopNavRef }: DemoMobileMenuProps) {
  const { t } = useTranslation("nav");
  const closedByBreakpoint = useRef(false);
  const popupRef = useRef<HTMLDivElement>(null);
  const close = () => onOpenChange(false);

  // 視窗變寬到桌機版時關掉（桌機版沒有這個選單，頁面也要顯示回來）。
  useCloseAcrossBreakpoint(open, DESKTOP_QUERY, () => {
    closedByBreakpoint.current = true;
    close();
  });

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Trigger aria-label={t("nav.menu.open")} className={`${ICON_BUTTON_CLASS} split:hidden`}>
        <MenuIcon />
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Popup
          aria-label={t("nav.menu.open")}
          className="fixed inset-[0px] z-10 flex flex-col overflow-y-auto bg-background split:hidden"
          ref={popupRef}
          finalFocus={() => {
            // 「焦點已經移到別處就留在那裡；還在選單裡、或落在 body 才回到『選單』按鈕（回傳 true）」這個判斷同成員版
            // （MobileMenu.tsx 的 finalFocus，epic-3j 6-2）。跨斷點關上時交給誰不同：成員版交給桌機版的「帳號」，
            // 這裡交給桌機導覽列的目前頁連結（下面那一段）。
            const active = document.activeElement;
            const returnFocus = active === null || active === document.body || popupRef.current?.contains(active) === true;
            if (closedByBreakpoint.current) {
              closedByBreakpoint.current = false;
              // 變寬到桌機寬度關上的：「選單」已經看不到，交給桌機導覽列的目前頁連結（沒有目前頁——論文頁、資料涵蓋範圍——時是第一個連結「趨勢」）。
              const nav = desktopNavRef.current;
              const target = nav?.querySelector<HTMLElement>("a[aria-current='page']") ?? nav?.querySelector<HTMLElement>("a") ?? null;
              return returnFocus ? target : false;
            }
            return returnFocus;
          }}
        >
          <div className={HEADER_CLASS}>
            {brand}
            <Dialog.Close aria-label={t("nav.menu.close")} className={ICON_BUTTON_CLASS}>
              <CloseIcon />
            </Dialog.Close>
          </div>
          <nav className="flex-1 px-gutter-mobile pt-[28px] pb-[40px] leading-normal tablet:px-gutter-tablet">
            <MenuNavLinks links={links} onClick={close} />
          </nav>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
