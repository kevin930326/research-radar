import { useQuery, useQueryClient, type Query } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type CSSProperties, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { NEW_TAB_NOTE_ID, NewTabNote } from "../components/ExternalArrow";
import { FilterSheet } from "../components/search/MobileFilters";
import { ErrorBar, More } from "../components/search/ListParts";
import { Meta, OpenFullText, RemoveText, RowTitle } from "../components/search/PaperRows";
import { FilterOption, NoticeIcon } from "../components/search/parts";
import { DESKTOP_QUERY } from "../hooks/use-close-across-breakpoint";
import { useDesktop } from "../hooks/use-desktop";
import type { LibraryFilters, LibraryItem, LibraryRemoveRefusal } from "../datasource/types";
import type { AddedVia, StorageUsageResponse } from "../generated/model";
import { useLibraryChange, type LibraryAction } from "../routes/library-change";
import { clientConfigQuery, displayNamesQuery, libraryListKey, libraryListQuery } from "../routes/paper-queries";
import { uploadStorageQuery, useAwaitingConfirmation } from "../routes/upload-queries";
import { LIBRARY_VIAS, hasLibraryFilters, libraryFiltersKey } from "./library-filters";
import { externalUrl, formatCount, splitTemplate } from "./paper-format";
import { bytesParts, storageRatio } from "./upload-rows";

// 我的文獻庫（Story 3.17；EXPERIENCE.md 畫面 13、State Patterns「13. 我的文獻庫」；設計稿 docs/ux/reference/screens/library.html）。
// 標題、篇數、論文列（勾選框、標題、期刊 · 年份、「移出」＋「開啟全文」）、勾選後的選取列、再載入。
// 2026-11-20 第二版（EXPERIENCE.md「Kevin 的決定」第 86～91 項；設計稿 library.html 第二版）：每列自己有「開啟全文」（不用勾；
// 沒有 DOI 的沒有）；勾選框平常暗一階；選取列是「已選 N 篇」＋「開啟全文」＋「取消」；批次開啟的結果與說明桌機跟著選取列
// 黏在上緣，手機在底部選取列的正上方。
// Story 6.11 接上（AR-67「我的文獻庫」那幾列）：
// - 篩選：「全部／我上傳的／別人分享的／我自己加入的」一次選一個，「有我的 PDF」「追蹤範圍外」兩個獨立的開關；寫進網址
//   （library-filters.ts）。手機收成一個「篩選」按鈕，點開是滿版（找論文的外殼，選了立刻套用）。篩到 0 篇是「沒有符合的論文」＋
//   「清除篩選」，寫篇數的那一行不顯示；有篩選時寫篇數那一行後面多一個「清除篩選」（設計稿）。
// - 每列的標記：「● 有我的 PDF」（`has_my_pdf`）、「追蹤範圍外」（`in_scope` 是假）、「使用者輸入」（`is_manual_entry`）。
// - 有自己的 PDF 或手填書目的論文按「移出」不送出，在那一列下面寫原因與到論文頁的連結，再按一次收起來（兩種都符合時先刪 PDF）；
//   畫面以為可以移出、後端卻拒絕（例如別的分頁剛上傳了 PDF）時也寫同一句。
// - 清單上方「有 N 篇等你確認」（N＝useAwaitingConfirmation，全站只有一個算法），連到上傳頁第三段。
// - 右欄（手機：「上傳或匯入」在標題下面、儲存空間在頁面下方，照設計稿）：「上傳或匯入」、儲存空間「已用 N MB，上限 1.5 GB」
//   （數字只用 /me/storage，寫法是上傳頁同一個 bytesParts）、超過九成變金色＋「快滿了…」、「看有 PDF 的論文」（打開「有我的 PDF」；
//   已用空間是 0 時不放）。
// 每列第三行「AI 整理」不做（D1，Kevin 2026-11-20 決定）。
// - 一次列 client-config 的 library_page_size 篇（50）；「再載入 N 篇」「已顯示 n／N」，剩下不到一頁時寫實際的篇數，
//   全部列出來以後不顯示。目前顯示幾篇寫進網址（shown，AD-21）；換篩選回到只列一頁。
// - 勾選後：900px 以上，寫篇數的那一行原地換成選取列（黏在視窗上緣）；899px 以下選取列固定在畫面底部（寫篇數那一行照留著）。
//   「開啟全文」：一次最多 10 篇（超過時停用，旁邊「最多 10 篇」）；每篇開一個新分頁（DOI 連結），
//   沒有 DOI 的跳過（「N 篇沒有全文連結，已跳過」）；開了之後按鈕原地顯示「已開啟 N 篇」2 秒；
//   瀏覽器擋住新分頁時不顯示這一句，改在選取列下方列出連結。手機一次只能開一篇：在底部選取列上方列出連結。
//   瀏覽器擋住時列出的是還沒開出來的那幾篇（已經開了的不重複列）。
//   連結只開後端給的 DOI 連結（externalUrl 只收 http／https），不組學校代理或付費牆的網址。
// - 「移出」：那一列原地變成「已移出」＋「復原」，不跳確認；離開這一頁後消失（離開時丟掉文獻庫清單的快取）。
//   後端回 404（已經不在，例如另一個分頁移出了）時只顯示「已移出」、不給「復原」：這一次沒有真的移出，
//   復原會拿到別次移出的封存（ADR-0049 復原取最新一筆；審查 F3）。
// - 空的：「還沒有論文」＋三種加入方法各一行＋主要按鈕「上傳或匯入」；右欄只有儲存空間。
// - 載入中：論文列的骨架（右欄是骨架）；錯誤：「沒有載入成功」＋「重新整理」（照設計稿的字，列給 Kevin 決定）。
// - 任何一個 API 回 401：照登入過期處理（路由清快取、回登入頁）。已用空間的 401、409 不另外處理（清單的讀取同時會收到）。
// 頁面最外層把字級、行高、字距設成設計稿 .pp 的樣子，區塊只寫不一樣的地方。

/** 上一份清單（換鍵之前的查詢鍵）是不是同一位、同一組篩選讀的（libraryListKey 的最後一段；沒有篩選時那一段是成員 ID）。 */
function sameFilters(previousKey: readonly unknown[], memberId: string, filtersKey: string): boolean {
  return previousKey.at(-1) === (filtersKey === "" ? memberId : filtersKey);
}

/** 一次最多開幾篇全文（EXPERIENCE.md 畫面 13 第 4 點）。 */
export const MAX_OPEN = 10;
/** 「已開啟 N 篇」顯示多久（EXPERIENCE.md：按鈕原地顯示結果 2 秒）。 */
const FLASH_MS = 2000;

