// 成員版全站共用的上傳狀態（Story 6.8 建骨架，6.9、6.11 接著用；ADR-0013「不加入」第 2 點、Kevin 2026-12-19 決定 7）：
// - 這一頁正在傳的 PDF（離開上傳頁、在站內換頁也繼續傳，回來還在；重新整理或關掉分頁就沒了，已經傳完的由後端繼續處理）。
// - 還沒送出的「不加入」（6.9；ADR-0013「不加入」決定 B）：按了不送，離開上傳頁時才送（站內換頁 sendPendingDeclines、
//   關頁／重新整理／連到站外 pagehide 的 keepalive）。等確認的篇數全站只有一個算法：awaitingAfterDeclines。
// - 從首頁帶過來的已選 PDF（6.11 用；到上傳頁停在「已選 N 個 PDF」，不自己開始上傳）。記下是哪一位帶的，拿的時候比對。
// 不接受、已取消、空間不夠的列沒有進系統，只在當下這一頁列出來（EXPERIENCE.md 畫面 14）：上傳頁進出時拿掉（dropPageOnlyRows）。
// 只放在記憶體裡（這個模組的變數），不寫 localStorage、sessionStorage、IndexedDB（決定 7）。只有成員版的路由 import 它。
import { datasource } from "../datasource";
import { declineBatches } from "../datasource/decline-batches";
import type { SendResult, UploadSource } from "../datasource/types";
import { MAX_FILE_BYTES } from "../pages/upload-rows";

/** 一份這一頁選的 PDF（還沒進系統、或剛收下）。 */
export interface LocalRow {
  key: string;
  filename: string;
  /** 還在等、正在傳、傳完了、按了取消、不接受（不是 PDF、超過 50 MB）、收檔時空間不夠、後端不收（其他原因）。 */
  state: "queued" | "uploading" | "sent" | "cancelled" | "notPdf" | "tooLarge" | "overQuota" | "failed";
  percent: number;
  /** 收下之後的項目 ID（之後照後端的狀態顯示）。 */
  itemId: string | null;
  /** 哪一批（建好批次之前是 null）。 */
  batchId: string | null;
}

/** 一筆「不加入」：`sending` 正在用一般的請求送；`sentAt` 送到的時間（之後讀到的等確認篇數已經不含它）。 */
export interface DeclineEntry {
  readonly sending: boolean;
  readonly sentAt: number | null;
}

export interface UploadShared {
  memberId: string | null;
  rows: readonly LocalRow[];
  /** 上傳中斷（網路）的批次：已傳完的繼續處理，剩下的等「繼續上傳」；每一批各自記，別批照樣傳。 */
  paused: ReadonlySet<string>;
  /** 收檔時伺服器說登入過期（401）或換了人（409）：整個佇列停下，交給上傳頁照全站做法處理。 */
  stopped: "signedOut" | "memberChanged" | null;
  /**
   * 按了「不加入」的（項目 ID → 送出的狀態）：還沒送、正在送、送到了（`sentAt`：伺服器回了、或 pagehide 用 keepalive 送出的時間）。
   * 都是 `memberId` 這一位按的；換人、登出、重新整理就沒了。等確認篇數怎麼扣見 awaitingAfterDeclines。
   */
  pendingDeclines: ReadonlyMap<string, DeclineEntry>;
  /** 從首頁帶過來、還沒交給上傳頁的 PDF（6.11 用），和帶的是哪一位。 */
  carried: { memberId: string; files: readonly File[] } | null;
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

/**
 * 這份選擇是不是勾選框做出來的（論文頁的「換成我自己下載的版本」用，Story 6.10：送出前檢查，不是就不送）。
 * 只看是不是 `declarationFromCheckbox` 做的，不看勾了沒有。
 */
export function isCheckboxDeclaration(declaration: Declaration): boolean {
  return madeByCheckbox.has(declaration);
}

/** 同時傳幾份（設計稿「上傳中」那一張同時有 4 份在走百分比）。 */
const PARALLEL = 4;

interface Job {
  key: string;
  file: File;
  batchId: string;
  running: boolean;
  controller: AbortController | null;
  /** 收下這一份之後叫（上傳頁重讀清單）。 */
  onSent: () => void;
}

const EMPTY: UploadShared = { memberId: null, rows: [], paused: new Set(), stopped: null, pendingDeclines: new Map(), carried: null };
let state: UploadShared = EMPTY;
let jobs: Job[] = [];
/** 建批次期間（還沒有批次）的列：key → 那一份 PDF。這段期間按了「取消」，交還給上傳頁從已選的拿掉（建批失敗後重按「開始」不會再送）。 */
const unbatched = new Map<string, File>();
let nextKey = 0;
const listeners = new Set<() => void>();
/** 讀快取的「我是誰」（成員版外框掛上時給；沒給的時候，例如單元測試，不擋）。 */
let readCachedMember: (() => string | undefined) | null = null;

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
  unbatched.clear();
  set({ ...EMPTY, memberId, pendingDeclines: new Map() });
}

