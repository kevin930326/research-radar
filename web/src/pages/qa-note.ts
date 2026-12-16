// 問答頁第一次進來的三句說明有沒有關掉（Story 5.4；EXPERIENCE.md 決定第 171 項）：只在這台瀏覽器存一個記號，
// 不存任何問題、回答或成員資料。讀寫失敗（瀏覽器擋住儲存空間）時當成沒關過、不報錯。

export const NOTE_KEY = "research-radar:qa-note-closed";

export function noteClosed(): boolean {
  try {
    return window.localStorage.getItem(NOTE_KEY) !== null;
  } catch {
    return false;
  }
}

export function closeNote(): void {
  try {
    window.localStorage.setItem(NOTE_KEY, "1");
  } catch {
    // 存不了：這一次照樣關掉，下次進來會再出現。
  }
}
