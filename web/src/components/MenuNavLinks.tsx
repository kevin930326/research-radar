import { Link, type LinkProps } from "@tanstack/react-router";
import type { ReactNode } from "react";

// 手機滿版選單裡「導覽連結那一塊」（設計稿 docs/ux/reference/screens/login-account.html 的 .mmenu）：每個連結 60px 高、
// 上方一條髮線，最後一條在下方；24px 標題字、字距 0.06em。成員版（MobileMenu.tsx）與示範站（DemoMobileMenu.tsx）共用，
// 連結與字由使用的地方給（示範站不能 import 成員版的 nav-links.ts：裡面有 /library，build-output.spec.ts 擋）。
// 目前頁照成員版選單的做法：沒有看得到的標示（設計稿沒畫金點，見 MobileMenu.tsx），只有路由自己加的 aria-current。

export interface MenuNavLink {
  to: LinkProps["to"];
  text: string;
  /** 什麼時候算目前頁（同桌機導覽列；省略是路由的預設）。 */
  activeOptions?: LinkProps["activeOptions"];
  /** 接在字後面的東西（成員版：有上傳做完還沒看時的小圓點；示範站不用）。 */
  after?: ReactNode;
}

export function MenuNavLinks({ links, onClick }: { links: readonly MenuNavLink[]; onClick: () => void }) {
  return (
    <div className="border-b border-hairline">
      {links.map(({ to, text, activeOptions, after }) => (
        <Link
          key={to}
          to={to}
          activeOptions={activeOptions}
          onClick={onClick}
          className="flex min-h-[60px] items-center justify-between border-t border-hairline font-title-zh text-section-title-zh leading-normal tracking-006 text-text-primary no-underline transition-[color] duration-200 hover:text-accent-gold"
        >
          {after === undefined ? (
            text
          ) : (
            <span>
              {text}
              {after}
            </span>
          )}
        </Link>
      ))}
    </div>
  );
}
