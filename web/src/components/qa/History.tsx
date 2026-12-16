import { Dialog } from "@base-ui/react/dialog";
import { Link } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import type { QaHistoryItem } from "../../generated/model";
import { formatCount } from "../../pages/paper-format";
import { taipeiDate } from "../taipei-date";

// 我的問答紀錄（Story 5.5；EXPERIENCE.md 畫面 16 第 6 點、State Patterns「刪除紀錄」；設計稿 qa.html 的 aside 與手機的「紀錄」分頁）。
// - 先列最近 20 筆，「再載入 N 筆」「已顯示 20／47」。點一筆在回答區看當時的回答（QaPage）。
// - 刪一筆：原地再確認一次。全部刪除：彈出視窗，N 是全部的筆數（後端的 total），包含還沒列出來的。
// - 刪除沒成功：確認留著、按鈕恢復，那一列還在（EXPERIENCE.md 沒有這時候要寫的字）。401、換了人由呼叫端處理。
// - 「再載入」不用找論文的 More：那一個寫「篇」，排法也是左右排開，這一欄只有 216px 寬。
// 樣式：看得到的按鈕 28px 高（設計稿），可點範圍 44px（ADR-0037），負外距抵掉；字包在裡面一層，量位置時量到的是字。

const PAGE_SIZE = 20;
const TEXT_BUTTON =
  "-mx-2 -my-2 inline-flex h-tap-target min-w-tap-target cursor-pointer items-center justify-center bg-transparent px-2 py-[0px] text-s13 leading-normal tracking-004 whitespace-nowrap transition-[color] duration-200 aria-disabled:cursor-default";

const TEXT_LABEL = "inline-flex min-h-[28px] items-center";

export interface HistoryProps {
  /** 還沒讀到是 null。 */
  items: QaHistoryItem[] | null;
  total: number;
  failed: boolean;
  onRetry: () => void;
  /** 回答區正在看的那一筆。 */
  currentId: string | null;
  onOpen: (item: QaHistoryItem) => void;
  hasMore: boolean;
  loadingMore: boolean;
  /** 上一次「再載入」沒有成功。 */
  moreFailed: boolean;
  onMore: () => void;
  /** 有一件刪除還沒回來（一次只做一件）。 */
  deleting: boolean;
  /** 刪好了回 true（那一列由呼叫端從清單拿掉）。 */
  onDelete: (item: QaHistoryItem) => Promise<boolean>;
  onDeleteAll: () => Promise<boolean>;
  /** 打開「全部刪除」的視窗：重讀一次，N 才是最新的。讀到了回 true，才能按確定。 */
  onAskDeleteAll: () => Promise<boolean>;
}

