import { Link, useRouter } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";

import type { SnapshotRef } from "../generated/model";
import { taipeiDate } from "./taipei-date";

// 資料日期列（DESIGN.md Components、EXPERIENCE.md Component Patterns「資料日期列」、FR-40、ADR-0010）：
// 金色小圓點＋「資料截至 YYYY-MM-DD」。資料只來自 snapshot（截止時間是 UTC，這裡換成台北的日期）；
// 沒有快照（還沒發佈過）就整列不顯示。快照編號（原本的「· #N」與說明框「第 N 次整理」）Kevin 2026-12-10 決定不顯示，
// API 照樣回 snapshot.number，只是畫面不用。
// 日期連到資料涵蓋範圍（Story 3.15；EXPERIENCE.md「資料日期列」）；在資料涵蓋範圍那一頁上不是連結（連到自己）。
// 字色不變，滑過才出現底線（日期不是篇數，照舊；讀數的篇數連結 2026-12-10 起是常駐細底線，和這裡不同）。可點範圍往上加 24px、往下 4px（至少 44px 高，ADR-0037；往下少加，才不會疊到下面的標題），用負外距抵掉、不撐高這一列。首頁的日期列照首頁規格不是連結（系統首頁 Story 4.5 傳 `linked={false}`）。
// 樣子照設計稿（docs/ux/reference/screens/paper.html）：DM Mono 12px、字距 0.08em、第二層文字色，
// 圓點 5px、和日期隔 10px。

export function DataDateBar({ snapshot, linked: linkAllowed = true }: { snapshot: SnapshotRef | null; linked?: boolean }) {
  const { t } = useTranslation("common");
  // 不在路由裡畫的時候（元件的單元測試直接 render）沒有路由可以連，日期照原樣是字。
  const router = useRouter({ warn: false }) as ReturnType<typeof useRouter> | undefined;
  const linked = linkAllowed && router !== undefined && router !== null && router.state.location.pathname !== "/coverage";
  if (snapshot === null) {
    return null;
  }
  const date = taipeiDate(snapshot.as_of);
  if (date === null) {
    return null;
  }
  return (
    <div
      data-data-date
      className="flex items-center gap-[10px] font-mono text-s12 leading-normal tracking-008 text-text-secondary"
    >
      <span aria-hidden="true" className="h-[5px] w-[5px] shrink-0 rounded-full bg-accent-gold" />
      {!linked ? (
        <span>{t("dataDate.bar.asOf", { date })}</span>
      ) : (
        <Link to="/coverage" data-data-date-link className="-mt-[24px] -mb-[4px] pt-[24px] pb-[4px] text-text-secondary no-underline decoration-1 underline-offset-4 hover:underline">
          {t("dataDate.bar.asOf", { date })}
        </Link>
      )}
    </div>
  );
}
