import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { GoArrow } from "../components/qa/parts";
import { NoticeIcon } from "../components/search/parts";
import { ErrorBar } from "../components/search/ListParts";
import { UploadAlert } from "../components/upload/UploadAlert";
import { UploadTable, type TableRow } from "../components/upload/UploadTable";
import type { UploadRead } from "../datasource/types";
import type { UploadListItemResponse } from "../generated/model";
import { uploadItemsQuery, uploadSource, uploadStatusQuery, uploadStorageQuery, useAwaitingConfirmation, usePollSeconds } from "../routes/upload-queries";
import {
  cancelUpload,
  continueUpload,
  declarationFromCheckbox,
  dropPageOnlyRows,
  peekCarriedFiles,
  declineApplies,
  pendingDeclinesOf,
  sendPendingDeclines,
  startUpload,
  subscribeUploads,
  takeCarriedFiles,
  uploadSnapshot,
  unsent,
  type DeclineEntry,
  type LocalRow,
} from "../routes/upload-session";
import { UploadConfirm, type ConfirmCard } from "./UploadConfirm";
import { needsCard } from "./upload-confirm";
import { splitTemplate } from "./paper-format";
import { MAX_FILES, TOGGLE_DEFAULT_LIMIT, formatBytes, inProgress, notAdded, remainingMb, summarize, uploadRowView } from "./upload-rows";

// 上傳與匯入（Story 6.8；EXPERIENCE.md 畫面 14 第一、二段、State Patterns「14. 上傳與匯入」；設計稿 docs/ux/reference/screens/upload.html）。
// 第三段「要你確認的」是 Story 6.9（UploadConfirm.tsx）：表格裡「可能是這一篇，請確認」這類連結跳到那一張（#upload-card-<項目 ID>）。
// 按了「不加入」的離開這一頁時才送（卸下時 sendPendingDeclines；關頁、重新整理是 upload-session 的 pagehide）；從上一頁快取還原
// （pageshow persisted）時重讀這一批。
// - 第一段：上傳區（拖 PDF 或整個資料夾、按了選 PDF）、「已選 N 個 PDF」＋「清除」、超過 100 個在開始之前擋下、兩個勾選框、
//   固定那一句、「開始」。批次建好之後收成「＋ 再上傳一批」，點了才展開；沒有建成時選的 PDF 與勾選框照原樣留著，可以再按「開始」。
// - 空間不夠不在前端先算（/me/storage 沒有伺服器收檔用的寬限與「收進來還沒算的」，PR 5 決定紀錄）：伺服器收檔回 409
//   upload_quota_exceeded 時，那幾列寫「空間不夠，沒有加入」，上面一句「空間剩 N MB，這些 PDF 放不下」（N 只在顯示時取整）。
// - 第二段：總結（上傳中、處理中、網路中斷、全部完成）、「沒加入的 N」「全部 N」的切換、表格。後端的項目每隔 client-config
//   的秒數重讀，只在有東西還在處理或暫時查不到時；讀到 401、409 時安靜地停（這次進頁之後第一次就讀不到才照登入過期、換人處理）。
// - 上傳中的 PDF 放在全站共用的上傳狀態（routes/upload-session.ts）：在站內換頁也繼續傳，回來還在（不接受、已取消、空間不夠的不留）。
// - 進到這一頁就把做完的批次記成看過了（導覽列的小圓點消失）：只用這次進頁之後讀到的清單；沒有送成的隔一段時間再送。
// - 換人途中（paused）不讀、也不送任何寫入（看過了、重試、刪除、開始、繼續上傳）。收檔時伺服器說 401／409 由成員版外框接手
//   （routes/member.tsx 的 useUploadRefusals：離開這一頁也有人處理）。
// - 下載聲明（紅線）：只有勾選框做出的選擇能開始上傳（declarationFromCheckbox）；從首頁帶過來的 PDF 也停在「已選 N 個 PDF」，不自己開始。

interface UploadPageProps {
  memberId: string;
  /** 換人進行中（路由還是上一位）：不讀（同我的文獻庫），也不送寫入。 */
  paused?: boolean;
  onSignedOut: () => void;
  onMemberChanged: () => Promise<void>;
}

/**
 * 讀到過的最後一份（輪詢再讀時 401、409 不蓋掉畫面）；這次掛上之後第一次讀就讀不到時回 `refused`
 * （輪詢留在快取裡的 401、409 不算：回到這一頁時那是上一次的結果）。
 */
function useLastFound<T>(query: { data: UploadRead<T> | undefined; isFetchedAfterMount: boolean }): {
  found: T | null;
  refused: "signedOut" | "memberChanged" | null;
} {
  const result = query.data;
  const [last, setLast] = useState<T | null>(null);
  if (result?.kind === "found" && result.data !== last) setLast(result.data);
  if (result?.kind === "found") return { found: result.data, refused: null };
  return { found: last, refused: result !== undefined && last === null && query.isFetchedAfterMount ? result.kind : null };
}

/** 清單上還在處理的（辨認中）。 */
function processingItem(item: UploadListItemResponse): boolean {
  return item.status === "received" || item.status === "identifying";
}

