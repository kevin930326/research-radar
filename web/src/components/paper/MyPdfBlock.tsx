import { Link } from "@tanstack/react-router";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ExternalArrow, NEW_TAB_NOTE_ID } from "../ExternalArrow";
import { PaperTitle, titleLang } from "../PaperText";
import { NoticeIcon } from "../search/parts";
import { RAIL_LABEL_CLASS } from "./parts";

// 論文頁成員版的「我的 PDF」（Story 6.10；EXPERIENCE.md 畫面 8 輔助欄「我的 PDF」、State Patterns「8. 論文頁」；
// 設計稿 docs/ux/reference/screens/paper-my-pdf.html 的 .pdfb）。只有成員版有：PaperPage 經 PaperLayout 的 `member` 放進來，
// 示範站不 import 這個檔（e2e/build-output-my-pdf.spec.ts 檢查示範站的建置沒有這一塊的記號）。狀態與送出在 routes/paper-my-pdf.ts，這裡只畫。
// - 900px 以上在輔助欄「引用」下面；899px 以下在書目下面那一塊的「引用」下面（設計稿兩種寬度的順序都是取得全文、我的文獻庫、引用、我的 PDF）。
// - 上面 28px＋髮線＋28px、標題「我的 PDF」、內容離標題 14px（同我的文獻庫）。
// - 焦點（第一輪修正 P12、P14）：這一塊裡有焦點的元素不在畫面上了（按了按鈕換了樣子、選了 PDF、「換一個」），焦點移到新樣子
//   的第一個按鈕、連結或勾選框，鍵盤使用者不會掉回頁面開頭；再確認刪除時移到「取消」（連按 Enter 不會直接刪掉），按「取消」
//   回到「刪除 PDF」／「刪除這筆書目」。「辨認中…」沒有按鈕：等辨認完換了樣子再移。
//   焦點被使用者移出這一塊（Tab、點了別處或頁面空白處）就不再記著，之後這一塊換樣子也不把焦點拉回來；記著的元素被拿掉、
//   或還在文件裡但看不到，都算不見了（第二輪修正 Q7）。
// - 「已刪除 PDF」的報讀區（role=status）一直都在這一塊的最上面，刪掉之後才填字（報讀區要在字出現之前就在，報讀器才會唸；P13）。
// - 文字按鈕可點範圍至少 44×44（ADR-0037；寬度不夠的字靠左、右邊留透明；P11）。

/** 選到的 PDF：檔名與能不能傳。 */
export interface PickedPdf {
  name: string;
  problem: "notPdf" | "tooLarge" | null;
}

/** 這一塊現在的樣子（設計稿的 data-pdf）。 */
export type MyPdfView =
  /** 還沒有 PDF；`gone`：剛刪掉，上面多一行「已刪除 PDF」。手填書目換成「刪除這筆書目」（見 MyPdfControl.manual）。 */
  | { kind: "none"; gone: boolean }
  | { kind: "form"; picked: PickedPdf | null; declared: boolean; noSpaceMb: number | null }
  /** 上傳中（`identifying`：收完了、等辨認，百分比停在 100、沒有「取消」）。 */
  | { kind: "uploading"; filename: string; percent: number; identifying: boolean }
  | { kind: "failed"; filename: string }
  /** `pdfTitle`：從 PDF 讀出的標題（外部輸入，只當純文字畫）；沒讀出是 null。 */
  | { kind: "mismatch"; filename: string; pdfTitle: string | null; busy: boolean }
  | { kind: "has"; pdf: { filename: string; url: string } }
  /** `failed`：上一次「確定刪除」沒有成功（按鈕下面「沒有刪除成功，再試一次」）。 */
  | { kind: "confirmDelete"; filename: string; busy: boolean; failed: boolean }
  | { kind: "deleteEntry"; busy: boolean; failed: boolean };

/** 「我的 PDF」的樣子與動作（routes/paper-my-pdf.ts 給）。 */
export interface MyPdfControl {
  view: MyPdfView;
  /** 自己手填的書目：沒有 PDF 時是「刪除這筆書目」，不是「換成我自己下載的版本」。 */
  manual: boolean;
  onStartReplace: () => void;
  onPick: (file: File) => void;
  onRepick: () => void;
  /** 勾選框的 onChange（聲明只從這裡來）。 */
  onDeclared: (checked: boolean) => void;
  onUpload: () => void;
  onCancelForm: () => void;
  onCancelUpload: () => void;
  onRetry: () => void;
  onCancelFailed: () => void;
  onKeep: () => void;
  onOther: () => void;
  onDelete: () => void;
  onCancelDelete: () => void;
  onConfirmDelete: () => void;
  onDeleteEntry: () => void;
  onCancelDeleteEntry: () => void;
  onConfirmDeleteEntry: () => void;
}

