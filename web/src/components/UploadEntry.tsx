import { Link } from "@tanstack/react-router";

/**
 * 找論文、問答「文獻庫是空的」那一條的「上傳或匯入」（Story 6.11；EXPERIENCE.md 決定第 189 項）：樣子照設計稿 search.html、
 * qa.html 的 button.sec（36px 高、左右 20、膠囊、細框、14px／0.06em、主要字色；滑過時框變主要字色），按了到上傳頁。
 * 它是換頁，所以是長得像按鈕的連結（設計稿是 <button>）。看得到的 36px，連結本身 44px（ADR-0037），負外距抵掉。
 */
export function UploadEntry({ label }: { label: string }) {
  return (
    <Link to="/upload" data-upload-entry className="group -my-1 inline-flex h-tap-target items-center no-underline">
      <span className="inline-flex h-[36px] items-center rounded-full border border-border px-[20px] text-s14 tracking-006 whitespace-nowrap text-text-primary transition-[border-color] duration-200 group-hover:border-text-primary">
        {label}
      </span>
    </Link>
  );
}
