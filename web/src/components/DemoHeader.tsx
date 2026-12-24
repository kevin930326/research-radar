import { Link, useLinkProps } from "@tanstack/react-router";
import { useRef } from "react";
import { useTranslation } from "react-i18next";

import { BrandName, HEADER_CLASS, RadarIcon } from "./Brand";
import { DemoMobileMenu } from "./DemoMobileMenu";
import type { MenuNavLink } from "./MenuNavLinks";

// 示範站的導覽列（EXPERIENCE.md「導覽」的「示範站其他頁面」：品牌＋範圍標示「示範站」／趨勢、關係排行表、
// 論文、展示問答、架構與評估、成員登入）。樣子照設計稿 docs/ux/reference/screens/papers-demo.html：
// 900px 以上上方 30px、品牌 24px，範圍標示接在品牌右邊（DM Mono 12px、第三層字色）；899px 以下上方 14px、品牌 21px，
// 範圍標示在品牌下面（11px、和品牌名對齊、離品牌 2px）。品牌連結可點範圍 44px（ADR-0037），899px 以下用負外距
// 抵掉多出來的高度，導覽列和設計稿一樣 60px 高。
// 依 AR-67 只放目的地已經做好的：「趨勢」（Story 9.6，2026-12-12 epic-9e 接上）、「論文」（論文清單，Story 3.14），
// 順序照設計稿（趨勢在論文前面）。關係排行表（Epic 10）、展示問答（Epic 13）不放；架構與評估第一段只放在首頁；「成員登入」要連到成員版的網址，
// 示範站的建置還沒有這個設定，列給 Kevin，先不放。
// 899px 以下連結收進右上的「選單」按鈕（44×44、右邊 -10，照 papers-demo.html 手機版），點開是和成員版同一個樣子的滿版選單，
// 只有導覽連結那一塊（DemoMobileMenu.tsx；2026-12-12 Kevin 決定 3）。
// 品牌連到示範站首頁（Story 13.4）。首頁有自己的導覽列（pages/DemoHomePage.tsx），不用這一個。

/**
 * 導覽連結（桌機導覽列與手機選單共用）。帶著篩選條件時也算在這一頁（網址參數不比）；論文頁（/papers/<ID>）不算
 * （設計稿 paper-demo.html 的「論文」是一般的字色）。
 */
const DEMO_NAV_LINKS = [
  { to: "/trend", label: "trend" },
  { to: "/papers", label: "papers" },
] as const;
const ACTIVE_OPTIONS = { exact: true, includeSearch: false } as const;

/**
 * 品牌與範圍標示（導覽列與手機選單上方共用，選單的「關閉選單」才會在「選單」按鈕原本的位置）。
 * 「目前頁」由導覽連結標示，品牌不標，報讀器才不會念兩次。`Link` 在目前頁時一定會加上 aria-current、從外面蓋不掉，
 * 所以用 `useLinkProps` 拿出同一份屬性再清掉這一個（品牌現在連到首頁、首頁不用這個導覽列，不會遇到；換了落點也不會標錯）。
 */
function DemoBrand({ onClick }: { onClick?: () => void }) {
  const { t } = useTranslation("demo");
  const brandProps = useLinkProps({
    to: "/",
    onClick,
    className: "flex min-h-tap-target items-center gap-[10px] no-underline max-split:-my-[8px] split:gap-3",
  });
  return (
    <div className="flex flex-col gap-[2px] split:flex-row split:flex-wrap split:items-center split:gap-x-3 split:gap-y-[2px]">
      <a {...brandProps} aria-current={undefined} data-brand>
        <RadarIcon className="size-[22px]" />
        <BrandName className="text-s21 tracking-001 split:text-brand" />
      </a>
      <span className="ml-8 font-mono text-s11 leading-normal tracking-008 whitespace-nowrap text-text-tertiary split:ml-2 split:pt-[5px] split:text-s12">
        {t("demo.header.scope")}
      </span>
    </div>
  );
}

interface DemoHeaderProps {
  mobileMenuOpen: boolean;
  onMobileMenuChange: (open: boolean) => void;
}

export function DemoHeader({ mobileMenuOpen, onMobileMenuChange }: DemoHeaderProps) {
  const { t } = useTranslation("demo");
  // 手機選單打開時視窗變寬到桌機版：選單關上，焦點交給桌機導覽列（DemoMobileMenu.tsx）。
  const navRef = useRef<HTMLElement>(null);
  const links: MenuNavLink[] = DEMO_NAV_LINKS.map(({ to, label }) => ({
    to,
    text: t(`demo.header.${label}`),
    activeOptions: ACTIVE_OPTIONS,
  }));
  return (
    <header className={HEADER_CLASS}>
      <DemoBrand />
      <nav ref={navRef} className="hidden items-center text-nav leading-normal split:flex">
        {links.map(({ to, text }, index) => (
          <Link
            key={to}
            to={to}
            activeOptions={ACTIVE_OPTIONS}
            // 連結之間 32px（設計稿每個連結左右各 16px）；最後一個右邊不留（「論文」原本就是這樣，字和頁面右緣對齊）。
            className={`group py-[13px] pl-4 text-text-secondary no-underline transition-[color] duration-200 hover:text-text-primary data-[status=active]:text-text-primary ${index < links.length - 1 ? "pr-4" : ""}`}
          >
            <span className="border-b border-transparent pb-[6px] group-data-[status=active]:border-accent-gold">{text}</span>
          </Link>
        ))}
      </nav>
      <DemoMobileMenu
        brand={<DemoBrand onClick={() => onMobileMenuChange(false)} />}
        links={links} open={mobileMenuOpen} onOpenChange={onMobileMenuChange} desktopNavRef={navRef} />
    </header>
  );
}