const SMALL_CLASS = "text-s13 leading-170 text-text-secondary";
const FILENAME_CLASS = "font-mono text-s12 leading-170 tracking-0 wrap-anywhere text-text-primary";
const ROW_CLASS = "mt-4 flex flex-wrap items-center gap-x-[18px] gap-y-2";

/**
 * 文字按鈕（設計稿 button.txt：看得到 32px 高；按鈕本身 44px，ADR-0037，負外距抵掉）。
 * 字放在裡面的 span：按鈕的盒子往上下各伸 6px，字的盒子不伸，才不會和上一行的字疊在一起（a11y-floor 的重疊檢查）。
 */
function TextButton({
  tone = "plain",
  onClick,
  disabled = false,
  action,
  describedBy,
  end = false,
  children,
}: {
  tone?: "plain" | "gold" | "danger";
  onClick: () => void;
  disabled?: boolean;
  action: string;
  describedBy?: string;
  /** 放在一列最右邊的（「上傳中」的「取消」）：字靠右，最小寬度 44 往左撐，字的位置和設計稿一樣。 */
  end?: boolean;
  children: ReactNode;
}) {
  const color =
    tone === "gold"
      ? "text-accent-gold"
      : tone === "danger"
        ? "text-text-secondary enabled:hover:text-danger"
        : "text-text-secondary enabled:hover:text-text-primary";
  return (
    <button
      type="button"
      data-my-pdf-action={action}
      onClick={onClick}
      disabled={disabled}
      aria-describedby={describedBy}
      className={`group -my-[6px] inline-flex h-tap-target min-w-tap-target cursor-pointer items-center bg-transparent p-[0px] text-left text-s14 tracking-004 whitespace-nowrap transition-[color] duration-200 disabled:cursor-default ${end ? "justify-end" : ""} ${color}`}
    >
      <span className={tone === "gold" ? "decoration-1 underline-offset-4 group-enabled:group-hover:underline" : undefined}>{children}</span>
    </button>
  );
}

/** 小按鈕（設計稿 button.sm：36px 高的膠囊；按鈕本身 44px，ADR-0037，負外距抵掉）。 */
function PillButton({
  tone = "plain",
  onClick,
  disabled = false,
  busy = false,
  action,
  describedBy,
  children,
}: {
  tone?: "plain" | "fill" | "danger";
  onClick: () => void;
  disabled?: boolean;
  busy?: boolean;
  action: string;
  describedBy?: string;
  children: ReactNode;
}) {
  const look =
    tone === "fill"
      ? "border-text-primary bg-text-primary text-button text-on-button group-disabled:border-hairline group-disabled:bg-transparent group-disabled:text-text-tertiary"
      : tone === "danger"
        ? "border-danger text-danger group-enabled:group-hover:bg-danger/10"
        : "border-border text-text-primary group-enabled:group-hover:border-text-primary";
  return (
    <button
      type="button"
      data-my-pdf-action={action}
      onClick={onClick}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      aria-describedby={describedBy}
      className="group -my-1 inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] disabled:cursor-default"
    >
      <span
        className={`inline-flex h-[36px] items-center rounded-full border px-[18px] text-s14 tracking-006 whitespace-nowrap transition-[border-color,background-color,color] duration-200 ${look}`}
      >
        {children}
      </span>
    </button>
  );
}

/** 擋下或沒有成功的那一句（設計稿的 role=alert：13px、紅色的圖示）。 */
function Alert({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div role="alert" data-my-pdf-alert className={`flex items-start gap-2 text-s13 leading-170 text-text-primary ${className}`}>
      <span className="flex text-danger">
        <NoticeIcon className="mt-[4px]" />
      </span>
      <span>{children}</span>
    </div>
  );
}

function UploadIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true" className="shrink-0">
      <path
        d="M7 9.5V1.5M4 4.5l3-3 3 3M1.5 9.5v3h11v-3"
        stroke="currentColor"
        strokeWidth="1"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/**
 * 「這是我自己用學校權限下載的」（設計稿 label.ckl：14px、行高 1.6、16px 的方框；同上傳頁的勾選框做法）。
 * 可點範圍 44×44：方框外框 16px、絕對定位從 14px 的內框往外算，所以每邊伸 15px（14＋30＝44，同 UploadPage；P11）。
 */
function DeclareCheckbox({ checked, onChange }: { checked: boolean; onChange: (value: boolean) => void }) {
  const { t } = useTranslation("paper");
  return (
    <label className="group flex cursor-pointer items-start gap-[10px] text-s14 leading-160 text-text-primary">
      <span className="relative mt-[3px] inline-flex size-[16px] shrink-0 items-center justify-center border border-text-secondary transition-[background-color,border-color] duration-150 group-hover:border-text-primary has-checked:border-text-primary has-checked:bg-text-primary">
        <input
          type="checkbox"
          data-my-pdf="declare"
          checked={checked}
          onChange={(event) => onChange(event.target.checked)}
          className="absolute -inset-[15px] m-[0px] cursor-pointer appearance-none bg-transparent"
        />
        {checked ? (
          <svg width="10" height="8" viewBox="0 0 10 8" fill="none" aria-hidden="true" className="pointer-events-none text-on-button">
            <path d="M1 4l2.8 2.8L9 1.2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        ) : null}
      </span>
      <span>{t("paper.myPdf.declare")}</span>
    </label>
  );
}

function FormView({ control, view }: { control: MyPdfControl; view: Extract<MyPdfView, { kind: "form" }> }) {
  const { t } = useTranslation("paper");
  const input = useRef<HTMLInputElement>(null);
  const { picked } = view;
  const ready = picked !== null && picked.problem === null && view.declared;
  return (
    <div data-my-pdf-state="form">
      <input
        ref={input}
        type="file"
        accept="application/pdf,.pdf"
        data-my-pdf="file"
        tabIndex={-1}
        aria-hidden="true"
        className="hidden"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file !== undefined) control.onPick(file);
        }}
      />
      {picked === null ? (
        <button
          type="button"
          data-my-pdf-action="pick"
          onClick={() => input.current?.click()}
          className="flex h-[48px] w-full cursor-pointer items-center justify-center gap-[10px] border border-dashed border-border bg-transparent text-s14 tracking-004 text-text-primary transition-[border-color,background-color] duration-200 hover:border-accent-gold hover:bg-accent-gold/5"
        >
          <UploadIcon />
          {t("paper.myPdf.pick")}
        </button>
      ) : (
        <div>
          <div data-my-pdf="filename" className={FILENAME_CLASS}>
            {picked.name}
          </div>
          {picked.problem === null ? null : (
            <Alert className="mt-[6px]">{picked.problem === "notPdf" ? t("paper.myPdf.notPdf") : t("paper.myPdf.tooLarge")}</Alert>
          )}
          <div>
            <TextButton action="repick" onClick={control.onRepick}>
              {t("paper.myPdf.repick")}
            </TextButton>
          </div>
        </div>
      )}
      <div className="mt-2 text-s13 leading-170 text-text-tertiary">{t("paper.myPdf.accepts")}</div>
      <div className="mt-4">
        <DeclareCheckbox checked={view.declared} onChange={control.onDeclared} />
      </div>
      {view.declared ? <div className={`mt-2 pl-[26px] ${SMALL_CLASS}`}>{t("paper.myPdf.declareNote")}</div> : null}
      {view.noSpaceMb === null ? null : (
        <Alert className="mt-[14px]">
          {t("paper.myPdf.noSpace", { mb: view.noSpaceMb })}
          <br />
          {/* 看得到的字一行 22px 高，可點範圍撐到 44（ADR-0037），上下負外距抵掉。 */}
          <Link
            to="/library"
            className="-my-[11px] inline-flex min-h-tap-target items-center text-accent-gold no-underline hover:underline"
          >
            {t("paper.myPdf.toLibrary")}
          </Link>
        </Alert>
      )}
      <div className={ROW_CLASS}>
        <PillButton tone="fill" action="upload" disabled={!ready} onClick={control.onUpload}>
          {t("paper.myPdf.upload")}
        </PillButton>
        <TextButton action="cancel" onClick={control.onCancelForm}>
          {t("paper.myPdf.cancel")}
        </TextButton>
      </div>
    </div>
  );
}

