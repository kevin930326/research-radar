import { useNavigate } from "@tanstack/react-router";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { UploadAlert } from "../components/upload/UploadAlert";
import { Mark, OverQuota, TitleLink, cardAnchor } from "../components/upload/UploadTable";
import { PaperTitle, titleLang } from "../components/PaperText";
import { taipeiDate } from "../components/taipei-date";
import type { UploadWrite } from "../datasource/types";
import type { StorageUsageResponse, UploadListItemResponse, UploadListPaperResponse, UploadPdfVersionResponse } from "../generated/model";
import { uploadSource } from "../routes/upload-queries";
import { declineLater, undoDecline, type DeclineEntry } from "../routes/upload-session";
import {
  EMPTY_DRAFT,
  cardView,
  manualBody,
  manualFieldError,
  replaceShortfall,
  savedAsManual,
  yearInput,
  type CardView,
  type ManualDraft,
  type ManualFieldError,
} from "./upload-confirm";

// 上傳頁第三段「要你確認的」（Story 6.9；EXPERIENCE.md 畫面 14 第三段、State Patterns「14. 上傳與匯入」；設計稿 upload.html
// 「沒填標題」「確認完」「不加入」「一次 25 個」「要換 PDF 嗎」「換的時候空間不夠」）。每個要確認的 PDF 一張，最上面是檔名。
// - 候選比對：「是這一篇」「不是」（按「不是」當下就送，原地換成手填書目）。左欄「PDF 裡的標題」是從 PDF 讀出來的
//   （清單的 `pdf_title`，當使用者輸入、只當純文字畫）；讀不出來時只有右欄。
// - 手填書目：五個欄位、「儲存」、「不加入」。沒填標題不存，欄位下「請填標題」、焦點到那一欄；伺服器不收年份、DOI 時同樣寫在
//   那一欄下面（不另外寫「沒有送出成功」），一改內容或重新送出就拿掉；焦點沒有移到那一欄時，那一句會唸出來（role="alert"）。兩張以上還沒存時「全部儲存（N 篇）」。
// - 「不加入」不送請求，記在全站共用的上傳狀態（routes/upload-session.ts）；「復原」拿掉，已經填的內容在這裡的草稿，還在。
// - 要不要換：「換成新的」「不換」（「不換」按下去就送，沒有復原）。伺服器說空間不夠時兩份都不動、按鈕還在，數字只用伺服器給的。
// - 處理完的那一張留在原地（這一次進頁看過的才留；離開再回來就不列）。換人途中（paused）什麼都不送。
// 送出去的只有自己的 API；草稿只放在記憶體。

export interface ConfirmCard {
  key: string;
  item: UploadListItemResponse;
}

interface UploadConfirmProps {
  memberId: string;
  paused: boolean;
  cards: readonly ConfirmCard[];
  declines: ReadonlyMap<string, DeclineEntry>;
  /** 清單讀到的時間（送到了的「不加入」只套在送到之前讀的清單上，見 declineApplies）。 */
  readAt: number;
  /** 這一頁剛存的手填書目（項目 ID → 標題）。 */
  saved: ReadonlyMap<string, string>;
  onSaved: (itemId: string, title: string) => void;
  /** 等確認的篇數（useAwaitingConfirmation）；還沒讀到是 null。 */
  awaiting: number | null;
  storage: StorageUsageResponse | null;
  /** 重讀清單與我的狀態（處理完之後）；已用空間另外重讀。 */
  refresh: () => Promise<unknown>;
  refreshStorage: () => Promise<unknown>;
  onSignedOut: () => void;
  onMemberChanged: () => Promise<void>;
  /** 有沒有哪一張正寫著「換的時候空間不夠」（右欄的已用空間照設計稿變金色）。 */
  onNoSpace: (shown: boolean) => void;
}