export function History(props: HistoryProps) {
  const { items, total, failed, onRetry, currentId, onOpen, hasMore, loadingMore, moreFailed, onMore, deleting, onDelete, onDeleteAll, onAskDeleteAll } = props;
  const { t } = useTranslation("qa");
  const { t: ts } = useTranslation("search");
  const { t: tc } = useTranslation("common");
  const rootRef = useRef<HTMLDivElement>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  // 原地換掉的按鈕、拿掉的列：焦點移到接手的那一個。
  const [focus, setFocus] = useState<{ id: string | null; part: "open" | "delete" | "cancel" } | null>(null);
  const record = (id: string, part: string) => rootRef.current?.querySelector<HTMLElement>(`[data-qa-record="${CSS.escape(id)}"] [data-qa-record-${part}]`);
  useEffect(() => {
    if (focus === null) return;
    ((focus.id === null ? null : record(focus.id, focus.part)) ?? rootRef.current)?.focus();
  }, [focus]);
  // 視窗開著時清單空了（全部刪除，或重讀發現別的分頁刪光了）：視窗與按鈕都不在了，焦點移到「還沒有紀錄」這一塊。
  const allOpen = useRef(false);
  // 「再載入」讀完、按鈕不在了：焦點移到新讀到的第一筆；一筆都沒有（別的分頁刪了）就是最後一筆。
  const moreFrom = useRef<{ at: number; loading: boolean } | null>(null);
  useEffect(() => {
    if (allOpen.current && (items === null || items.length === 0)) {
      allOpen.current = false;
      // 換人確認中（null）視窗也不在了：只把記號清掉。
      if (items !== null) rootRef.current?.focus();
    }
    const from = moreFrom.current;
    if (from === null) return;
    if (loadingMore) from.loading = true;
    else if (from.loading) {
      moreFrom.current = null;
      const next = items?.[from.at] ?? items?.at(-1);
      if (!hasMore && next !== undefined && document.activeElement === document.body) record(next.id, "open")?.focus();
    }
  });

  const remove = async (item: QaHistoryItem) => {
    const at = (items ?? []).findIndex((entry) => entry.id === item.id);
    const next = items?.[at + 1] ?? items?.[at - 1] ?? null;
    const done = await onDelete(item);
    if (!done) return;
    setConfirming((current) => (current === item.id ? null : current));
    const active = document.activeElement;
    // 等的時候使用者已經移到別處就不拉回來。
    if (active === null || active === document.body || record(item.id, "confirm") === active) setFocus({ id: next?.id ?? null, part: "open" });
  };

  return (
    <div ref={rootRef} tabIndex={-1} data-qa-history>
      {items === null && failed ? (
        <div role="alert" data-state="history-error" className="flex flex-wrap items-center gap-x-[14px] gap-y-1 text-s14 leading-160 text-text-secondary">
          <span className={TEXT_LABEL}>{tc("states.loadFailed.message")}</span>
          <button
            type="button"
            onClick={() => {
              // 按鈕會換成骨架：焦點先移到這一塊。
              rootRef.current?.focus();
              onRetry();
            }}
            className={`${TEXT_BUTTON} text-text-primary`}
          >
            <span className={TEXT_LABEL}>{tc("states.loadFailed.action")}</span>
          </button>
        </div>
      ) : items === null ? (
        <div aria-busy="true" data-state="loading">
          <div aria-hidden="true" className="flex flex-col gap-3">
            <div className="h-4 w-full bg-hairline" />
            <div className="h-4 w-full bg-hairline" />
            <div className="h-4 w-[60%] bg-hairline" />
          </div>
        </div>
      ) : items.length === 0 ? (
        <p data-state="no-records" className="text-s14 leading-normal text-text-tertiary">
          {t("qa.history.empty")}
        </p>
      ) : (
        <>
          <ul>
            {items.map((item) => (
              <Record
                key={item.id}
                item={item}
                current={item.id === currentId}
                confirming={item.id === confirming}
                deleting={deleting}
                onOpen={() => onOpen(item)}
                onAsk={() => {
                  setConfirming(item.id);
                  // 放在「取消」：按住 Enter 才不會一路按到「確定刪除」。
                  setFocus({ id: item.id, part: "cancel" });
                }}
                onCancel={() => {
                  setConfirming(null);
                  setFocus({ id: item.id, part: "delete" });
                }}
                onConfirm={() => void remove(item)}
              />
            ))}
          </ul>
          {hasMore ? (
            <div className="mt-4">
              {/* 沒有載入成功：「再載入」就是重試，下面不再多放一個「重新整理」。 */}
              {moreFailed && !loadingMore ? (
                <p role="alert" data-state="more-error" className="mb-3 text-center text-s14 leading-160 text-text-secondary split:text-left">
                  {tc("states.loadFailed.message")}
                </p>
              ) : null}
              <button
                type="button"
                data-qa-more
                aria-disabled={loadingMore || undefined}
                aria-busy={loadingMore || undefined}
                onClick={() => {
                  if (loadingMore) return;
                  moreFrom.current = { at: items.length, loading: false };
                  onMore();
                }}
                className="group -my-[2px] inline-flex h-tap-target w-full cursor-pointer items-center bg-transparent p-[0px] aria-disabled:cursor-default split:w-auto"
              >
                <span className="inline-flex h-[40px] w-full items-center justify-center rounded-full border border-border px-[20px] text-button text-s14 tracking-006 text-text-primary transition-[border-color] duration-250 group-hover:border-text-primary group-aria-disabled:border-border">
                  {loadingMore ? ts("search.results.loadingMore") : t("qa.history.more", { count: Math.max(1, Math.min(PAGE_SIZE, total - items.length)) })}
                </span>
              </button>
              <div className="mt-[10px] text-center split:text-left">
                <span data-qa-shown className="font-mono text-s12 leading-normal tracking-006 text-text-tertiary">
                  {ts("search.results.shown", { shown: formatCount(items.length), total: formatCount(total) })}
                </span>
              </div>
            </div>
          ) : null}
          <DeleteAll
            total={total}
            deleting={deleting}
            onAsk={onAskDeleteAll}
            onToggle={(open) => {
              allOpen.current = open;
            }}
            onDeleteAll={() => void onDeleteAll()}
          />
        </>
      )}
      <p className="mt-[20px] text-s13 leading-170 text-text-tertiary">
        {t("qa.history.private")}
        <Link to="/notice" data-qa-history-notice className="ml-3 inline-block py-[11px] -my-[11px] text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline">
          {t("qa.note.link")}
        </Link>
      </p>
    </div>
  );
}

