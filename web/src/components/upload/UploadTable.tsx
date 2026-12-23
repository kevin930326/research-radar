import { Link } from "@tanstack/react-router";
import type { MouseEvent } from "react";
import { useTranslation } from "react-i18next";

import type { UploadListItemResponse } from "../../generated/model";
import { prefersReducedMotion } from "../../hooks/use-reduced-motion";
import type { LocalRow } from "../../routes/upload-session";
import type { RowCategory, RowView } from "../../pages/upload-rows";
import { PaperTitle, titleLang } from "../PaperText";
import { GoArrow } from "../qa/parts";

// 上傳頁第二段的表格（Story 6.8；設計稿 docs/ux/reference/screens/upload.html 的 .ftable、.frow）：每個 PDF 一列，
// 左邊檔名（DM Mono 13px，太長時省略、滑過看全名）、右邊狀態。899px 以下改成上下兩行（設計稿 .pp.m .frow）。
// 哪一列寫哪一句由 pages/upload-rows.ts 的 uploadRowView 決定，這裡只畫。

/** 表格的一列：後端的項目（照 status 畫），或這一頁還沒進系統的（上傳中、已取消、不接受、送不出去）。 */
export type TableRow =
  | {
      key: string;
      filename: string;
      category: RowCategory;
      outOfScope: boolean;
      kind: "item";
      item: UploadListItemResponse;
      view: RowView;
      /** 手填書目：多「使用者輸入」「未經 OpenAlex 驗證」兩個標記（清單的 `is_manual_entry`，見 savedAsManual）。 */
      manual: boolean;
    }
  | { key: string; filename: string; category: RowCategory; outOfScope: false; kind: "local"; local: LocalRow };

interface RowActions {
  onCancel: (key: string) => void;
  /** `key`：那一列（做完之後焦點移到那一列的檔名）。 */
  onRetry: (item: UploadListItemResponse, key: string) => void;
  onDelete: (item: UploadListItemResponse, key: string) => void;
  /** 「重試」「刪除」還在送的項目。 */
  busy: ReadonlySet<string>;
  /** 「重試」「刪除」沒有送出成功的項目。 */
  failed: ReadonlySet<string>;
}

const MONO_MARK = "font-mono text-s12 leading-normal tracking-006";
const SM_BUTTON =
  "group -my-[5px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] disabled:cursor-default";
const SM_FACE =
  "inline-flex h-[34px] items-center rounded-full border border-border px-[18px] text-s13 leading-normal tracking-006 whitespace-nowrap text-text-primary transition-[border-color] duration-200 group-hover:border-text-primary";
// 「取消」「刪除」兩個字寬 27px：可點範圍撐到 44×44、置中，左右負外距各 8.5px 抵掉，看得到的字照設計稿的位置（ADR-0037）。
const TXT_BUTTON =
  "-mx-[8.5px] -my-[8px] inline-flex min-h-tap-target min-w-tap-target cursor-pointer items-center justify-center bg-transparent p-[0px] text-s13 leading-normal tracking-004 whitespace-nowrap text-text-secondary transition-[color] duration-200 hover:text-text-primary disabled:cursor-default";
const TAG = "inline-flex h-[22px] items-center border border-border px-2 font-mono text-s12 leading-normal tracking-004 whitespace-nowrap text-text-reading";
const GOLD_LINK = "-my-[8px] inline-flex min-h-tap-target items-center text-s15 leading-normal text-accent-gold no-underline hover:underline";

export function UploadTable({ rows, actions }: { rows: readonly TableRow[]; actions: RowActions }) {
  return (
    <div data-upload-table className="mt-[20px] border-y border-hairline">
      {rows.map((row) => (
        <div
          key={row.key}
          data-upload-row={row.category}
          className="grid grid-cols-[minmax(0,1fr)] items-start gap-y-[6px] border-t border-hairline py-4 first:border-t-0 split:grid-cols-[232px_minmax(0,1fr)] split:gap-x-[28px] split:gap-y-[0px]"
        >
          <div title={row.filename} data-upload-file={row.key} tabIndex={-1} className="truncate pt-[2px] font-mono text-s13 leading-170 tracking-002 text-text-secondary">
            {row.filename}
          </div>
          {/* 多包一層同設計稿的 .st（design-compare 從字往上找五層看髮線，層數不同會誤判成「上方有髮線」）。 */}
          <div className="min-w-[0px]">
            <div>{row.kind === "item" ? <ItemStatus row={row} actions={actions} /> : <LocalStatus row={row.local} onCancel={actions.onCancel} />}</div>
          </div>
        </div>
      ))}
    </div>
  );
}

