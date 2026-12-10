import { useCanGoBack, useLocation, useRouter } from "@tanstack/react-router";
import { createContext, useContext, useEffect, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

// 「← 返回」（Kevin 2026-12-10 決定；EXPERIENCE.md「Interaction Primitives」的「返回」、畫面 8、9、17）：
// 論文頁（成員版、示範站）、資料涵蓋範圍（成員版、示範站）、使用須知的主欄最上面。按了等於瀏覽器的上一頁
// （router.history.back()，不是連到固定的網址），篩選條件、搜尋的字、捲動位置照瀏覽器上一頁的結果。
//
// 什麼時候顯示：同一個分頁按一次上一頁確定回到站內的另一頁才顯示（全站規則：按了沒反應或會帶離網站的東西不放）。
// 用路由套件現成的 useCanGoBack()（@tanstack/react-router 1.170.46）：它看歷史紀錄這一筆的序號 `__TSR_index`。
// 序號存在瀏覽器的 history.state 裡，重新整理、上一頁再下一頁都還在；一份新的文件（直接開網址、從站外連進來、
// 新分頁）沒有序號，路由把它設成 0；站內點連結（push）是上一筆加 1，replace（登入、登出、登入過期的導頁）不變。
// 所以序號大於 0 等於「上一筆是這個分頁裡、這一份文件用路由走過來的站內頁」。
//
// 外框（routes/member.tsx 的 AppLayout、routes/demo.tsx 的 DemoLayout）用 BackProvider 算一次，頁面用 BackButton 放、
// 用 useBackShown 知道有沒有（論文頁的輔助欄要跟著調）。沒有路由的時候（元件的單元測試直接 render）沒有 Provider，
// 預設是沒有上一頁：不顯示、也不會去讀路由。
//
// 樣子（設計稿 paper.html、coverage.html、login-account.html 的 button.back）：和導覽列的文字同一種（text-nav：14px、
// 字距 0.04em；第二層文字色，滑過或聚焦變主要文字色、不加底線，過場和導覽列一樣只動字色）；左邊 16×8 的箭頭、離字 8px；
// 看得到的高度 28。間距：有「返回」時主內容上方留白 64（899px 以下 32），比沒有時（72／40）少 8，用這一列的負外距做，
// 外框的內距不動，所以沒有「返回」時畫面和原本一模一樣；下面到下一個東西 24。
// 可點範圍至少 44×44（ADR-0037）：寬度本來就超過 44；高度只往上補 16（透明的內距＋負外距抵掉），不往下補——
// 下面的資料日期是連結，它的可點範圍已經往上加了 24（DataDateBar.tsx），往下補會疊在一起。
// 箭頭是 aria-hidden 的圖示，按鈕的名稱只有「返回」兩個字。
// 連按兩下（或按住 Enter）只退一頁：按下之後到位置換了之前，後面的按壓都不理（審查 Opus 中 1、agy：第二下會再退一頁，
// 前一頁是站外時會離開網站）。
// 前提（審查 Opus 低 6）：useCanGoBack 讀的位置在換頁「開始」時就換了，舊頁面會用新的序號多畫一次；現在三種頁面連出去的
// 頁面都沒有要等很久的讀取，畫面上看不到。以後若從這三種頁面連到要讀很久的頁面（例如論文頁連到另一篇），讀取期間舊頁面
// 會多出或少掉這一列（約 52px），那時要改讀換頁完成後的位置。

const BackAvailable = createContext(false);

/** 算一次「站內有沒有上一頁」，給底下的頁面用（只放在路由的外框裡）。 */
export function BackProvider({ children }: { children: ReactNode }) {
  const canGoBack = useCanGoBack();
  return <BackAvailable.Provider value={canGoBack}>{children}</BackAvailable.Provider>;
}

/** 這一頁有沒有「返回」（沒有 BackProvider 時是 false）。 */
export function useBackShown(): boolean {
  return useContext(BackAvailable);
}

/** 「← 返回」那一列：站內有上一頁才畫。 */
export function BackButton() {
  return useBackShown() ? <BackRow /> : null;
}

function BackRow() {
  const router = useRouter();
  const { t } = useTranslation("nav");
  // 這一筆歷史紀錄（網址＋序號）；換了就表示上一頁走完了，可以再按。
  const entry = useLocation({ select: (location) => `${location.href}#${String(location.state.__TSR_index)}` });
  const sent = useRef(false);
  useEffect(() => {
    sent.current = false;
  }, [entry]);
  return (
    <div data-back-row className="-mt-2 mb-6 flex">
      <button
        type="button"
        data-back
        onClick={() => {
          if (sent.current) return;
          sent.current = true;
          router.history.back();
        }}
        className="-mt-4 inline-flex min-h-tap-target min-w-tap-target cursor-pointer items-center gap-2 bg-transparent px-[0px] pt-4 pb-[0px] text-nav leading-normal text-text-secondary transition-[color] duration-200 hover:text-text-primary focus-visible:text-text-primary"
      >
        <svg width="16" height="8" viewBox="0 0 16 8" fill="none" aria-hidden="true" className="shrink-0">
          <path d="M16 4H2M5 1L2 4l3 3" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        {t("nav.back.label")}
      </button>
    </div>
  );
}