/** 把表格要列的列排好：先是後端清單裡不是這一頁傳的，再接這一頁傳的（照選的順序；收下了就照後端的狀態畫）。 */
// 這一頁按了「不加入」的（還沒送出或剛送出、清單還沒重讀）照「沒有加入」畫、算進「沒有加入」（Story 6.9）；這一頁剛存的手填書目
// 多兩個標記（清單沒有「手填的」這一欄，PR 6 決定紀錄）。
export function tableRows(
  items: readonly UploadListItemResponse[],
  local: readonly LocalRow[],
  declines: ReadonlyMap<string, DeclineEntry> = new Map(),
  saved: ReadonlyMap<string, string> = new Map(),
  readAt = 0,
): TableRow[] {
  const byId = new Map(items.map((item) => [item.id, item]));
  const mine = new Set(local.flatMap((row) => (row.itemId === null ? [] : [row.itemId])));
  const fromItem = (item: UploadListItemResponse, key: string): TableRow => {
    const declinedHere = item.status === "needs_manual" && declineApplies(declines.get(item.id), readAt);
    const { view, category } = declinedHere ? uploadRowView("declined", "needs_manual") : uploadRowView(item.status, item.prior_status);
    const outOfScope = category === "added" && item.paper !== null && item.paper.journal === null;
    const manual = category === "added" && saved.has(item.id);
    return { key, filename: item.filename, category, outOfScope, manual, kind: "item", item, view };
  };
  const earlier = items.filter((item) => !mine.has(item.id)).map((item) => fromItem(item, item.id));
  const now = local.map((row): TableRow => {
    const item = row.itemId === null ? undefined : byId.get(row.itemId);
    if (item !== undefined) return fromItem(item, row.key);
    const category =
      row.state === "queued" || row.state === "uploading"
        ? "uploading"
        : row.state === "sent"
          ? "processing"
          : row.state === "cancelled"
            ? "cancelled"
            : row.state === "overQuota"
              ? "overQuota"
              : "rejected";
    return { key: row.key, filename: row.filename, category, outOfScope: false, kind: "local", local: row };
  });
  return [...earlier, ...now];
}