function LocalStatus({ row, onCancel }: { row: LocalRow; onCancel: (key: string) => void }) {
  const { t } = useTranslation("upload");
  switch (row.state) {
    case "queued":
    case "uploading":
      return (
        <div className="flex min-h-[28px] items-center gap-4">
          <div aria-hidden="true" className="h-[2px] max-w-[260px] flex-1 bg-hairline">
            <div className="h-[2px] bg-text-secondary" style={{ width: `${String(row.percent)}%` }} />
          </div>
          <span className="w-[40px]">
            <span className="font-mono text-s12 leading-normal tracking-006 text-text-secondary">{t("upload.row.percent", { percent: row.percent })}</span>
          </span>
          <button type="button" data-upload="cancel" onClick={() => onCancel(row.key)} className={TXT_BUTTON}>
            {t("upload.row.cancel")}
          </button>
        </div>
      );
    case "sent":
      return <Identifying />;
    case "cancelled":
      return <Line tone="tertiary">{t("upload.row.cancelled")}</Line>;
    case "notPdf":
      return <Line tone="secondary">{t("upload.row.notPdf")}</Line>;
    case "tooLarge":
      return <Line tone="secondary">{t("upload.row.tooLarge")}</Line>;
    case "overQuota":
      return <OverQuota />;
    case "failed":
      return <Line tone="primary">{t("upload.row.sendFailed")}</Line>;
  }
}

/** 空間不夠，沒有加入＋到我的文獻庫刪 PDF（辨認完才發現的、收檔時伺服器就說放不下的都是這樣；第三段的卡片也用）。 */
export function OverQuota() {
  const { t } = useTranslation("upload");
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-[2px]">
      <span className="text-s15 leading-170 text-text-primary">{t("upload.row.overQuota")}</span>
      <Link to="/library" className={GOLD_LINK}>
        {t("upload.limit.toLibrary")}
      </Link>
    </div>
  );
}

function Identifying() {
  const { t } = useTranslation("upload");
  return (
    <div className="flex min-h-[28px] items-center gap-[10px] text-s15 leading-normal text-text-secondary">
      <span aria-hidden="true" className="size-[5px] shrink-0 rounded-full bg-accent-gold" />
      {t("upload.row.identifying")}
    </div>
  );
}

const TONE = { primary: "text-text-primary", secondary: "text-text-secondary", tertiary: "text-text-tertiary" } as const;

function Line({ tone, children }: { tone: keyof typeof TONE; children: string }) {
  return <div className={`text-s15 leading-170 ${TONE[tone]}`}>{children}</div>;
}

/**
 * 「沒有換」那一列寫哪一句：等確認取代到期、而且自己在這一篇已經沒有 PDF（後端的 `has_my_pdf` 明確是 false）時只寫「沒有換」；
 * 還有、不知道（空值、沒有這一欄）、或是按了「不換」的，照舊寫「沒有換，原本的 PDF 還在」（Kevin 2026-12-23 決定）。
 */
function shownMark(item: UploadListItemResponse, mark: MarkView): MarkView | "keptGone" {
  return mark === "kept" && item.status === "expired" && item.has_my_pdf === false ? "keptGone" : mark;
}

function ItemStatus({ row, actions }: { row: Extract<TableRow, { kind: "item" }>; actions: RowActions }) {
  const { t } = useTranslation("upload");
  const { item, view } = row;
  const busy = actions.busy.has(item.id);
  const failedNote = actions.failed.has(item.id) ? (
    <p role="alert" className="basis-full text-s13 leading-160 text-danger">
      {t("upload.row.sendFailed")}
    </p>
  ) : null;
  switch (view.shape) {
    case "identifying":
      return <Identifying />;
    case "title":
      return (
        <>
          {item.paper === null ? null : <TitleLink paperId={item.paper.id} title={item.paper.title} />}
          <Mark view={shownMark(item, view.mark)} outOfScope={row.outOfScope} manual={row.manual} />
        </>
      );
    case "card":
      return (
        <a href={`#${cardAnchor(item.id)}`} onClick={(event) => goToCard(event, item.id)} className={GOLD_LINK}>
          {t(`upload.row.${view.text}`)}
          <GoArrow />
        </a>
      );
    case "text":
      return <Line tone={view.tone}>{t(`upload.row.${view.text}`)}</Line>;
    case "failed":
      return (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-[6px]">
          <span className="text-s15 leading-170 text-text-primary">{t("upload.row.failed")}</span>
          <button type="button" data-upload="retry" disabled={busy} onClick={() => actions.onRetry(item, row.key)} className={SM_BUTTON}>
            <span className={SM_FACE}>{t("upload.row.retry")}</span>
          </button>
          <button type="button" data-upload="delete" disabled={busy} onClick={() => actions.onDelete(item, row.key)} className={TXT_BUTTON}>
            {t("upload.row.delete")}
          </button>
          {failedNote}
        </div>
      );
    case "overQuota":
      return <OverQuota />;
    case "blank":
      return null;
  }
}

