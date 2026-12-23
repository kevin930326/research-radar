// 論文頁的中文標題（手填的中文論文，Story 6.10；設計稿 paper-my-pdf.html「手填的書目」）：語言屬性與字體。
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { PaperTitle, titleLang } from "./PaperText";

// 測試用的字放在變數裡（程式裡不寫死中文：用百分比編碼解回來）。
const ZH_TITLE = decodeURIComponent("%E5%B9%B3%E5%8F%B0%E4%BF%A1%E4%BB%BB");
const EN_TITLE = "Mixed Signals";

describe("titleLang", () => {
  it("a title with Chinese characters is zh-Hant; others are en", () => {
    expect(titleLang(ZH_TITLE)).toBe("zh-Hant");
    expect(titleLang(`${EN_TITLE} ${ZH_TITLE}`)).toBe("zh-Hant");
    expect(titleLang(EN_TITLE)).toBe("en");
    expect(titleLang("")).toBe("en");
  });
});

describe("paper page title in Chinese", () => {
  it("uses the Chinese title face and the 30px / 24px sizes", () => {
    const html = renderToStaticMarkup(
      <PaperTitle as="h1" lang="zh-Hant">
        {ZH_TITLE}
      </PaperTitle>,
    );
    expect(html).toMatch(/^<h1 lang="zh-Hant"/);
    for (const name of ["font-title-zh", "text-paper-title-zh", "max-split:text-s24"]) expect(html).toContain(name);
    expect(html).not.toContain("font-display");
    // 不是英文論文標題的角色（paper-title）。
    expect(html).not.toMatch(/text-paper-title(?!-zh)/);
  });

  it("an English title keeps the paper title face; Chinese rows keep the row size", () => {
    const en = renderToStaticMarkup(<PaperTitle as="h1">{EN_TITLE}</PaperTitle>);
    expect(en).toContain("font-display");
    expect(en).toContain("text-paper-title");
    expect(en).not.toContain("font-title-zh");
    const row = renderToStaticMarkup(
      <PaperTitle lang="zh-Hant" size="row">
        {ZH_TITLE}
      </PaperTitle>,
    );
    expect(row).toContain("text-paper-title-row");
    expect(row).not.toContain("font-title-zh");
  });
});
