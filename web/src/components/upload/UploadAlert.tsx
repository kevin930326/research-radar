import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import { NoticeIcon } from "../search/parts";

/**
 * 擋下或沒有成功的那一句（設計稿「超過 100 個」「空間不夠」「換的時候空間不夠」的樣子）；`toLibrary`：後面接「到我的文獻庫刪 PDF」。
 * 上傳頁第一段與第三段（要不要換 PDF 那一張）共用。
 */
export function UploadAlert({ note, toLibrary = false }: { note: string; toLibrary?: boolean }) {
  const { t } = useTranslation("upload");
  return (
    <div className="mt-4">
      <div role="alert" data-upload-limit className="flex items-start gap-[10px] text-s15 leading-170 text-text-primary">
        <span className="flex text-danger">
          <NoticeIcon className="mt-[7px]" />
        </span>
        <span>
          {note}
          {toLibrary ? (
            // 看得到的字一行 25.5px 高，可點範圍撐到 44（ADR-0037），上下負外距抵掉，那一行不變高。
            <Link to="/library" className="-my-[9.25px] ml-[14px] inline-flex min-h-tap-target items-center whitespace-nowrap text-accent-gold no-underline hover:underline">
              {t("upload.limit.toLibrary")}
            </Link>
          ) : null}
        </span>
      </div>
    </div>
  );
}
