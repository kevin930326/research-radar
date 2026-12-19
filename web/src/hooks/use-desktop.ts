import { useCallback, useSyncExternalStore } from "react";

import { DESKTOP_QUERY } from "./use-close-across-breakpoint";

/** 有沒有 matchMedia（單元測試的伺服器端渲染沒有 window、jsdom 沒有 matchMedia）。 */
function canMatchMedia(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function";
}

/**
 * 900px 以上（桌機）；不能量寬度（單元測試）時當桌機。寬度跨過斷點時重新渲染（首頁搜尋框的提示字、
 * 首頁上傳區的字跟著換）。
 */
export function useDesktop(): boolean {
  const subscribe = useCallback((onChange: () => void) => {
    if (!canMatchMedia()) return () => {};
    const query = window.matchMedia(DESKTOP_QUERY);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, []);
  const read = () => !canMatchMedia() || window.matchMedia(DESKTOP_QUERY).matches;
  return useSyncExternalStore(subscribe, read, () => true);
}