export function UploadPage({ memberId, paused = false, onSignedOut, onMemberChanged }: UploadPageProps) {
  const { t } = useTranslation("upload");
  const { t: tc } = useTranslation("common");
  const queryClient = useQueryClient();
  const shared = useSyncExternalStore(subscribeUploads, uploadSnapshot, uploadSnapshot);
  const mine = shared.memberId === memberId;
  const local = mine ? shared.rows : [];
  const interrupted = mine && local.some((row) => row.batchId !== null && unsent(row) && shared.paused.has(row.batchId));
  const uploading = local.some(unsent);
  // 不接受、已取消、空間不夠的列只在當下這一頁（進來、離開時拿掉）。
  useLayoutEffect(() => {
    dropPageOnlyRows();
    return dropPageOnlyRows;
  }, []);

  const [pollSeen, setPollSeen] = useState(false);
  const seconds = usePollSeconds(pollSeen || uploading);
  const itemsQuery = useQuery({ ...uploadItemsQuery(memberId, seconds), enabled: !paused });
  const storageQuery = useQuery({ ...uploadStorageQuery(memberId), enabled: !paused });
  // 導覽列（routes/member.tsx）讀的我的狀態：這裡只看，不自己讀。
  const status = useQuery({ ...uploadStatusQuery(memberId, seconds), enabled: false });
  const items = useLastFound(itemsQuery);
  const storage = useLastFound(storageQuery);

  // 這次進頁之後第一次讀就 401、409：照全站做法回登入頁、走換人流程（收檔時的 401、409 由外框接手）。
  const refused = items.refused ?? storage.refused;
  const notified = useRef(false);
  useEffect(() => {
    if (refused === null || notified.current) return;
    notified.current = true;
    if (refused === "signedOut") onSignedOut();
    else void onMemberChanged();
  }, [refused, onSignedOut, onMemberChanged]);

  // 第三段：這次進頁看到過要確認的才有卡片（處理完的那一張留在原地；離開再回來就不列）。
  const declines = pendingDeclinesOf(shared, memberId);
  const [saved, setSaved] = useState<ReadonlyMap<string, string>>(new Map());
  const listItems = items.found?.items ?? [];
  const [cardIds, setCardIds] = useState<ReadonlySet<string>>(new Set());
  // 已經送出「不加入」、清單還是送出之前讀的那一份（回到這一頁時快取裡的）：不算這次看到的（那一列照「沒有加入」）。
  const newCards = listItems.filter(
    (item) => needsCard(item) && !cardIds.has(item.id) && !(declineApplies(declines.get(item.id), itemsQuery.dataUpdatedAt) && declines.get(item.id)?.sentAt !== null),
  );
  if (newCards.length > 0) setCardIds(new Set([...cardIds, ...newCards.map((item) => item.id)]));
  const cards: ConfirmCard[] = listItems.filter((item) => cardIds.has(item.id) || newCards.includes(item)).map((item) => ({ key: item.id, item }));
  const awaiting = useAwaitingConfirmation(memberId);
  // 第三段「換的時候空間不夠」寫著的時候，右欄的已用空間照設計稿變金色（同處理完才發現空間不夠）。
  const [replaceNoSpace, setReplaceNoSpace] = useState(false);

  const rows = tableRows(listItems, local, declines, saved, itemsQuery.dataUpdatedAt);
  const pollNow = rows.some((row) => row.category === "processing") || rows.some((row) => row.category === "deferred");
  if (pollNow !== pollSeen) setPollSeen(pollNow);

  // 做完的批次記成看過了（導覽列的小圓點）：有做完還沒看的、這一頁沒有還在傳的、清單是這次進頁之後讀到的（上一次進頁留在快取的
  // 不算）、沒有被截斷（那一批的項目都在清單上）、不在換人途中才送。每一批這一頁只送一次；沒有送成（伺服器說還在處理、斷線）的
  // 隔 `seconds` 秒再送（不等下一次讀清單：都做完了清單不會再讀）。伺服器說 401、409 的不隔時間再送（其他讀取會發現；下一次讀到清單時照舊再送）。
  const unseen = status.data?.kind === "found" ? status.data.data.unseen_uploads : 0;
  const marked = useRef(new Set<string>());
  const list = items.found;
  const [seenRetry, setSeenRetry] = useState(0);
  const retryTimer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (retryTimer.current !== null) window.clearTimeout(retryTimer.current);
    },
    [],
  );
  const doneBatches = (() => {
    if (list === null || !itemsQuery.isFetchedAfterMount || paused || uploading || unseen === 0 || list.total > list.items.length) return "";
    const busy = new Set(list.items.filter(processingItem).map((item) => item.batch_id));
    return [...new Set(list.items.map((item) => item.batch_id))].filter((id) => !busy.has(id)).join(" ");
  })();
  const listReadAt = itemsQuery.dataUpdatedAt;
  useEffect(() => {
    if (doneBatches === "") return;
    for (const id of doneBatches.split(" ").filter((batch) => !marked.current.has(batch))) {
      marked.current.add(id);
      void uploadSource()
        .markSeen(id, memberId)
        .then(
          (result) => result.kind,
          () => "failed" as const,
        )
        .then((kind) => {
          if (kind !== "done") marked.current.delete(id);
          if (kind === "failed" && retryTimer.current === null) {
            retryTimer.current = window.setTimeout(() => {
              retryTimer.current = null;
              setSeenRetry((count) => count + 1);
            }, seconds * 1000);
          }
          void queryClient.invalidateQueries({ queryKey: ["upload-status", memberId] });
        });
    }
  }, [doneBatches, listReadAt, seenRetry, seconds, memberId, queryClient]);

  const refreshItems = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ["upload-items", memberId] }),
      queryClient.invalidateQueries({ queryKey: ["upload-status", memberId] }),
    ]);
  const refreshStorage = () => void queryClient.invalidateQueries({ queryKey: ["upload-storage", memberId] });
  // 收下一份：清單、我的狀態、已用空間都重讀。
  const onSent = () => {
    void refreshItems();
    refreshStorage();
  };
  // 離開這一頁（站內換頁）：還沒送的「不加入」用一般的請求送，回來之後重讀清單與等確認篇數（導覽列那一份也跟著更新）。
  useEffect(
    () => () =>
      void sendPendingDeclines((id) =>
        Promise.all([queryClient.invalidateQueries({ queryKey: ["upload-items", id] }), queryClient.invalidateQueries({ queryKey: ["upload-status", id] })]),
      ),
    [queryClient],
  );
  // 從上一頁快取還原（關頁時 pagehide 已經送了「不加入」）：重讀這一批的狀態、等確認篇數、已用空間。
  useEffect(() => {
    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      void queryClient.invalidateQueries({ queryKey: ["upload-items", memberId] });
      void queryClient.invalidateQueries({ queryKey: ["upload-status", memberId] });
      void queryClient.invalidateQueries({ queryKey: ["upload-storage", memberId] });
    };
    window.addEventListener("pageshow", restored);
    return () => window.removeEventListener("pageshow", restored);
  }, [memberId, queryClient]);

  // 已用空間在用量可能變的時候重讀：清單上有項目從處理中變成有結果、伺服器收檔時說放不下。
  const processingIds = (list?.items ?? []).filter(processingItem).map((item) => item.id);
  const processingKey = processingIds.join(" ");
  const quotaRows = local.filter((row) => row.state === "overQuota").length;
  const usage = useRef({ processing: processingIds, quota: quotaRows });
  useEffect(() => {
    const before = usage.current;
    const now = processingKey === "" ? [] : processingKey.split(" ");
    usage.current = { processing: now, quota: quotaRows };
    if (quotaRows > before.quota || before.processing.some((id) => !now.includes(id))) {
      void queryClient.invalidateQueries({ queryKey: ["upload-storage", memberId] });
    }
  }, [processingKey, quotaRows, memberId, queryClient]);

  // 動作之後焦點移到哪裡（按的那一顆不見了時；ADR-0037）：依序的選擇器，下一次畫完移到第一個找得到的；都找不到也清掉（不留失效的目標）。
  const focusNext = useRef<readonly string[] | null>(null);
  const [, setFocusTick] = useState(0);
  useEffect(() => {
    const wanted = focusNext.current;
    if (wanted === null) return;
    focusNext.current = null;
    for (const selector of wanted) {
      const target = document.querySelector<HTMLElement>(selector);
      if (target !== null) {
        target.focus();
        return;
      }
    }
  });

  // 第一段：選好的 PDF、兩個勾選框、展開與否（null：自己決定，沒有任何列時展開）。
  // 從首頁帶過來的 PDF（6.11）：第一次畫的時候只看（是這一位帶的才收），掛上之後在 effect 裡拿走一次（StrictMode 跑兩次也不會丟、
  // 不會重複）；有帶過來的就展開第一段、停在「已選 N 個 PDF」，勾選框不勾、不自己開始。
  const [chosen, setChosen] = useState<readonly File[]>(() => peekCarriedFiles(memberId) ?? []);
  const [declared, setDeclared] = useState(false);
  const [share, setShare] = useState(false);
  const [expanded, setExpanded] = useState<boolean | null>(() => (peekCarriedFiles(memberId) === null ? null : true));
  const [starting, setStarting] = useState(false);
  const [startFailed, setStartFailed] = useState(false);
  useEffect(() => void takeCarriedFiles(memberId), [memberId]);
  const open = expanded ?? (rows.length === 0 && items.found !== null);
  const remaining = storage.found === null ? null : remainingMb(storage.found.used_bytes, storage.found.limit_bytes);
  const tooMany = chosen.length > MAX_FILES;
  const choose = (files: readonly File[]) => {
    setChosen(files);
    setStartFailed(false);
    if (files.length === 0) focusNext.current = ["[data-upload=pick]"];
  };

  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [actionFailed, setActionFailed] = useState<ReadonlySet<string>>(new Set());
  // 「重試」「刪除」成功：清單重讀完才移焦點，到那一列的檔名；那一列因為篩選或清單不再列而不見時，到下一列、上一列，都沒有就到表格的標題。
  const act = (item: UploadListItemResponse, key: string, action: "retry" | "delete") => {
    if (paused || busy.has(item.id)) return;
    const index = shownRows.findIndex((row) => row.key === key);
    const targets = [key, shownRows[index + 1]?.key, index > 0 ? shownRows[index - 1]?.key : undefined]
      .flatMap((candidate) => (candidate === undefined ? [] : [`[data-upload-file="${candidate}"]`]))
      .concat("#upload-progress");
    setBusy((current) => new Set(current).add(item.id));
    const sent = action === "retry" ? uploadSource().retry(item.id, memberId) : uploadSource().decline([item.id], memberId);
    void sent
      .then((result) => {
        if (result.kind === "signedOut") onSignedOut();
        else if (result.kind === "memberChanged") void onMemberChanged();
        const ok = result.kind === "done";
        setActionFailed((current) => {
          const next = new Set(current);
          if (ok) next.delete(item.id);
          else next.add(item.id);
          return next;
        });
        if (ok) {
          void refreshItems().finally(() => {
            focusNext.current = targets;
            setFocusTick((count) => count + 1);
          });
          if (action === "delete") refreshStorage();
        }
      })
      .catch(() => setActionFailed((current) => new Set(current).add(item.id)))
      .finally(() =>
        setBusy((current) => {
          const next = new Set(current);
          next.delete(item.id);
          return next;
        }),
      );
  };

  // 「開始」：批次建好之前第一段照原樣（選的 PDF、勾選框都是使用者剛才的樣子），建好才清掉、收起來。
  const start = () => {
    const files = chosen;
    if (paused || files.length === 0 || tooMany || starting) return;
    const declaration = declarationFromCheckbox(declared, share);
    setStarting(true);
    setStartFailed(false);
    setExpanded(true);
    void startUpload(memberId, files, declaration, onSent).then((result) => {
      setStarting(false);
      if (result === "started" || result === "nothing") {
        setChosen([]);
        setDeclared(false);
        setShare(false);
        setExpanded(false);
        focusNext.current = ["[data-upload=again]"];
        void refreshItems();
      } else if (result === "signedOut") onSignedOut();
      else if (result === "memberChanged") void onMemberChanged();
      else if (result === "failed") setStartFailed(true);
    });
  };

  // 「取消」：建批次期間取消的那一份也從已選的拿掉（建批失敗後再按「開始」不會再送它）。
  const cancel = (key: string) => {
    const file = cancelUpload(key);
    if (file !== null) setChosen((current) => current.filter((candidate) => candidate !== file));
  };

  // 第二段：總結、切換、表格。
  const counted = summarize(rows);
  // 「全部 N」和總結的 PDF 數同一個篩選（不算已取消、不接受）；「沒加入的」照畫面 14 也列不接受的。
  const listed = rows.filter((row) => row.category !== "cancelled" && row.category !== "rejected");
  const waiting = rows.filter((row) => notAdded(row.category));
  const allDone = !interrupted && rows.length > 0 && !rows.some((row) => inProgress(row.category));
  const [toggleShown, setToggleShown] = useState(false);
  if (allDone && counted.total > 0 && !toggleShown) setToggleShown(true);
  const [view, setView] = useState<"notAdded" | "all" | null>(null);
  const showToggle = toggleShown && waiting.length > 0;
  const chosenView = view ?? (counted.total > TOGGLE_DEFAULT_LIMIT ? "notAdded" : "all");
  const shownRows = showToggle && chosenView === "notAdded" ? waiting : rows;

  let summary: ReactNode = null;
  if (interrupted) {
    summary = (
      <div role="alert" className="mt-[20px] flex flex-wrap items-center gap-x-[20px] gap-y-[10px]">
        <span className="flex gap-[10px] text-s16 leading-170 text-text-primary">
          <span className="flex text-danger">
            <NoticeIcon className="mt-[7px]" />
          </span>
          <span>{t("upload.progress.cut", { count: local.filter((row) => row.state === "sent" && row.batchId !== null && shared.paused.has(row.batchId)).length })}</span>
        </span>
        <SmallButton onClick={() => (paused ? undefined : continueUpload(memberId))} data="resume">
          {t("upload.progress.resume")}
        </SmallButton>
      </div>
    );
  } else if (counted.total > 0) {
    const uploadingNow = rows.some((row) => row.category === "uploading");
    const finished = rows.filter((row) => !inProgress(row.category) && row.category !== "cancelled" && row.category !== "rejected").length;
    summary = (
      <div role="status" data-upload-summary className="mt-[14px]">
        <p className="text-s17 leading-180 text-text-primary">
          {uploadingNow ? (
            <Numbers template={t("upload.progress.uploading")} values={{ done: counted.total - rows.filter((row) => row.category === "uploading").length, total: counted.total }} spaced={false} />
          ) : !allDone ? (
            <Numbers template={t("upload.progress.processing")} values={{ done: finished, total: counted.total }} spaced={false} />
          ) : (
            t("upload.summary.total", { count: counted.total }) +
            counted.parts
              .map(
                (part) =>
                  t(`upload.summary.${part.item}`, { count: part.count }) +
                  (part.item === "added" && counted.outOfScope > 0 ? t("upload.summary.outOfScope", { count: counted.outOfScope }) : ""),
              )
              .join(t("upload.summary.separator"))
          )}
        </p>
        {allDone ? (
          <Link to="/library" className="mt-[2px] -mb-[6px] inline-flex min-h-tap-target items-center text-s15 leading-normal tracking-002 text-accent-gold no-underline hover:underline">
            {t("upload.summary.toLibrary")}
            <GoArrow />
          </Link>
        ) : null}
      </div>
    );
  }

  // 收檔時伺服器說放不下（409 upload_quota_exceeded）：「空間剩 N MB，這些 PDF 放不下」＋到我的文獻庫刪 PDF（設計稿「空間不夠」那一句）。
  // N 是重讀的 /me/storage 只在顯示時取整（照已用空間的 MB 寫法）；讀不到已用空間時只有那幾列。
  const quotaNote = quotaRows > 0 && remaining !== null ? <UploadAlert note={t("upload.limit.noSpace", { mb: remaining })} toLibrary /> : null;
  const failed = items.found === null && itemsQuery.isError;
  const collapsed = !open;
  const section2 =
    failed ? (
      <ErrorBar message={tc("states.loadFailed.message")} action={tc("states.loadFailed.action")} onRetry={() => void itemsQuery.refetch()} />
    ) : rows.length === 0 ? null : (
      <section
        aria-labelledby="upload-progress"
        className={collapsed ? "mt-[28px]" : "mt-16 border-t border-hairline pt-[44px]"}
      >
        <h2 id="upload-progress" tabIndex={-1} className="font-title-zh text-section-title-zh text-text-primary">
          {t("upload.progress.heading")}
        </h2>
        {summary}
        {showToggle ? (
          <div role="group" aria-label={t("upload.filter.label")} className="mt-[28px] flex">
            {(["notAdded", "all"] as const).map((option) => (
              // 看得到的字與底線 27px 高，按鈕撐到 44px（ADR-0037），上下負外距抵掉。
              <button
                key={option}
                type="button"
                aria-pressed={chosenView === option}
                onClick={() => setView(option)}
                className="group -my-[8.5px] mr-[28px] inline-flex min-h-tap-target min-w-tap-target cursor-pointer items-center bg-transparent p-[0px] text-s15 leading-normal tracking-002 text-text-secondary transition-[color] duration-200 hover:text-text-primary aria-pressed:text-text-primary"
              >
                <span className="border-b border-transparent pb-[5px] transition-[border-color] duration-200 group-aria-pressed:border-accent-gold">
                  <Numbers
                    template={t(option === "notAdded" ? "upload.filter.notAdded" : "upload.filter.all")}
                    values={{ count: option === "notAdded" ? waiting.length : listed.length }}
                    small
                  />
                </span>
              </button>
            ))}
          </div>
        ) : null}
        <UploadTable
          rows={shownRows}
          actions={{ onCancel: cancel, onRetry: (item, key) => act(item, key, "retry"), onDelete: (item, key) => act(item, key, "delete"), busy, failed: actionFailed }}
        />
      </section>
    );

  return (
    <div data-upload-page className="-mt-[12px] flex tracking-0 items-start justify-between split:-mt-[16px]">
      <div className="min-w-[0px] flex-1 split:max-w-reading-width">
        <Link
          to="/library"
          className="-mt-4 inline-flex min-h-tap-target items-center pt-4 text-nav leading-normal text-text-secondary no-underline transition-[color] duration-200 hover:text-text-primary"
        >
          <svg width="16" height="8" viewBox="0 0 16 8" fill="none" aria-hidden="true" className="mr-2 shrink-0">
            <path d="M16 4H2M5 1L2 4l3 3" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          {t("upload.page.back")}
        </Link>
        <h1 className="mt-2 font-title-zh text-page-title-zh text-text-primary split:mt-[10px]">{t("upload.page.title")}</h1>
        {collapsed && rows.length > 0 ? (
          <div className="mt-6 split:mt-8">
            <SmallButton
              onClick={() => {
                setExpanded(true);
                focusNext.current = ["[data-upload=pick]"];
              }}
              data="again"
              tall
            >
              <svg width="11" height="11" viewBox="0 0 11 11" fill="none" aria-hidden="true" className="mr-[9px]">
                <path d="M5.5 0.5v10M0.5 5.5h10" stroke="currentColor" strokeWidth="1" />
              </svg>
              {t("upload.form.again")}
            </SmallButton>
            {open ? null : quotaNote}
          </div>
        ) : null}
        {open ? (
          <UploadForm
            chosen={chosen}
            onChoose={choose}
            declared={declared}
            onDeclared={setDeclared}
            share={share}
            onShare={setShare}
            note={tooMany ? t("upload.limit.tooMany", { count: chosen.length }) : null}
            quota={quotaNote}
            failed={startFailed}
            starting={starting}
            onStart={start}
          />
        ) : null}
        {section2}
        {cards.length === 0 ? null : (
          <UploadConfirm
            memberId={memberId}
            paused={paused}
            cards={cards}
            declines={declines}
            readAt={itemsQuery.dataUpdatedAt}
            saved={saved}
            onSaved={(itemId, title) => setSaved((current) => new Map(current).set(itemId, title))}
            awaiting={awaiting}
            storage={storage.found}
            refresh={refreshItems}
            refreshStorage={() => queryClient.invalidateQueries({ queryKey: ["upload-storage", memberId] })}
            onSignedOut={onSignedOut}
            onMemberChanged={onMemberChanged}
            onNoSpace={setReplaceNoSpace}
          />
        )}
      </div>
      {storage.found === null ? null : <StorageRail used={storage.found.used_bytes} limit={storage.found.limit_bytes} full={replaceNoSpace || rows.some((row) => row.category === "overQuota")} />}
    </div>
  );
}