/** 第三段那一張的位置（表格的「可能是這一篇，請確認 →」等連到這裡）。 */
export function cardAnchor(itemId: string): string {
  return `upload-card-${itemId}`;
}

/** 點了跳到第三段的那一張：捲到中間、焦點移到那一張的第一個按鈕或輸入框（設計稿的做法；ADR-0037 焦點跟著走）。那一張不在時照連結原本的樣子。 */
function goToCard(event: MouseEvent<HTMLAnchorElement>, itemId: string): void {
  const card = document.getElementById(cardAnchor(itemId));
  if (card === null) return;
  event.preventDefault();
  card.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
  card.querySelector<HTMLElement>("button, input")?.focus({ preventScroll: true });
}

/**
 * 論文標題（連到論文頁；表格與第三段的卡片共用）。`large`：第三段候選與要不要換那一張的 19px。
 * 經全站的 PaperTitle 加 `lang` 與 `data-paper-text`（ADR-0010 第 17 點、ADR-0037 第 5 項；PR 6 第一輪修正 I10）：
 * 有中日韓文字給 zh-Hant，否則 en。字級、行高、字距照原本寫在連結上（PaperTitle 只當外層，不影響看得到的樣子）。
 */
export function TitleLink({ paperId, title, large = false }: { paperId: string; title: string; large?: boolean }) {
  return (
    <PaperTitle as="p" size="row" wrap="pretty" lang={titleLang(title)}>
      {/* 標題一行 24px 高：上下各補 10px 透明的可點範圍（ADR-0037，同找論文的 RowTitle），負外距抵掉。 */}
      <Link
        to="/papers/$paperId"
        params={{ paperId }}
        className={`-my-[10px] block py-[10px] font-display leading-135 tracking-0005 text-pretty text-text-primary no-underline decoration-1 underline-offset-[5px] hover:underline ${large ? "text-s19" : "text-s18"}`}
      >
        {title}
      </Link>
    </PaperTitle>
  );
}

/** 那一列分類出來的標記（upload-rows.ts 的 `title`）。 */
type MarkView = Extract<RowView, { shape: "title" }>["mark"];

/**
 * 標題下面那一行的標記（已加入、重複、已換成新的 PDF、沒有換）。`keptGone`：沒有換，而且已經沒有自己的 PDF（只有表格用，見 shownMark）。
 * `manual`：手填書目，多兩個標記（設計稿「確認完」「要換 PDF 嗎」）。
 */
export function Mark({ view, outOfScope, manual = false }: { view: MarkView | "keptGone"; outOfScope: boolean; manual?: boolean }) {
  const { t } = useTranslation("upload");
  if (view === "duplicate" || view === "kept" || view === "keptGone") {
    return (
      <div className="mt-1 leading-normal">
        <span className={`${MONO_MARK} text-text-secondary`}>{t(`upload.row.${view}`)}</span>
      </div>
    );
  }
  return (
    <div className="mt-[6px] flex flex-wrap items-center gap-y-[6px]">
      <span className={`inline-flex items-center gap-[7px] whitespace-nowrap text-text-reading ${MONO_MARK}`}>
        <span aria-hidden="true" className="size-[5px] rounded-full bg-accent-gold" />
        {t(`upload.row.${view}`)}
      </span>
      {outOfScope ? <span className={`ml-3 ${TAG}`}>{t("upload.row.outOfScope")}</span> : null}
      {manual ? (
        <>
          <span className={`${outOfScope ? "ml-2" : "ml-3"} ${TAG}`}>{t("upload.confirm.manual")}</span>
          <span className={`ml-2 ${TAG}`}>{t("upload.confirm.unverified")}</span>
        </>
      ) : null}
    </div>
  );
}
