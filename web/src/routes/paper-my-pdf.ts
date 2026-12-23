// 論文頁成員版的「我的 PDF」（Story 6.10；EXPERIENCE.md 畫面 8 輔助欄、State Patterns「8. 論文頁」；設計稿
// docs/ux/reference/screens/paper-my-pdf.html）：狀態與送出。畫面在 components/paper/MyPdfBlock.tsx。
// - 有自己的 PDF：檔名、「開啟 PDF」（一般連結、開新分頁；網址由資料來源層產生，不用程式抓 PDF，ADR-0013「開啟 PDF」第 5 點）、
//   「刪除 PDF」→ 原地再確認一次 →「確定刪除」：刪掉之後回到還沒上傳的樣子，上面多一行「已刪除 PDF」。
//   沒有刪除成功：再確認留著，下面「沒有刪除成功，再試一次」，再按一次時先拿掉（刪除手填書目也一樣；`sendDelete`）。
//   後端說那一份已經不見了（404 `not_found`，例如別的分頁刪了）：不是這一頁刪的，不寫「已刪除 PDF」，其他和刪掉一樣
//   （重讀這一篇；手填書目回到我的文獻庫）（Kevin 2026-12-23 決定）。
// - 自己手填的書目、沒有 PDF：「刪除這筆書目」→ 原地再確認一次 →「確定刪除」：刪掉之後回到我的文獻庫（不顯示「復原」：
//   那一篇已經不存在，快取裡的清單整份丟掉重讀，沒有本頁移出暫留的列）。
// - 其他：「換成我自己下載的版本」→ 原地展開選 PDF、勾聲明、「上傳」。送出只收勾選框做出來的聲明（upload-session 的
//   declarationFromCheckbox；`sendPaperUpload` 再檢查一次，不是就丟例外、什麼都不送）。
//   上傳之後等辨認（帶 `target_paper_id` 的批次只和這一篇比，ADR-0013「2026-12-18 補」第 4 點）：
//   matched／duplicate → 重讀這一篇（變成有 PDF、算在我的文獻庫裡）；mismatch_confirm →「這個 PDF 看起來是另一篇」
//   ＋從 PDF 讀出的標題（那一項的 `pdf_title`，不是資料庫那一篇的；沒讀出就不寫）；
//   over_quota 或收檔時 409 `upload_quota_exceeded` →「空間剩 N MB，這個 PDF 放不下」；其他 →「沒有上傳成功」＋「重試」。
// - 寫入一律經 paper-write.ts（帶畫面那份資料的 `readAs`、409 換人、401 回登入頁；ADR-0055）。
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { useCallback, useEffect, useRef, useState } from "react";

import type { MyPdfControl, MyPdfView, PickedPdf } from "../components/paper/MyPdfBlock";
import type { LibraryRemoveRefusal, PaperPage, ReadAs, UploadSource } from "../datasource/types";
import type { UploadStatus } from "../generated/model";
import { MAX_FILE_BYTES, remainingMb } from "../pages/upload-rows";
import { usePaperWrite, type PaperWriteResult } from "./paper-write";
import { uploadSource, uploadStorageQuery, usePollSeconds } from "./upload-queries";
import { declarationFromCheckbox, isCheckboxDeclaration, looksLikePdf, type Declaration } from "./upload-session";

/** 論文頁上傳的結果（`sendPaperUpload`）。 */
export type PaperUploadOutcome =
  | { kind: "placed" }
  /** `pdfTitle`：從 PDF 讀出的標題（那一項的 `pdf_title`）；沒讀出是 null。 */
  | { kind: "mismatch"; itemId: string; pdfTitle: string | null }
  | { kind: "noSpace" }
  /** `itemId`：伺服器上留著、可以「不加入」的那一項（failed、needs_manual、replace_confirm）；沒有是 null。 */
  | { kind: "failed"; itemId: string | null };

export type PaperUploadResult =
  { kind: "done"; outcome: PaperUploadOutcome } | { kind: "signedOut" } | { kind: "memberChanged" } | { kind: "aborted" };