/**
 * 句子裡的數字用 DM Mono（設計稿 .chn、.vn-*）：從第一個數字到最後一個數字是同一段（「4／12」整段一起）。
 * `small`：數字 13px（切換的 N）；`spaced`：字距 0.02em（設計稿的總結句「上傳中 4／12」沒有）。
 */
function Numbers({ template, values, small = false, spaced = true }: { template: string; values: Record<string, number>; small?: boolean; spaced?: boolean }) {
  const parts = splitTemplate(template);
  const first = parts.findIndex((part) => part.slot !== null);
  const last = parts.findLastIndex((part) => part.slot !== null);
  const filled = (from: number, to: number) =>
    parts
      .slice(from, to)
      .map((part) => (part.slot === null ? part.text : String(values[part.slot])))
      .join("");
  if (first === -1) return <>{template}</>;
  return (
    <>
      {filled(0, first)}
      <span className={`font-mono ${spaced ? "tracking-002" : ""} ${small ? "text-s13" : ""}`}>{filled(first, last + 1)}</span>
      {filled(last + 1, parts.length)}
    </>
  );
}

function SmallButton({ onClick, data, tall = false, children }: { onClick: () => void; data: string; tall?: boolean; children: ReactNode }) {
  return (
    <button type="button" data-upload={data} onClick={onClick} className={`group inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] ${tall ? "-my-[3px]" : "-my-[5px]"}`}>
      <span
        className={`inline-flex items-center rounded-full border border-border text-s13 leading-normal tracking-006 whitespace-nowrap text-text-primary transition-[border-color] duration-200 group-hover:border-text-primary ${
          tall ? "h-[38px] px-[20px]" : "h-[34px] px-[18px]"
        }`}
      >
        {children}
      </span>
    </button>
  );
}