/**
 * 「是另一篇」：兩顆按鈕用 aria-describedby 指到那兩句（報讀器聽得出在問什麼；不加新字，P16）。
 * 兩句中間是從 PDF 讀出的標題（設計稿：左邊一條細線、襯線字 16px／1.4）；沒讀出就只有兩句。
 */
function MismatchView({ control, view }: { control: MyPdfControl; view: Extract<MyPdfView, { kind: "mismatch" }> }) {
  const { t } = useTranslation("paper");
  const askId = useId();
  return (
    <div data-my-pdf-state="mismatch">
      <div className={FILENAME_CLASS}>{view.filename}</div>
      <div id={askId} className="mt-3 text-s14 leading-170 text-text-primary">
        <div>{t("paper.myPdf.mismatch")}</div>
        {view.pdfTitle === null || view.pdfTitle === "" ? null : (
          <div data-my-pdf="pdf-title" className="my-[6px] border-l border-border pl-3">
            <PaperTitle as="p" size="row" lang={titleLang(view.pdfTitle)}>
              <span className="block text-s16 leading-140 tracking-0 text-wrap wrap-anywhere">{view.pdfTitle}</span>
            </PaperTitle>
          </div>
        )}
        <div>{t("paper.myPdf.mismatchAsk")}</div>
      </div>
      <div className={ROW_CLASS}>
        <PillButton action="keep" busy={view.busy} describedBy={askId} onClick={control.onKeep}>
          {t("paper.myPdf.keep")}
        </PillButton>
        <TextButton action="other" disabled={view.busy} describedBy={askId} onClick={control.onOther}>
          {t("paper.myPdf.other")}
        </TextButton>
      </div>
    </div>
  );
}

/** 「上傳中 N%」：數字自己一個 span（同設計稿，讀報與樣式不變）；「%」放在哪裡照 i18n 的 percent 那一句。 */
function UploadingPercent({ percent }: { percent: number }) {
  const { t } = useTranslation("paper");
  const MARK = "\u0001";
  const [before = "", after = ""] = t("paper.myPdf.percent", { percent: MARK }).split(MARK);
  return (
    <>
      {t("paper.myPdf.uploading")} {before}
      <span>{percent}</span>
      {after}
    </>
  );
}