// 鎖住（送出中、換人途中）時用 aria-disabled，不用原生 disabled：焦點留在按的那一顆（原生 disabled 會把焦點丟到頁面最上面），
// 按了照樣叫 onClick，由 decide、saveAll 在事件裡擋掉（PR 5 同樣的做法；PR 6 第一輪修正 I9）。
// 按下去先把焦點放到那一顆（WebKit 用滑鼠點按鈕不會給焦點）：decide、saveAll 讀到的 activeElement 就是按的那一顆（第三輪修正 K2）。
const SM_BUTTON = "group -my-[5px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] aria-disabled:cursor-default";
// whitespace-pre：face 是 flex，「全部儲存（4 篇）」數字後面的空白不這樣會被吃掉（字裡沒有換行）。
const SM_FACE = "inline-flex items-center rounded-full border text-s13 leading-normal tracking-006 whitespace-pre transition-[border-color] duration-200";
// 「不加入」「復原」字寬不到 44：可點範圍撐到 44×44、置中，負外距抵掉，看得到的字照設計稿的位置（ADR-0037）。
// 左右的負外距是 (44 − 字寬) ÷ 2：「不加入」約 41px、「復原」約 27px。
const TXT_BUTTON =
  "-my-[8px] inline-flex min-h-tap-target min-w-tap-target cursor-pointer items-center justify-center bg-transparent p-[0px] text-s13 leading-normal tracking-004 whitespace-nowrap text-text-secondary transition-[color] duration-200 hover:text-text-primary aria-disabled:cursor-default";
const MONO_LABEL = "font-mono text-s12 leading-normal tracking-008 text-text-secondary";
const MONO_NOTE = "font-mono text-s12 leading-normal tracking-006 text-text-secondary";

function SmButton({ fill = false, tall = false, data, disabled, onClick, children }: { fill?: boolean; tall?: boolean; data: string; disabled: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      data-confirm={data}
      aria-disabled={disabled || undefined}
      onClick={(event) => {
        if (document.activeElement !== event.currentTarget) event.currentTarget.focus({ preventScroll: true });
        onClick();
      }}
      className={`${SM_BUTTON} ${tall ? "-my-[3px]" : ""}`}
    >
      <span
        className={`${SM_FACE} ${tall ? "h-[38px] px-[20px]" : "h-[34px] px-[18px]"} ${
          fill ? "text-button text-s13 tracking-006 border-text-primary bg-text-primary text-on-button" : "border-border text-text-primary group-hover:border-text-primary"
        }`}
      >
        {children}
      </span>
    </button>
  );
}

/** 送一個決定的結果：送成、送失敗（伺服器拒絕、讀不到回應、登出、換人）、沒送（換人途中、那一張還在送；PR 6 第三輪修正 K1）。 */
type Outcome = "sent" | "failed" | "skipped";

/**
 * 伺服器不收的那一欄。`alert`：那一句要不要唸出來（role="alert"）——焦點移到那一欄時，報讀器唸欄位就會帶到（aria-describedby），
 * 不重複唸；焦點沒有移過去才要。null 是還沒決定（「全部儲存」等全部回來才知道焦點移到哪一張）。
 */
interface FieldProblem {
  field: ManualFieldError;
  alert: boolean | null;
}

/** 等請求回來才移焦點：按的那一顆還有焦點，或它不在畫面上了、焦點因此掉到 body（PR 6 第三輪修正 K2）。點了空白處（那一顆還在）不算。 */
function focusStillOn(control: Element | null): boolean {
  const active = document.activeElement;
  if (control !== null && active === control) return true;
  return (control === null || !control.isConnected) && (active === null || active === document.body);
}

