import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import { GoArrow } from "../components/qa/parts";
import { useDocumentTitle } from "../hooks/use-document-title";

// 「找不到這份 PDF」（Story 6.10；EXPERIENCE.md State Patterns「8. 論文頁」「開啟 PDF：打不開」；設計稿 upload.html「找不到這份 PDF」）：
// 開啟 PDF 的網址打不開時（已經刪除、不是自己上傳的、不存在、物件不見了），後端一律轉到這一頁，不分原因（ADR-0013「開啟 PDF」）。
// 只有成員版有（routes/member.tsx 的 /pdf-not-found；示範站沒有 PDF）。標題、一句、一個連結「到我的文獻庫」。
// 設計稿的主內容上面留 120px（手機 56px）；成員版外框已經留 72px（899px 以下 40px），這裡補差的 48px（16px）。
export function PdfNotFoundPage() {
  const { t } = useTranslation("upload");
  const title = t("upload.pdfNotFound.title");
  useDocumentTitle(title);
  return (
    <section data-page="pdf-not-found" className="mt-4 split:mt-12">
      <h1 className="font-title-zh text-page-title-zh text-text-primary">{title}</h1>
      <p className="mt-[14px] text-s16 leading-180 tracking-0 text-text-reading split:mt-[18px]">{t("upload.pdfNotFound.message")}</p>
      {/* 看得到的高度 32px（設計稿），連結本身 44px（ADR-0037），負外距抵掉。 */}
      <div className="mt-[28px]">
        <Link
          to="/library"
          className="-my-[6px] inline-flex min-h-tap-target items-center text-s15 leading-normal tracking-002 text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline"
        >
          {t("upload.pdfNotFound.toLibrary")}
          <GoArrow />
        </Link>
      </div>
    </section>
  );
}
