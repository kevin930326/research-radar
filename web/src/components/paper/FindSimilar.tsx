import { useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

// 論文頁的「找相似論文」（Story 4.3；EXPERIENCE.md 畫面 8 第 6 點「一個按鈕，結果開在找論文」；設計稿 paper.html、
// paper-ai-failed.html）：主要欄最後（原文摘要之後；沒有摘要時在研究模型之後），上面一條髮線，上外距 48、上內距 40。
// 次要按鈕的樣子（高 50、全圓角、1px 框、15px、字重 500、字距 0.08em），左右內距 28、桌機照字的寬度，手機滿寬。
// 按了到找論文並帶 similar_to（多一筆瀏覽紀錄，上一頁回到這篇）。
// 只有成員版有（需要後端；示範站的論文頁不 import 這個檔，State Patterns「全站共用」的「示範站的後端功能」）；
// 手填書目的論文沒有（State Patterns「8. 論文頁」），由 PaperPage 判斷。

export function FindSimilar({ paperId }: { paperId: string }) {
  const { t } = useTranslation("paper");
  const navigate = useNavigate();
  return (
    <div data-find-similar className="mt-12 border-t border-hairline pt-[40px]">
      <button
        type="button"
        onClick={() => void navigate({ to: "/search", search: { similar_to: paperId } })}
        className="inline-flex h-button-height w-full cursor-pointer items-center justify-center gap-[10px] rounded-full border border-border bg-transparent px-[28px] font-body text-button text-text-primary transition-[border-color] duration-250 hover:border-text-primary split:w-auto"
      >
        {t("paper.similar.open")}
      </button>
    </div>
  );
}
