// 回答的片段（文字與出處交錯）→ 一段一段（Story 5.4）。串流一次來幾個字，同一句會切成很多片段：先把連著的文字接起來，
// 再照換行分段。出處只從 `citation` 片段來；文字裡長得像「[1]」的字就是字（ADR-0006）。
// 畫面上的出處編號不用後端給的編號：照回答裡第一次出現的順序從 [1] 連號，同一篇論文永遠同一個編號（後端可能跳號、
// 同一篇給兩個編號）。內文、出處清單、無障礙名稱、跳轉錨點都用 displayNumbers 這一份對照；顯示時才算，存下來的紀錄不動。
import type { QaAnswer, QaTextSegment } from "../../generated/model";

export type AnswerPiece = { kind: "text"; text: string } | { kind: "citation"; number: number; paperId: string };

/**
 * 文字片段還是出處片段：分段與編號都用這一個判斷，同一個片段不會在一邊當文字、另一邊又佔一個編號。
 * 有 `text` 就是文字（同時帶著 `paper_id` 也一樣），其他都當出處。
 */
function isText(segment: QaAnswer["segments"][number]): segment is QaTextSegment {
  return "text" in segment;
}

/**
 * 論文 ID → 顯示用的編號：照第一次出現的順序 1、2、3…。串流時片段只會往後加，已經出現的論文編號之後不會變。
 */
function displayNumbers(segments: QaAnswer["segments"]): Map<string, number> {
  const numbers = new Map<string, number>();
  for (const segment of segments) {
    if (!isText(segment) && !numbers.has(segment.paper_id)) numbers.set(segment.paper_id, numbers.size + 1);
  }
  return numbers;
}

/** 一段一段的片段；出處的 `number` 是顯示用的編號（displayNumbers）。 */
export function answerParagraphs(segments: QaAnswer["segments"]): AnswerPiece[][] {
  const numbers = displayNumbers(segments);
  const paragraphs: AnswerPiece[][] = [[]];
  let open = "";
  const flush = () => {
    if (open !== "") paragraphs.at(-1)!.push({ kind: "text", text: open });
    open = "";
  };
  for (const segment of segments) {
    if (isText(segment)) {
      const [first = "", ...lines] = segment.text.split(/\r?\n/);
      open += first;
      for (const line of lines) {
        flush();
        paragraphs.push([]);
        open = line;
      }
    } else {
      flush();
      paragraphs.at(-1)!.push({ kind: "citation", number: numbers.get(segment.paper_id)!, paperId: segment.paper_id });
    }
  }
  flush();
  return paragraphs.filter((pieces) => pieces.some((piece) => piece.kind === "citation" || piece.text.trim() !== ""));
}

/**
 * 片段開頭像 Markdown 清單、標題、引言、分隔線、註腳、程式碼的記號（「1. 」「- 」「# 」「>」「---」「[註]: 」「```」）加上跳脫：一個片段只是
 * 一句話的一部分，當成那些東西解析時字會不見。提示詞要求純文字（prompts/qa_answer/v1.md），這裡照模型寫的字原樣顯示。
 * 粗體照常；像 HTML 標籤的字照 AiText 的規則拿掉。開頭的空白拿掉（四格以上會被當成程式碼，跳脫就不算數），由呼叫的地方補。
 */
export function plainStart(text: string): string {
  return text
    .trimStart()
    .replace(/^(\d+)([.)])(?=\s|$)/, "$1\\$2")
    .replace(/^(?=>|[-+*#](?:[\s#]|$)|([-*_])\s*(?:\1\s*){2,}$|\[[^\]]*\]:|`{3}|~{3})/, "\\");
}

/** 用到的論文：照回答裡第一次出現的順序，同一篇只列一次；`number` 是顯示用的編號（和內文同一份對照）。 */
export function answerSources(segments: QaAnswer["segments"]): { number: number; paperId: string }[] {
  return [...displayNumbers(segments)].map(([paperId, number]) => ({ number, paperId }));
}
