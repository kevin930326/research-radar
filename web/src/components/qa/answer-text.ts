// 回答的片段（文字與出處交錯）→ 一段一段（Story 5.4）。串流一次來幾個字，同一句會切成很多片段：先把連著的文字接起來，
// 再照換行分段。出處只從 `citation` 片段來；文字裡長得像「[1]」的字就是字（ADR-0006）。
import type { QaAnswer } from "../../generated/model";

export type AnswerPiece = { kind: "text"; text: string } | { kind: "citation"; number: number; paperId: string };

export function answerParagraphs(segments: QaAnswer["segments"]): AnswerPiece[][] {
  const paragraphs: AnswerPiece[][] = [[]];
  let open = "";
  const flush = () => {
    if (open !== "") paragraphs.at(-1)!.push({ kind: "text", text: open });
    open = "";
  };
  for (const segment of segments) {
    if ("text" in segment) {
      const [first = "", ...lines] = segment.text.split(/\r?\n/);
      open += first;
      for (const line of lines) {
        flush();
        paragraphs.push([]);
        open = line;
      }
    } else {
      flush();
      paragraphs.at(-1)!.push({ kind: "citation", number: segment.number, paperId: segment.paper_id });
    }
  }
  flush();
  return paragraphs.filter((pieces) => pieces.some((piece) => piece.kind === "citation" || piece.text.trim() !== ""));
}

/**
 * 片段開頭像 Markdown 清單、標題、引言、分隔線、註腳的記號（「1. 」「- 」「# 」「> 」「---」「[註]: 」）加上跳脫：一個片段只是
 * 一句話的一部分，當成那些東西解析時字會不見。提示詞要求純文字（prompts/qa_answer/v1.md），這裡照模型寫的字原樣顯示。
 * 粗體照常；像 HTML 標籤的字照 AiText 的規則拿掉。
 */
export function plainStart(text: string): string {
  return text
    .replace(/^(\s*\d+)([.)])(?=\s)/, "$1\\$2")
    .replace(/^(\s*)([-+*#>])(?=[\s#>]|$)/, "$1\\$2")
    .replace(/^(\s*)(?=([-*_])\s*(?:\2\s*){2,}$)/, "$1\\")
    .replace(/^(\s*)(?=\[[^\]]*\]:)/, "$1\\");
}

/** 用到的論文：照編號排，同一篇只列一次（留最小的編號）。 */
export function answerSources(segments: QaAnswer["segments"]): { number: number; paperId: string }[] {
  const sources: { number: number; paperId: string }[] = [];
  const cited = segments.flatMap((segment) => ("paper_id" in segment ? [{ number: segment.number, paperId: segment.paper_id }] : []));
  for (const entry of cited.sort((a, b) => a.number - b.number)) {
    if (!sources.some((source) => source.paperId === entry.paperId)) sources.push(entry);
  }
  return sources;
}