/** 900px 以上（動作列在上緣）或以下（固定在底部、原地列出連結）；寬度改變時重新渲染。只渲染看得到的那一個動作列。 */
function subscribeDesktop(onChange: () => void): () => void {
  const query = window.matchMedia(DESKTOP_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}
const isDesktop = () => window.matchMedia(DESKTOP_QUERY).matches;

interface LibraryPageProps {
  /** 網址上的「目前顯示幾篇」（按過「再載入」才有）。 */
  shown: number | undefined;
  onMore: (shown: number) => void;
  /** 網址上的篩選（Story 6.11）。 */
  filters?: LibraryFilters;
  /** 換篩選（寫進網址；回到只列一頁）。 */
  onFilters?: (filters: LibraryFilters) => void;
  onSignedOut: () => void;
  /** 這一頁認定的成員（路由的 context）：清單的讀取帶它當預期成員（ADR-0055）。 */
  memberId: string;
  /** 清單的讀取回 409 member_changed（另一個分頁換了人；ADR-0055）。 */
  onMemberChanged: () => void | Promise<void>;
  /** 換人進行中（路由還沒換成新的人）：清單先不讀，是骨架（審查 fix2 N1）。 */
  paused?: boolean;
}

type Note = { kind: "skipped"; count: number } | { kind: "blocked" | "mobile"; links: { id: string; title: string; url: string }[] };

/**
 * 開新分頁並看有沒有被瀏覽器擋住：先開空白分頁（被擋時回 null），切斷和這一頁的關係（opener）之後再前往連結。
 * 直接帶 noopener 開的話一律回 null，分不出有沒有被擋。回 false 表示被擋住了。
 */
function openTab(url: string): boolean {
  const tab = window.open("", "_blank");
  if (tab === null) return false;
  tab.opener = null;
  tab.location.replace(url);
  return true;
}

const NO_FILTERS: LibraryFilters = {};

export function LibraryPage({
  shown,
  onMore,
  filters = NO_FILTERS,
  onFilters = () => {},
  onSignedOut,
  memberId,
  onMemberChanged,
  paused = false,
}: LibraryPageProps) {
  const { t } = useTranslation("library");
  const { t: tc } = useTranslation("common");
  const queryClient = useQueryClient();
  const config = useQuery(clientConfigQuery);
  const names = useQuery(displayNamesQuery);
  const pageSize = config.data?.kind === "found" ? config.data.config.library_page_size : null;
  const limit = pageSize === null ? null : Math.max(shown ?? pageSize, pageSize);
  const filtersKey = libraryFiltersKey(filters);
  const list = useQuery({
    ...libraryListQuery(queryClient, limit ?? 0, memberId, filters),
    enabled: limit !== null && !paused,
    // 換篩選時不拿上一組篩選的清單先頂著（數字和列都不對）：只有「再載入」（同一組篩選）沿用上一份。
    placeholderData: (previous, previousQuery) =>
      previousQuery === undefined || sameFilters(previousQuery.queryKey, memberId, filtersKey) ? previous : undefined,
  });
  const storage = useQuery({ ...uploadStorageQuery(memberId), enabled: !paused });
  const awaiting = useAwaitingConfirmation(memberId);
  // 讀到過清單（這一頁掛上之後）：換篩選重讀的期間篩選列與右欄留著（手機的滿版篩選也不會被關掉），只有清單是骨架。
  // 第一次載入照設計稿「載入中」：沒有篩選列、右欄是骨架。
  const [hadList, setHadList] = useState(false);
  // 畫面算的當下就記（React 的「渲染時調整狀態」寫法），不另外用 effect 多畫一次。
  if (list.data?.kind === "found" && !hadList) setHadList(true);
  // 從有篩選換成沒有篩選（清除篩選、關掉最後一個）：回到的是真正空的文獻庫時篩選列不畫了，原本在篩選列（或手機滿版篩選）
  // 上的焦點會掉到頁首；「空的」畫出來時把焦點交給主要按鈕「上傳或匯入」（審查 U4）。
  const [lastFilters, setLastFilters] = useState(filtersKey);
  const [unfiltered, setUnfiltered] = useState(false);
  if (lastFilters !== filtersKey) {
    setLastFilters(filtersKey);
    setUnfiltered(filtersKey === "" && lastFilters !== "");
  }
  // 移出被拒的原因（那一列下面那一句；Story 6.11）：論文 ID → 原因。再按一次「移出」收起來。
  const [refusals, setRefusals] = useState<ReadonlyMap<string, LibraryRemoveRefusal>>(new Map());
  const onRefused = useCallback((reason: LibraryRemoveRefusal, paperId: string) => {
    setRefusals((current) => new Map(current).set(paperId, reason));
  }, []);
  // 移出、復原帶「這份清單是用誰的身分讀的」（ADR-0055）。
  const change = useLibraryChange(list.data?.kind === "found" ? list.data.readAs : undefined, { onRefused });
  const desktop = useSyncExternalStore(subscribeDesktop, isDesktop, () => true);

  // 離開這一頁就丟掉清單的快取：再回來時重讀，移出的那幾篇不再出現（State Patterns「離開頁面後消失」）。
  useEffect(() => () => queryClient.removeQueries({ queryKey: ["library"] }), [queryClient]);

  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  // 移出了的（值是能不能復原：這一次真的移出了才能）。
  const [gone, setGone] = useState<ReadonlyMap<string, boolean>>(new Map());
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  // 送出中的那幾篇、目前移出了的那幾篇，同步記一份（審查 G7）：同一次畫面裡連按兩下時，第二下還看不到 busy／gone 的
  // 新狀態，靠這兩份擋掉第二次送出，也不讓篇數多扣或多加。
  const sending = useRef(new Set<string>());
  const goneNow = useRef(new Set<string>());
  // 篇數＝API 的 total 加上「讀到清單之後」在同一組篩選移出（−1）與復原（+1）的篇數；更早的已經算在 total 裡。
  // 別組篩選的清單不知道有沒有那一篇，只在讀到的列裡有那一篇時加減：移出、復原之後把別組的快取丟掉（切過去時重讀；
  // 審查 T1）；送出途中換到的那一組重讀失敗、留著舊清單時，列寫「已移出」，篇數也要跟著扣（審查 U1）。
  const [changes, setChanges] = useState<{ at: number; delta: number; filters: string; id: string }[]>([]);
  const [notes, setNotes] = useState<Note[]>([]);
  const [opened, setOpened] = useState<number | null>(null);
  const [focus, setFocus] = useState<{ id: string; target: "remove" | "restore" | "gone" } | null>(null);
  const flashTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(flashTimer.current), []);

  const signedOut = [config.data, names.data, list.data].some((data) => data?.kind === "signedOut");
  const notified = useRef(false);
  useEffect(() => {
    if (!signedOut || notified.current) return;
    notified.current = true;
    onSignedOut();
  }, [signedOut, onSignedOut]);
  // 讀取時後端說換了人（409，ADR-0055）：照「發現換人」處理；這段期間清單是骨架。每一份 409 的結果只處理一次
  // （同 SearchPage；審查 fix2 N1）。用這次結果的時間（dataUpdatedAt）認是哪一份，不用結果物件：結構共享在內容相同時
  // 沿用同一個物件，重讀又是 409 時會被當成處理過（審查 fix3 N1）。
  const memberChanged = list.data?.kind === "memberChanged" ? list.dataUpdatedAt : undefined;
  const followed = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (memberChanged === undefined || followed.current === memberChanged) return;
    followed.current = memberChanged;
    void onMemberChanged();
  }, [memberChanged, onMemberChanged]);

  // 直接打開（重新整理）網址時最多讀 MAX_SHOWN 篇（libraryListQuery）：網址的 shown 比讀到的多、後面還有的時候，
  // 把 shown 對齊成讀到的篇數。不對齊的話 shown 剛好是 MAX_SHOWN＋一頁時，「再載入」算出來的篇數就是現在的 shown，
  // 網址不變、什麼都不會發生（審查 G8）。對齊後的清單從讀到的那一份接著用，不重讀；對齊之後把原本那一份（只讀到
  // MAX_SHOWN 篇、卻記在較大的篇數底下）丟掉，之後再載入到那個篇數時才會從對齊後的那一份接著讀。
  const alignedFrom = useRef<number | null>(null);
  useEffect(() => {
    if (alignedFrom.current === null || limit === alignedFrom.current) return;
    queryClient.removeQueries({ queryKey: libraryListKey(alignedFrom.current, memberId, filtersKey), exact: true });
    alignedFrom.current = null;
  }, [limit, queryClient, memberId, filtersKey]);
  const capped =
    list.data?.kind === "found" &&
    !list.isPlaceholderData &&
    limit !== null &&
    list.data.list.items.length < limit &&
    (list.data.list.pending.length > 0 || list.data.list.next_cursor !== null)
      ? list.data.list.items.length
      : null;
  useEffect(() => {
    if (capped === null) return;
    alignedFrom.current = limit;
    onMore(capped);
  }, [capped, limit, onMore]);

  // 移出、復原之後，焦點移到同一列的另一個按鈕（設計稿：移出 → 復原、復原 → 移出）。
  useEffect(() => {
    if (focus === null) return;
    const selector = `[data-library-row="${CSS.escape(focus.id)}"] [data-library="${focus.target}"]`;
    for (const element of document.querySelectorAll<HTMLElement>(selector)) {
      if (element.offsetParent !== null) {
        element.focus();
        break;
      }
    }
  }, [focus]);

  if (signedOut) {
    return null;
  }

  const found = list.data?.kind === "found" ? list.data.list : null;
  const failed = [config, names, list].some((query) => query.isError && query.data === undefined);
  const namesData = names.data?.kind === "found" ? names.data.names : null;

  const clearNotes = () => {
    setNotes([]);
    setOpened(null);
  };
  const setOf = (set: ReadonlySet<string>, id: string, on: boolean) => {
    const next = new Set(set);
    if (on) next.add(id);
    else next.delete(id);
    return next;
  };

  const run = (item: LibraryItem, action: Extract<LibraryAction, "remove" | "restore">) => {
    const id = item.paper.id;
    // 有自己的 PDF、或是自己手填的書目：不送出，那一列下面寫原因；已經寫著就收起來（EXPERIENCE.md 畫面 13 第 3 點）。
    const blocked = removeBlocked(item);
    if (action === "remove" && (blocked !== null || refusals.has(id))) {
      setRefusals((current) => {
        const next = new Map(current);
        if (current.has(id)) next.delete(id);
        else if (blocked !== null) next.set(id, blocked);
        return next;
      });
      return;
    }
    if (sending.current.has(id)) return;
    // 按下去時是哪一組篩選（這一列在這一組的清單裡）。
    const madeIn = filtersKey;
    sending.current.add(id);
    setBusy((current) => setOf(current, id, true));
    void change(id, action).then((outcome) => {
      sending.current.delete(id);
      setBusy((current) => setOf(current, id, false));
      if (outcome === "failed") return;
      // 篇數只在「移出了／還在」真的改變時增減。
      const wasGone = goneNow.current.has(id);
      if (action === "remove") goneNow.current.add(id);
      else goneNow.current.delete(id);
      const changed = wasGone !== (action === "remove");
      setGone((current) => {
        const next = new Map(current);
        if (action === "remove") next.set(id, outcome === "done");
        else next.delete(id);
        return next;
      });
      if (changed) {
        setChanges((current) => [...current, { at: Date.now(), delta: action === "remove" ? -1 : 1, filters: madeIn, id }]);
        // 別組篩選的清單（快取）：沒在看的丟掉，切過去時重讀；正在看的（送出途中換了篩選）重讀。
        const others = (query: Query) => !sameFilters(query.queryKey, memberId, madeIn);
        queryClient.removeQueries({ queryKey: ["library"], type: "inactive", predicate: others });
        void queryClient.invalidateQueries({ queryKey: ["library"], type: "active", predicate: others });
      }
      if (action === "remove") setSelected((current) => setOf(current, id, false));
      clearNotes();
      // 不能復原的那一列沒有按鈕可以接焦點：焦點交給「已移出」那一段字。
      setFocus({ id, target: action === "restore" ? "remove" : outcome === "done" ? "restore" : "gone" });
    });
  };

  let body: ReactNode;
  // 899px 以下勾了論文時的底部選取列（放在內容外面，見下面的 return）。
  let dock: ReactNode = null;
  // 清單上面（等確認、篩選、手機的「上傳或匯入」）與右欄：有讀到論文才有（設計稿「載入中」「錯誤」「空的」沒有）。
  let top: ReactNode = null;
  // 錯誤時沒有右欄（不畫空的 aside：報讀器的地標清單會多一個空的「補充」區；審查 T11）。
  let rail: ReactNode = null;
  let bottom: ReactNode = null;
  const storageFound = storage.data?.kind === "found" ? storage.data.data : null;
  const filtered = hasLibraryFilters(filters);
  // 「看有 PDF 的論文」連到的篩選：目前的篩選再打開「有我的 PDF」。
  const withPdf: LibraryFilters = { ...filters, has_my_pdf: true };
  if (failed) {
    body = (
      <ErrorBar
        message={t("library.error.message")}
        action={tc("states.loadFailed.action")}
        onRetry={() => {
          for (const query of [config, names, list]) {
            if (query.isError) void query.refetch();
          }
        }}
      />
    );
  } else if (found === null || limit === null || namesData === null) {
    body = <LibrarySkeleton label={t("library.list.loading")} />;
    if (hadList) {
      top = <TopBar awaiting={awaiting} filters={filters} onFilters={onFilters} total={null} />;
      rail = <Rail usage={storageFound} withPdf={withPdf} />;
    } else {
      rail = <RailSkeleton />;
    }
  } else if (found.total === 0 && found.items.length === 0 && !filtered) {
    body = <EmptyLibrary takeFocus={unfiltered} />;
    rail = (
      <aside data-library-rail className={RAIL_CLASS}>
        {storageFound === null ? null : <Storage usage={storageFound} withPdf={null} />}
      </aside>
    );
    bottom = storageFound === null ? null : <Storage usage={storageFound} withPdf={null} mobile />;
  } else if (found.total === 0 && found.items.length === 0) {
    top = <TopBar awaiting={awaiting} filters={filters} onFilters={onFilters} total={0} />;
    body = <NoMatch onClear={() => clearFilters(onFilters)} />;
    rail = <Rail usage={storageFound} withPdf={withPdf} />;
    bottom = storageFound === null ? null : <Storage usage={storageFound} withPdf={withPdf} mobile />;
  } else {
    const items = found.items.slice(0, limit);
    const read = new Set([...found.items, ...found.pending].map((item) => item.paper.id));
    const count =
      found.total +
      changes
        .filter((entry) => entry.at > list.dataUpdatedAt && (entry.filters === filtersKey || read.has(entry.id)))
        .reduce((sum, entry) => sum + entry.delta, 0);
    const goneShown = items.filter((item) => gone.has(item.paper.id)).length;
    const picked = items.filter((item) => selected.has(item.paper.id) && !gone.has(item.paper.id));
    const over = picked.length > MAX_OPEN;
    const loadingMore = list.isPlaceholderData && list.fetchStatus !== "idle";
    // 「已顯示 n／N」：和設計稿一樣，已移出還在畫面上的那幾列也算。
    const moreTotal = count + goneShown;
    const hasMore =
      items.length < moreTotal && (found.items.length > items.length || found.pending.length > 0 || found.next_cursor !== null);

    const openPicked = () => {
      const links = picked.flatMap((item) => {
        const url = externalUrl(item.paper.doi_url);
        return url === null ? [] : [{ id: item.paper.id, title: item.paper.title, url }];
      });
      const skipped = picked.length - links.length;
      const next: Note[] = [];
      window.clearTimeout(flashTimer.current);
      setOpened(null);
      if (!isDesktop()) {
        if (links.length > 0) next.push({ kind: "mobile", links });
      } else if (links.length > 0) {
        // 第一個被擋住的那一篇起，後面的都沒開出來（已經開了的不再列）。
        const firstBlocked = links.findIndex((link) => !openTab(link.url));
        if (firstBlocked >= 0) {
          next.push({ kind: "blocked", links: links.slice(firstBlocked) });
        } else {
          setOpened(links.length);
          flashTimer.current = window.setTimeout(() => setOpened(null), FLASH_MS);
        }
      }
      if (skipped > 0) next.push({ kind: "skipped", count: skipped });
      setNotes(next);
    };
    const unselect = () => {
      setSelected(new Set());
      clearNotes();
    };
    const actions = { count: picked.length, over, opened, onOpen: openPicked, onCancel: unselect };
    // 批次開啟的結果與說明（設計稿 .notes）：桌機在選取列下面、一起黏在上緣；手機在底部選取列的最上面（決定第 90、91 項）。
    const notesBlock = <Notes notes={notes} mobile={!desktop} />;
    if (picked.length > 0 && !desktop) dock = <Dock {...actions} notes={notesBlock} />;
    top = <TopBar awaiting={awaiting} filters={filters} onFilters={onFilters} total={count} />;
    rail = <Rail usage={storageFound} withPdf={withPdf} />;
    bottom = storageFound === null ? null : <Storage usage={storageFound} withPdf={withPdf} mobile />;

    body = (
      <>
        {/* 寫篇數的那一行／選取列（＋結果與說明）：900px 以上黏在視窗上緣（設計稿 .slot），899px 以下不黏。 */}
        <div className="mt-2 bg-background split:sticky split:top-[0px] split:z-[4] split:mt-[20px] split:py-3">
          <div className={`flex min-h-[40px] items-center ${picked.length > 0 ? "split:hidden" : ""}`}>
            <h2 data-library-count className="font-mono text-s13 tracking-006 text-text-secondary">
              {/* 數字自己一段（設計稿 .cn），樣式和整句一樣。 */}
              {splitTemplate(t("library.list.count")).map((part, index) =>
                part.slot === null ? part.text : <span key={index}>{formatCount(count)}</span>,
              )}
            </h2>
            {/* 有篩選時：寫篇數那一行後面的「清除篩選」（設計稿 button.txt.clr：13px、第三層字色、左邊 20px）。 */}
            {filtered ? (
              <button
                type="button"
                data-library-clear
                onClick={() => clearFilters(onFilters)}
                className="-my-[2px] ml-[11px] inline-flex h-tap-target cursor-pointer items-center bg-transparent px-[9px] py-[0px] text-s13 tracking-004 whitespace-nowrap text-text-tertiary transition-[color] duration-200 hover:text-text-primary"
              >
                {t("library.filters.clear")}
              </button>
            ) : null}
          </div>
          {picked.length > 0 && desktop ? (
            <>
              <ActionBar {...actions} />
              {notesBlock}
            </>
          ) : null}
        </div>
        <ul data-library-rows className="border-y border-hairline">
          {items.map((item, index) => (
            <LibraryRow
              key={item.paper.id}
              item={item}
              first={index === 0}
              names={namesData}
              selected={selected.has(item.paper.id)}
              refusal={refusals.get(item.paper.id) ?? null}
              gone={gone.has(item.paper.id)}
              restorable={gone.get(item.paper.id) === true}
              busy={busy.has(item.paper.id)}
              onSelect={(on) => {
                setSelected((current) => setOf(current, item.paper.id, on));
                clearNotes();
              }}
              onRemove={() => run(item, "remove")}
              onRestore={() => run(item, "restore")}
            />
          ))}
        </ul>
        {hasMore && pageSize !== null ? (
          <More
            shown={items.length}
            total={moreTotal}
            pageSize={pageSize}
            next={Math.min(pageSize, moreTotal - items.length)}
            loading={loadingMore}
            onMore={() => onMore(items.length + pageSize)}
          />
        ) : null}
      </>
    );
  }

  // 這一頁撐滿 main 的高度（外框 main 是直排的 flex）：底部選取列前面有一段會伸長的空白（最少 32px，設計稿 margin-top 32），
  // 清單很短時選取列也在視窗最下面；有選取列時往下吃掉 main 的下內距（899px 以下 64px、900px 以上 96px），選取列貼齊
  // 全站頁尾的上緣（設計稿 library.html 390：.pp 至少一個視窗高、main flex:1、.dock 接在 main 後面；審查 R9）。
  // 選取列是 sticky，只在這一頁的範圍內移動：捲到最底時停在頁尾上面，不會蓋住頁尾（Story 3.15）。
  // 900px 以上兩欄：左邊清單（最寬 760）、右欄 248（設計稿 main 兩端對齊）；899px 以下一欄，右欄的東西分到標題下面與頁面下方。
  return (
    <div
      data-page="library"
      className={`flex flex-1 flex-col text-s14 leading-normal tracking-0 text-text-primary ${dock === null ? "" : "-mb-[64px] split:-mb-24"}`}
    >
      <div className="split:flex split:items-start split:justify-between">
        <div className="min-w-[0px] split:max-w-reading-width split:flex-1">
          <h1 className="font-title-zh text-page-title-zh text-text-primary">{t("library.page.title")}</h1>
          {top}
          {body}
          <NewTabNote />
          {/* 寬度只畫其中一邊（不是只用 CSS 藏起來）：藏起來的站內連結還在頁面上，鍵盤與自動檢查會碰到看不到的連結。 */}
          {desktop ? null : bottom}
        </div>
        {desktop ? rail : null}
      </div>
      {dock === null ? null : (
        <>
          <div aria-hidden="true" className="min-h-8 flex-1" />
          {dock}
        </>
      )}
    </div>
  );
}

