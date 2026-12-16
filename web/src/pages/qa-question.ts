// 問題的字（Story 5.4）：送出前的整理與長度。後端只收一行字（`clean_search_query`：換行、Tab、控制字元、看不見的格式字元
// 都回 422），輸入框卻是多行的，所以送出之前在這裡換成一行；帶到找論文的也是同一個字。
import { SEARCH_QUERY_MAX_LENGTH } from "./search-filters";

/** 一題最多幾個字：和找論文的搜尋框同一個上限（後端都用 `clean_search_query` 檢查）。輸入框用 maxLength 擋住，不另外寫字。 */
export const QUESTION_MAX_LENGTH = SEARCH_QUERY_MAX_LENGTH;

/**
 * 換行、Tab、控制字元、行分隔換成一個空白；看不見的格式字元（零寬空格、方向控制…）與壞掉的半個字拿掉，
 * 只留 U+200D（組合表情符號用的）；去掉頭尾空白。
 */
export function cleanQuestion(text: string): string {
  return text
    .replace(/[\p{Cc}\p{Zl}\p{Zp}]+/gu, " ")
    .replace(/(?!‍)[\p{Cf}\p{Cs}]/gu, "")
    .trim();
}

/** 找論文用網址帶過來的那句話：同一套整理；網址可以手寫，超過上限從後面截掉（輸入框的 maxLength 只擋打字）。 */
export function carriedQuestion(text: string): string {
  return Array.from(cleanQuestion(text)).slice(0, QUESTION_MAX_LENGTH).join("");
}

/** 「整理這個方向已有的研究：」接原本的問題（EXPERIENCE.md 決定第 170 項）。已經有這個前綴就不再加；超過上限從後面截掉。 */
export function organizeQuestion(prefix: string, question: string): string {
  const full = question.startsWith(prefix) ? question : `${prefix}${question}`;
  return Array.from(full).slice(0, QUESTION_MAX_LENGTH).join("").trim();
}