interface RecordProps {
  item: QaHistoryItem;
  current: boolean;
  confirming: boolean;
  deleting: boolean;
  onOpen: () => void;
  onAsk: () => void;
  onCancel: () => void;
  onConfirm: () => void;
}

function Record({ item, current, confirming, deleting, onOpen, onAsk, onCancel, onConfirm }: RecordProps) {
  const { t } = useTranslation("qa");
  const questionId = useId();
  const warningId = useId();
  const dateId = useId();
  return (
    <li data-qa-record={item.id} className="border-t border-hairline py-[14px] first:border-t-0 first:pt-[0px]">
      <button
        type="button"
        id={questionId}
        data-qa-record-open
        aria-current={current || undefined}
        onClick={onOpen}
        className={`-my-[11px] block w-full cursor-pointer bg-transparent px-[0px] py-[11px] text-left text-s14 leading-160 wrap-break-word transition-[color] duration-200 hover:text-text-primary ${current ? "text-text-primary" : "text-text-secondary"}`}
      >
        <span className="block">{item.question}</span>
      </button>
      {confirming ? (
        <div data-qa-record-confirming className="mt-2 flex flex-wrap items-center gap-x-[14px] gap-y-1">
          <span id={warningId} className="text-s13 leading-normal text-text-reading">{t("qa.history.irreversible")}</span>
          <button type="button" data-qa-record-confirm aria-describedby={`${questionId} ${warningId}`} aria-disabled={deleting || undefined} aria-busy={deleting || undefined} onClick={deleting ? undefined : onConfirm} className={`${TEXT_BUTTON} text-danger`}>
            <span className={TEXT_LABEL}>{t("qa.history.confirm")}</span>
          </button>
          <button type="button" data-qa-record-cancel aria-describedby={`${questionId} ${warningId}`} aria-disabled={deleting || undefined} onClick={deleting ? undefined : onCancel} className={`${TEXT_BUTTON} text-text-tertiary hover:text-text-primary`}>
            <span className={TEXT_LABEL}>{t("qa.history.cancel")}</span>
          </button>
        </div>
      ) : (
        <div className="mt-1 flex items-center justify-between gap-3">
          <span id={dateId} className="font-mono text-s12 leading-normal tracking-006 text-text-tertiary">{taipeiDate(item.created_at)}</span>
          <button type="button" data-qa-record-delete aria-describedby={`${questionId} ${dateId}`} aria-disabled={deleting || undefined} onClick={deleting ? undefined : onAsk} className={`${TEXT_BUTTON} text-text-tertiary hover:text-text-primary`}>
            <span className={TEXT_LABEL}>{t("qa.history.delete")}</span>
          </button>
        </div>
      )}
    </li>
  );
}

interface DeleteAllProps {
  total: number;
  deleting: boolean;
  onAsk: () => Promise<boolean>;
  onToggle: (open: boolean) => void;
  onDeleteAll: () => void;
}

/**
 * 「全部刪除」與確認的視窗（設計稿 .scrim、.modal）。行為用 Base UI Dialog（ADR-0010）：焦點留在裡面、Esc 關上、關上後回到按鈕；
 * 打開時焦點在「取消」，不放在不能復原的那一個上。
 * 設計稿的模糊背景不做（DESIGN.md「不用毛玻璃」）；右上角沒有「×」，照設計稿用「取消」。
 * 刪除中、刪除沒成功：視窗留著；成功之後清單空了，整塊不在，焦點由 History 接手。
 * 筆數重讀到了才能按「全部刪除」：不然可能照舊的數字按下去（後端刪的是當下的全部）。沒讀到就不寫筆數，
 * 寫全站共用的「沒有載入成功」與「重新整理」。
 */
