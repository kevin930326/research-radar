// 成員版全站共用的上傳狀態（Story 6.8 建骨架，6.9、6.11 接著用；ADR-0013「不加入」第 2 點、Kevin 2026-12-19 決定 7）：
// - 這一頁正在傳的 PDF（離開上傳頁、在站內換頁也繼續傳，回來還在；重新整理或關掉分頁就沒了，已經傳完的由後端繼續處理）。
// - 還沒送出的「不加入」（6.9 用；導覽列、上傳頁、我的文獻庫上方的等確認篇數都要先扣掉）。
// - 從首頁帶過來的已選 PDF（6.11 用；到上傳頁停在「已選 N 個 PDF」，不自己開始上傳）。
// 只放在記憶體裡（這個模組的變數），不寫 localStorage、sessionStorage、IndexedDB（決定 7）。只有成員版的路由 import 它。
import { datasource } from "../datasource";
import type { SendResult, UploadSource } from "../datasource/types";
import { MAX_FILE_BYTES } from "../pages/upload-rows";

/** 一份這一頁選的 PDF（還沒進系統、或剛收下）。 */
export interface LocalRow {
  key: string;
  filename: string;
  /** 還在等、正在傳、傳完了、按了取消、不接受（不是 PDF、超過 50 MB）、後端不收（其他原因）。 */
  state: "queued" | "uploading" | "sent" | "cancelled" | "notPdf" | "tooLarge" | "failed";
  percent: number;
  /** 收下之後的項目 ID（之後照後端的狀態顯示）。 */
  itemId: string | null;
}

export interface UploadShared {
  memberId: string | null;
  rows: readonly LocalRow[];
  /** 上傳中斷（網路）：已傳完的繼續處理，剩下的等「繼續上傳」。 */
  interrupted: boolean;
  /** 還沒送出的「不加入」（項目 ID；6.9 用）。 */
  pendingDeclines: ReadonlySet<string>;
  /** 從首頁帶過來、還沒交給上傳頁的 PDF（6.11 用）。 */
  carried: readonly File[] | null;
}

/**
 * 下載聲明的選擇：只能由上傳頁的勾選框做出來（`declarationFromCheckbox`），開始上傳時檢查是不是那裡做的（紅線：
 * 沒勾聲明的 PDF 不能被當成勾了聲明保存；首頁帶過來的 PDF 也一定要在上傳頁看過勾選框、按了「開始」才傳）。
 */
export interface Declaration {
  readonly declared: boolean;
  readonly share: boolean;
}
const madeByCheckbox = new WeakSet<Declaration>();

/** 上傳頁的勾選框做出的選擇。勾了下載聲明就沒有分享（畫面 14、ADR-0013「兩個旗標的關係」）。 */
export function declarationFromCheckbox(declaredChecked: boolean, shareChecked: boolean): Declaration {
  const declaration = Object.freeze({ declared: declaredChecked, share: !declaredChecked && shareChecked });
  madeByCheckbox.add(declaration);
  return declaration;
}

/** 同時傳幾份（設計稿「上傳中」那一張同時有 4 份在走百分比）。 */
const PARALLEL = 4;

interface Job {
  key: string;
  file: File;
  batchId: string;
  running: boolean;
  controller: AbortController | null;
}

const EMPTY: UploadShared = { memberId: null, rows: [], interrupted: false, pendingDeclines: new Set(), carried: null };
let state: UploadShared = EMPTY;
let jobs: Job[] = [];
let nextKey = 0;
const listeners = new Set<() => void>();

function set(change: Partial<UploadShared>): void {
  state = { ...state, ...change };
  for (const listener of listeners) listener();
}

function updateRow(key: string, change: Partial<LocalRow>): void {
  set({ rows: state.rows.map((row) => (row.key === key ? { ...row, ...change } : row)) });
}

function rowOf(key: string): LocalRow | undefined {
  return state.rows.find((row) => row.key === key);
}