interface UploadFormProps {
  chosen: readonly File[];
  onChoose: (files: readonly File[]) => void;
  declared: boolean;
  onDeclared: (value: boolean) => void;
  share: boolean;
  onShare: (value: boolean) => void;
  /** 開始之前就擋下的那一句（超過 100 個）；有的時候不顯示「已選 N 個 PDF」（同設計稿）。 */
  note: string | null;
  /** 收檔時空間不夠的那一句（展開第一段時放在設計稿「空間不夠」那一句的位置）。 */
  quota: ReactNode;
  /** 批次沒有建成：可以再按「開始」。 */
  failed: boolean;
  /** 批次建立中：第一段整個鎖住（選檔、拖放、清除、兩個勾選框、「開始」都沒有作用，樣子同擋著的「開始」），成功才清、失敗才解開。 */
  starting: boolean;
  onStart: () => void;
}

/** 拖進來的東西裡的檔案：資料夾一層一層打開（看不到的檔，名字以 . 開頭的，不算）。 */
async function droppedFiles(transfer: DataTransfer): Promise<File[]> {
  const entries = [...transfer.items].flatMap((item) => {
    const entry = item.webkitGetAsEntry();
    return entry === null ? [] : [entry];
  });
  if (entries.length === 0) return [...transfer.files];
  const files: File[] = [];
  const walk = async (entry: FileSystemEntry): Promise<void> => {
    if (entry.name.startsWith(".")) return;
    if (entry.isFile) {
      files.push(await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject)));
      return;
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    for (;;) {
      const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
      if (batch.length === 0) break;
      for (const child of batch) await walk(child);
    }
  };
  for (const entry of entries) await walk(entry);
  return files;
}

