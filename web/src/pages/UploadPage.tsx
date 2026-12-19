import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { GoArrow } from "../components/qa/parts";
import { NoticeIcon } from "../components/search/parts";
import { ErrorBar } from "../components/search/ListParts";
import { UploadTable, type TableRow } from "../components/upload/UploadTable";
import type { UploadRead } from "../datasource/types";
import type { UploadListItemResponse } from "../generated/model";
import { uploadItemsQuery, uploadSource, uploadStatusQuery, uploadStorageQuery, usePollSeconds } from "../routes/upload-queries";
import {
  cancelUpload,
  continueUpload,
  declarationFromCheckbox,
  looksLikePdf,
  startUpload,
  subscribeUploads,
  takeCarriedFiles,
  uploadSnapshot,
  unsent,
  type LocalRow,
} from "../routes/upload-session";
import { splitTemplate } from "./paper-format";
import { MAX_FILE_BYTES, MAX_FILES, TOGGLE_DEFAULT_LIMIT, formatBytes, inProgress, notAdded, remainingMb, summarize, uploadRowView } from "./upload-rows";

// 上傳與匯入（Story 6.8；EXPERIENCE.md 畫面 14 第一、二段、State Patterns「14. 上傳與匯入」；設計稿 docs/ux/reference/screens/upload.html）。
// 第三段「要你確認的」是 Story 6.9：表格裡「可能是這一篇，請確認」這類連結先連到那一張的位置（#upload-card-<項目 ID>），那一段還沒有。
// - 第一段：上傳區（拖 PDF 或整個資料夾、按了選 PDF）、「已選 N 個 PDF」＋「清除」、超過 100 個與空間不夠（只有勾了下載聲明時）
//   在開始之前擋下、兩個勾選框、固定那一句、「開始」。按了「開始」之後收成「＋ 再上傳一批」，點了才展開。
// - 第二段：總結（上傳中、處理中、網路中斷、全部完成）、「沒加入的 N」「全部 N」的切換、表格。後端的項目每隔 client-config
//   的秒數重讀，只在有東西還在處理時；讀到 401、409 時安靜地停（第一次就讀不到才照登入過期、換人處理）。
// - 上傳中的 PDF 放在全站共用的上傳狀態（routes/upload-session.ts）：在站內換頁也繼續傳，回來還在。
// - 進到這一頁就把做完的批次記成看過了（導覽列的小圓點消失）。
// - 下載聲明（紅線）：只有勾選框做出的選擇能開始上傳（declarationFromCheckbox）；從首頁帶過來的 PDF 也停在「已選 N 個 PDF」，不自己開始。

interface UploadPageProps {
  memberId: string;
  onSignedOut: () => void;
  onMemberChanged: () => Promise<void>;
}

/** 讀到過的最後一份（輪詢再讀時 401、409 不蓋掉畫面）；第一次就讀不到時回 `refused`。 */
function useLastFound<T>(result: UploadRead<T> | undefined): { found: T | null; refused: "signedOut" | "memberChanged" | null } {
  const [last, setLast] = useState<T | null>(null);
  if (result?.kind === "found" && result.data !== last) setLast(result.data);
  if (result?.kind === "found") return { found: result.data, refused: null };
  return { found: last, refused: result !== undefined && last === null ? result.kind : null };
}

/** 把表格要列的列排好：先是後端清單裡不是這一頁傳的，再接這一頁傳的（照選的順序；收下了就照後端的狀態畫）。 */
export function tableRows(items: readonly UploadListItemResponse[], local: readonly LocalRow[]): TableRow[] {
  const byId = new Map(items.map((item) => [item.id, item]));
  const mine = new Set(local.flatMap((row) => (row.itemId === null ? [] : [row.itemId])));
  const fromItem = (item: UploadListItemResponse, key: string): TableRow => {
    const { view, category } = uploadRowView(item.status, item.prior_status);
    const outOfScope = category === "added" && item.paper !== null && item.paper.journal === null;
    return { key, filename: item.filename, category, outOfScope, kind: "item", item, view };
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
            : "rejected";
    return { key: row.key, filename: row.filename, category, outOfScope: false, kind: "local", local: row };
  });
  return [...earlier, ...now];
}