/**
 * 換了人（或登出：`null`）：上一位還在傳的全部中止，畫面上的列、不加入、帶過來的 PDF 都不留。上一位還沒送出的「不加入」
 * 丟掉、不送（不能用新的人的身分送；伺服器上那幾篇還在等上一位確認，ADR-0013「不加入」第 6 點；PR 6 決定紀錄）。
 * 佇列因為 401、409 停下過的，同一位再登入也從頭來。
 */
export function switchUploadsTo(memberId: string | null): void {
  if (state.memberId !== memberId || state.stopped !== null) clear(memberId);
}

/** 首頁把拖進來的 PDF 帶到上傳頁（6.11）：記下是哪一位帶的。 */
export function carryFiles(memberId: string, files: readonly File[]): void {
  set({ carried: { memberId, files: [...files] } });
}

/**
 * 拖進來的東西裡的檔案：資料夾一層一層打開（看不到的檔，名字以 . 開頭的，不算）。
 * 上傳頁的上傳區與首頁的上傳區（Story 6.11，拖上去帶到上傳頁）共用。
 */
export async function droppedFiles(transfer: DataTransfer): Promise<File[]> {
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

/** 帶過來、還沒拿走的 PDF（只看不拿；上傳頁第一次畫的時候用）：不是這一位帶的回 null。 */
export function peekCarriedFiles(memberId: string): readonly File[] | null {
  const carried = state.carried;
  return carried !== null && carried.memberId === memberId ? carried.files : null;
}

/** 上傳頁拿走帶過來的 PDF（拿了就清掉；掛上之後在 effect 裡叫）；不是這一位帶的就丟掉、回 null。 */
export function takeCarriedFiles(memberId: string): readonly File[] | null {
  const carried = peekCarriedFiles(memberId);
  if (state.carried !== null) set({ carried: null });
  return carried;
}

/** 還沒傳完的列（還在等的也算）。 */
export function unsent(row: LocalRow): boolean {
  return row.state === "queued" || row.state === "uploading";
}

/** 只在當下這一頁列出來的：沒有進系統的不接受、已取消、空間不夠（EXPERIENCE.md 畫面 14「離開再回來時不列」）。 */
export function pageOnly(row: LocalRow): boolean {
  return row.state === "cancelled" || row.state === "notPdf" || row.state === "tooLarge" || row.state === "overQuota";
}

/** 上傳頁進出時叫：只在當下這一頁的列拿掉。 */
export function dropPageOnlyRows(): void {
  if (state.rows.some(pageOnly)) set({ rows: state.rows.filter((row) => !pageOnly(row)) });
}

/** 選的檔案是不是 PDF：看副檔名或類型（後端另外檢查開頭是不是 `%PDF-`）。 */
export function looksLikePdf(file: { name: string; type: string }): boolean {
  return file.type === "application/pdf" || /\.pdf$/i.test(file.name);
}

/** `stale`：建批次的期間這個分頁已經換了人（本地換人，不用再叫換人流程）。 */
export type StartResult = "started" | "nothing" | "signedOut" | "memberChanged" | "failed" | "stale";

/**
 * 開始上傳（「開始」唯一的入口）：不接受的先列出來，其餘建一批再一份一份傳。
 * `declaration` 一定要是勾選框做出來的；不是就什麼都不送、丟例外。`onSent`：每收下一份叫一次（重讀清單）。
 * 建批次的期間按了「取消」的，批次回來時跳過。批次沒有建成（斷線、伺服器錯誤、401、409）：這一次加的列都拿掉，
 * 選的 PDF 留在上傳頁的第一段（建批次期間取消的，cancelUpload 已經交還給上傳頁拿掉），可以再按「開始」。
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
    return { key: `local-${String(nextKey)}`, filename: file.name, state: rejected ?? "queued", percent: 0, itemId: null, batchId: null };
  });
  set({ rows: [...state.rows, ...added] });
  const accepted = added.flatMap((row, index) => (row.state === "queued" ? [{ key: row.key, file: files[index] as File }] : []));
  if (accepted.length === 0) return "nothing";
  for (const { key, file } of accepted) unbatched.set(key, file);
  let result: StartResult;
  try {
    const batch = await source()
      .createBatch({ declared: declaration.declared, share_out_of_scope: declaration.share, file_count: accepted.length }, memberId)
      .finally(() => {
        for (const { key } of accepted) unbatched.delete(key);
      });
    if (state.memberId !== memberId) return "stale";
    if (batch.kind === "done") {
      const keep = accepted.filter(({ key }) => rowOf(key)?.state === "queued");
      const keys = new Set(keep.map(({ key }) => key));
      set({ rows: state.rows.map((row) => (keys.has(row.key) ? { ...row, batchId: batch.data.id } : row)) });
      jobs.push(...keep.map(({ key, file }) => ({ key, file, batchId: batch.data.id, running: false, controller: null, onSent })));
      pump();
      return "started";
    }
    result = batch.kind;
  } catch {
    result = "failed";
  }
  if (state.memberId === memberId) {
    const keys = new Set(added.map(({ key }) => key));
    set({ rows: state.rows.filter((row) => !keys.has(row.key)) });
  }
  return result;
}

/** 上傳中斷之後「繼續上傳」：停住的批次照原本那一批再傳。 */
export function continueUpload(memberId: string): void {
  if (state.memberId !== memberId) return;
  set({ paused: new Set() });
  pump();
}

/**
 * 「取消」：只能取消還沒傳完的（建批次的期間也可以）；取消後那一列是「已取消」，空出來的名額接著傳下一份。
 * 建批次期間取消的回那一份 PDF（上傳頁從已選的拿掉）；其他時候回 null。
 */
export function cancelUpload(key: string): File | null {
  const row = rowOf(key);
  if (row === undefined || !unsent(row)) return null;
  const file = unbatched.get(key) ?? null;
  unbatched.delete(key);
  const job = jobs.find((candidate) => candidate.key === key);
  jobs = jobs.filter((candidate) => candidate !== job);
  job?.controller?.abort();
  updateRow(key, { state: "cancelled" });
  pump();
  return file;
}

/**
 * 換人途中：快取的「我是誰」不是這一位（暫時沒有也算；換人流程清快取之後、寫回新的人之前，畫面會先重畫一次）。
 * 全站只有這一個判斷：各頁的 `paused`（routes/member.tsx 的 useMemberSwapPending）和這裡發收檔前的檢查都用它。
 */
export function memberSwapInProgress(cachedMemberId: string | undefined, memberId: string): boolean {
  return cachedMemberId !== memberId;
}

/** 成員版外框掛上時叫：之後每次發收檔前都用它看是不是換人途中。 */
export function watchCachedMember(read: () => string | undefined): void {
  readCachedMember = read;
}

/** 換人途中擋下的收檔：快取的「我是誰」回到這一位時接著送（外框叫；換成別人時 switchUploadsTo 會整個清掉）。 */
export function resumeUploads(memberId: string): void {
  if (state.memberId === memberId) pump();
}

// 共用的上傳排程（建批回來、收完一份、取消、繼續上傳都經過這裡）：每次發收檔前看換人狀態，換人途中不發新的。
function pump(): void {
  const memberId = state.memberId;
  if (memberId === null || state.stopped !== null) return;
  if (readCachedMember !== null && memberSwapInProgress(readCachedMember(), memberId)) return;
  const running = jobs.filter((job) => job.running).length;
  const waiting = jobs.filter((job) => !job.running && !state.paused.has(job.batchId));
  for (const job of waiting.slice(0, Math.max(0, PARALLEL - running))) void send(job, memberId);
}

/** 收檔回 401、409：還在傳的中止、回到還沒傳，不再送下一份（之後由上傳頁回登入頁或走換人流程）。 */
function stop(reason: "signedOut" | "memberChanged"): void {
  for (const job of jobs) job.controller?.abort();
  set({ stopped: reason, rows: state.rows.map((row) => (row.state === "uploading" ? { ...row, state: "queued", percent: 0 } : row)) });
}

async function send(job: Job, memberId: string): Promise<void> {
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
  // 換了人、已經取消或佇列已經停下：這一份不再算。
  if (state.memberId !== memberId || !jobs.includes(job) || state.stopped !== null) return;
  if (result.kind === "signedOut" || result.kind === "memberChanged") {
    updateRow(job.key, { state: "queued", percent: 0 });
    stop(result.kind);
    return;
  }
  if (result.kind === "network") {
    // 網路中斷：這一份回到還沒傳，同一批的其他份傳完手上那一份也停下，等「繼續上傳」；別批照樣傳。
    set({ paused: new Set(state.paused).add(job.batchId) });
    updateRow(job.key, { state: "queued", percent: 0 });
    pump();
    return;
  }
  jobs = jobs.filter((candidate) => candidate !== job);
  if (result.kind === "done") {
    updateRow(job.key, { state: "sent", percent: 100, itemId: result.item.id });
    job.onSent();
  } else if (result.kind === "failed" && result.code === "upload_not_pdf") {
    updateRow(job.key, { state: "notPdf" });
  } else if (result.kind === "failed" && result.code === "upload_too_large") {
    updateRow(job.key, { state: "tooLarge" });
  } else if (result.kind === "failed" && result.code === "upload_quota_exceeded") {
    updateRow(job.key, { state: "overQuota" });
  } else if (result.kind === "aborted") {
    updateRow(job.key, { state: "cancelled" });
  } else {
    updateRow(job.key, { state: "failed" });
  }
  pump();
}


// --- 「不加入」（Story 6.9；ADR-0013「不加入」決定 B） -------------------------------------------------------------

/**
 * 等確認的篇數（全站只有這一個算法）：伺服器的 `awaiting_confirmation` 先扣掉還沒送出的「不加入」。送到了的（`sentAt`），
 * 只在伺服器的數字是送到之前讀的（`readAt` 比較早）時才扣：之後讀到的已經不含它，不會扣兩次。
 * 上傳頁「要你確認的」標題旁、我的文獻庫上方（6.11）都經 routes/upload-queries.ts 的 useAwaitingConfirmation 用它。
 */
export function awaitingAfterDeclines(serverCount: number, readAt: number, pending: ReadonlyMap<string, DeclineEntry>): number {
  const counted = [...pending.values()].filter((entry) => declineApplies(entry, readAt)).length;
  return Math.max(0, serverCount - counted);
}

/**
 * 伺服器的資料（`readAt` 讀到的時間）要不要再套上這一筆「不加入」：還沒送到的一律套；送到了的只套在送到之前讀的資料上
 * （之後讀的以伺服器為準：真的不加入了就是 declined；keepalive 沒送到就還在等確認，照樣能再處理）。
 * 等確認篇數、表格那一列、第三段那一張都照這一條。
 */
export function declineApplies(entry: DeclineEntry | undefined, readAt: number): boolean {
  return entry !== undefined && (entry.sentAt === null || readAt < entry.sentAt);
}

/** 這一位按的「不加入」（換人那一刻共用狀態還是上一位的：回空的）。 */
export function pendingDeclinesOf(shared: UploadShared, memberId: string): ReadonlyMap<string, DeclineEntry> {
  return shared.memberId === memberId ? shared.pendingDeclines : EMPTY.pendingDeclines;
}

/** 還能「復原」的：還沒送、也不在送。 */
export function undoable(entry: DeclineEntry | undefined): boolean {
  return entry !== undefined && !entry.sending && entry.sentAt === null;
}

function setDeclines(change: (pending: Map<string, DeclineEntry>) => void): void {
  const pending = new Map(state.pendingDeclines);
  change(pending);
  set({ pendingDeclines: pending });
}

/**
 * 按「不加入」：不送請求，只記下來（離開上傳頁時才送）。第一次按的時候掛上 pagehide。
 * 已經記成送到了（`sentAt`）的那一筆又按得到，表示之後讀到的伺服器資料還是要手填書目（keepalive 沒送到、或重讀比它先到）：
 * 換成新的一筆「還沒送」，照樣能復原、離開時再送（PR 6 第一輪修正 I1）。還沒送、在送的那一筆不重記。
 */
export function declineLater(memberId: string, itemId: string): void {
  if (state.memberId !== memberId) return;
  const entry = state.pendingDeclines.get(itemId);
  if (entry !== undefined && entry.sentAt === null) return;
  listenForPageHide();
  setDeclines((pending) => pending.set(itemId, { sending: false, sentAt: null }));
}

/** 「復原」：拿掉還沒送出的那一筆（在送的、送了的不能復原）。已經填的內容在上傳頁，不在這裡。 */
export function undoDecline(memberId: string, itemId: string): void {
  if (state.memberId !== memberId || !undoable(state.pendingDeclines.get(itemId))) return;
  setDeclines((pending) => pending.delete(itemId));
}

/** 換人途中（快取的「我是誰」不是按「不加入」的那一位）：不送，丟掉（不能用別人的身分送）。 */
function declinesBlocked(memberId: string): boolean {
  return readCachedMember !== null && memberSwapInProgress(readCachedMember(), memberId);
}

/**
 * 站內離開上傳頁（上傳頁卸下、登出之前）：用一般的請求送還沒送的「不加入」（每批最多 200 項），等它回來記下送到的時間，再 `afterSent`（重讀
 * 等確認篇數）；這段期間等確認篇數照樣扣掉它們（ADR-0013 第 3 點）。帶按的那一位的預期成員（ADR-0055），不是路由現在的人。
 * 沒有送成（斷線、伺服器錯誤、401、409）就拿掉：伺服器上那幾篇還在等確認，回來可以再按一次（第 6 點）。換人途中不送、拿掉。
 */
export async function sendPendingDeclines(afterSent: (memberId: string) => Promise<unknown>): Promise<void> {
  const memberId = state.memberId;
  const ids = [...state.pendingDeclines].filter(([, entry]) => undoable(entry)).map(([id]) => id);
  if (memberId === null || ids.length === 0) return;
  if (declinesBlocked(memberId)) {
    setDeclines((pending) => ids.forEach((id) => pending.delete(id)));
    return;
  }
  setDeclines((pending) => ids.forEach((id) => pending.set(id, { sending: true, sentAt: null })));
  // 一次最多 200 項（後端的上限；關頁時同一個分批）：每一批各自記結果，送到的記時間、沒送成的拿掉。
  const sent = await Promise.all(
    declineBatches(ids).map(async (batch) => {
      const result = await source()
        .decline(batch, memberId)
        .catch(() => null);
      if (state.memberId !== memberId) return false;
      const done = result?.kind === "done";
      const sentAt = Date.now();
      setDeclines((pending) =>
        batch.forEach((id) => {
          if (!pending.get(id)?.sending) return;
          if (done) pending.set(id, { sending: false, sentAt });
          else pending.delete(id);
        }),
      );
      return done;
    }),
  );
  // 全部批次都回來之後，有任何一批送到才重讀等確認篇數（只重讀一次）。
  if (state.memberId === memberId && sent.some(Boolean)) await afterSent(memberId).catch(() => undefined);
}

/**
 * 關掉分頁、重新整理、連到站外（pagehide 叫；單元測試直接叫）：還沒送到的（含正在送的，那一個請求關頁時可能被中止）一律用
 * keepalive 再送一次（同一份清單重送結果一樣），記成送到了，不能再復原。從上一頁快取還原時上傳頁重讀這一批的狀態。
 */
export function sendDeclinesOnPageHide(): void {
  const memberId = state.memberId;
  const ids = [...state.pendingDeclines].filter(([, entry]) => entry.sentAt === null).map(([id]) => id);
  if (memberId === null || ids.length === 0) return;
  if (declinesBlocked(memberId)) {
    setDeclines((pending) => ids.forEach((id) => pending.delete(id)));
    return;
  }
  source().declineOnLeave(ids, memberId);
  const sentAt = Date.now();
  setDeclines((pending) => ids.forEach((id) => pending.set(id, { sending: false, sentAt })));
}

let pageHideListened = false;
// 不用 unload（新版的 Chrome 不執行，也會讓頁面進不了上一頁快取）。
function listenForPageHide(): void {
  if (pageHideListened || typeof window === "undefined") return;
  pageHideListened = true;
  window.addEventListener("pagehide", sendDeclinesOnPageHide);
}

/** 測試用：回到一開始（沒有人、沒有列、沒有讀快取的函式）。 */
export function resetUploadsForTest(): void {
  clear(null);
  readCachedMember = null;
}
