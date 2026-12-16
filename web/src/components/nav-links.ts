// 導覽列的頁面連結（桌機導覽列與手機滿版選單共用）。AR-67：Epic 3 只有找論文與我的文獻庫（Story 3.17）；
// Story 9.3 加上趨勢（排在我的文獻庫後面，設計稿 trend.html 的順序）。Story 5.5 加上問答（排在趨勢後面，設計稿 qa.html 的順序）。關係排行表還沒做，不放。
export const NAV_LINKS = [
  { to: "/search", label: "search" },
  { to: "/library", label: "library" },
  { to: "/trend", label: "trend" },
  { to: "/qa", label: "qa" },
] as const;