function Content({ control }: { control: MyPdfControl }) {
  const { t } = useTranslation("paper");
  const { view } = control;
  switch (view.kind) {
    case "none":
      return (
        <div data-my-pdf-state="none">
          {/* 「已刪除 PDF」在 MyPdfBlock 一直都在的報讀區裡（刪掉之後才填字）。 */}
          <div className={SMALL_CLASS}>{t("paper.myPdf.none")}</div>
          {control.manual ? (
            <div className="mt-[6px]">
              <TextButton tone="danger" action="delete-entry" onClick={control.onDeleteEntry}>
                {t("paper.myPdf.deleteEntry")}
              </TextButton>
            </div>
          ) : (
            <div className="mt-[2px]">
              <TextButton tone="gold" action="replace" onClick={control.onStartReplace}>
                {t("paper.myPdf.replace")}
              </TextButton>
            </div>
          )}
        </div>
      );
    case "form":
      return <FormView control={control} view={view} />;
    case "uploading":
      return (
        <div data-my-pdf-state="uploading">
          <div className={FILENAME_CLASS}>{view.filename}</div>
          <div
            role="progressbar"
            aria-label={t("paper.myPdf.progress")}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={view.percent}
            className="mt-3 h-[2px] bg-hairline"
          >
            <div
              className="h-[2px] bg-text-primary transition-[width] duration-200 ease-linear"
              style={{ width: `${String(view.percent)}%` }}
            />
          </div>
          <div className="mt-[10px] flex items-center justify-between gap-3">
            <span className="font-mono text-s13 tracking-006 text-text-secondary">
              {view.identifying ? t("paper.myPdf.identifying") : <UploadingPercent percent={view.percent} />}
            </span>
            {view.identifying ? null : (
              <TextButton action="cancel" end onClick={control.onCancelUpload}>
                {t("paper.myPdf.cancel")}
              </TextButton>
            )}
          </div>
        </div>
      );
    case "failed":
      return (
        <div data-my-pdf-state="failed">
          <div className={FILENAME_CLASS}>{view.filename}</div>
          <Alert className="mt-[10px]">{t("paper.myPdf.failed")}</Alert>
          <div className={ROW_CLASS}>
            <PillButton action="retry" onClick={control.onRetry}>
              {t("paper.myPdf.retry")}
            </PillButton>
            <TextButton action="cancel" onClick={control.onCancelFailed}>
              {t("paper.myPdf.cancel")}
            </TextButton>
          </div>
        </div>
      );
    case "mismatch":
      return <MismatchView control={control} view={view} />;
    case "has":
      return (
        <div data-my-pdf-state="has">
          <div data-my-pdf="filename" className={FILENAME_CLASS}>
            {view.pdf.filename}
          </div>
          {/* 一般的連結、開新分頁（Kevin 2026-11-13 決定）：網址由資料來源層產生，不用程式先把 PDF 抓下來（ADR-0013「開啟 PDF」第 5 點）。
              看得到的高度 32px（設計稿），連結本身 44px（ADR-0037），負外距抵掉。 */}
          <div className="mt-1 text-s14 tracking-004">
            <a
              href={view.pdf.url}
              target="_blank"
              rel="noopener noreferrer"
              aria-describedby={NEW_TAB_NOTE_ID}
              data-my-pdf-action="open"
              className="group -my-[6px] inline-flex min-h-tap-target items-center text-accent-gold no-underline"
            >
              {/* 字放在 span：連結的盒子上下各伸 6px，字的盒子不伸（同 TextButton）。 */}
              <span className="decoration-1 underline-offset-4 group-hover:underline">{t("paper.myPdf.open")}</span>
              <ExternalArrow />
            </a>
          </div>
          <div className={`mt-[6px] ${SMALL_CLASS}`}>
            {t("paper.myPdf.onlyYou")}
            <br />
            {t("paper.myPdf.storedOnly")}
          </div>
          <div className="mt-[6px]">
            <TextButton tone="danger" action="delete" onClick={control.onDelete}>
              {t("paper.myPdf.delete")}
            </TextButton>
          </div>
        </div>
      );
    case "confirmDelete":
      return (
        <div data-my-pdf-state="confirm-delete">
          <div className={FILENAME_CLASS}>{view.filename}</div>
          <div className="mt-3 text-s14 leading-170 text-text-primary">{t("paper.myPdf.cannotUndo")}</div>
          <div className={ROW_CLASS}>
            <PillButton tone="danger" action="confirm-delete" busy={view.busy} onClick={control.onConfirmDelete}>
              {t("paper.myPdf.confirmDelete")}
            </PillButton>
            <TextButton action="cancel" disabled={view.busy} onClick={control.onCancelDelete}>
              {t("paper.myPdf.cancel")}
            </TextButton>
          </div>
          {view.failed ? <Alert className="mt-[14px]">{t("paper.myPdf.deleteFailed")}</Alert> : null}
        </div>
      );
    case "deleteEntry":
      return (
        <div data-my-pdf-state="delete-entry">
          <div className="text-s14 leading-170 text-text-primary">{t("paper.myPdf.deleteEntry")}</div>
          <div className={SMALL_CLASS}>{t("paper.myPdf.cannotUndo")}</div>
          <div className={ROW_CLASS}>
            <PillButton tone="danger" action="confirm-delete-entry" busy={view.busy} onClick={control.onConfirmDeleteEntry}>
              {t("paper.myPdf.confirmDelete")}
            </PillButton>
            <TextButton action="cancel" disabled={view.busy} onClick={control.onCancelDeleteEntry}>
              {t("paper.myPdf.cancel")}
            </TextButton>
          </div>
          {view.failed ? <Alert className="mt-[14px]">{t("paper.myPdf.deleteFailed")}</Alert> : null}
        </div>
      );
  }
}

/** 焦點掉了之後移到哪裡：再確認時「取消」；從再確認按「取消」回來時「刪除 PDF」／「刪除這筆書目」；其他是第一個能按的。 */
function focusTarget(box: HTMLElement, from: MyPdfView["kind"], to: MyPdfView["kind"]): HTMLElement | null {
  const preferred =
    to === "confirmDelete" || to === "deleteEntry"
      ? "cancel"
      : from === "confirmDelete" && to === "has"
        ? "delete"
        : from === "deleteEntry" && to === "none"
          ? "delete-entry"
          : null;
  const pick = preferred === null ? null : box.querySelector<HTMLElement>(`[data-my-pdf-action='${preferred}']:not([disabled])`);
  return pick ?? box.querySelector<HTMLElement>("button:not([disabled]), a[href], input[type=checkbox]");
}