interface ActionProps {
  count: number;
  over: boolean;
  /** 剛開了幾篇（「已開啟 N 篇」顯示中）；沒有是 null。 */
  opened: number | null;
  onOpen: () => void;
  onCancel: () => void;
}

/**
 * 「開啟全文」（設計稿 button.go：40px 高、暖白底、14px／500／0.06em、字後箭頭；停用時透明、髮線框、第三層字色）。
 * 按了之後原地顯示「已開啟 N 篇」2 秒。看得到的 40px，按鈕本身 44px（ADR-0037），負外距抵掉。
 */
function OpenButton({ over, opened, onOpen, className }: ActionProps & { className: string }) {
  const { t } = useTranslation("library");
  return (
    <button
      type="button"
      data-library="open"
      disabled={over}
      onClick={onOpen}
      className="group -my-[2px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px] disabled:cursor-default"
    >
      <span
        className={`inline-flex h-[40px] w-full items-center justify-center rounded-full border border-text-primary bg-text-primary text-button text-s14 tracking-006 whitespace-nowrap text-on-button transition-transform duration-200 group-enabled:group-hover:-translate-y-px group-disabled:border-hairline group-disabled:bg-transparent group-disabled:text-text-tertiary ${className}`}
      >
        {opened === null ? (
          <>
            {t("library.actions.open")}
            <OpenArrow className="ml-[6px]" />
          </>
        ) : (
          t("library.actions.opened", { count: opened })
        )}
      </span>
    </button>
  );
}