function DeleteAll({ total, deleting, onAsk, onToggle, onDeleteAll }: DeleteAllProps) {
  const { t } = useTranslation("qa");
  const [open, setOpen] = useState(false);
  const { t: tc } = useTranslation("common");
  const [count, setCount] = useState<"reading" | "read" | "failed">("reading");
  const waiting = count === "reading" || deleting;
  const blocked = count !== "read" || deleting;
  const cancelRef = useRef<HTMLButtonElement>(null);
  // 關掉又打開：只認最後一次打開的那次重讀。
  const asked = useRef(0);
  const readCount = async () => {
    const ticket = ++asked.current;
    setCount("reading");
    const read = await onAsk();
    if (ticket === asked.current) setCount(read ? "read" : "failed");
  };
  return (
    <div className="mt-[14px] border-t border-hairline pt-3">
      <Dialog.Root
        open={open}
        onOpenChange={(next) => {
          // 刪除送出之後不能關：關掉也不會停。
          if (deleting) return;
          if (next) void readCount();
          onToggle(next);
          setOpen(next);
        }}
      >
        <Dialog.Trigger data-qa-delete-all aria-disabled={deleting || undefined} className={`${TEXT_BUTTON} text-text-tertiary hover:text-text-primary`}>
          <span className={TEXT_LABEL}>{t("qa.history.deleteAll")}</span>
        </Dialog.Trigger>
        <Dialog.Portal>
          <Dialog.Backdrop className="fixed inset-[0px] z-10 bg-scrim" />
          <Dialog.Popup
            data-qa-delete-all-dialog
            initialFocus={cancelRef}
            className="fixed top-[min(200px,25vh)] left-1/2 z-10 w-[420px] max-w-[calc(100%-40px)] -translate-x-1/2 border border-border bg-background px-[28px] pt-[28px] pb-6 split:top-[min(220px,25vh)]"
          >
            <Dialog.Title className="font-title-zh text-section-title-zh text-s22 leading-normal tracking-004 text-text-primary">{t("qa.history.allTitle")}</Dialog.Title>
            <Dialog.Description className="mt-3 text-s15 leading-180 tracking-0 text-text-reading">{count === "failed" ? tc("states.loadFailed.message") : t("qa.history.allText", { count: formatCount(total) })}</Dialog.Description>
            {count === "failed" ? (
              <button
                type="button"
                data-qa-delete-all-retry
                onClick={() => {
                  // 按鈕馬上不在了：焦點回到「取消」。
                  cancelRef.current?.focus();
                  void readCount();
                }}
                className={`${TEXT_BUTTON} mt-1 text-text-primary`}
              >
                <span className={TEXT_LABEL}>{tc("states.loadFailed.action")}</span>
              </button>
            ) : null}
            <div className="mt-6 flex flex-wrap gap-[10px]">
              <button
                type="button"
                data-qa-delete-all-confirm
                aria-disabled={blocked || undefined}
                aria-busy={waiting || undefined}
                onClick={blocked ? undefined : onDeleteAll}
                className="group -my-[2px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] aria-disabled:cursor-default"
              >
                {/* 沒讀到筆數時和停用的「送出」同一個樣子；重讀與刪除只是一下子，不換樣子才不會閃。 */}
                <span
                  className={`inline-flex h-[40px] items-center rounded-full border px-6 text-button text-s14 tracking-008 ${count === "failed" ? "border-border bg-transparent text-text-tertiary" : "border-text-primary bg-text-primary text-on-button"}`}
                >
                  {t("qa.history.deleteAll")}
                </span>
              </button>
              <Dialog.Close ref={cancelRef} data-qa-delete-all-cancel aria-disabled={deleting || undefined} className="group -my-[2px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] aria-disabled:cursor-default">
                <span className="inline-flex h-[40px] items-center rounded-full border border-border px-[22px] text-button text-s14 tracking-006 text-text-primary transition-[border-color] duration-250 group-hover:border-text-primary">
                  {t("qa.history.cancel")}
                </span>
              </Dialog.Close>
            </div>
          </Dialog.Popup>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