/**
 * 還能拿著焦點：在文件裡、看得到（`display: none` 的 getClientRects 是空的；`visibility: hidden` 還有矩形，另外看
 * computed style）、沒有停用（送出中停用的按鈕會掉焦點）。不是的話算「原本有焦點的元素不見了」（第二輪修正 Q7、第三輪修正 R3）。
 */
export function holdsFocus(element: HTMLElement): boolean {
  return (
    element.isConnected &&
    element.getClientRects().length > 0 &&
    getComputedStyle(element).visibility === "visible" &&
    !element.matches(":disabled")
  );
}

/** 輔助欄（900px 以上）與手機版（899px 以下）共用的一塊；`placement` 只決定標題的 ID 與給測試認的標記。 */
export function MyPdfBlock({ control, placement }: { control: MyPdfControl; placement: "rail" | "mobile" }) {
  const { t } = useTranslation("paper");
  const headingId = useId();
  const box = useRef<HTMLDivElement>(null);
  const { view } = control;
  const kind = view.kind;
  // 這一塊裡最後拿到焦點的元素，和那時的樣子。
  const focused = useRef<{ element: HTMLElement; kind: MyPdfView["kind"] } | null>(null);
  // 每次畫完：記下的元素已經拿不住焦點（被拿掉、看不到或停用）、焦點掉到 body（不是使用者自己移到別處），而且這一塊看得到，
  // 就移到新樣子該去的地方。找不到能按的（「辨認中…」、刪除送出中）就先不動，下次換了樣子再試。
  // 同一個樣子裡只是送出中停用、現在又能按了（刪除沒有成功）：放回剛按的那一顆，才能照「再試一次」直接再按。
  useEffect(() => {
    const last = focused.current;
    const element = box.current;
    if (element === null) return;
    const active = document.activeElement;
    if (last !== null && element.offsetParent !== null && (active === null || active === document.body)) {
      if (!holdsFocus(last.element)) focusTarget(element, last.kind, kind)?.focus();
      else if (last.kind === kind) last.element.focus();
    }
    // 這一次畫完的焦點判斷做完了：把這一次畫的樣子（data-my-pdf-view）抄到 data-my-pdf-focus-checked。e2e 等兩個一樣
    // 才看焦點有沒有被拉回（看得到的同步點；第三輪修正 R4）。
    element.dataset.myPdfFocusChecked = element.dataset.myPdfView;
  });
  const deleted = view.kind === "none" && view.gone;
  return (
    <section aria-labelledby={headingId} data-my-pdf-block={placement} className="mt-[28px] border-t border-hairline pt-[28px]">
      <h2 id={headingId} className={RAIL_LABEL_CLASS}>
        {t("paper.myPdf.heading")}
      </h2>
      <div
        ref={box}
        className="mt-[14px]"
        data-my-pdf-view={JSON.stringify(view)}
        onFocus={(event) => {
          focused.current = { element: event.target, kind };
        }}
        onBlur={(event) => {
          const next = event.relatedTarget;
          if (next instanceof Node && box.current?.contains(next) === true) return;
          const left = event.target;
          // 下一個焦點已知、在這一塊外面：使用者自己移走（Tab、點了別處），馬上不再記著；同一次更新裡離開的那一個被拿掉或
          // 停用也一樣（第三輪修正 R3）。
          if (next instanceof Node) {
            if (focused.current?.element === left) focused.current = null;
            return;
          }
          // 沒有下一個（焦點回到頁面）：等這一次更新做完再看離開的那一個。還能拿著焦點，是使用者自己移走（點了空白處），
          // 不再記著；被拿掉、藏起來或停用的（換了樣子、送出中；Chromium 拿掉有焦點的元素時也會發 focusout）留給上面的 effect。
          queueMicrotask(() => {
            if (focused.current?.element === left && holdsFocus(left)) focused.current = null;
          });
        }}
      >
        <div role="status" data-my-pdf-status className={deleted ? "mb-1 text-s13 leading-170 text-text-primary" : undefined}>
          {deleted ? t("paper.myPdf.deleted") : null}
        </div>
        <Content control={control} />
      </div>
    </section>
  );
}