export function UploadPage({ memberId, onSignedOut, onMemberChanged }: UploadPageProps) {
  const { t } = useTranslation("upload");
  const { t: tc } = useTranslation("common");
  const queryClient = useQueryClient();
  const shared = useSyncExternalStore(subscribeUploads, uploadSnapshot, uploadSnapshot);
  const mine = shared.memberId === memberId;
  const local = mine ? shared.rows : [];
  const interrupted = mine && shared.interrupted;
  const uploading = local.some(unsent);

  const [processingSeen, setProcessingSeen] = useState(false);
  const seconds = usePollSeconds(processingSeen || uploading);
  const itemsQuery = useQuery(uploadItemsQuery(memberId, seconds));
  const storageQuery = useQuery(uploadStorageQuery(memberId));
  // 導覽列（routes/member.tsx）讀的我的狀態：這裡只看，不自己讀。
  const status = useQuery({ ...uploadStatusQuery(memberId, seconds), enabled: false });
  const items = useLastFound(itemsQuery.data);
  const storage = useLastFound(storageQuery.data);

  const refused = items.refused ?? storage.refused;
  const notified = useRef(false);
  useEffect(() => {
    if (refused === null || notified.current) return;
    notified.current = true;
    if (refused === "signedOut") onSignedOut();
    else void onMemberChanged();
  }, [refused, onSignedOut, onMemberChanged]);

  const rows = tableRows(items.found?.items ?? [], local);
  const anyProcessing = rows.some((row) => row.category === "processing");
  if (anyProcessing !== processingSeen) setProcessingSeen(anyProcessing);

  // 做完的批次記成看過了（導覽列的小圓點）：有做完還沒看的、而且這一頁沒有還在傳的才送；每一批這一頁只送一次。
  const unseen = status.data?.kind === "found" ? status.data.data.unseen_uploads : 0;
  const marked = useRef(new Set<string>());
  const doneBatches = (() => {
    if (items.found === null || uploading || unseen === 0) return "";
    const busy = new Set(items.found.items.filter((item) => item.status === "received" || item.status === "identifying").map((item) => item.batch_id));
    return [...new Set(items.found.items.map((item) => item.batch_id))].filter((id) => !busy.has(id)).join(" ");
  })();
  useEffect(() => {
    if (doneBatches === "") return;
    const batches = doneBatches.split(" ").filter((id) => !marked.current.has(id));
    if (batches.length === 0) return;
    for (const id of batches) marked.current.add(id);
    void Promise.all(batches.map((id) => uploadSource().markSeen(id, memberId))).then((results) => {
      batches.forEach((id, index) => {
        if (results[index]?.kind !== "done") marked.current.delete(id);
      });
      void queryClient.invalidateQueries({ queryKey: ["upload-status", memberId] });
    });
  }, [doneBatches, memberId, queryClient]);

  const refreshItems = () => {
    void queryClient.invalidateQueries({ queryKey: ["upload-items", memberId] });
    void queryClient.invalidateQueries({ queryKey: ["upload-status", memberId] });
  };

  // 第一段：選好的 PDF、兩個勾選框、展開與否（null：自己決定，沒有任何列時展開）。
  const [chosen, setChosen] = useState<readonly File[]>(() => takeCarriedFiles() ?? []);
  const [declared, setDeclared] = useState(false);
  const [share, setShare] = useState(false);
  const [expanded, setExpanded] = useState<boolean | null>(null);
  const open = expanded ?? (rows.length === 0 && items.found !== null);
  const remaining = storage.found === null ? null : remainingMb(storage.found.used_bytes, storage.found.limit_bytes);
  const limits = uploadLimits(chosen, declared, remaining);

  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [actionFailed, setActionFailed] = useState<ReadonlySet<string>>(new Set());
  const act = (item: UploadListItemResponse, action: "retry" | "delete") => {
    if (busy.has(item.id)) return;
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
          refreshItems();
          if (action === "delete") void queryClient.invalidateQueries({ queryKey: ["upload-storage", memberId] });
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

  const start = () => {
    const files = chosen;
    if (files.length === 0 || limits.tooMany || limits.noSpace) return;
    const declaration = declarationFromCheckbox(declared, share);
    setChosen([]);
    setDeclared(false);
    setShare(false);
    setExpanded(false);
    void startUpload(memberId, files, declaration, refreshItems).then((result) => {
      if (result === "signedOut") onSignedOut();
      else if (result === "memberChanged") void onMemberChanged();
      else refreshItems();
    });
  };

  // 第二段：總結、切換、表格。
  const counted = summarize(rows);
  const listed = rows.filter((row) => row.category !== "cancelled");
  const waiting = listed.filter((row) => notAdded(row.category));
  const allDone = !interrupted && rows.length > 0 && !rows.some((row) => inProgress(row.category));
  const [toggleShown, setToggleShown] = useState(false);
  if (allDone && counted.total > 0 && !toggleShown) setToggleShown(true);
  const [view, setView] = useState<"notAdded" | "all" | null>(null);
  const showToggle = toggleShown && waiting.length > 0;
  const chosenView = view ?? (listed.length > TOGGLE_DEFAULT_LIMIT ? "notAdded" : "all");
  const shownRows = showToggle && chosenView === "notAdded" ? waiting : rows;

  let summary: ReactNode = null;
  if (interrupted) {
    summary = (
      <div role="alert" className="mt-[20px] flex flex-wrap items-center gap-x-[20px] gap-y-[10px]">
        <span className="flex gap-[10px] text-s16 leading-170 text-text-primary">
          <span className="flex text-danger">
            <NoticeIcon className="mt-[7px]" />
          </span>
          <span>{t("upload.progress.cut", { count: local.filter((row) => row.state === "sent").length })}</span>
        </span>
        <SmallButton onClick={() => continueUpload(memberId, refreshItems)} data="resume">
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
          <Link to="/library" className="mt-2 inline-flex min-h-[32px] items-center text-s15 leading-normal tracking-002 text-accent-gold no-underline hover:underline">
            {t("upload.summary.toLibrary")}
            <GoArrow />
          </Link>
        ) : null}
      </div>
    );
  }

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
        <h2 id="upload-progress" className="font-title-zh text-section-title-zh text-text-primary">
          {t("upload.progress.heading")}
        </h2>
        {summary}
        {showToggle ? (
          <div role="group" aria-label={t("upload.filter.label")} className="mt-[28px] flex">
            {(["notAdded", "all"] as const).map((option) => (
              <button
                key={option}
                type="button"
                aria-pressed={chosenView === option}
                onClick={() => setView(option)}
                className="mr-[28px] cursor-pointer border-b border-transparent bg-transparent p-[0px] pb-[5px] text-s15 leading-normal tracking-002 text-text-secondary transition-[color,border-color] duration-200 hover:text-text-primary aria-pressed:border-accent-gold aria-pressed:text-text-primary"
              >
                <Numbers
                  template={t(option === "notAdded" ? "upload.filter.notAdded" : "upload.filter.all")}
                  values={{ count: option === "notAdded" ? waiting.length : listed.length }}
                  small
                />
              </button>
            ))}
          </div>
        ) : null}
        <UploadTable
          rows={shownRows}
          actions={{ onCancel: cancelUpload, onRetry: (item) => act(item, "retry"), onDelete: (item) => act(item, "delete"), busy, failed: actionFailed }}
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
            <SmallButton onClick={() => setExpanded(true)} data="again" tall>
              <svg width="11" height="11" viewBox="0 0 11 11" fill="none" aria-hidden="true" className="mr-[9px]">
                <path d="M5.5 0.5v10M0.5 5.5h10" stroke="currentColor" strokeWidth="1" />
              </svg>
              {t("upload.form.again")}
            </SmallButton>
          </div>
        ) : null}
        {open ? (
          <UploadForm
            chosen={chosen}
            onChoose={setChosen}
            declared={declared}
            onDeclared={setDeclared}
            share={share}
            onShare={setShare}
            remaining={remaining}
            limits={limits}
            onStart={start}
          />
        ) : null}
        {section2}
      </div>
      {storage.found === null ? null : <StorageRail used={storage.found.used_bytes} limit={storage.found.limit_bytes} full={(open && limits.noSpace) || rows.some((row) => row.category === "overQuota")} />}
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
  /** 剩幾 MB（讀不到已用空間時是 null：不在前端擋，交給後端）。 */
  remaining: number | null;
  limits: { tooMany: boolean; noSpace: boolean };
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