function Checkbox({
  checked,
  onChange,
  data,
  locked,
  children,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  data: string;
  locked: boolean;
  children: string;
}) {
  // 方框本身就是勾選框（透明、蓋在方框上）：焦點外框照全站規則畫在方框外面（同我的文獻庫的勾選框）。
  // 鎖住（批次建立中）：按了不改（受控的勾選框，onChange 不改值就留在原樣），字與方框換成擋著的樣子。
  return (
    <label
      data-blocked={locked || undefined}
      className={`group flex items-start gap-3 text-s16 leading-160 ${locked ? "cursor-default text-text-tertiary" : "cursor-pointer text-text-primary"}`}
    >
      <span
        className={`relative mt-[5px] inline-flex size-[16px] shrink-0 items-center justify-center border transition-[background-color,border-color] duration-150 ${
          locked ? "border-hairline has-checked:bg-text-tertiary" : "border-text-secondary group-hover:border-text-primary has-checked:border-text-primary has-checked:bg-text-primary"
        }`}
      >
        <input
          type="checkbox"
          data-upload={data}
          checked={checked}
          aria-disabled={locked || undefined}
          onChange={(event) => {
            if (!locked) onChange(event.target.checked);
          }}
          className={`absolute -inset-[15px] m-[0px] appearance-none bg-transparent ${locked ? "cursor-default" : "cursor-pointer"}`}
        />
        {checked ? (
          <svg width="10" height="8" viewBox="0 0 10 8" fill="none" aria-hidden="true" className="pointer-events-none text-on-button">
            <path d="M1 4l2.8 2.8L9 1.2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        ) : null}
      </span>
      <span>{children}</span>
    </label>
  );
}

function UploadForm({ chosen, onChoose, declared, onDeclared, share, onShare, note, quota, failed, starting, onStart }: UploadFormProps) {
  const { t } = useTranslation("upload");
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const locked = starting;
  const blocked = chosen.length === 0 || note !== null || locked;
  // 拖放讀檔是非同步的（資料夾一層一層打開）：讀完時再看一次，鎖住了、或不是最新的一次（之後又選檔、清除、拖放、按了「開始」）
  // 就丟掉，不改已選的、也不改送出的。
  const picks = useRef(0);
  const lockedNow = useRef(locked);
  useLayoutEffect(() => {
    lockedNow.current = locked;
  }, [locked]);
  return (
    <section data-upload-form className="mt-[28px] split:mt-[40px]">
      <input
        ref={input}
        type="file"
        multiple
        accept="application/pdf,.pdf"
        tabIndex={-1}
        aria-hidden="true"
        className="hidden"
        onChange={(event) => {
          const files = [...(event.target.files ?? [])];
          event.target.value = "";
          if (files.length > 0 && !locked) {
            picks.current += 1;
            onChoose(files);
          }
        }}
      />
      <button
        type="button"
        data-upload="pick"
        data-over={over || undefined}
        data-blocked={locked || undefined}
        aria-disabled={locked || undefined}
        onClick={() => {
          if (!locked) input.current?.click();
        }}
        onDragOver={(event) => {
          event.preventDefault();
          if (!locked) setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          event.preventDefault();
          setOver(false);
          if (locked) return;
          picks.current += 1;
          const pick = picks.current;
          void droppedFiles(event.dataTransfer).then((files) => {
            if (pick !== picks.current || lockedNow.current) return;
            if (files.length > 0) onChoose(files);
          });
        }}
        className={`block w-full border border-dashed bg-transparent px-4 py-[28px] text-center transition-[border-color,background-color] duration-200 split:px-6 split:py-[44px] ${
          locked
            ? "cursor-default border-hairline text-text-tertiary"
            : "cursor-pointer border-border text-text-primary hover:border-accent-gold hover:bg-accent-gold/5 data-over:border-accent-gold data-over:bg-accent-gold/5"
        }`}
      >
        <span className="block leading-normal text-text-secondary">
          <svg width="22" height="22" viewBox="0 0 22 22" fill="none" aria-hidden="true" className="inline">
            <path d="M11 15V3M6.5 7.5L11 3l4.5 4.5M3 15v4h16v-4" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
        <span className="mt-[10px] block text-s16 leading-normal tracking-004 split:hidden">{t("upload.drop.pickMobile")}</span>
        <span className="mt-[14px] hidden text-s17 leading-170 split:block">
          {t("upload.drop.lead")}
          <span className={locked ? undefined : "text-accent-gold"}>{t("upload.drop.pick")}</span>
        </span>
      </button>
      <div className="mt-3 text-s16 leading-normal">
        <span className="font-mono text-s12 tracking-006 text-text-secondary">{t("upload.drop.limits")}</span>
        <div className="mt-1 split:hidden">
          <span className="font-mono text-s12 tracking-006 text-text-secondary">{t("upload.drop.folderHint")}</span>
        </div>
      </div>
      {chosen.length > 0 && note === null ? (
        <div data-upload-chosen className="mt-4 flex items-center gap-[20px] text-s16 leading-normal text-text-primary">
          <span>
            <Numbers template={t("upload.chosen.count")} values={{ count: chosen.length }} />
          </span>
          <button
            type="button"
            data-upload="clear"
            data-blocked={locked || undefined}
            aria-disabled={locked || undefined}
            onClick={() => {
              if (locked) return;
              picks.current += 1;
              onChoose([]);
            }}
            className={`-mx-[8.5px] -my-[8px] inline-flex min-h-tap-target min-w-tap-target items-center justify-center bg-transparent p-[0px] text-s13 tracking-004 transition-[color] duration-200 ${
              locked ? "cursor-default text-text-tertiary" : "cursor-pointer text-text-secondary hover:text-text-primary"
            }`}
          >
            {t("upload.chosen.clear")}
          </button>
        </div>
      ) : null}
      {note === null ? null : <UploadAlert note={note} />}
      {quota}
      {failed ? <UploadAlert note={t("upload.row.sendFailed")} /> : null}
      <div className="mt-8">
        <Checkbox checked={declared} onChange={onDeclared} data="declare" locked={locked}>
          {t("upload.form.declare")}
        </Checkbox>
        {declared ? <p className="mt-[6px] ml-[28px] text-s14 leading-180 text-text-secondary">{t("upload.form.declareOn")}</p> : null}
        {declared ? null : (
          <div className="mt-[18px]">
            <Checkbox checked={share} onChange={onShare} data="share" locked={locked}>
              {t("upload.form.share")}
            </Checkbox>
          </div>
        )}
      </div>
      <p className="mt-[28px] border-t border-hairline pt-[20px] text-s14 leading-180 text-text-reading">{t("upload.form.warning")}</p>
      <div className="mt-6">
        <button
          type="button"
          data-upload="start"
          data-blocked={blocked || undefined}
          // aria-disabled 只在鎖住（批次建立中）時加：沒選檔、超過 100 個擋著時也加的話，站內連結檢查（links.spec，點每個按鈕）
          // 會一直等它能按（Playwright 把 aria-disabled 當成不能按），那條測試不在准改表上（PR 5 第三輪修正 H3，停下交 Kevin）。
          aria-disabled={locked || undefined}
          onClick={() => {
            if (blocked) return;
            picks.current += 1;
            onStart();
          }}
          className={`inline-flex h-[46px] w-full items-center justify-center rounded-full border px-[36px] text-button leading-normal whitespace-nowrap transition-[background-color,color,border-color,transform] duration-200 split:w-auto ${
            blocked ? "cursor-default border-hairline bg-transparent text-text-tertiary" : "cursor-pointer border-text-primary bg-text-primary text-on-button hover:-translate-y-px"
          }`}
        >
          {t("upload.form.start")}
        </button>
      </div>
    </section>
  );
}

/** `full`：選的 PDF 放不下（第一段顯示「空間剩 N MB」時），或有辨認完空間不夠的列：字與條改成金色（設計稿「空間不夠」「辨認完空間不夠」兩張）。 */
function StorageRail({ used, limit, full }: { used: number; limit: number; full: boolean }) {
  const { t } = useTranslation("upload");
  const ratio = limit > 0 ? Math.min(1, used / limit) : 1;
  return (
    <aside data-upload-storage className="sticky top-8 mt-[46px] ml-[40px] hidden box-content w-rail-width shrink-0 border-l border-hairline pl-8 split:block">
      <h2 className="font-mono text-s13 leading-normal tracking-008 text-text-secondary">{t("upload.storage.label")}</h2>
      <p className={`mt-[14px] text-s15 leading-160 ${full ? "text-accent-gold" : "text-text-reading"}`}>
        {t("upload.storage.value", { used: formatBytes(used), limit: formatBytes(limit) })}
      </p>
      <div aria-hidden="true" className="mt-3 h-[2px] bg-hairline">
        <div className={`h-[2px] ${full ? "bg-accent-gold" : "bg-text-secondary"}`} style={{ width: `${String(Math.round(ratio * 100))}%` }} />
      </div>
      <p className="mt-3 text-s13 leading-170 text-text-secondary">{t("upload.storage.note")}</p>
    </aside>
  );
}
