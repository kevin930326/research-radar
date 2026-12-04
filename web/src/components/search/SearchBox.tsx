// 找論文的搜尋框（Story 4.2；EXPERIENCE.md 畫面 12 第 1 點、State Patterns「12. 找論文」的「空的：還沒搜尋」；
// 設計稿 docs/ux/reference/screens/search.html 的 .qbox 與「還沒搜尋」的例句）。
// - 按 Enter 或右邊的放大鏡才送出（寫進網址的 q）；打字時不查。送出的是去掉頭尾空白的字，空的就是拿掉 q。
// - 有字時右邊出現清空鈕：只清掉框裡的字、焦點回到框裡，不送出（設計稿的 .qx）。
// - 網址的 q 換了（送出、按例句、按導覽列的「找論文」）時，框裡的字跟著換成網址的；沒換時框裡打到一半的字留著（錯誤、換篩選時字留著）。
//   送出是換掉這一筆網址（replace），在找論文裡按上一頁不會回到前一個查詢；從別頁（例如論文頁）按上一頁回來時，
//   這個元件重新掛上、框裡的字從網址的 q 來。
// - 例句（只在還沒搜尋時出現）：按了就用那一句搜尋（畫面 11 第 1 點「可以直接點的例句」），焦點移到搜尋框（例句會消失）。
// - 打的字是使用者輸入：只放在輸入框的 value（純文字），不拼進 HTML、不寫進日誌。
// 鍵盤焦點照全站規則（ADR-0037 第 4 點：1px 金色外框、外擴 4px），設計稿拿掉輸入框外框的那一條不照做；
// 聚焦時底線變金色照設計稿。
// 系統首頁（Story 4.5；EXPERIENCE.md 畫面 11 第 1 點、設計稿 home-member-two-step.html）用同一個搜尋框（`variant="home"`）：
// 框最寬 820px、上面沒有外距；提示字桌機是「用一句話描述想找的論文，中英文都可以」，手機縮短成「用一句話描述想找的論文」、
// 「中英文都可以」放到框下面一行；例句一直都在。送出與按例句由首頁接到找論文（/search?q=…）。
import { useCallback, useRef, useState, useSyncExternalStore, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { DESKTOP_QUERY } from "../../hooks/use-close-across-breakpoint";
import { SEARCH_QUERY_MAX_LENGTH } from "../../pages/search-filters";
import { CrossIcon } from "./parts";

/** 有沒有 matchMedia（單元測試的伺服器端渲染沒有 window、jsdom 沒有 matchMedia）。 */
function canMatchMedia(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function";
}

/** 900px 以上（桌機）；不能量寬度（單元測試）時當桌機。寬度跨過斷點時重新渲染（首頁的提示字跟著換）。 */
function useDesktop(): boolean {
  const subscribe = useCallback((onChange: () => void) => {
    if (!canMatchMedia()) return () => {};
    const query = window.matchMedia(DESKTOP_QUERY);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  const read = () => !canMatchMedia() || window.matchMedia(DESKTOP_QUERY).matches;
  return useSyncExternalStore(subscribe, read, () => true);
}

/** 三個例句的 i18n 鍵（EXPERIENCE.md State Patterns「12. 找論文」的順序）。 */
const EXAMPLES = ["search.example.trust", "search.example.erp", "search.example.supplyChain"] as const;

/** 放大鏡（設計稿的搜尋鈕，18px）。 */
function SearchIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="none" aria-hidden="true" className="shrink-0">
      <circle cx="7.5" cy="7.5" r="6" stroke="currentColor" strokeWidth="1" />
      <path d="M12 12l5 5" stroke="currentColor" strokeWidth="1" strokeLinecap="round" />
    </svg>
  );
}

export function SearchBox({
  query,
  examples,
  onSearch,
  variant = "search",
}: {
  /** 網址上的 q（路由驗證過、去掉頭尾空白的）；沒有是 undefined。 */
  query: string | undefined;
  /** 要不要列三個例句（還沒搜尋、沒有任何條件時）。 */
  examples: boolean;
  /** 送出（undefined 是拿掉 q）。 */
  onSearch: (query: string | undefined) => void;
  /** 找論文（預設）或系統首頁（見檔頭）。 */
  variant?: "search" | "home";
}) {
  const { t } = useTranslation("search");
  const { t: th } = useTranslation("home");
  const home = variant === "home";
  const desktop = useDesktop();
  const placeholder = home && desktop ? th("home.search.placeholder") : t("search.box.placeholder");
  const inputRef = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(query ?? "");
  // 網址的 q 換了才把框裡的字換成網址的（React 的「從 props 推導的狀態」寫法，不用 effect）。
  const [synced, setSynced] = useState(query);
  if (synced !== query) {
    setSynced(query);
    setText(query ?? "");
  }

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = text.trim();
    onSearch(trimmed === "" ? undefined : trimmed);
  };

  return (
    <>
      <form role="search" onSubmit={submit} className={home ? "max-w-[820px]" : "mt-6 max-w-reading-width split:mt-8"}>
        <div className="flex items-center gap-1 border-b border-border pb-2 transition-[border-color] duration-250 focus-within:border-accent-gold split:pb-[10px]">
          <input
            ref={inputRef}
            type="text"
            data-search-input
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder={placeholder}
            aria-label={t("search.box.label")}
            autoComplete="off"
            // 字是 22px、行高 1.5（33px），輸入框本身 44px 高（ADR-0037）：這一列本來就被 44px 的搜尋鈕撐到 44，版面不變。
            enterKeyHint="search"
            maxLength={SEARCH_QUERY_MAX_LENGTH}
            className="h-tap-target min-w-[0px] flex-1 bg-transparent p-[0px] text-s19 leading-150 tracking-002 text-text-primary placeholder:text-text-tertiary split:text-s22"
          />
          {text === "" ? null : (
            // 按鈕本身 44px（ADR-0037），負外距 6px 讓它在版面上只佔 32px。裡面是設計稿那個 32px 的圓（button.qx）：
            // 滑過時圖示變亮、圓有 10% 的底色（Kevin 2026-12-04 決定 15 乙，代幣 clear-button-hover）。
            <button
              type="button"
              data-search-clear
              aria-label={t("search.box.clear")}
              onClick={() => {
                setText("");
                inputRef.current?.focus();
              }}
              className="group -m-[6px] inline-flex size-tap-target shrink-0 cursor-pointer items-center justify-center rounded-full bg-transparent p-[0px] text-text-secondary hover:text-text-primary"
            >
              <span data-search-clear-circle className="inline-flex size-[32px] items-center justify-center rounded-full group-hover:bg-clear-button-hover">
                <CrossIcon size={11} />
              </span>
            </button>
          )}
          <button
            type="submit"
            data-search-submit
            aria-label={t("search.box.submit")}
            className="-mr-3 inline-flex size-tap-target shrink-0 cursor-pointer items-center justify-center bg-transparent p-[0px] text-text-secondary hover:text-text-primary"
          >
            <SearchIcon />
          </button>
        </div>
        {/* 首頁的手機：「中英文都可以」放到框下面一行（EXPERIENCE.md 畫面 11 第 1 點）。 */}
        {home ? <p className="mt-[10px] text-s13 leading-160 text-text-tertiary split:hidden">{th("home.search.hint")}</p> : null}
      </form>
      {examples ? (
        <div data-search-examples className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-[10px] split:mt-[20px]">
          <span className="font-mono text-s13 tracking-006 text-text-secondary">{t("search.example.label")}</span>
          <div className="flex flex-wrap gap-2">
            {EXAMPLES.map((key) => (
              // 看得到的標籤 34px 高（設計稿），按鈕本身 44px（ADR-0037），負外距抵掉。
              <button
                key={key}
                type="button"
                data-search-example
                onClick={() => {
                  inputRef.current?.focus();
                  onSearch(t(key));
                }}
                className="group -my-[5px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]"
              >
                <span className="inline-flex h-[34px] items-center rounded-full border border-border px-[14px] text-s13 leading-normal tracking-004 whitespace-nowrap text-text-reading transition-[border-color] duration-200 group-hover:border-text-primary">
                  {t(key)}
                </span>
              </button>
            ))}
          </div>
        </div>
      ) : null}
    </>
  );
}