export function UploadConfirm({ memberId, paused, cards, declines, readAt, saved, onSaved, awaiting, storage, refresh, refreshStorage, onSignedOut, onMemberChanged, onNoSpace }: UploadConfirmProps) {
  const { t } = useTranslation("upload");
  const [drafts, setDrafts] = useState<ReadonlyMap<string, ManualDraft>>(new Map());
  // 現在的草稿（送出之後、回應回來之前可能又改過；欄位的錯只寫在沒改過的那一欄）。
  const draftsNow = useRef(drafts);
  useLayoutEffect(() => {
    draftsNow.current = drafts;
  }, [drafts]);
  const [missingTitle, setMissingTitle] = useState<ReadonlySet<string>>(new Set());
  // 伺服器不收的那一欄（項目 ID → 年份或 DOI；兩欄都錯時照後端回的那一個）。
  const [fieldErrors, setFieldErrors] = useState<ReadonlyMap<string, FieldProblem>>(new Map());
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  // 正在送的卡片：送不送只看這個同步的鎖（busy 只用來畫，下一次畫面才更新；PR 6 第三輪修正 K1）。
  const sending = useRef(new Set<string>());
  const [failed, setFailed] = useState<ReadonlySet<string>>(new Set());
  const [noSpace, setNoSpace] = useState<ReadonlySet<string>>(new Set());

  // 動作之後焦點移到哪裡（按的那一顆不見了時；ADR-0037）：下一次畫完移過去。依序候補，第一個找得到的拿焦點；都找不到
  // （例如重讀之後那一張不畫了）就到「要你確認的」標題（PR 5 G6 同樣的做法；PR 6 第一輪修正 I12）。
  // 等請求回來才移的（`origin` 是按的那一顆）照 focusStillOn；使用者這段期間移到別處就不搶（PR 6 第二輪修正 J5、第三輪 K2）。
  // 用 layout effect：畫面上看得到結果時，焦點已經移好了。
  const focusNext = useRef<{ selectors: readonly string[]; origin?: Element | null } | null>(null);
  const [, setFocusTick] = useState(0);
  useLayoutEffect(() => {
    const wanted = focusNext.current;
    if (wanted === null) return;
    focusNext.current = null;
    if (wanted.origin !== undefined && !focusStillOn(wanted.origin)) return;
    for (const selector of [...wanted.selectors, "#upload-confirm"]) {
      const target = document.querySelector<HTMLElement>(selector);
      if (target !== null) {
        target.focus();
        return;
      }
    }
  });
  // 從別頁連到這一段（我的文獻庫的「有 N 篇等你確認」，網址 #upload-confirm；Story 6.11）：這一段要等清單讀到才畫出來，
  // 換頁時瀏覽器找不到它、不會自己捲，所以畫出來的那一次捲到這一段的標題，焦點也移過去（標題本來就能接焦點；審查 T15）。
  // 只捲這一次：捲完就把網址的片段拿掉（不留歷史紀錄），確認完這一段不見、之後又有要確認的而重新畫出來時不再捲（審查 T16）。
  const navigate = useNavigate();
  useEffect(() => {
    if (window.location.hash !== "#upload-confirm") return;
    const heading = document.getElementById("upload-confirm");
    if (heading === null) return;
    heading.scrollIntoView();
    heading.focus({ preventScroll: true });
    void navigate({ to: "/upload", replace: true, resetScroll: false, hashScrollIntoView: false });
  }, [navigate]);
  const focus = (...selectors: string[]) => focusAfter(undefined, ...selectors);
  const focusAfter = (origin: Element | null | undefined, ...selectors: string[]) => {
    focusNext.current = { selectors, origin };
    setFocusTick((count) => count + 1);
  };
  const titleField = (id: string) => `#${cardAnchor(id)} [data-confirm-field=title]`;
  const cardFile = (id: string) => `#${cardAnchor(id)} [data-confirm-file]`;
  const button = (id: string, name: string) => `#${cardAnchor(id)} [data-confirm=${name}]`;
  /** 存手填書目沒有成功之後：標著有錯的那一欄，沒有就是「儲存」。 */
  const saveFailedAt = (id: string) => [`#${cardAnchor(id)} [data-confirm-field][aria-invalid=true]`, button(id, "save")];

  const toggle = (set: (change: (current: ReadonlySet<string>) => ReadonlySet<string>) => void, id: string, on: boolean) =>
    set((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  const setFieldError = (id: string, problem: FieldProblem | null) =>
    setFieldErrors((current) => {
      const next = new Map(current);
      if (problem === null) next.delete(id);
      else next.set(id, problem);
      return next;
    });

  const views = cards
    .map((card) => {
      const view = cardView(card.item, declines.get(card.item.id), savedAsManual(card.item, saved), readAt);
      // 伺服器說過空間不夠、還畫成「要不要換」（逐卡的狀態，和數字分開；右欄的金色只看這個；PR 6 第三輪修正 K3）。卡片那一句
      // 只在版本與已用空間都讀得到時寫（沒有數字的情況沒有原句可用）。
      const noSpaceSaid = view.kind === "replace" && noSpace.has(card.item.id);
      const shortfall = noSpaceSaid && card.item.replace !== null && storage !== null ? replaceShortfall(card.item.replace, storage) : null;
      return { ...card, view, noSpaceSaid, shortfall };
    })
    .filter((card) => card.view.kind !== "gone");
  const openManual = views.filter((card) => card.view.kind === "manual");
  // 右欄的金色只看說過空間不夠、還在問的那幾張（按了「不換」、別的分頁處理掉之後就恢復；PR 6 第一輪修正 I3、第三輪修正 K3）。
  const noSpaceShown = views.some((card) => card.noSpaceSaid);
  useEffect(() => onNoSpace(noSpaceShown), [noSpaceShown, onNoSpace]);

  /**
   * 送一個決定；成功之後重讀清單（那一張照新的狀態畫），焦點移到 `focusTo`。沒有送成：焦點到 `from` 裡第一個找得到的（按的
   * 那一顆；存手填書目時先到有錯的那一欄），重讀之後都不在了就到那一張的檔名、再不在就到標題；`from` 是 null 時由呼叫的人移。這段期間使用者把焦點移到別處，回來之後都不移。
   * 同一張卡片的請求還沒回來時（`sending`），再按哪一顆都不送，回 "skipped"。
   */
  const decide = (
    item: UploadListItemResponse,
    send: () => Promise<UploadWrite<unknown>>,
    {
      from,
      focusTo,
      onDone,
      onFailed,
    }: { from: readonly string[] | null; focusTo: string | null; onDone?: () => void; onFailed?: (code: string | null) => Promise<boolean> | boolean },
  ): Promise<Outcome> => {
    if (paused || sending.current.has(item.id)) return Promise.resolve("skipped");
    const origin = document.activeElement;
    sending.current.add(item.id);
    toggle(setBusy, item.id, true);
    toggle(setFailed, item.id, false);
    const back = () => {
      if (from !== null) focusAfter(origin, ...from, cardFile(item.id));
    };
    const failedHere = (): Outcome => {
      toggle(setFailed, item.id, true);
      back();
      return "failed";
    };
    return send()
      .then(async (result): Promise<Outcome> => {
        if (result.kind === "signedOut") {
          onSignedOut();
          return "failed";
        }
        if (result.kind === "memberChanged") {
          void onMemberChanged();
          return "failed";
        }
        if (result.kind === "failed") {
          const handled = (await onFailed?.(result.code)) ?? false;
          // 另一個分頁先處理掉、候選變了：重讀，那一張照伺服器現在的狀態畫。
          if (result.code === "upload_item_status_changed" || result.code === "upload_candidate_changed") await refresh();
          if (!handled) return failedHere();
          back();
          return "failed";
        }
        onDone?.();
        await refresh();
        if (focusTo !== null) focusAfter(origin, focusTo);
        return "sent";
      })
      .catch(failedHere)
      .finally(() => {
        sending.current.delete(item.id);
        toggle(setBusy, item.id, false);
      });
  };

  const confirm = (item: UploadListItemResponse, candidate: UploadListPaperResponse) =>
    void decide(item, () => uploadSource().confirmCandidate(item.id, candidate.id, memberId), {
      from: [button(item.id, "yes")],
      focusTo: cardFile(item.id),
      onDone: () => void refreshStorage(),
    });
  const reject = (item: UploadListItemResponse) =>
    void decide(item, () => uploadSource().rejectCandidate(item.id, memberId), { from: [button(item.id, "no")], focusTo: titleField(item.id) });

  /**
   * 存一張手填書目；沒填標題的不送，回 null（畫面寫「請填標題」）。`alone`：只按了這一張的「儲存」——存好之後焦點到那一張的檔名、
   * 沒有送成時到有錯的那一欄或那一張的「儲存」；全部儲存時焦點由 saveAll 等全部回來之後再移。
   * 伺服器說年份或 DOI 不能用：句子寫在那一欄下面，不寫通用的「沒有送出成功」。送出之後那一欄又改過的話，那個錯說的是舊的內容，
   * 不標欄位、照舊寫通用的那一句。
   */
  const save = (item: UploadListItemResponse, alone: boolean): Promise<Outcome> | null => {
    const draft = drafts.get(item.id) ?? EMPTY_DRAFT;
    const body = manualBody(draft);
    toggle(setMissingTitle, item.id, body === null);
    if (body === null) return null;
    setFieldError(item.id, null);
    const origin = document.activeElement;
    return decide(item, () => uploadSource().saveManual(item.id, body, memberId), {
      from: alone ? saveFailedAt(item.id) : null,
      focusTo: alone ? cardFile(item.id) : null,
      onDone: () => {
        onSaved(item.id, body.title);
        void refreshStorage();
      },
      onFailed: (code) => {
        const field = manualFieldError(code);
        if (field === null || (draftsNow.current.get(item.id) ?? EMPTY_DRAFT)[field] !== draft[field]) return false;
        setFieldError(item.id, { field, alert: alone ? !focusStillOn(origin) : null });
        return true;
      },
    });
  };
  const saveOne = (item: UploadListItemResponse) => {
    if (paused) return;
    if (save(item, true) === null) focus(titleField(item.id));
  };
  // 全部儲存：沒填標題的不存、各自寫「請填標題」，焦點到第一張沒填標題的標題欄；其餘照常存。按了「不加入」的不動。
  // 還在送的那幾張略過（和 decide 看同一個 `sending`；沒有送，不算送失敗；PR 6 第二輪修正 J4、第三輪修正 K1）。
  // 都有填標題時，等全部回來再移焦點（同 decide，照 focusStillOn）：有送失敗的就到第一張送失敗的那一欄或「儲存」
  // （要改、要再按的是它；「全部儲存」可能跟著不見），不然到第一張送成的檔名；沒送的不算。
  const saveAll = () => {
    if (paused) return;
    const origin = document.activeElement;
    const sends = openManual.filter((card) => !sending.current.has(card.item.id)).map((card) => ({ id: card.item.id, sent: save(card.item, false) }));
    if (sends.length === 0) return;
    const missing = sends.find((entry) => entry.sent === null);
    if (missing !== undefined) focus(titleField(missing.id));
    void Promise.all(sends.map((entry) => entry.sent)).then((results) => {
      const failedAt = results.findIndex((outcome) => outcome === "failed");
      const sentAt = results.findIndex((outcome) => outcome === "sent");
      // 年份、DOI 的錯：焦點等一下會移過去的那一張不唸，其他張的要唸（焦點只到得了一張）。
      const focused = missing === undefined && failedAt >= 0 && focusStillOn(origin) ? sends[failedAt]!.id : null;
      const ids = new Set(sends.map((entry) => entry.id));
      setFieldErrors((current) => new Map([...current].map(([id, problem]) => [id, problem.alert === null && ids.has(id) ? { ...problem, alert: id !== focused } : problem])));
      if (missing !== undefined) return;
      if (failedAt >= 0) focusAfter(origin, ...saveFailedAt(sends[failedAt]!.id), cardFile(sends[failedAt]!.id));
      else if (sentAt >= 0) focusAfter(origin, cardFile(sends[sentAt]!.id));
    });
  };

  const swap = (item: UploadListItemResponse) =>
    void decide(item, () => uploadSource().confirmReplace(item.id, memberId), {
      from: [button(item.id, "swap")],
      focusTo: cardFile(item.id),
      onDone: () => {
        toggle(setNoSpace, item.id, false);
        void refreshStorage();
      },
      // 空間不夠：兩份都不動、按鈕還在；先重讀已用空間，那一句的「你剩 N MB」用伺服器現在的數字。
      onFailed: async (code) => {
        if (code !== "upload_quota_exceeded") return false;
        await refreshStorage();
        toggle(setNoSpace, item.id, true);
        return true;
      },
    });
  // 不換：按下去就送（ADR-0013「同一篇的第二份 PDF」第 5 點），沒有復原。
  const keep = (item: UploadListItemResponse) =>
    void decide(item, () => uploadSource().decline([item.id], memberId), {
      from: [button(item.id, "keep")],
      focusTo: cardFile(item.id),
    });

  const decline = (item: UploadListItemResponse) => {
    if (paused) return;
    declineLater(memberId, item.id);
    focus(`#${cardAnchor(item.id)} [data-confirm=undo]`);
  };
  const undo = (item: UploadListItemResponse) => {
    if (paused) return;
    undoDecline(memberId, item.id);
    focus(titleField(item.id));
  };

  const setDraft = (id: string, change: Partial<ManualDraft>) => {
    setDrafts((current) => new Map(current).set(id, { ...(current.get(id) ?? EMPTY_DRAFT), ...change }));
    if (change.title !== undefined && change.title.trim() !== "") toggle(setMissingTitle, id, false);
    // 內容真的變了才拿掉（年份欄多打的字被濾掉、值沒變時，那一句還在）。
    const wrong = fieldErrors.get(id)?.field;
    if (wrong !== undefined && change[wrong] !== undefined && change[wrong] !== (drafts.get(id) ?? EMPTY_DRAFT)[wrong]) setFieldError(id, null);
  };

  return (
    <section aria-labelledby="upload-confirm" data-upload-confirm className="mt-16 border-t border-hairline pt-[44px]">
      <h2 id="upload-confirm" tabIndex={-1} className="font-title-zh text-section-title-zh text-text-primary">
        {t("upload.confirm.heading")}
        {awaiting === null ? null : (
          <span className="ml-3">
            <span data-confirm-count className="font-mono text-s14 tracking-006 text-text-secondary">
              {awaiting}
            </span>
          </span>
        )}
      </h2>
      <p className="mt-[10px] text-s14 leading-170 text-text-secondary">{t("upload.confirm.later")}</p>
      {openManual.length >= 2 ? (
        <div className="mt-[20px]">
          <SmButton tall data="save-all" disabled={paused} onClick={saveAll}>
            {splitCount(t("upload.confirm.saveAll", { count: openManual.length }), openManual.length)}
          </SmButton>
        </div>
      ) : null}
      <div className="mt-[20px] border-b border-hairline">
        {views.map(({ key, item, view, shortfall }) => (
          // 每一張是一組，名稱是檔名（幾張卡片的欄位都叫「標題」，報讀器才分得出是哪一份 PDF；PR 6 第一輪修正 I13）。
          <div key={key} id={cardAnchor(item.id)} role="group" aria-labelledby={`${cardAnchor(item.id)}-file`} data-confirm-card={view.kind} className="border-t border-hairline py-6">
            <div
              id={`${cardAnchor(item.id)}-file`}
              data-confirm-file
              tabIndex={-1}
              title={item.filename}
              className="truncate pb-[14px] font-mono text-s13 leading-170 tracking-002 text-text-secondary"
            >
              {item.filename}
            </div>
            <CardBody
              item={item}
              view={view}
              savedTitle={saved.get(item.id)}
              draft={drafts.get(item.id) ?? EMPTY_DRAFT}
              onDraft={(change) => setDraft(item.id, change)}
              missingTitle={missingTitle.has(item.id)}
              fieldError={fieldErrors.get(item.id) ?? null}
              busy={busy.has(item.id) || paused}
              failed={failed.has(item.id)}
              noSpace={shortfall}
              actions={{ confirm, reject, save: saveOne, decline, undo, swap, keep }}
            />
          </div>
        ))}
      </div>
    </section>
  );
}

/** 「全部儲存（N 篇）」的 N 用 DM Mono（設計稿 .bn）。 */
function splitCount(text: string, count: number): ReactNode {
  const at = text.indexOf(String(count));
  if (at < 0) return text;
  return (
    <>
      {text.slice(0, at)}
      <span className="font-mono">{count}</span>
      {text.slice(at + String(count).length)}
    </>
  );
}

interface CardActions {
  confirm: (item: UploadListItemResponse, candidate: UploadListPaperResponse) => void;
  reject: (item: UploadListItemResponse) => void;
  save: (item: UploadListItemResponse) => void;
  decline: (item: UploadListItemResponse) => void;
  undo: (item: UploadListItemResponse) => void;
  swap: (item: UploadListItemResponse) => void;
  keep: (item: UploadListItemResponse) => void;
}

function CardBody({
  item,
  view,
  savedTitle,
  draft,
  onDraft,
  missingTitle,
  fieldError,
  busy,
  failed,
  noSpace,
  actions,
}: {
  item: UploadListItemResponse;
  view: CardView;
  savedTitle: string | undefined;
  draft: ManualDraft;
  onDraft: (change: Partial<ManualDraft>) => void;
  missingTitle: boolean;
  fieldError: FieldProblem | null;
  busy: boolean;
  failed: boolean;
  noSpace: { more: number; left: number } | null;
  actions: CardActions;
}) {
  const { t } = useTranslation("upload");
  const failedNote = failed ? <UploadAlert note={t("upload.row.sendFailed")} /> : null;
  // 處理完的那一張：論文標題（清單重讀之前先用候選或剛填的標題）＋標記。
  const done = (mark: "added" | "duplicate" | "replaced" | "kept", manual = false) => {
    const paper = item.paper ?? item.candidate;
    const title = paper?.title ?? savedTitle;
    return (
      <div>
        {paper !== null && title !== undefined ? <TitleLink paperId={paper.id} title={title} /> : null}
        <Mark view={mark} outOfScope={mark === "added" && item.paper !== null && item.paper.journal === null} manual={manual} />
      </div>
    );
  };
  switch (view.kind) {
    case "candidate": {
      const candidate = item.candidate;
      const pdfTitle = item.pdf_title ?? "";
      return (
        <div>
          {candidate === null ? null : (
            <div className="flex flex-col gap-[20px] split:flex-row split:gap-[40px]">
              {pdfTitle === "" ? null : (
                <div data-confirm-pdf-title className="min-w-[0px] flex-1">
                  <div className={MONO_LABEL}>{t("upload.confirm.inPdf")}</div>
                  {/* 經全站的 PaperTitle 加 lang（ADR-0010 第 17 點）；字照設計稿的內文字，寫在裡面那一層（同 TitleLink 的做法）。 */}
                  <div className="mt-2">
                    <PaperTitle as="p" size="row" lang={titleLang(pdfTitle)}>
                      <span className="block font-body text-s16 leading-160 tracking-0 text-wrap wrap-anywhere text-text-reading">{pdfTitle}</span>
                    </PaperTitle>
                  </div>
                </div>
              )}
              <div className="min-w-[0px] flex-1">
                <div className={MONO_LABEL}>{t("upload.confirm.inDatabase")}</div>
                <div className="mt-2">
                  <TitleLink paperId={candidate.id} title={candidate.title} large />
                </div>
                <PaperMeta paper={candidate} />
              </div>
            </div>
          )}
          <div className="mt-[20px] flex gap-3">
            {/* 候選讀不到（變成看不到的論文）時只有「不是」：改成手填書目。 */}
            {candidate === null ? null : (
              <SmButton fill data="yes" disabled={busy} onClick={() => actions.confirm(item, candidate)}>
                {t("upload.confirm.yes")}
              </SmButton>
            )}
            <SmButton data="no" disabled={busy} onClick={() => actions.reject(item)}>
              {t("upload.confirm.no")}
            </SmButton>
          </div>
          {failedNote}
        </div>
      );
    }
    case "manual":
      return (
        <div>
          <div className="flex flex-col gap-4">
            <Field id={item.id} name="title" label={t("upload.confirm.title")} value={draft.title} onChange={(title) => onDraft({ title })} error={missingTitle ? t("upload.confirm.needTitle") : null} />
            <Field id={item.id} name="authors" label={t("upload.confirm.authors")} value={draft.authors} onChange={(authors) => onDraft({ authors })} />
            <div className="flex flex-col gap-4 split:flex-row">
              <div className="split:w-[120px] split:flex-none">
                <Field id={item.id} name="year" label={t("upload.confirm.year")} value={draft.year} onChange={(year) => onDraft({ year: yearInput(year) })} error={fieldError?.field === "year" ? t("upload.confirm.badYear") : null} alert={fieldError?.alert === true} numeric />
              </div>
              <div className="min-w-[0px] flex-1">
                <Field id={item.id} name="venue" label={t("upload.confirm.venue")} value={draft.venue} onChange={(venue) => onDraft({ venue })} />
              </div>
            </div>
            <Field id={item.id} name="doi" label={t("upload.confirm.doi")} value={draft.doi} onChange={(doi) => onDraft({ doi })} error={fieldError?.field === "doi" ? t("upload.confirm.badDoi") : null} alert={fieldError?.alert === true} />
          </div>
          <div className="mt-[20px] flex flex-wrap items-center gap-x-[20px] gap-y-[10px]">
            <SmButton fill data="save" disabled={busy} onClick={() => actions.save(item)}>
              {t("upload.confirm.save")}
            </SmButton>
            <span className={MONO_NOTE}>{t("upload.confirm.saveNote")}</span>
            <span className="ml-auto inline-flex">
              <button
                type="button"
                data-confirm="decline"
                aria-disabled={busy || undefined}
                onClick={() => {
                  if (!busy) actions.decline(item);
                }}
                className={`-mx-[1.5px] ${TXT_BUTTON}`}
              >
                {t("upload.confirm.decline")}
              </button>
            </span>
          </div>
          {failedNote}
        </div>
      );
    case "declinedHere":
    case "declined":
      return (
        <div className="flex items-center gap-[20px] text-s15 leading-170 text-text-tertiary">
          {t("upload.row.declined")}
          {view.kind === "declinedHere" ? (
            <button type="button" data-confirm="undo" onClick={() => actions.undo(item)} className={`-mx-[8.5px] ${TXT_BUTTON}`}>
              {t("upload.confirm.undo")}
            </button>
          ) : null}
        </div>
      );
    case "replace":
      return (
        <div>
          {item.paper === null ? null : (
            <>
              <TitleLink paperId={item.paper.id} title={item.paper.title} large />
              <PaperMeta paper={item.paper} />
            </>
          )}
          <div className="mt-[20px] flex flex-col gap-4 split:flex-row split:gap-[40px]">
            <Version label={t("upload.confirm.current")} version={item.replace?.current ?? null} />
            <Version label={t("upload.confirm.incoming")} version={item.replace?.incoming ?? null} />
          </div>
          <div className="mt-[20px] flex flex-wrap items-center gap-x-3 gap-y-[10px]">
            <SmButton fill data="swap" disabled={busy} onClick={() => actions.swap(item)}>
              {t("upload.confirm.swap")}
            </SmButton>
            <SmButton data="keep" disabled={busy} onClick={() => actions.keep(item)}>
              {t("upload.confirm.keep")}
            </SmButton>
            <span className="ml-2">
              <span className={MONO_NOTE}>{t("upload.confirm.swapNote")}</span>
            </span>
          </div>
          {noSpace === null ? null : <UploadAlert note={t("upload.confirm.noSpace", noSpace)} toLibrary />}
          {failedNote}
        </div>
      );
    case "added":
      return done("added", view.manual);
    case "replaced":
      return done("replaced");
    case "duplicate":
      return done("duplicate");
    case "kept":
      return done("kept");
    case "overQuota":
      return <OverQuota />;
    case "gone":
      return null;
  }
}

/** 期刊（代號）· 年份（設計稿 TEM · 2020）；都沒有就不畫。 */
function PaperMeta({ paper }: { paper: UploadListPaperResponse }) {
  if (paper.journal === null && paper.publication_year === null) return null;
  return (
    <div className="mt-[6px] font-mono text-s13 leading-normal tracking-004 text-text-secondary">
      {paper.journal === null ? null : <span className="text-text-reading">{paper.journal}</span>}
      {paper.journal !== null && paper.publication_year !== null ? <span className="px-[9px] text-text-tertiary">·</span> : null}
      {paper.publication_year === null ? null : String(paper.publication_year)}
    </div>
  );
}

/** 要不要換那一張的一欄：「原本的」「新的」、檔名、頁數與上傳日期（台北的日期）。 */
function Version({ label, version }: { label: string; version: UploadPdfVersionResponse | null }) {
  const { t } = useTranslation("upload");
  const date = version === null ? null : taipeiDate(version.uploaded_at);
  return (
    <div className="min-w-[0px] flex-1">
      <div className={MONO_LABEL}>{label}</div>
      {version === null ? null : (
        <>
          <div title={version.filename} className="mt-2 truncate font-mono text-s14 leading-170 tracking-002 text-text-primary">
            {version.filename}
          </div>
          {date === null ? null : (
            <div className="mt-1 font-body text-s14 leading-normal">
              <span className={MONO_NOTE}>
                {version.page_count === null ? t("upload.confirm.versionNoPages", { date }) : t("upload.confirm.version", { pages: version.page_count, date })}
              </span>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Field({
  id,
  name,
  label,
  value,
  onChange,
  error = null,
  alert = false,
  numeric = false,
}: {
  id: string;
  name: keyof ManualDraft;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string | null;
  /** 那一句要唸出來（焦點沒有移到這一欄時，見 FieldProblem）。 */
  alert?: boolean;
  numeric?: boolean;
}) {
  const inputId = `upload-${name}-${id}`;
  return (
    <div>
      <label htmlFor={inputId} className="mb-[6px] block text-s13 leading-normal tracking-004 text-text-secondary">
        {label}
      </label>
      {/* 看得到的框 40px 高（設計稿），輸入框本身撐到 44px（ADR-0037），上下負外距抵掉；框畫在後面那一層。 */}
      <div className="group relative flex flex-col">
        <span
          aria-hidden="true"
          className={`pointer-events-none absolute inset-[0px] border transition-[border-color] duration-200 group-focus-within:border-accent-gold ${error === null ? "border-border" : "border-danger"}`}
        />
        <input
          id={inputId}
          type="text"
          data-confirm-field={name}
          value={value}
          inputMode={numeric ? "numeric" : undefined}
          aria-invalid={error === null ? undefined : true}
          aria-describedby={error === null ? undefined : `${inputId}-error`}
          onChange={(event) => onChange(event.target.value)}
          className="relative -my-[2px] block h-tap-target w-full rounded-none border-0 bg-transparent px-3 font-body text-s15 tracking-001 text-text-primary"
        />
      </div>
      {error === null ? null : (
        // key：先畫出來、後來才決定要唸的（「全部儲存」），換成新的一塊，報讀器才會唸。
        <div key={alert ? "alert" : "text"} id={`${inputId}-error`} role={alert ? "alert" : undefined} className="mt-[6px] text-s13 leading-normal text-danger">
          {error}
        </div>
      )}
    </div>
  );
}
