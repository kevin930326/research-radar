import type { Ref } from "react";
import { useTranslation } from "react-i18next";

import { QUESTION_MAX_LENGTH } from "../../pages/qa-question";
import { QA_SCOPES, type QaScope } from "./parts";

// 問答的輸入框（Story 5.4；EXPERIENCE.md 畫面 16 第 2 點；設計稿 docs/ux/reference/screens/qa.html 的 .cbox）：
// 多行輸入框，下面一排是範圍（三選一）、「今天還能問 N 題」、「送出」（本月用完時是「找論文」）。
// - Enter 是換行；按「送出」或 Ctrl／⌘＋Enter 送出。長度用 maxLength 擋住。
// - 桌機放在回答上面；手機是固定在畫面底部的那一塊（`dock`，外框由 QaPage 給），字小一級、框矮一點、題數在框下面。
// - 輸入框是空的時候「送出」看起來是停用的樣子（設計稿），但還是按得到：按了焦點移到輸入框、什麼都不送出。
//   正在回答、今天用完時才真的停用。
// 鍵盤焦點照全站規則（1px 金色外框；ADR-0037 第 4 點），設計稿拿掉輸入框外框的那一條不照做；聚焦時框變金色照設計稿。

interface ComposerProps {
  inputRef: Ref<HTMLTextAreaElement>;
  /** 目前選的那個範圍按鈕（「換一個範圍再問」把焦點移到這裡）。 */
  scopeRef: Ref<HTMLButtonElement>;
  text: string;
  onText: (text: string) => void;
  scope: QaScope;
  onScope: (scope: QaScope) => void;
  /** 今天還能問幾題；null 不顯示（還沒讀到、今天用完、本月用完）。 */
  remaining: number | null;
  /** 正在回答、今天用完：輸入框與按鈕停用。 */
  disabled: boolean;
  /** 本月用完：按鈕的字是「找論文」。 */
  findOnly: boolean;
  /** 手機的大小（899px 以下）。 */
  compact: boolean;
  onSubmit: () => void;
  /** 焦點在輸入框或範圍上（離開是 null）：手機換位置重畫時用來放回去。 */
  onHold: (part: "input" | "scope" | null) => void;
}

export function Composer(props: ComposerProps) {
  const { inputRef, scopeRef, text, onText, scope, onScope, remaining, disabled, findOnly, compact, onSubmit, onHold } = props;
  const { t } = useTranslation("qa");
  const { t: ts } = useTranslation("search");
  const ready = !disabled && text.trim() !== "";
  const left =
    remaining === null ? null : (
      <span data-qa-remaining className="font-mono text-s12 tracking-006 whitespace-nowrap text-text-secondary">
        {t("qa.box.remaining", { count: remaining })}
      </span>
    );
  return (
    <form
      data-qa-composer
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
      onFocus={(event) => {
        const { target } = event;
        onHold(target instanceof HTMLTextAreaElement ? "input" : target.hasAttribute("data-qa-scope") ? "scope" : null);
      }}
      onBlur={() => onHold(null)}
    >
      <div
        className={`border transition-[border-color] duration-250 focus-within:border-accent-gold ${disabled ? "border-hairline" : "border-border"}`}
      >
        <div className={compact ? "px-[14px] pt-3 pb-2" : "px-[18px] pt-4 pb-3"}>
          <textarea
            ref={inputRef}
            data-qa-input
            rows={compact ? 2 : 3}
            value={text}
            onChange={(event) => onText(event.target.value)}
            onKeyDown={(event) => {
              // 組字中（注音、拼音選字）的 Enter 不算。
              if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || event.nativeEvent.isComposing) return;
              event.preventDefault();
              onSubmit();
            }}
            placeholder={t("qa.box.placeholder")}
            aria-label={t("qa.box.label")}
            autoComplete="off"
            maxLength={QUESTION_MAX_LENGTH}
            disabled={disabled}
            className="block w-full resize-none bg-transparent p-[0px] text-s18 leading-170 tracking-002 text-text-primary placeholder:text-text-tertiary disabled:text-text-tertiary"
          />
        </div>
        <div
          className={`flex flex-wrap items-center justify-between gap-y-2 border-t border-hairline ${compact ? "gap-x-[10px] pt-[6px] pr-[10px] pb-2 pl-[14px]" : "gap-x-[10px] py-2 pr-3 pl-[18px]"}`}
        >
          <div className={`flex ${compact ? "gap-x-3" : "flex-wrap gap-x-6"}`}>
            {QA_SCOPES.map((value) => {
              const on = value === scope;
              return (
                // 看得到的高度 32px（設計稿），按鈕本身 44px（ADR-0037），負外距抵掉。
                <button
                  key={value}
                  ref={on ? scopeRef : undefined}
                  type="button"
                  data-qa-scope={value}
                  aria-pressed={on}
                  onClick={() => onScope(value)}
                  className={`-my-[6px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] tracking-004 whitespace-nowrap transition-[color] duration-200 hover:text-text-primary ${compact ? "text-s13" : "text-s14"} ${on ? "text-text-primary" : "text-text-secondary"}`}
                >
                  <span className={`border-b py-[5px] transition-[border-color] duration-200 ${on ? "border-accent-gold" : "border-transparent"}`}>
                    {ts(`search.scope.${value}`)}
                  </span>
                </button>
              );
            })}
          </div>
          <div className="ml-auto flex items-center gap-4">
            {compact ? null : left}
            {/* 看得到的高度 40px（手機 36px），按鈕本身 44px，負外距抵掉。 */}
            <button
              type="submit"
              data-qa-send
              disabled={disabled}
              className={`group inline-flex h-tap-target min-w-tap-target cursor-pointer items-center bg-transparent p-[0px] disabled:cursor-default ${compact ? "-my-1" : "-my-[2px]"}`}
            >
              <span
                className={`inline-flex items-center rounded-full border text-button text-s14 whitespace-nowrap transition-[background-color,color,border-color,transform] duration-250 ${compact ? "h-[36px] px-[14px] tracking-004" : "h-[40px] px-6 tracking-008"} ${ready ? "border-text-primary bg-text-primary text-on-button group-hover:-translate-y-px" : "border-hairline bg-transparent text-text-tertiary"}`}
              >
                {findOnly ? t("qa.box.find") : t("qa.box.send")}
              </span>
            </button>
          </div>
        </div>
      </div>
      {compact && left !== null ? <div className="mt-2 text-right leading-normal">{left}</div> : null}
    </form>
  );
}
