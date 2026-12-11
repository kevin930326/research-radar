// 六個重點主題（系統首頁第一步的六個領域、趨勢頁的六張小圖與主題交集的 15 個組合共用一份；epic-9d 決定 13）。
// 值是分類表（config/taxonomy.yaml）的主題代號；順序照設計稿，也是「一樣多時照設定的順序」用的順序（ADR-0011 規則 4）。
// 名稱用顯示名稱（display-names 的 topics），不放這裡。

/** 六個重點主題的代號（系統首頁決定第 7 點；趨勢頁沿用同一份）。 */
export const FOCUS_TOPICS = ["erp", "supply_chain", "e_commerce", "it_project_management", "information_economics", "ai_data_analytics"] as const;