export function subscribeUploads(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function uploadSnapshot(): UploadShared {
  return state;
}

function source(): UploadSource {
  const uploads = datasource.uploads;
  if (uploads === null) throw new Error("uploads are only available in the member build");
  return uploads;
}

function clear(memberId: string | null): void {
  for (const job of jobs) job.controller?.abort();
  jobs = [];
  set({ ...EMPTY, memberId, pendingDeclines: new Set() });
}

/** 換了人：上一位還在傳的全部中止，畫面上的列、不加入、帶過來的 PDF 都不留。 */
export function switchUploadsTo(memberId: string): void {
  if (state.memberId !== memberId) clear(memberId);
}

/** 首頁把拖進來的 PDF 帶到上傳頁（6.11）。 */
export function carryFiles(files: readonly File[]): void {
  set({ carried: [...files] });
}

/** 上傳頁拿走帶過來的 PDF（拿了就清掉）。 */
export function takeCarriedFiles(): readonly File[] | null {
  const carried = state.carried;
  if (carried !== null) set({ carried: null });
  return carried;
}

/** 還沒傳完的列（還在等的也算）。 */
export function unsent(row: LocalRow): boolean {
  return row.state === "queued" || row.state === "uploading";
}

/** 選的檔案是不是 PDF：看副檔名或類型（後端另外檢查開頭是不是 `%PDF-`）。 */
export function looksLikePdf(file: { name: string; type: string }): boolean {
  return file.type === "application/pdf" || /\.pdf$/i.test(file.name);
}

export type StartResult = "started" | "nothing" | "signedOut" | "memberChanged" | "failed";

/**
 * 開始上傳（「開始」唯一的入口）：不接受的先列出來，其餘建一批再一份一份傳。
 * `declaration` 一定要是勾選框做出來的；不是就什麼都不送、丟例外。`onSent`：每收下一份叫一次（重讀清單）。
 */
export async function startUpload(
  memberId: string,
  files: readonly File[],
  declaration: Declaration,
  onSent: () => void,
): Promise<StartResult> {
  if (!madeByCheckbox.has(declaration)) throw new Error("upload: the declaration must come from the checkbox on the upload page");
  switchUploadsTo(memberId);
  const added = files.map((file): LocalRow => {
    nextKey += 1;
    const rejected = !looksLikePdf(file) ? "notPdf" : file.size > MAX_FILE_BYTES ? "tooLarge" : null;
    return { key: `local-${String(nextKey)}`, filename: file.name, state: rejected ?? "queued", percent: 0, itemId: null };
  });
  set({ rows: [...state.rows, ...added], interrupted: false });
  const accepted = added.flatMap((row, index) => (row.state === "queued" ? [{ key: row.key, file: files[index] as File }] : []));
  if (accepted.length === 0) return "nothing";
  let result: StartResult;
  try {
    const batch = await source().createBatch(
      { declared: declaration.declared, share_out_of_scope: declaration.share, file_count: accepted.length },
      memberId,
    );
    if (state.memberId !== memberId) return "memberChanged";
    if (batch.kind === "done") {
      jobs.push(...accepted.map(({ key, file }) => ({ key, file, batchId: batch.data.id, running: false, controller: null })));
      pump(memberId, onSent);
      return "started";
    }
    result = batch.kind;
  } catch {
    result = "failed";
  }
  if (state.memberId === memberId) {
    const keys = new Set(accepted.map(({ key }) => key));
    set({ rows: state.rows.map((row) => (keys.has(row.key) ? { ...row, state: "failed" } : row)) });
  }
  return result;
}

/** 上傳中斷之後「繼續上傳」：還沒傳完的照原本那一批再傳。 */
export function continueUpload(memberId: string, onSent: () => void): void {
  if (state.memberId !== memberId) return;
  set({ interrupted: false });
  pump(memberId, onSent);
}

/** 「取消」：只能取消還沒傳完的；取消後那一列是「已取消」。 */
export function cancelUpload(key: string): void {
  const job = jobs.find((candidate) => candidate.key === key);
  if (job === undefined) return;
  jobs = jobs.filter((candidate) => candidate !== job);
  job.controller?.abort();
  updateRow(key, { state: "cancelled" });
}

function pump(memberId: string, onSent: () => void): void {
  if (state.interrupted) return;
  const running = jobs.filter((job) => job.running).length;
  const waiting = jobs.filter((job) => !job.running);
  for (const job of waiting.slice(0, Math.max(0, PARALLEL - running))) void send(job, memberId, onSent);
}

async function send(job: Job, memberId: string, onSent: () => void): Promise<void> {
  job.running = true;
  job.controller = new AbortController();
  updateRow(job.key, { state: "uploading", percent: 0 });
  const result: SendResult = await source().sendFile(job.batchId, job.file, rowOf(job.key)?.filename ?? job.file.name, {
    expectedMemberId: memberId,
    onProgress: (percent) => {
      if (jobs.includes(job)) updateRow(job.key, { percent });
    },
    signal: job.controller.signal,
  });
  job.running = false;
  job.controller = null;
  // 換了人或已經取消：這一份不再算。
  if (state.memberId !== memberId || !jobs.includes(job)) return;
  if (result.kind === "network") {
    // 網路中斷：這一份回到還沒傳，其他的傳完手上那一份也停下，等「繼續上傳」。
    set({ interrupted: true });
    updateRow(job.key, { state: "queued", percent: 0 });
    return;
  }
  jobs = jobs.filter((candidate) => candidate !== job);
  if (result.kind === "done") {
    updateRow(job.key, { state: "sent", percent: 100, itemId: result.item.id });
    onSent();
  } else if (result.kind === "failed" && result.code === "upload_not_pdf") {
    updateRow(job.key, { state: "notPdf" });
  } else if (result.kind === "failed" && result.code === "upload_too_large") {
    updateRow(job.key, { state: "tooLarge" });
  } else if (result.kind === "aborted") {
    updateRow(job.key, { state: "cancelled" });
  } else {
    updateRow(job.key, { state: "failed" });
  }
  pump(memberId, onSent);
}

/** 測試用：回到一開始（沒有人、沒有列）。 */
export function resetUploadsForTest(): void {
  clear(null);
}