function Checkbox({ checked, onChange, data, children }: { checked: boolean; onChange: (value: boolean) => void; data: string; children: string }) {
  // 方框本身就是勾選框（透明、蓋在方框上）：焦點外框照全站規則畫在方框外面（同我的文獻庫的勾選框）。
  return (
    <label className="group flex cursor-pointer items-start gap-3 text-s16 leading-160 text-text-primary">
      <span className="relative mt-[5px] inline-flex size-[16px] shrink-0 items-center justify-center border border-text-secondary transition-[background-color,border-color] duration-150 group-hover:border-text-primary has-checked:border-text-primary has-checked:bg-text-primary">
        <input
          type="checkbox"
          data-upload={data}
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
      <span>{children}</span>
    </label>
  );
}

/** 開始之前就擋下的兩種：超過 100 個；勾了下載聲明、會收的 PDF（是 PDF、50 MB 以內）加起來比剩的空間大（沒勾的辨認完就刪除，不佔空間）。 */
export function uploadLimits(chosen: readonly File[], declared: boolean, remaining: number | null): { tooMany: boolean; noSpace: boolean } {
  const tooMany = chosen.length > MAX_FILES;
  const bytes = chosen.filter((file) => looksLikePdf(file) && file.size <= MAX_FILE_BYTES).reduce((sum, file) => sum + file.size, 0);
  return { tooMany, noSpace: declared && remaining !== null && !tooMany && bytes > remaining * 1024 * 1024 };
}

