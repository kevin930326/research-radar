import { Fragment } from "react";
import { useTranslation } from "react-i18next";

import type { QaAnswer } from "../../generated/model";
import { AiText } from "../AiText";
import { answerParagraphs, plainStart, type AnswerPiece } from "./answer-text";

// 回答的本文（Story 5.4；設計稿 qa.html 的 .atext、a.cite）：17px、行高 1.9、段落之間 18px、最寬 700px。
// - 模型寫的字一律經 AiText（ADR-0010 第 7 點、AD-22）。
// - 出處的金色編號只從 `citation` 片段畫（後端驗證過的），點了跳到出處清單的那一篇；文字裡的「[1]」就是字。
// - 編號前後各一個 U+2060（不換行的零寬字元，設計稿）：編號不會自己跑到下一行的開頭。

const JOINER = "⁠";

/**
 * 編號看得到的只有一點點大。可點範圍高 44px（上下補透明的內距，行內元素的上下內距不撐開行高），左右旁邊不是另一個編號時
 * 各補到一共至少 44px 寬，負外距抵掉；兩個編號緊接著時相鄰的那一側不補，不然會點到隔壁那一個（ADR-0037）。
 */
function citeClass(previous: AnswerPiece | undefined, next: AnswerPiece | undefined): string {
  const left = previous?.kind === "citation" ? "pl-[3px]" : "-ml-[18px] pl-[21px]";
  const right = next?.kind === "citation" ? "pr-px" : "-mr-[18px] pr-[19px]";
  return `${left} ${right} py-4 align-[4px] font-mono text-s12 leading-100 tracking-0 text-accent-gold no-underline transition-[color] duration-200 hover:text-text-primary`;
}

/** AiText 會去掉頭尾空白：接在編號或另一段字旁邊的空白補回來。 */
function Text({ text }: { text: string }) {
  return (
    <>
      {/^\s/.test(text) ? " " : null}
      <AiText inline text={plainStart(text)} />
      {/\s$/.test(text) ? " " : null}
    </>
  );
}

/** 出處清單每一列的錨點 ID（同一頁只有一個回答）。 */
export function sourceAnchor(number: number): string {
  return `qa-source-${number}`;
}

export function AnswerText({
  segments,
  onCite,
}: {
  segments: QaAnswer["segments"];
  /** 按了編號：跳到那一篇。 */
  onCite: (paperId: string) => void;
}) {
  const { t } = useTranslation("qa");
  return (
    <div data-qa-answer className="mt-6 flex max-w-[700px] flex-col gap-[18px]">
      {answerParagraphs(segments).map((pieces, index) => (
        <p key={index} className="text-s17 leading-190 tracking-001 wrap-break-word text-text-primary">
          {pieces.map((piece, at) => (
            <Fragment key={at}>
              {piece.kind === "text" ? (
                <Text text={piece.text} />
              ) : (
                <a
                  href={`#${sourceAnchor(piece.number)}`}
                  data-qa-cite={piece.number}
                  aria-label={t("qa.answer.cite", { number: piece.number })}
                  onClick={(event) => {
                    event.preventDefault();
                    onCite(piece.paperId);
                  }}
                  className={citeClass(pieces[at - 1], pieces[at + 1])}
                >
                  {`${JOINER}[${piece.number}]${JOINER}`}
                </a>
              )}
            </Fragment>
          ))}
        </p>
      ))}
    </div>
  );
}
