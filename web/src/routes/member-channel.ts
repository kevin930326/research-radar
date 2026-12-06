// 各分頁互相提示「身分可能變了」用的 BroadcastChannel 名稱（routes/member-broadcast.ts，09-H1）。
// 單獨一個檔：e2e 要用同一個名稱，但不能帶進 React 與資料來源。
export const MEMBER_CHANNEL = "radar-member-change";