interface PaperUploadOptions {
  memberId: string;
  paperId: string;
  file: File;
  /** 一定要是勾選框做出來、而且勾了的聲明。 */
  declaration: Declaration;
  onProgress: (percent: number) => void;
  /** 收完了、開始等辨認。 */
  onIdentifying: () => void;
  signal: AbortSignal;
  /** 等辨認時多久讀一次（毫秒；每次等之前問一次，client-config 讀到之後就照它）。收完之後馬上先讀一次。 */
  pollMs: () => number;
}

const PROCESSING: readonly UploadStatus[] = ["received", "identifying"];
/**
 * 伺服器上留著、可以「不加入」的狀態（decline 端點收的，後端 radar/domain/uploads.py 的 DECLINABLE_STATUSES；ADR-0013「不加入」）。
 * mismatch_confirm 也在後端那一組裡，但它有自己的樣子（「是另一篇」，帶 itemId），不經這裡。
 */
const DECLINABLE: readonly UploadStatus[] = ["failed", "needs_manual", "replace_confirm"];

function outcomeOf(status: UploadStatus, itemId: string, pdfTitle: string | null): PaperUploadOutcome {
  if (status === "matched" || status === "duplicate") return { kind: "placed" };
  if (status === "mismatch_confirm") return { kind: "mismatch", itemId, pdfTitle };
  if (status === "over_quota") return { kind: "noSpace" };
  return { kind: "failed", itemId: DECLINABLE.includes(status) ? itemId : null };
}

