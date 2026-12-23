import type { ReactNode } from "react";

// 論文標題與原文摘要只經這兩個元件顯示（ADR-0010 第 17 點），由它們加語言屬性：
// 頁面是繁體中文，論文標題與摘要多半是英文，所以預設 lang="en"；手填的中文論文由呼叫端照論文的語言欄位傳。
// 英文論文標題用 Instrument Serif、換行要平均（text-wrap: balance）；原文摘要用系統無襯線字（reading-en）。
// 論文頁的中文標題（手填的中文論文）照 paper-my-pdf.html：角色 paper-title-zh（宋體 30px、行高 1.45、字距 0.03em、字重 300），
// 899px 以下 24px（DESIGN.md；設計稿從 899px 就縮，所以不在 styles.css 的 768px 覆寫裡）。

/** 有中日韓文字的標題是中文（手填的中文論文）；其他當英文（a11y-floor 的語言檢查同一個判斷）。 */
const CJK = /[\u3400-\u9fff\uf900-\ufaff]/;

/** 論文標題的語言屬性：有中日韓文字給 zh-Hant，否則 en。 */
export function titleLang(title: string): string {
  return CJK.test(title) ? "zh-Hant" : "en";
}

type TitleSize = "page" | "hover" | "row";

const TITLE_SIZE_CLASS: Record<TitleSize, string> = {
  page: "font-display text-paper-title",
  hover: "font-display text-paper-title-hover",
  row: "font-display text-paper-title-row",
};
const ZH_PAGE_TITLE_CLASS = "font-title-zh text-paper-title-zh max-split:text-s24";

interface PaperTitleProps {
  children: ReactNode;
  lang?: string;
  /** 論文頁 34px、首頁資訊區 25px、論文列 21px。 */
  size?: TitleSize;
  /** 論文頁的標題是 h1；清單裡多半是 h2 或 p。 */
  as?: "h1" | "h2" | "h3" | "p" | "span";
  /** 換行方式：預設平均（balance）；找論文的論文列照設計稿用 pretty（Story 3.14）。 */
  wrap?: "balance" | "pretty";
  /** 額外的類別（例如手機的字級）。 */
  className?: string;
}

export function PaperTitle({
  children,
  lang = "en",
  size = "page",
  as: Tag = "p",
  wrap = "balance",
  className = "",
}: PaperTitleProps) {
  const wrapClass = wrap === "balance" ? "text-balance" : "text-pretty";
  const sizeClass = size === "page" && lang.startsWith("zh") ? ZH_PAGE_TITLE_CLASS : TITLE_SIZE_CLASS[size];
  // 沒有空格的超長字串（化學名、網址）也要斷行，不撐出橫向捲動（審查 S2-19）。
  return (
    <Tag
      lang={lang}
      data-paper-text="title"
      className={`${wrapClass} wrap-break-word text-text-primary ${sizeClass} ${className}`}
    >
      {children}
    </Tag>
  );
}

interface PaperAbstractProps {
  children: ReactNode;
  lang?: string;
}

export function PaperAbstract({ children, lang = "en" }: PaperAbstractProps) {
  return (
    <p lang={lang} data-paper-text="abstract" className="font-reading-en text-reading-en text-text-reading">
      {children}
    </p>
  );
}