function UploadForm({ chosen, onChoose, declared, onDeclared, share, onShare, remaining, limits, onStart }: UploadFormProps) {
  const { t } = useTranslation("upload");
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const { tooMany, noSpace } = limits;
  const blocked = chosen.length === 0 || tooMany || noSpace;
  const note = tooMany ? t("upload.limit.tooMany", { count: chosen.length }) : noSpace ? t("upload.limit.noSpace", { mb: remaining ?? 0 }) : null;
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
          if (files.length > 0) onChoose(files);
        }}
      />
      <button
        type="button"
        data-upload="pick"
        data-over={over || undefined}
        onClick={() => input.current?.click()}
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          event.preventDefault();
          setOver(false);
          void droppedFiles(event.dataTransfer).then((files) => {
            if (files.length > 0) onChoose(files);
          });
        }}
        className="block w-full cursor-pointer border border-dashed border-border bg-transparent px-4 py-[28px] text-center text-text-primary transition-[border-color,background-color] duration-200 hover:border-accent-gold hover:bg-accent-gold/5 data-over:border-accent-gold data-over:bg-accent-gold/5 split:px-6 split:py-[44px]"
      >
        <span className="block leading-normal text-text-secondary">
          <svg width="22" height="22" viewBox="0 0 22 22" fill="none" aria-hidden="true" className="inline">
            <path d="M11 15V3M6.5 7.5L11 3l4.5 4.5M3 15v4h16v-4" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
        <span className="mt-[10px] block text-s16 leading-normal tracking-004 split:hidden">{t("upload.drop.pickMobile")}</span>
        <span className="mt-[14px] hidden text-s17 leading-170 split:block">
          {t("upload.drop.lead")}
          <span className="text-accent-gold">{t("upload.drop.pick")}</span>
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
            onClick={() => onChoose([])}
            className="-my-[8px] inline-flex min-h-tap-target cursor-pointer items-center bg-transparent p-[0px] text-s13 tracking-004 text-text-secondary transition-[color] duration-200 hover:text-text-primary"
          >
            {t("upload.chosen.clear")}
          </button>
        </div>
      ) : null}
      {note === null ? null : (
        <div className="mt-4">
          <div role="alert" data-upload-limit className="flex items-start gap-[10px] text-s15 leading-170 text-text-primary">
            <span className="flex text-danger">
              <NoticeIcon className="mt-[7px]" />
            </span>
            <span>
              {note}
              {noSpace ? (
                <Link to="/library" className="ml-[14px] whitespace-nowrap text-accent-gold no-underline hover:underline">
                  {t("upload.limit.toLibrary")}
                </Link>
              ) : null}
            </span>
          </div>
        </div>
      )}
      <div className="mt-8">
        <Checkbox checked={declared} onChange={onDeclared} data="declare">
          {t("upload.form.declare")}
        </Checkbox>
        {declared ? <p className="mt-[6px] ml-[28px] text-s14 leading-180 text-text-secondary">{t("upload.form.declareOn")}</p> : null}
        {declared ? null : (
          <div className="mt-[18px]">
            <Checkbox checked={share} onChange={onShare} data="share">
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
          onClick={() => {
            if (!blocked) onStart();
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