/** 等 `ms` 毫秒；中途取消回 false。 */
function wait(ms: number, signal: AbortSignal): Promise<boolean> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve(false);
      return;
    }
    const onAbort = () => {
      clearTimeout(timer);
      resolve(false);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve(true);
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * 從論文頁上傳一份 PDF 並等到辨認完（建一批、收檔、讀那一批的項目）。`declaration` 不是勾選框做的、或沒有勾：丟例外、
 * 什麼都不送（紅線：沒勾聲明不能上傳；EXPERIENCE.md 畫面 8「沒勾不能上傳」）。網路或伺服器錯誤都算「沒有上傳成功」，不丟例外。
 * 收下之後等辨認時讀那一批失敗（網路、伺服器錯誤）不放棄：照 `pollMs` 一直再讀，停在「辨認中…」，直到讀到結果、401／409
 * （交給呼叫端）或取消（離開這一頁）。那一項還在辨認中（received、identifying 不能「不加入」），放棄的話「重試」會留下
 * 舊的那一項、之後可能自己放到這一篇（第二輪修正 Q3）。
 */
export async function sendPaperUpload(source: UploadSource, options: PaperUploadOptions): Promise<PaperUploadResult> {
  const { memberId, paperId, file, declaration, onProgress, onIdentifying, signal, pollMs } = options;
  if (!isCheckboxDeclaration(declaration) || !declaration.declared || declaration.share) {
    throw new Error("upload: an upload from the paper page needs the declaration checkbox ticked");
  }
  const failed: PaperUploadResult = { kind: "done", outcome: { kind: "failed", itemId: null } };
  try {
    const batch = await source.createBatch(
      { declared: true, share_out_of_scope: false, file_count: 1, target_paper_id: paperId },
      memberId,
    );
    if (batch.kind === "signedOut" || batch.kind === "memberChanged") return batch;
    if (signal.aborted) return { kind: "aborted" };
    if (batch.kind !== "done") return failed;
    const sent = await source.sendFile(batch.data.id, file, file.name, { expectedMemberId: memberId, onProgress, signal });
    if (sent.kind === "aborted" || sent.kind === "signedOut" || sent.kind === "memberChanged") return sent;
    if (sent.kind === "failed" && sent.code === "upload_quota_exceeded") return { kind: "done", outcome: { kind: "noSpace" } };
    if (sent.kind !== "done") return failed;
    const itemId = sent.item.id;
    let status = sent.item.status;
    let pdfTitle: string | null = null;
    let first = true;
    while (PROCESSING.includes(status)) {
      onIdentifying();
      if (!first && !(await wait(pollMs(), signal))) return { kind: "aborted" };
      first = false;
      if (signal.aborted) return { kind: "aborted" };
      let read: Awaited<ReturnType<UploadSource["batchItems"]>>;
      try {
        read = await source.batchItems(batch.data.id, memberId);
      } catch {
        if (signal.aborted) return { kind: "aborted" };
        continue;
      }
      // 讀取送出之後才離開這一頁：資料來源不收取消訊號，回應回來時先看取消了沒有，取消了就不管它（401、409、辨認完都一樣；
      // 不然離頁之後還會回登入頁、跑換人流程；第三輪修正 R1）。
      if (signal.aborted) return { kind: "aborted" };
      if (read.kind !== "found") return read;
      const item = read.data.items.find((entry) => entry.id === itemId);
      if (item === undefined) return failed;
      status = item.status;
      pdfTitle = item.pdf_title ?? null;
    }
    return { kind: "done", outcome: outcomeOf(status, itemId, pdfTitle) };
  } catch {
    return signal.aborted ? { kind: "aborted" } : failed;
  }
}

/** 選的 PDF 能不能傳（設計稿：選檔的地方下面寫「不是 PDF」或「超過 50 MB，壓縮後再上傳」，不上傳）。 */
export function pickProblem(file: { name: string; type: string; size: number }): PickedPdf["problem"] {
  if (!looksLikePdf(file)) return "notPdf";
  if (file.size > MAX_FILE_BYTES) return "tooLarge";
  return null;
}

/**
 * 移出文獻庫要先擋下的原因（State Patterns「8. 論文頁」最後兩列）：有自己的 PDF、或是自己手填的書目。
 * 兩種都符合時先說 PDF（EXPERIENCE.md 畫面「我的文獻庫」第 3 點「兩種都符合時，先刪 PDF」；有 PDF 時畫面上沒有「刪除這筆書目」）。
 */
export function removeBlockedBy(page: PaperPage, pdfShown: boolean): LibraryRemoveRefusal | null {
  if (pdfShown) return "hasPdf";
  return page.is_my_manual_entry === true ? "manualEntry" : null;
}

/**
 * 「上傳」「重試」送出的聲明：照勾選框現在的狀態做（`declarationFromCheckbox`），不寫死「勾了」。畫面那一層的擋
 * （按鈕停用、處理函式的條件）萬一漏了，沒勾的聲明到 `sendPaperUpload` 也會被擋下來（第一輪修正 P6）。
 */
export function formDeclaration(form: { declared: boolean }): Declaration {
  return declarationFromCheckbox(form.declared, false);
}

/**
 * 再確認刪除的那一份還在不在畫面上那份資料裡（按「刪除 PDF」時記下 ID；第一輪修正 P1）。確認期間重讀到另一份、或那一份
 * 已經不在了：回 false，再確認關掉、回到一般的樣子，不改刪另一份。
 */
export function confirmTargetListed(pdfs: readonly { id: string }[] | null | undefined, targetId: string): boolean {
  return (pdfs ?? []).some((entry) => entry.id === targetId);
}

export type Mode =
  | { kind: "idle" }
  | { kind: "form"; file: File | null; picked: PickedPdf | null; declared: boolean; noSpaceMb: number | null }
  | { kind: "uploading"; file: File; declared: boolean; percent: number; identifying: boolean }
  | { kind: "failed"; file: File; declared: boolean; itemId: string | null }
  | { kind: "mismatch"; file: File; declared: boolean; itemId: string; pdfTitle: string | null; busy: boolean }
  /** 按「刪除 PDF」時記下的那一份（確認畫面與送出都用它，不取當下的資料；第一輪修正 P1）。`failed`：上一次「確定刪除」沒有成功。 */
  | { kind: "confirmDelete"; id: string; filename: string; busy: boolean; failed: boolean }
  | { kind: "deleteEntry"; busy: boolean; failed: boolean };

/**
 * 「上傳」的處理函式（MyPdfControl.onUpload 叫它）：只在選了能傳的 PDF、勾了聲明時送出（畫面上的按鈕也停用；`declared` 只由
 * 勾選框的 onChange 改）。送出的聲明照勾選框做（formDeclaration），這裡的擋萬一漏了，sendPaperUpload 也擋（第三輪修正 R2：
 * 單元測試直接叫它）。
 */
export function uploadFromForm(mode: Mode, send: (file: File, declaration: Declaration) => void): void {
  if (mode.kind !== "form" || mode.file === null || mode.picked?.problem !== null || !mode.declared) return;
  send(mode.file, formDeclaration(mode));
}

type UploadWriteResult =
  | { kind: "done"; data: unknown }
  | { kind: "signedOut" }
  | { kind: "memberChanged" }
  | { kind: "failed"; status: number; code: string | null };

/** 資料來源的寫入結果換成 paper-write.ts 的形狀（其他狀態都是「沒有成功」）。 */
function toWrite(result: UploadWriteResult): PaperWriteResult<{ data: unknown }> {
  if (result.kind === "done") return { kind: "done", data: result.data };
  if (result.kind === "failed") return { kind: "rejected" };
  return result;
}

/**
 * 送出一次刪除（自己的 PDF、自己手填的書目）。經 `write`（usePaperWrite）送，401、換人照它的規則處理。
 * - "deleted"：刪掉了。
 * - "alreadyGone"：後端說那一份已經不見了（404，而且代碼是 `not_found`）：畫面變成刪除後的樣子（Kevin 2026-12-23 決定）。
 *   和 "deleted" 一樣只在送出之後沒有換人、登出時才回（`write` 的 `apply` 先比對世代號）。
 * - "failed"：伺服器或網路沒有成功：再確認下面寫「沒有刪除成功，再試一次」（Kevin 2026-12-21 決定，題 25）。本文讀不成 JSON
 *   的（例如中間的代理回 404 加一頁 HTML）也是：請求那一層讀本文時就丟例外，和網路錯誤一樣。
 * - "unchanged"：再確認留著、不寫字。401 回登入頁、換人整頁換掉；404 但代碼不是 `not_found`、或沒有代碼（不是後端說的
 *   「不見了」）照原本的樣子。
 */
export async function sendDelete(
  write: ReturnType<typeof usePaperWrite>,
  request: (expectedMemberId: string) => Promise<UploadWriteResult>,
): Promise<"deleted" | "alreadyGone" | "failed" | "unchanged"> {
  let failed = false;
  let alreadyGone = false;
  const done = await write<{ data: unknown }, "deleted" | "alreadyGone">({
    write: async (expected) => {
      failed = true;
      const result = await request(expected);
      failed = result.kind === "failed" && result.status !== 404;
      alreadyGone = result.kind === "failed" && result.status === 404 && result.code === "not_found";
      return alreadyGone ? { kind: "done", data: null } : toWrite(result);
    },
    apply: () => (alreadyGone ? "alreadyGone" : "deleted"),
  });
  return done ?? (failed ? "failed" : "unchanged");
}

/**
 * 手填書目刪掉之後：這一篇與每一份清單的快取都丟掉（回到我的文獻庫時照伺服器重讀，沒有本頁暫留的列、沒有「復原」）。
 * 在換到我的文獻庫之後才叫（論文頁已經卸下，丟掉這一篇的快取不會讓它先閃一下「找不到」；第一輪修正 P17）。
 * 我的文獻庫的清單（`["library", …]`）離開那一頁時就丟掉了、回來時一定重讀（LibraryPage），這裡不動它（正在讀的那一份不能丟）。
 */
export function forgetDeletedEntry(queryClient: QueryClient, paperId: string): void {
  queryClient.removeQueries({ queryKey: ["papers", paperId] });
  queryClient.removeQueries({ queryKey: ["paper-list"] });
  void queryClient.invalidateQueries({ queryKey: ["library-count"] });
  void queryClient.invalidateQueries({ queryKey: ["home-library"] });
  void queryClient.invalidateQueries({ queryKey: ["upload-storage"] });
}

/**
 * 論文頁「我的 PDF」的狀態與動作。`page`、`readAs` 同 PaperWithNames（寫入帶 `readAs`）。
 * 回 `control`（畫面）與 `pdfShown`（畫面上是不是有 PDF：我的文獻庫的「移出」看它決定要不要先擋下）。
 */
export function usePaperMyPdf(page: PaperPage, readAs: ReadAs): { control: MyPdfControl; pdfShown: boolean } {
  const queryClient = useQueryClient();
  const router = useRouter();
  const navigate = useNavigate();
  const write = usePaperWrite(readAs);
  const [mode, setMode] = useState<Mode>({ kind: "idle" });
  const [gone, setGone] = useState(false);
  // 刪掉的那一份（重讀回來之前畫面上的資料還有它；重讀沒成功也不再顯示）。
  const [deletedId, setDeletedId] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const pollSeconds = usePollSeconds(mode.kind === "uploading");
  const pollMs = useRef(pollSeconds * 1000);
  useEffect(() => {
    pollMs.current = pollSeconds * 1000;
  }, [pollSeconds]);
  useEffect(() => () => abort.current?.abort(), []);

  const pdf = page.my_pdfs?.find((entry) => entry.id !== deletedId) ?? null;
  // 再確認時記下的那一份重讀之後不在了（第一輪修正 P1）：當成一般的樣子（再確認關掉、「確定刪除」不送；送出中的不算，等結果）。
  // 其他按鈕（刪除 PDF、換成我自己下載的版本）照常換到新的樣子。
  const confirmStale = mode.kind === "confirmDelete" && !mode.busy && !confirmTargetListed(page.my_pdfs, mode.id);
  // 而且那一次確認就此作廢（第二輪修正 Q1）：之後重讀又列出同一份，也不會自己回到再確認，要再按一次「刪除 PDF」。
  // 在畫的時候改（React 的「依上一次畫的結果調整狀態」做法），這一次畫出來的已經照上面當成一般的樣子，不會閃一下。
  if (confirmStale) setMode({ kind: "idle" });
  const manual = page.is_my_manual_entry === true;
  const paperId = page.paper.id;

  const reload = useCallback(async () => {
    await queryClient.invalidateQueries({ queryKey: ["papers", paperId], refetchType: "none" });
    await router.invalidate();
  }, [queryClient, router, paperId]);

  // 放上 PDF 之後：已用空間變了；這一篇也自動算進我的文獻庫，文獻庫筆數、首頁、清單等下一次讀（審查 B L5）。
  const placed = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["upload-storage"] });
    void queryClient.invalidateQueries({ queryKey: ["paper-list"] });
    void queryClient.invalidateQueries({ queryKey: ["library-count"] });
    void queryClient.invalidateQueries({ queryKey: ["home-library"] });
  }, [queryClient]);

  const decline = useCallback(
    (itemId: string | null) => {
      if (itemId === null || readAs === undefined) return;
      void uploadSource()
        .decline([itemId], readAs)
        .catch(() => undefined);
    },
    [readAs],
  );

  const showNoSpace = useCallback(
    async (file: File, declared: boolean) => {
      if (readAs === undefined) return;
      let mb: number | null = null;
      try {
        const storage = await queryClient.fetchQuery({ ...uploadStorageQuery(readAs), staleTime: 0 });
        if (storage.kind === "found") mb = remainingMb(storage.data.used_bytes, storage.data.limit_bytes);
      } catch {
        mb = null;
      }
      // 讀不到剩多少：沒有數字的那一句不能寫，照「沒有上傳成功」。
      setMode(
        mb === null
          ? { kind: "failed", file, declared, itemId: null }
          : { kind: "form", file, picked: { name: file.name, problem: null }, declared, noSpaceMb: mb },
      );
    },
    [queryClient, readAs],
  );

  const upload = useCallback(
    async (file: File, declaration: Declaration) => {
      const controller = new AbortController();
      abort.current?.abort();
      abort.current = controller;
      const declared = declaration.declared;
      setMode({ kind: "uploading", file, declared, percent: 0, identifying: false });
      const outcome = await write<{ outcome: PaperUploadOutcome }, PaperUploadOutcome>({
        write: async (expected) => {
          const result = await sendPaperUpload(uploadSource(), {
            memberId: expected,
            paperId,
            file,
            declaration,
            signal: controller.signal,
            pollMs: () => pollMs.current,
            onProgress: (percent) =>
              setMode((current) => (current.kind === "uploading" && current.file === file ? { ...current, percent } : current)),
            onIdentifying: () =>
              setMode((current) =>
                current.kind === "uploading" && current.file === file ? { ...current, percent: 100, identifying: true } : current,
              ),
          });
          if (result.kind === "aborted") return { kind: "rejected" };
          if (result.kind === "done") return { kind: "done", outcome: result.outcome };
          return result;
        },
        apply: ({ outcome: result }) => result,
      });
      if (controller.signal.aborted) return;
      abort.current = null;
      if (outcome === null || outcome.kind === "failed") {
        setMode({ kind: "failed", file, declared, itemId: outcome?.kind === "failed" ? outcome.itemId : null });
      } else if (outcome.kind === "mismatch") {
        setMode({ kind: "mismatch", file, declared, itemId: outcome.itemId, pdfTitle: outcome.pdfTitle, busy: false });
      } else if (outcome.kind === "noSpace") {
        await showNoSpace(file, declared);
      } else {
        setGone(false);
        placed();
        await reload();
        setMode({ kind: "idle" });
      }
    },
    [write, paperId, showNoSpace, reload, placed],
  );

  let view: MyPdfView;
  switch (mode.kind) {
    case "idle":
      view =
        pdf !== null ? { kind: "has", pdf: { filename: pdf.filename, url: uploadSource().pdfContentUrl(pdf.id) } } : { kind: "none", gone };
      break;
    case "form":
      view = { kind: "form", picked: mode.picked, declared: mode.declared, noSpaceMb: mode.noSpaceMb };
      break;
    case "uploading":
      view = { kind: "uploading", filename: mode.file.name, percent: mode.percent, identifying: mode.identifying };
      break;
    case "failed":
      view = { kind: "failed", filename: mode.file.name };
      break;
    case "mismatch":
      view = { kind: "mismatch", filename: mode.file.name, pdfTitle: mode.pdfTitle, busy: mode.busy };
      break;
    case "confirmDelete":
      view = confirmStale
        ? pdf !== null
          ? { kind: "has", pdf: { filename: pdf.filename, url: uploadSource().pdfContentUrl(pdf.id) } }
          : { kind: "none", gone }
        : { kind: "confirmDelete", filename: mode.filename, busy: mode.busy, failed: mode.failed };
      break;
    case "deleteEntry":
      view = { kind: "deleteEntry", busy: mode.busy, failed: mode.failed };
      break;
  }

  const control: MyPdfControl = {
    view,
    manual,
    onStartReplace: () => {
      setGone(false);
      setMode({ kind: "form", file: null, picked: null, declared: false, noSpaceMb: null });
    },
    onPick: (file) => {
      setMode((current) =>
        current.kind === "form" ? { ...current, file, picked: { name: file.name, problem: pickProblem(file) }, noSpaceMb: null } : current,
      );
    },
    onRepick: () => setMode((current) => (current.kind === "form" ? { ...current, file: null, picked: null, noSpaceMb: null } : current)),
    onDeclared: (checked) => setMode((current) => (current.kind === "form" ? { ...current, declared: checked } : current)),
    onUpload: () => uploadFromForm(mode, (file, declaration) => void upload(file, declaration)),
    onCancelForm: () => setMode({ kind: "idle" }),
    onCancelUpload: () => {
      if (mode.kind !== "uploading" || mode.identifying) return;
      abort.current?.abort();
      abort.current = null;
      setMode({ kind: "form", file: mode.file, picked: { name: mode.file.name, problem: null }, declared: mode.declared, noSpaceMb: null });
    },
    onRetry: () => {
      // 「沒有上傳成功」只會在勾了聲明送出之後出現；沒勾就不動（審查 Haiku L1：不讓 sendPaperUpload 丟出沒人接的例外）。
      if (mode.kind !== "failed" || !mode.declared) return;
      decline(mode.itemId);
      // 重試用同一份 PDF 與同一個勾選（勾選框做的選擇；畫面上那一格還是勾著的）。
      void upload(mode.file, formDeclaration(mode));
    },
    onCancelFailed: () => {
      if (mode.kind !== "failed") return;
      decline(mode.itemId);
      setMode({ kind: "form", file: mode.file, picked: { name: mode.file.name, problem: null }, declared: mode.declared, noSpaceMb: null });
    },
    onKeep: () => {
      if (mode.kind !== "mismatch" || mode.busy) return;
      const { file, declared, itemId, pdfTitle } = mode;
      setMode({ ...mode, busy: true });
      void (async () => {
        const result = await write<{ data: unknown }, { status: UploadStatus }>({
          write: async (expected) => toWrite(await uploadSource().placeOnPaper(itemId, expected)),
          apply: ({ data }) => data as { status: UploadStatus },
        });
        if (result === null) {
          setMode({ kind: "mismatch", file, declared, itemId, pdfTitle, busy: false });
        } else if (result.status === "over_quota") {
          await showNoSpace(file, declared);
        } else if (result.status === "matched" || result.status === "duplicate") {
          placed();
          await reload();
          setMode({ kind: "idle" });
        } else {
          // 放上去之後變成「要換 PDF 嗎」之類還留在伺服器上的狀態：帶著那一項，重試、取消時「不加入」（第一輪修正 P2）。
          setMode({ kind: "failed", file, declared, itemId: DECLINABLE.includes(result.status) ? itemId : null });
        }
      })();
    },
    onOther: () => {
      if (mode.kind !== "mismatch" || mode.busy) return;
      // 「換一個 PDF」：原本傳的那一份不加入、PDF 刪掉，沒有復原；回到選 PDF 的樣子（State Patterns「8. 論文頁」）。
      decline(mode.itemId);
      setMode({ kind: "form", file: null, picked: null, declared: mode.declared, noSpaceMb: null });
    },
    onDelete: () => {
      if (pdf !== null) setMode({ kind: "confirmDelete", id: pdf.id, filename: pdf.filename, busy: false, failed: false });
    },
    onCancelDelete: () => setMode({ kind: "idle" }),
    onConfirmDelete: () => {
      if (mode.kind !== "confirmDelete" || mode.busy || confirmStale) return;
      const { id, filename } = mode;
      // 送出時先拿掉上一次的「沒有刪除成功」；又沒有成功再寫一次，報讀器才會再唸。
      setMode({ kind: "confirmDelete", id, filename, busy: true, failed: false });
      void (async () => {
        const result = await sendDelete(write, (expected) => uploadSource().deletePdf(id, expected));
        if (result === "failed" || result === "unchanged") {
          setMode({ kind: "confirmDelete", id, filename, busy: false, failed: result === "failed" });
          return;
        }
        setDeletedId(id);
        // 已經不見了的不是這一頁刪的：不寫「已刪除 PDF」（之前刪過另一份時留著的那一行也拿掉）。
        setGone(result === "deleted");
        setMode({ kind: "idle" });
        void queryClient.invalidateQueries({ queryKey: ["upload-storage"] });
        await reload();
      })();
    },
    onDeleteEntry: () => setMode({ kind: "deleteEntry", busy: false, failed: false }),
    onCancelDeleteEntry: () => setMode({ kind: "idle" }),
    onConfirmDeleteEntry: () => {
      if (mode.kind !== "deleteEntry" || mode.busy) return;
      setMode({ kind: "deleteEntry", busy: true, failed: false });
      void (async () => {
        const result = await sendDelete(write, (expected) => uploadSource().deleteManualEntry(paperId, expected));
        if (result === "failed" || result === "unchanged") {
          setMode({ kind: "deleteEntry", busy: false, failed: result === "failed" });
          return;
        }
        await navigate({ to: "/library", replace: true });
        forgetDeletedEntry(queryClient, paperId);
      })();
    },
  };
  return { control, pdfShown: pdf !== null || (mode.kind === "confirmDelete" && !confirmStale) };
}