function OpenArrow({ className }: { className: string }) {
  return (
    <svg width="10" height="10" viewBox="0 0 10 10" fill="none" aria-hidden="true" className={`shrink-0 ${className}`}>
      <path d="M2 8L8 2M3.5 2H8v4.5" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/** 「已選 N 篇」（設計稿 .selc：DM Mono 13px、0.06em、主要字色；數字自己一段 .gn）。 */
function SelectedCount({ count }: { count: number }) {
  const { t } = useTranslation("library");
  return (
    <span data-library-selected className="font-mono text-s13 tracking-006 whitespace-nowrap text-text-primary">
      {splitTemplate(t("library.actions.selected")).map((part, index) =>
        part.slot === null ? part.text : <span key={index}>{count}</span>,
      )}
    </span>
  );
}

function MaxNote() {
  const { t } = useTranslation("library");
  return <span className="font-mono text-s12 tracking-006 text-text-secondary">{t("library.actions.max")}</span>;
}

/**
 * 「取消」（設計稿 button.txt.unsel：13px、第二層字色）；看得到的 28px（手機 40px）。可點範圍高 44px、左右各外擴 9px
 * （設計稿 .txt.hit），負外距抵掉。
 */
function CancelButton({ onCancel, className }: { onCancel: () => void; className: string }) {
  const { t } = useTranslation("library");
  return (
    <button
      type="button"
      data-library="cancel"
      onClick={onCancel}
      className={`-mx-[9px] inline-flex h-tap-target cursor-pointer items-center bg-transparent px-[9px] py-[0px] text-s13 tracking-004 whitespace-nowrap text-text-secondary transition-[color] duration-200 hover:text-text-primary ${className}`}
    >
      {t("library.actions.cancel")}
    </button>
  );
}

/** 900px 以上的選取列（設計稿 .abar）：原地換掉寫篇數的那一行；「已選 N 篇」→「開啟全文」→（最多 10 篇）→「取消」。 */
function ActionBar(props: ActionProps) {
  return (
    <div data-library-actions className="hidden min-h-[40px] flex-wrap items-center gap-x-[20px] gap-y-2 split:flex">
      <SelectedCount count={props.count} />
      <OpenButton {...props} className="px-[22px]" />
      {props.over ? <MaxNote /> : null}
      <CancelButton onCancel={props.onCancel} className="-my-2" />
    </div>
  );
}

/**
 * 899px 以下的選取列（設計稿 .dock）：黏在視窗底部（清單很短時也在最下面，見 LibraryPage 的 return）。由上到下：結果與說明（有才佔位）、「最多 10 篇」（各佔一整行）、
 * 左邊「已選 N 篇」、右邊「取消」＋「開啟全文」。
 */
function Dock({ notes, ...props }: ActionProps & { notes: ReactNode }) {
  return (
    <div
      data-library-dock
      className="sticky bottom-[0px] z-[4] -mx-gutter-mobile flex flex-wrap items-center justify-between gap-x-3 gap-y-2 border-t border-hairline bg-background px-gutter-mobile pt-3 pb-[14px] tablet:-mx-gutter-tablet tablet:px-gutter-tablet split:hidden"
    >
      {notes}
      {props.over ? (
        <span className="basis-full">
          <MaxNote />
        </span>
      ) : null}
      <SelectedCount count={props.count} />
      <span className="inline-flex items-center gap-[20px]">
        <CancelButton onCancel={props.onCancel} className="-my-[2px]" />
        <OpenButton {...props} className="px-[20px]" />
      </span>
    </div>
  );
}

/**
 * 批次開啟的結果與說明（設計稿 .notes）：讀得到（role=status）。桌機在選取列下面（每段上 10、下 4；連結清單最高 min(40vh,300px)，
 * 超過在裡面捲）；手機在底部選取列的最上面、佔一整行（每段下 12，相鄰的那一段往上 4；連結清單最高 38vh；沒有內容時不佔位，但留在無障礙樹裡）。
 */
function Notes({ notes, mobile }: { notes: Note[]; mobile: boolean }) {
  return (
    // 手機：沒有內容時用只給螢幕閱讀器的寫法（絕對定位、1px），不佔底部選取列的一行，但一直在無障礙樹裡；
    // display:none 的即時播報區在內容插進來的同時才出現，螢幕閱讀器常常不念（審查 R11）。
    <div role="status" data-library-notes className={mobile ? "basis-full empty:sr-only" : ""}>
      {notes.map((note, index) => (
        <NoteBlock key={`${note.kind}-${index}`} note={note} mobile={mobile} first={index === 0} />
      ))}
    </div>
  );
}

/** 一段說明（設計稿 .anote）：圖示＋14px 的字；有連結時下面接一串連結（.flist）。 */
function NoteBlock({ note, mobile, first }: { note: Note; mobile: boolean; first: boolean }) {
  const { t } = useTranslation("library");
  const text =
    note.kind === "skipped"
      ? t("library.notes.skipped", { count: note.count })
      : t(note.kind === "blocked" ? "library.notes.blocked" : "library.notes.mobile");
  return (
    <div data-library-note={note.kind} className={mobile ? `pb-3 ${first ? "" : "-mt-1"}` : "pt-[10px] pb-1"}>
      <div className="flex items-start gap-[10px] text-s14 leading-170 text-text-reading">
        <span className="flex text-text-secondary">
          <NoticeIcon className="mt-[6px]" />
        </span>
        <span>{text}</span>
      </div>
      {note.kind === "skipped" ? null : (
        <div
          className={`mt-[10px] overflow-auto border-t border-hairline ${mobile ? "max-h-[38vh] overscroll-contain" : "max-h-[min(40vh,300px)]"}`}
        >
          {note.links.map((link, index) => (
            <a
              key={link.id}
              href={link.url}
              target="_blank"
              rel="noopener noreferrer"
              aria-describedby={NEW_TAB_NOTE_ID}
              className={`flex items-baseline gap-[6px] py-3 font-display text-s18 leading-135 text-text-primary no-underline transition-[color] duration-200 hover:text-accent-gold ${
                index < note.links.length - 1 ? "border-b border-hairline" : ""
              }`}
            >
              <span className="min-w-[0px]">{link.title}</span>
              <OpenArrow className="ml-[2px] text-accent-gold" />
            </a>
          ))}
        </div>
      )}
    </div>
  );
}

interface RowProps {
  item: LibraryItem;
  first: boolean;
  names: Parameters<typeof Meta>[0]["names"];
  selected: boolean;
  /** 按了「移出」、不能直接移出的原因（那一列下面那一句）；沒有是 null。 */
  refusal: LibraryRemoveRefusal | null;
  gone: boolean;
  /** 移出了而且能復原（這一次真的移出了）。 */
  restorable: boolean;
  busy: boolean;
  onSelect: (on: boolean) => void;
  onRemove: () => void;
  onRestore: () => void;
}

/**
 * 一篇論文（設計稿第二版 .lrow）：勾選框、標題（連到論文頁）、期刊 · 年份；右側「移出」＋「開啟全文」（沒有 DOI 的只有「移出」）。
 * 900px 以上右側一欄寬 120（.lact：「移出」靠左、「開啟全文」靠右）；899px 以下兩個在書目下面一行（間距 24，兩端對齊：
 * 「開啟全文」靠右）。
 * 移出後是「已移出」＋標題＋「復原」。
 */
function LibraryRow({ item, first, names, selected, refusal, gone, restorable, busy, onSelect, onRemove, onRestore }: RowProps) {
  const { t } = useTranslation("library");
  const paper = item.paper;
  const doiUrl = externalUrl(paper.doi_url);
  // 放原因的那一塊（一直在，見下面）；按了「移出」會展開、收起原因的（前端先擋的、或伺服器擋過的）帶 aria-expanded。
  const whyId = `library-why-${paper.id}`;
  const expandable = removeBlocked(item) !== null || refusal !== null;
  const remove = (className: string) => (
    <RemoveText
      title={paper.title}
      label={t("library.row.remove")}
      busy={busy}
      onRemove={onRemove}
      className={className}
      reason={expandable ? { id: whyId, expanded: refusal !== null } : undefined}
    />
  );
  return (
    // 沒移出時 li 自己就是一排（勾選框、文字、右側動作；設計稿 .lbody），不多包一層：標題的文字離 li 的上框線不超過
    // 四層，比對工具才量得到每列上方的髮線（設計稿也是三層）。
    // 排法是格子：第一行勾選框、文字、右側動作（900px 以上 120 寬），不能移出的原因在第二行、對齊文字那一欄。原因排在右側動作
    // 後面，按 Tab 的順序和看的順序一樣（「移出」→「開啟全文」→ 原因裡的連結；審查 T3）。
    <li
      data-library-row={paper.id}
      className={`group py-[20px] split:py-[22px] ${first ? "" : "border-t border-hairline"} ${
        gone ? "" : "grid grid-cols-[auto_minmax(0px,1fr)] items-start gap-x-2 split:grid-cols-[auto_minmax(0px,1fr)_120px] split:gap-x-3"
      }`}
    >
      {gone ? (
        <div data-library-gone className="flex min-h-[28px] items-center gap-4">
          <span data-library="gone" tabIndex={-1} className="shrink-0 font-mono text-s13 tracking-006 text-text-secondary">
            {t("library.row.removed")}
          </span>
          <span className="min-w-[0px] flex-1 truncate font-display text-s17 text-text-tertiary split:text-s18">{paper.title}</span>
          {restorable ? (
            <button
              type="button"
              data-library="restore"
              disabled={busy}
              aria-busy={busy || undefined}
              onClick={onRestore}
              className="-my-2 inline-flex h-tap-target min-w-tap-target cursor-pointer items-center justify-end bg-transparent p-[0px] text-s13 tracking-004 whitespace-nowrap text-accent-gold decoration-1 underline-offset-4 hover:underline disabled:cursor-default"
            >
              {t("library.row.restore")}
            </button>
          ) : null}
        </div>
      ) : (
        <>
          {/* 看得到的勾選框 16px、可點範圍 28px（設計稿 .ck）；label 與輸入框補到 44×44（ADR-0037），負外距抵掉。
              框線平常是第三層字色，滑到那一列變第二層、滑到勾選框變主要字色；勾了填主要字色（設計稿第二版「勾選框退到次要」）。
              焦點外框照全站規則（外擴 4px，畫在 44×44 外面；設計稿是勾選框外 3px，ADR-0037 兩條規則同時要守，列進決定紀錄）。 */}
          <label className="relative -my-2 -mr-2 -ml-[14px] inline-flex size-tap-target shrink-0 cursor-pointer items-center justify-center">
            <input
              type="checkbox"
              checked={selected}
              onChange={(event) => onSelect(event.target.checked)}
              aria-label={t("library.list.select", { title: paper.title })}
              className="peer absolute inset-[0px] m-[0px] cursor-pointer appearance-none bg-transparent"
            />
            <span
              aria-hidden="true"
              className={`inline-flex size-4 items-center justify-center border transition-[background-color,border-color] duration-150 ${
                selected
                  ? "border-text-primary bg-text-primary"
                  : "border-text-tertiary group-hover:border-text-secondary peer-hover:border-text-primary"
              }`}
            >
              {selected ? (
                <svg width="10" height="8" viewBox="0 0 10 8" fill="none" aria-hidden="true" className="text-on-button">
                  <path d="M1 4l2.8 2.8L9 1.2" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              ) : null}
            </span>
          </label>
          <div className="min-w-[0px] flex-1">
            <RowTitle id={paper.id} title={paper.title} />
            <Meta row={paper} names={names} noAbstract={false} extra={<RowMarks item={item} />} />
            {/* 兩端對齊：「移出」靠左、「開啟全文」固定靠右（設計稿 2026-11-21 的小修改）。 */}
            <div className="mt-2 flex items-center justify-between gap-6 split:hidden">
              {remove("-ml-[9px]")}
              {doiUrl === null ? null : <OpenFullText href={doiUrl} size="compact" />}
            </div>
          </div>
          <div className="hidden min-h-[28px] w-[120px] shrink-0 items-center justify-between split:flex">
            {remove("-ml-[9px]")}
            {doiUrl === null ? null : <OpenFullText href={doiUrl} size="compact" />}
          </div>
          {/* 一直在頁面上（role=status 要先在，換字時報讀器才會唸；同論文頁 LibraryBlock）；沒有原因時是空的、不佔高度。 */}
          <div role="status" id={whyId} data-library-why-region className="col-start-2">
            {refusal === null ? null : <RemoveReason paperId={paper.id} refusal={refusal} />}
          </div>
        </>
      )}
    </li>
  );
}

/**
 * 有自己的 PDF、或是自己手填的書目：不能直接移出（EXPERIENCE.md 畫面 13 第 3 點；兩種都符合時先刪 PDF）。
 * 用清單每一列的 `has_my_pdf`、`is_manual_entry`（只有自己的資料）；可以移出是 null。
 */
function removeBlocked(item: LibraryItem): LibraryRemoveRefusal | null {
  if (item.has_my_pdf === true) return "hasPdf";
  if (item.is_manual_entry === true) return "manualEntry";
  return null;
}

/**
 * 不能直接移出的原因（設計稿 .why：上 12、圖示＋14px／1.7 的閱讀字色；後半句是到論文頁的金色連結）。
 * 放在那一列一直在的報讀區（role=status）裡；900px 以上在期刊 · 年份下面，899px 以下在「移出」那一行下面（設計稿）。
 */
function RemoveReason({ paperId, refusal }: { paperId: string; refusal: LibraryRemoveRefusal }) {
  const { t } = useTranslation("library");
  const sentence = t(refusal === "hasPdf" ? "library.why.hasPdf" : "library.why.manualEntry");
  const linkText = t(refusal === "hasPdf" ? "library.why.hasPdfLink" : "library.why.manualEntryLink");
  const at = sentence.indexOf(linkText);
  return (
    <div data-library-why={refusal} className="mt-3 flex items-start gap-[10px] text-s14 leading-170 text-text-reading">
      <span className="flex text-text-secondary">
        <NoticeIcon className="mt-[6px]" />
      </span>
      <span>
        {at < 0 ? (
          sentence
        ) : (
          <>
            {sentence.slice(0, at)}
            {/* 行內連結：上下各補 13px 透明的可點範圍（ADR-0037，同使用須知的句中連結），不影響排版。 */}
            <Link to="/papers/$paperId" params={{ paperId }} className="py-[13px] text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline">
              <span>{linkText}</span>
            </Link>
            {sentence.slice(at + linkText.length)}
          </>
        )}
      </span>
    </div>
  );
}

/**
 * 期刊 · 年份後面的標記（設計稿 .meta 裡的三種）：「● 有我的 PDF」（閱讀字色、前面 5px 金色圓點；900px 以上接在同一行、左邊 10px，
 * 899px 以下自己換一行）、「追蹤範圍外」「使用者輸入」（.stag：22px 高的細框、DM Mono 12px）。
 */
function RowMarks({ item }: { item: LibraryItem }) {
  const { t } = useTranslation("library");
  const pdf = item.has_my_pdf === true;
  const out = !item.paper.in_scope;
  const manual = item.is_manual_entry === true;
  if (!pdf && !out && !manual) return null;
  return (
    <>
      {pdf ? (
        <>
          {" "}
          <br className="split:hidden" />
          <span data-library-mark="pdf" className="inline-flex items-center whitespace-nowrap text-text-reading split:ml-[10px]">
            <span aria-hidden="true" className="mr-[7px] size-[5px] rounded-full bg-accent-gold" />
            {t("library.row.hasPdf")}
          </span>
        </>
      ) : null}
      {out ? (
        <span data-library-mark="out" className={`${TAG_CLASS} ml-3`}>
          {t("library.filters.outOfScope")}
        </span>
      ) : null}
      {manual ? (
        <span data-library-mark="manual" className={`${TAG_CLASS} ${out ? "ml-2" : "ml-3"}`}>
          {t("library.row.manual")}
        </span>
      ) : null}
    </>
  );
}

/** 設計稿 .stag：22px 高、左右 8px、細框、DM Mono 12px、字距 0.04em、閱讀字色。 */
const TAG_CLASS = "box-border inline-flex h-[22px] items-center border border-border px-2 font-mono text-s12 tracking-004 whitespace-nowrap text-text-reading";

/** 金色的文字連結（設計稿 .pp a：金色、滑到有底線）。 */
const GOLD_LINK_CLASS = "text-accent-gold no-underline decoration-1 underline-offset-4 hover:underline";

/**
 * 「上傳或匯入」（設計稿 button.up：暖白底的膠囊、15px／500／0.08em；它是換頁，所以是長得像按鈕的連結，同決定 10）。
 * 右欄與手機標題下面 46px 高、滿寬；空的時候的主要按鈕 50px 高、左右 32（手機滿寬）。
 */
function UploadButton({ size }: { size: "rail" | "main" }) {
  const { t } = useTranslation("library");
  return (
    <Link
      to="/upload"
      data-library-upload
      className={`inline-flex w-full items-center justify-center rounded-full bg-text-primary text-button text-s15 tracking-008 text-on-button no-underline transition-transform duration-250 hover:-translate-y-px ${
        size === "rail" ? "h-[46px] px-6" : "h-[50px] px-8 split:w-auto"
      }`}
    >
      {t("library.rail.upload")}
    </Link>
  );
}

/** 右欄（設計稿 aside：寬 248、左邊一條髮線、左內距 32、上 8、捲動時停在上方 32px）。只在 900px 以上。 */
const RAIL_CLASS = "sticky top-8 mt-2 ml-[40px] hidden box-content w-rail-width shrink-0 self-start border-l border-hairline pl-8 split:block";

/** 有論文時的右欄：「上傳或匯入」＋儲存空間（上面一條髮線、上下各 28）。讀不到已用空間時只有按鈕。 */
function Rail({ usage, withPdf }: { usage: StorageUsageResponse | null; withPdf: LibraryFilters }) {
  return (
    <aside data-library-rail className={RAIL_CLASS}>
      <UploadButton size="rail" />
      {usage === null ? null : (
        <div className="mt-[28px] border-t border-hairline pt-[28px]">
          <Storage usage={usage} withPdf={withPdf} />
        </div>
      )}
    </aside>
  );
}

/** 已用空間超過上限的九成：用量那一行與條變金色、加一句「快滿了…」（State Patterns「13. 我的文獻庫」）。 */
function nearlyFull(usage: StorageUsageResponse): boolean {
  return usage.limit_bytes > 0 && usage.used_bytes / usage.limit_bytes > 0.9;
}

/**
 * 儲存空間（設計稿 .stor）：小標「儲存空間」、「已用 N MB，上限 1.5 GB」（數字只用 /me/storage，寫法同上傳頁）、用量條、
 * 快滿時的那一句、「看有 PDF 的論文」（連到打開「有我的 PDF」的這一頁，其他篩選不動；`withPdf` 是 null 或已用空間是 0 時不放）。
 * `mobile`：899px 以下放在頁面下方（上 40）。
 */
function Storage({ usage, withPdf, mobile = false }: { usage: StorageUsageResponse; withPdf: LibraryFilters | null; mobile?: boolean }) {
  const { t } = useTranslation("library");
  const full = nearlyFull(usage);
  const ratio = storageRatio(usage.used_bytes, usage.limit_bytes);
  const used = bytesParts(usage.used_bytes);
  const limit = bytesParts(usage.limit_bytes);
  return (
    <div data-library-storage data-full={full || undefined} className={mobile ? "mt-[40px] split:hidden" : ""}>
      <h2 className="font-mono text-s13 leading-normal tracking-008 text-text-secondary">{t("library.rail.storage")}</h2>
      <p data-library-used className={`mt-[14px] text-s15 leading-160 ${full ? "text-accent-gold" : "text-text-reading"}`}>
        {t("library.rail.used", { used: used.value, usedUnit: used.unit, limit: limit.value, limitUnit: limit.unit })}
      </p>
      <div aria-hidden="true" className="mt-3 h-[2px] bg-hairline">
        <div data-library-bar className={`h-[2px] ${full ? "bg-accent-gold" : "bg-text-secondary"}`} style={{ width: `${String(Math.round(ratio * 100))}%` }} />
      </div>
      {full ? <p className="mt-[10px] text-s14 leading-170 text-text-reading">{t("library.rail.full")}</p> : null}
      {withPdf === null || usage.used_bytes === 0 ? null : (
        <div className="mt-[14px]">
          {/* 打開「有我的 PDF」（不是套用「我上傳的」）；換篩選和篩選列一樣不留歷史紀錄。看得到的 28px，連結本身 44px（ADR-0037），負外距抵掉。 */}
          <Link
            to="/library"
            search={withPdf}
            replace
            resetScroll={false}
            data-library-with-pdf
            className={`-my-2 inline-flex min-h-tap-target items-center text-s14 tracking-004 ${GOLD_LINK_CLASS}`}
          >
            {t("library.rail.withPdf")}
          </Link>
        </div>
      )}
    </div>
  );
}

/** 載入中的右欄（設計稿「載入中」）：按鈕的膠囊、小標與用量條。 */
function RailSkeleton() {
  return (
    <aside data-library-rail aria-hidden="true" className={RAIL_CLASS}>
      <div className="h-[46px] rounded-full bg-hairline" />
      <div className="mt-[28px] border-t border-hairline pt-[28px]">
        <div className="h-[10px] w-[64px] bg-hairline" />
        <div className="mt-4 h-[2px] bg-hairline" />
      </div>
    </aside>
  );
}

/**
 * 清單上面：手機的「上傳或匯入」（標題下面 20px，設計稿 390）、「有 N 篇等你確認」（有才放）、篩選列。
 * `total`：目前條件的篇數（手機滿版篩選的「看 N 篇」；換篩選讀取中是 null，那顆按鈕寫「載入中」）。
 */
function TopBar({
  awaiting,
  filters,
  onFilters,
  total,
}: {
  awaiting: number | null;
  filters: LibraryFilters;
  onFilters: (filters: LibraryFilters) => void;
  total: number | null;
}) {
  const { t } = useTranslation("library");
  const desktop = useDesktop();
  return (
    <>
      {/* 手機才畫（900px 以上在右欄）；只畫一邊，理由同 LibraryPage 的右欄與頁面下方。 */}
      {desktop ? null : (
        <div className="mt-[20px] split:hidden">
          <UploadButton size="rail" />
        </div>
      )}
      {awaiting === null || awaiting <= 0 ? null : (
        <div className="mt-[20px] split:mt-6">
          {/* 看得到的 32px（設計稿 .pend），連結本身 44px（ADR-0037），負外距抵掉。 */}
          <Link
            to="/upload"
            hash="upload-confirm"
            data-library-awaiting
            className={`-my-[6px] inline-flex min-h-tap-target items-center text-s15 tracking-002 ${GOLD_LINK_CLASS}`}
          >
            <span aria-hidden="true" className="mr-[10px] size-[5px] shrink-0 rounded-full bg-accent-gold" />
            {/* 整句一段字（設計稿數字沒有自己一段；拆開放在 flex 裡，數字前後的空白會被吃掉）。 */}
            {t("library.awaiting.count", { count: formatCount(awaiting) })}
            <svg width="16" height="8" viewBox="0 0 16 8" fill="none" aria-hidden="true" className="ml-2 shrink-0">
              <path d="M0 4h14M11 1l3 3-3 3" stroke="currentColor" strokeWidth="1" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </Link>
        </div>
      )}
      <Filters filters={filters} onFilters={onFilters} total={total} pending={awaiting !== null && awaiting > 0} />
    </>
  );
}

const VIA_LABELS: Record<AddedVia | "all", string> = {
  all: "library.filters.all",
  upload: "library.filters.upload",
  shared_list: "library.filters.shared",
  manual: "library.filters.manual",
};

/**
 * 篩選列（設計稿 .filters）。900px 以上：左邊「怎麼加入的」四個文字切換（.seg：14px、0.04em，選中的那個主要字色＋金色底線；間距 24），
 * 右邊兩個開關（.chip.f：32px 高的膠囊，打開時暖白底；間距 10）。上面有「有 N 篇等你確認」時上 28，沒有時上 36（設計稿）。
 * 899px 以下：一個「篩選」按鈕，點開是滿版（找論文的外殼 FilterSheet；選了立刻套用，「看 N 篇」是目前條件的篇數）。
 * 切換與開關都是按鈕（aria-pressed）；可點範圍 44px（ADR-0037），負外距讓這一排和設計稿一樣高。
 */
function Filters({
  filters,
  onFilters,
  total,
  pending,
}: {
  filters: LibraryFilters;
  onFilters: (filters: LibraryFilters) => void;
  total: number | null;
  pending: boolean;
}) {
  const { t } = useTranslation("library");
  const via = filters.added_via;
  const toggles = [
    { key: "has_my_pdf", label: t("library.filters.hasPdf"), on: filters.has_my_pdf === true },
    { key: "out_of_scope", label: t("library.filters.outOfScope"), on: filters.out_of_scope === true },
  ] as const;
  const toggle = (key: "has_my_pdf" | "out_of_scope", on: boolean) => {
    const next: LibraryFilters = { ...filters };
    if (on) delete next[key];
    else next[key] = true;
    onFilters(next);
  };
  const count = (via === undefined ? 0 : 1) + toggles.filter((item) => item.on).length;
  return (
    <div data-library-filters>
      <div className={`hidden flex-wrap items-center justify-between gap-x-8 gap-y-3 split:flex ${pending ? "mt-[28px]" : "mt-[36px]"}`}>
        <div className="flex flex-wrap gap-x-6">
          {/* 可點範圍：高 44（上下負外距 6）；左右各多 8px、負外距抵掉，最短的「全部」也有 44 寬（ADR-0037），字的位置不變。 */}
          {LIBRARY_VIAS.map((value) => {
            const on = value === via;
            return (
              <button
                key={value ?? "all"}
                type="button"
                aria-pressed={on}
                data-library-via={value ?? "all"}
                onClick={() => onFilters({ ...filters, added_via: value })}
                className={`group -mx-2 -my-[6px] inline-flex h-tap-target cursor-pointer items-center bg-transparent px-2 py-[0px] text-s14 tracking-004 transition-[color] duration-200 hover:text-text-primary ${
                  on ? "text-text-primary" : "text-text-secondary"
                }`}
              >
                <span className={`border-b py-[5px] transition-[border-color] duration-200 ${on ? "border-accent-gold" : "border-transparent"}`}>
                  {t(VIA_LABELS[value ?? "all"])}
                </span>
              </button>
            );
          })}
        </div>
        <div className="flex gap-[10px]">
          {toggles.map((item) => (
            <button
              key={item.key}
              type="button"
              aria-pressed={item.on}
              data-library-toggle={item.key}
              onClick={() => toggle(item.key, item.on)}
              className="group -my-[6px] inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]"
            >
              <span
                className={`inline-flex h-[32px] items-center rounded-full border px-[14px] text-s13 tracking-004 whitespace-nowrap transition-[border-color,color,background-color] duration-200 ${
                  item.on ? "border-text-primary bg-text-primary text-on-button" : "border-border text-text-reading group-hover:border-text-primary"
                }`}
              >
                {item.label}
              </span>
            </button>
          ))}
        </div>
      </div>
      <FilterSheet
        count={count}
        total={total}
        sections={[]}
        rowMarginClass="mt-6"
        clear={{ to: "/library", search: {} }}
        extra={
          <>
            <div className="border-b border-hairline py-2">
              {LIBRARY_VIAS.map((value) => (
                <FilterOption
                  key={value ?? "all"}
                  type="radio"
                  name="library-via"
                  checked={value === via}
                  onChange={() => onFilters({ ...filters, added_via: value })}
                  size="sheet"
                  label={t(VIA_LABELS[value ?? "all"])}
                />
              ))}
            </div>
            <div className="border-b border-hairline py-2">
              {toggles.map((item) => (
                <FilterOption key={item.key} type="checkbox" name={item.key} checked={item.on} onChange={() => toggle(item.key, item.on)} size="sheet" label={item.label} />
              ))}
            </div>
          </>
        }
      />
    </div>
  );
}

/**
 * 「清除篩選」（寫篇數那一行後面、篩到 0 篇的那一顆）：按了之後自己會不見，焦點先移到一定還在的地方（同找論文的 focusFilters；
 * 審查 T4）：900px 以上是篩選列的「全部」，899px 以下是「篩選」按鈕。
 */
function clearFilters(onFilters: (filters: LibraryFilters) => void) {
  document.querySelector<HTMLElement>(isDesktop() ? "[data-library-via='all']" : "[data-mobile-filter]")?.focus();
  onFilters({});
}

/** 篩到 0 篇（State Patterns「13. 我的文獻庫」）：「沒有符合的論文」＋「清除篩選」，緊接在篩選列下面（設計稿 .none）。 */
function NoMatch({ onClear }: { onClear: () => void }) {
  const { t } = useTranslation("library");
  return (
    <div role="status" data-state="no-match" className="mt-[36px] flex max-w-reading-width flex-wrap items-center gap-[14px]">
      <span className="flex text-text-secondary">
        <NoticeIcon />
      </span>
      <p className="text-s17 leading-170 text-text-primary">{t("library.filters.noMatch")}</p>
      <div className="ml-[10px]">
        {/* 看得到的按鈕 36px 高（設計稿），按鈕本身 44px（ADR-0037），負外距抵掉。 */}
        <button type="button" data-library-clear onClick={onClear} className="group -my-1 inline-flex h-tap-target cursor-pointer items-center bg-transparent p-[0px]">
          <span className="inline-flex h-[36px] items-center rounded-full border border-border px-[20px] text-s14 tracking-006 text-text-primary transition-[border-color] duration-250 group-hover:border-text-primary">
            {t("library.filters.clear")}
          </span>
        </button>
      </div>
    </div>
  );
}

/**
 * 空的（State Patterns「13. 我的文獻庫」）：訊息條「還沒有論文」、三種加入方法各一行、主要按鈕「上傳或匯入」（上 32；
 * 手機滿寬）。右欄只有儲存空間、沒有「看有 PDF 的論文」（LibraryPage）。
 */
function EmptyLibrary({ takeFocus }: { takeFocus: boolean }) {
  const { t } = useTranslation("library");
  const ref = useRef<HTMLDivElement>(null);
  // 剛清掉篩選、焦點跟著篩選列一起不見（落在 body）時才移；其他時候（直接打開、焦點還在別處）不搶。
  useEffect(() => {
    if (!takeFocus || (document.activeElement !== null && document.activeElement !== document.body)) return;
    ref.current?.querySelector<HTMLElement>("[data-library-upload]")?.focus();
  }, [takeFocus]);
  return (
    <div ref={ref} data-state="empty">
      <div role="status" className="mt-[36px] flex items-center gap-[14px] split:mt-12">
        <span className="flex text-text-secondary">
          <NoticeIcon />
        </span>
        <p className="text-s17 leading-170 text-text-primary">{t("library.empty.message")}</p>
      </div>
      <div className="mt-6 max-w-[520px] border-b border-hairline">
        {(["upload", "import", "fromPaper"] as const).map((key) => (
          <p key={key} className="border-t border-hairline py-3 text-s16 leading-160 text-text-reading">
            {t(`library.empty.${key}`)}
          </p>
        ))}
      </div>
      <div className="mt-8">
        <UploadButton size="main" />
      </div>
    </div>
  );
}

// 載入中的骨架（設計稿「載入中」）：寫篇數那一行＋5 列（勾選框、標題、期刊年份）。設計稿每列第三條（AI 整理那一行）不畫（D1）。
const SKELETON_WIDTHS = [
  [231, 420],
  [286, 520],
  [209, 380],
  [264, 480],
  [242, 440],
] as const;

function Bar({ className, width }: { className: string; width: readonly [number, number] }) {
  const style = { "--bar-mobile": `${width[0]}px`, "--bar-desktop": `${width[1]}px` } as CSSProperties;
  return <div style={style} className={`w-(--bar-mobile) max-w-full bg-hairline split:w-(--bar-desktop) ${className}`} />;
}

function LibrarySkeleton({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label} data-state="loading" className="mt-8 split:mt-[44px]">
      <Bar className="h-3" width={[280, 420]} />
      <div aria-hidden="true" className="mt-[26px] border-y border-hairline">
        {SKELETON_WIDTHS.map((width, index) => (
          <div key={index} className={`flex items-start gap-4 py-[26px] ${index > 0 ? "border-t border-hairline" : ""}`}>
            <div className="size-4 shrink-0 border border-hairline" />
            <div className="min-w-[0px] flex-1">
              <Bar className="h-4" width={width} />
              <div className="mt-4 h-[10px] w-[96px] max-w-full bg-hairline" />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
