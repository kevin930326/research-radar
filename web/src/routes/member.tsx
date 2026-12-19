import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { Link, Outlet, createRoute, lazyRouteComponent, redirect, useLocation, useNavigate, useRouter } from "@tanstack/react-router";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { flushSync } from "react-dom";

import { BackButton, BackProvider } from "../components/BackButton";
import { SiteFooter } from "../components/SiteFooter";
import { SiteHeader } from "../components/SiteHeader";
import type { ClassificationFixControl } from "../components/paper/ClassificationFix";
import type { SummaryReportControl } from "../components/paper/SummaryReport";
import type { LibraryControl } from "../components/paper/LibraryBlock";
import { LoadFailed } from "../components/states/LoadFailed";
import { Offline } from "../components/states/Offline";
import { NotFound } from "../components/states/NotFound";
import { PageLoading } from "../components/states/PageLoading";
import type { LibraryRemoveRefusal, PaperPage as PaperPageData } from "../datasource/types";
import { CoveragePage, NUMBER_LINK_CLASS } from "../pages/CoveragePage";
import { HomePage } from "../pages/HomePage";
import { LibraryPage } from "../pages/LibraryPage";
import { libraryFiltersOf, validateLibrarySearch } from "../pages/library-filters";
import { LoginPage } from "../pages/LoginPage";
import { NoticePage } from "../pages/NoticePage";
import { PaperPage } from "../pages/PaperPage";
import { PdfNotFoundPage } from "../pages/PdfNotFoundPage";
import { QaPage, type QaAddress } from "../pages/QaPage";
import { SearchPage } from "../pages/SearchPage";
import { TrendPage } from "../pages/TrendPage";
import { UploadPage } from "../pages/UploadPage";
import { isPaperId } from "../pages/paper-format";
import { validateSearchParams, type SearchParams } from "../pages/search-filters";
import { validateTrendParams, type TrendSearch } from "../pages/trend-params";
import type { Member, ReadAs } from "../datasource/types";
import { classificationFixesQuery, useSendClassificationFix } from "./classification-fix";
import { useSendSummaryReport } from "./summary-report";
import { alreadyFollowed, libraryShown, useFollowMemberChange, useLibraryChange } from "./library-change";
import { useMemberChangeHints } from "./member-broadcast";
import { removeBlockedBy, usePaperMyPdf } from "./paper-my-pdf";
import { useUploadsDone } from "./upload-queries";
import { memberSwapInProgress, resumeUploads, subscribeUploads, switchUploadsTo, uploadSnapshot, watchCachedMember } from "./upload-session";
import { isQaPath, memberToKeep, type ShownMember } from "./qa-member";
import { cubeQuery, displayNamesQuery, hasHeldRows, paperQuery, thisWeekQuery } from "./paper-queries";
import { PAGE_FRAME_CLASS, PlainMain, rootRoute } from "./root";
import {
  clearMemberQueries,
  loadMember,
  meQuery,
  memberGeneration,
  pendingMemberCheck,
  trackMemberCheck,
  useCachedMemberId,
  useMemberSwaps,
  validateLoginSearch,
  type MemberCheckVerdict,
} from "./session";

// 成員版的路由表（Story 3.5）：
// - /login：登入頁（開發與試用期間是假登入頁），不用登入。
// - 其他成員版的頁面都在「要登入」的外框（app）底下：每次進頁面先問「我是誰」。例外：在問答頁只換網址參數時沿用原本的成員
//   （Kevin 2026-12-17 選 B，條件見 qa-member.ts；換人確認、登出、清快取之後的下一次一定照問）。
//   沒登入（401）就到登入頁，網址帶 next（登入後回到原本那一頁）；本來在站內（快取裡有上一次的成員）
//   才是「登入過期」，多帶 expired，登入頁顯示「登入過期，請重新登入」。直接打開網址時快取是空的，不顯示。
//   「我是誰」問不到（網路、伺服器錯誤）是全站共用的「載入失敗」。
// - /：系統首頁（三步版，Story 4.5、9.6），也是登入後第一頁（之前是找論文、更早是使用須知，AR-67）。資料在頁面裡讀，
//   每個區塊各自載入、各自出錯；任何一個 API 回 401 時照登入過期處理，成員專屬的讀取回 409 時照「發現換人」處理。
// - /search：找論文（Story 3.14 成員版）。篩選與目前顯示幾篇都寫進網址（AD-21），路由驗證網址參數；
//   資料在頁面裡讀（篩選列先出來，論文列在讀的時候是骨架），任何一個 API 回 401 時照登入過期處理。
// - /papers/$paperId：論文頁（Story 3.8）。ID 不是 UUID 時不送請求；看不到或不存在（404）時在導覽列下方顯示
//   全站共用的「找不到這一頁」；論文或顯示名稱任一個 API 回 401 時照登入過期處理（清快取、回登入頁）。
//   論文讀到就顯示整頁；顯示名稱沒讀到只有分類那一行顯示訊息條與「重試」（Codex 審查 3.8 中 3、中 6）。
// - /library：我的文獻庫（Story 3.17、6.11）。篩選與「目前顯示幾篇」寫進網址（AD-21、AR-24；library-filters.ts），
//   換篩選回到只列一頁；資料在頁面裡讀，任何一個 API 回 401 時照登入過期處理。
// - /trend：趨勢（Story 9.3、9.4）。看的狀態寫進網址（trend-params.ts）；計數方塊與顯示名稱在路由讀，頁面吃 props；
//   任何一個 API 回 401 時照登入過期處理。示範站沒有這一頁（9.6 再接）。
// - /qa：問答（Story 5.4）。網址只記現在看的是哪一筆紀錄的編號（`entry`，2026-12-16），問題與回答的文字不進網址；任何一個 API（含送出的那一題）回 401 時照登入過期處理，
//   409 時照「發現換人」處理。示範站沒有這一頁。
// - /upload：上傳與匯入（Story 6.8）。資料在頁面裡讀；導覽列的小圓點與輪詢在外框（AppLayout）。示範站沒有這一頁。
// - 找不到的網址由最外層顯示（routes/root.tsx），不用登入。

const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/login",
  validateSearch: validateLoginSearch,
  component: function LoginRoute() {
    return <LoginPage search={loginRoute.useSearch()} />;
  },
});

/**
 * 登入後的頁面共用的外框：導覽列＋這一頁的內容。手機的滿版選單打開時，頁面本身藏起來（設計稿整頁換成選單）。
 * 掛著的時候聽同一個瀏覽器其他分頁的「身分可能變了」（登出、登入成功；routes/member-broadcast.ts，09-H1）。
 */
function AppLayout() {
  const { member, generation, queryClient } = appRoute.useRouteContext();
  const router = useRouter();
  // 掛著的時候讓 beforeLoad 看得到畫面用的成員、它是第幾代確認的，與換頁之前的位置（問答頁只換網址參數時沿用成員，見 appRoute）。
  // 用 useLayoutEffect：在 commit 階段登記與取消，早於子元件的 useEffect（問答頁換網址都在 useEffect 裡），三種時序都不會讀到舊的：
  // - 初掛（第一次載入、從「載入失敗」或登入頁回來）：問答頁掛上時馬上改網址（收下帶來的句子、拿掉編號），那時已經登記好
  //   （第一次載入時路由還沒記下已解析的位置，條件 (a) 不成立，那一次照問）。
  // - 換人重掛（路由換成另一位）：重新掛上的問答頁拿掉上一位的編號時，登記的已經是新的人與新的世代號。
  // - 卸下（到登入頁、外框換成「載入失敗」）：卸下的同一個 commit 就取消，不留已經不在畫面上的外框。
  // 這個 effect 不動焦點、捲動，也不畫東西（問答頁自己的 useLayoutEffect 只動焦點）。
  useLayoutEffect(() => {
    const shown = { member, generation, router };
    shownFrames.set(queryClient, shown);
    return () => {
      if (shownFrames.get(queryClient) === shown) shownFrames.delete(queryClient);
    };
  }, [queryClient, member, generation, router]);
  useMemberChangeHints();
  // 上傳（Story 6.8）：全站共用的上傳狀態換成這一位的（換了人就清掉上一位的）；導覽列的小圓點與輪詢只掛在這裡（示範站沒有）。
  // （上傳頁自己也只用 memberId 相同的那一份，所以換人的那一次畫面不會先看到上一位的列。）
  useLayoutEffect(() => switchUploadsTo(member.member_id), [member.member_id]);
  // 共用的上傳排程每次發收檔前看換人狀態（和上傳頁的 paused 同一個判斷）；換人途中擋下的，快取回到這一位時接著送。
  useLayoutEffect(() => watchCachedMember(() => queryClient.getQueryData(meQuery.queryKey)?.member_id), [queryClient]);
  const cachedMember = useCachedMemberId(queryClient);
  useEffect(() => {
    if (!memberSwapInProgress(cachedMember, member.member_id)) resumeUploads(member.member_id);
  }, [cachedMember, member.member_id]);
  const uploadsDone = useUploadsDone(member.member_id);
  useUploadRefusals(member.member_id);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  return (
    <div className={`${PAGE_FRAME_CLASS} flex min-h-screen flex-col ${mobileMenuOpen ? "max-split:hidden" : ""}`}>
      <SiteHeader member={member} mobileMenuOpen={mobileMenuOpen} onMobileMenuChange={setMobileMenuOpen} uploadsDone={uploadsDone} />
      {/* 標題離導覽列：900px 以上 72px、899px 以下 40px（設計稿）。下內距是內容到頁尾的距離：899px 以下 64px、900px 以上 96px。 */}
      {/* main 也是直排的 flex：頁面可以撐滿剩下的高度（我的文獻庫的底部選取列在清單很短時也貼在頁尾上面；審查 R9）。 */}
      <main className="flex flex-1 flex-col px-gutter-mobile pt-[40px] pb-[64px] tablet:px-gutter-tablet split:pt-[72px] split:pb-24 wide:px-gutter-desktop">
        <Offline />
        {/* 站內有沒有上一頁（「返回」，components/BackButton.tsx）：論文頁、資料涵蓋範圍、使用須知讀它。 */}
        <BackProvider>
          <Outlet />
        </BackProvider>
      </main>
      {/* 全站頁尾（Story 3.15）：和導覽列、內容同一個外框（ADR-0054）。 */}
      <SiteFooter site="member" />
    </div>
  );
}

/**
 * 收檔時伺服器說登入過期（401）或換了人（409）、上傳佇列停下（routes/upload-session.ts 的 `stopped`）：在外框接手，
 * 離開上傳頁之後也照全站做法處理——401 清快取、回登入頁並帶「登入過期」，409 走「發現換人」（換人流程已經做完之後才回來的
 * 舊回應不再跑一次，alreadyFollowed）。每一次停下只處理一次。背景查詢（導覽列、清單、已用空間）的 401、409 不在這裡（安靜地停）。
 * 只看停下的原因（字串），上傳的百分比變了外框不會重畫。
 */
function useUploadRefusals(memberId: string): void {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const router = useRouter();
  const href = useLocation({ select: (location) => location.href });
  const follow = useFollowMemberChange();
  const stoppedNow = () => {
    const shared = uploadSnapshot();
    return shared.memberId === memberId ? shared.stopped : null;
  };
  // 第三個參數：靜態渲染（頁面測試的 react-dom/server）也要有，同一個值。
  const stopped = useSyncExternalStore(subscribeUploads, stoppedNow, stoppedNow);
  const handled = useRef(false);
  useEffect(() => {
    if (stopped === null) {
      handled.current = false;
      return;
    }
    if (handled.current) return;
    handled.current = true;
    if (stopped === "signedOut") {
      void (async () => {
        await clearMemberQueries(queryClient);
        await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
      })();
      return;
    }
    const routeMember = (router.state.matches.at(-1)?.context as { member?: Member } | undefined)?.member?.member_id;
    if (!alreadyFollowed(queryClient, memberId, routeMember)) void follow();
  }, [stopped, memberId, queryClient, navigate, router, href, follow]);
}

/**
 * 已經畫出來的成員版外框（AppLayout 掛著的時候才有；第一次載入、重新整理、外框是「載入失敗」時沒有）：
 * 它用的成員與那一位是第幾代確認的（外框畫出來時 appRoute 的 context），與路由（beforeLoad 從這裡看換頁之前已解析的位置）。
 * 路由只寫用到的欄位，免得路由表的型別繞回自己。
 */
type ShownFrame = ShownMember & { router: { state: { resolvedLocation?: { pathname: string; href: string } } } };
const shownFrames = new WeakMap<QueryClient, ShownFrame>();

const appRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: "app",
  beforeLoad: async ({ context, location, preload }) => {
    const { queryClient } = context;
    // 問答頁只換網址參數（Kevin 2026-12-17 選 B）：條件都成立才不問「我是誰」、沿用快取裡的成員，條件與為什麼安全見
    // qa-member.ts。看著一筆紀錄時送出新的一題（網址拿掉編號），「我是誰」剛好失敗也不會整頁換成「載入失敗」、中止那一題。
    // 比的是外框登記的成員（外框畫出來時用的那一位），不是這一層 context：beforeLoad 拿到的 context 已經重設成上一層的。
    // 同一個網址再跑一次（router.invalidate）、換人確認或清快取之後（世代號變了）、「我是誰」正在問或有進行中的「確認登入的人」
    // （另一個分頁的提示、找論文切回視窗；pendingMemberCheck）、第一次進來、從別頁過來、
    // 重新整理、快取清掉或已經是另一位，都照問。
    // `generation`：這一位是第幾代確認的（問之前的世代號；問的途中認出別人、清了快取，下一次換頁會再問一次，往照問那邊錯）。
    const generation = memberGeneration(queryClient);
    const shown = shownFrames.get(queryClient);
    const kept = memberToKeep({
      preload,
      checking: queryClient.getQueryState(meQuery.queryKey)?.fetchStatus === "fetching" || pendingMemberCheck(queryClient) !== undefined,
      from: shown?.router.state.resolvedLocation,
      to: location,
      cached: queryClient.getQueryData(meQuery.queryKey),
      shown,
      generation,
    });
    if (kept !== null) return { member: kept, generation };
    // 換了人（另一個分頁換人登入）時 loadMember 先清掉上一位的查詢快取（審查 F1）。
    const { member, wasSignedIn } = await loadMember(queryClient);
    if (member === null) {
      // 登入過期（或還沒登入）：清掉所有查詢快取，再登入的可能是另一個人。
      await clearMemberQueries(queryClient);
      throw redirect({
        to: "/login",
        search: { next: location.href, ...(wasSignedIn ? { expired: true as const } : {}) },
        replace: true,
      });
    }
    return { member, generation };
  },
  component: AppLayout,
  // 還不知道是誰（沒有導覽列）時的載入中與載入失敗：用沒有導覽列的外框。
  pendingComponent: function AppPending() {
    return (
      <PlainMain>
        <PageLoading />
      </PlainMain>
    );
  },
  errorComponent: function AppLoadFailed() {
    return (
      <PlainMain>
        <LoadFailed />
      </PlainMain>
    );
  },
});

const indexRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/",
  component: function HomeRoute() {
    const navigate = indexRoute.useNavigate();
    const queryClient = useQueryClient();
    const href = useLocation({ select: (location) => location.href });
    // 換了人：整頁重新掛上（同找論文、我的文獻庫；ADR-0055）。
    const swaps = useMemberSwaps(queryClient);
    const { member } = indexRoute.useRouteContext();
    const follow = useFollowMemberChange();
    const paused = useMemberSwapPending(queryClient, member.member_id);
    return (
      <HomePage
        key={`${member.member_id}-${swaps}`}
        memberId={member.member_id}
        paused={paused}
        onMemberChanged={follow}
        onSearch={(q) => void navigate({ to: "/search", search: { q } })}
        onSignedOut={() =>
          void (async () => {
            await clearMemberQueries(queryClient);
            await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
          })()
        }
      />
    );
  },
});

const noticeRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/notice",
  component: NoticePage,
});

// 資料涵蓋範圍（Story 3.15）：計數方塊、顯示名稱（期刊的全名）與「本週新增」的篇數（找論文清單的總篇數）。
// 三個都讀到才顯示；任一個讀不到是「沒有載入成功」（按「重新整理」重讀沒讀到的）；任一個回 401 照登入過期處理。
// 計數方塊與本週新增的查詢在 paper-queries.ts（系統首頁也用；Story 4.5 從這裡搬過去，內容不變）。

const coverageRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/coverage",
  component: function CoverageRoute() {
    const queryClient = useQueryClient();
    const navigate = useNavigate();
    const href = useLocation({ select: (location) => location.href });
    const cube = useQuery(cubeQuery);
    const names = useQuery(displayNamesQuery);
    const thisWeek = useQuery(thisWeekQuery);
    const signedOut = cube.data?.kind === "signedOut" || names.data?.kind === "signedOut" || thisWeek.data?.kind === "signedOut";
    useEffect(() => {
      if (!signedOut) return;
      void (async () => {
        await clearMemberQueries(queryClient);
        await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
      })();
    }, [signedOut, queryClient, navigate, href]);
    if (signedOut) return null;
    const cubeData = cube.data?.kind === "found" ? cube.data.cube : null;
    const namesData = names.data?.kind === "found" ? names.data.names : null;
    // 「本週新增」用找論文清單的總篇數；清單的列不用（列裡有成員專屬的欄位，這裡只要篇數）。
    const listData = thisWeek.data?.kind === "found" ? thisWeek.data.list : null;
    const failed = cube.isError || names.isError || thisWeek.isError || thisWeek.data?.kind === "memberChanged";
    // 快照還沒發佈（snapshot 是 null）不會發生（State Patterns「9.」：空的不會發生）；真的遇到時當成沒有載入成功。
    const noSnapshot = cubeData !== null && cubeData.snapshot === null;
    const snapshot = cubeData?.snapshot ?? listData?.snapshot ?? null;
    const ready = cubeData !== null && cubeData.snapshot !== null && namesData !== null && listData !== null;
    return (
      <CoveragePage
        site="member"
        state={failed || noSnapshot ? "error" : ready ? "ready" : "loading"}
        snapshot={snapshot}
        data={
          ready && cubeData.snapshot !== null
            ? { rows: cubeData.rows, params: cubeData.params, names: namesData, snapshot: cubeData.snapshot, third: listData.total }
            : null
        }
        links={{
          third: (children) => (
            <Link to="/search" search={{ this_week: true }} className={NUMBER_LINK_CLASS}>
              {children}
            </Link>
          ),
        }}
        onRetry={() => {
          for (const query of [cube, names, thisWeek]) {
            if (query.isError || query.data?.kind === "memberChanged") void query.refetch({ cancelRefetch: false });
          }
          if (noSnapshot) void cube.refetch({ cancelRefetch: false });
        }}
      />
    );
  },
});

// 趨勢（Story 9.3～9.5）：計數方塊與顯示名稱（主題、期刊的名稱）。兩個都讀到才顯示；任一個讀不到是「沒有載入成功」
// （按「重新整理」重讀沒讀到的，篩選列留著）；任一個回 401 照登入過期處理（同資料涵蓋範圍）。看的狀態寫進網址（trend-params.ts）；
// 換狀態時換掉這一筆瀏覽紀錄（不多一筆），捲動位置不動（同找論文的篩選）。篇數連到找論文，帶期刊（全部時不帶）、那一年、主題
// （主題交集是兩個主題加 topic_match=all）。
const trendRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/trend",
  validateSearch: validateTrendParams,
  component: function TrendRoute() {
    const params = trendRoute.useSearch();
    const navigate = trendRoute.useNavigate();
    const queryClient = useQueryClient();
    const href = useLocation({ select: (location) => location.href });
    const cube = useQuery(cubeQuery);
    const names = useQuery(displayNamesQuery);
    const signedOut = cube.data?.kind === "signedOut" || names.data?.kind === "signedOut";
    useEffect(() => {
      if (!signedOut) return;
      void (async () => {
        await clearMemberQueries(queryClient);
        await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
      })();
    }, [signedOut, queryClient, navigate, href]);
    if (signedOut) return null;
    const cubeData = cube.data?.kind === "found" ? cube.data.cube : null;
    const namesData = names.data?.kind === "found" ? names.data.names : null;
    const failed = cube.isError || names.isError;
    // 快照還沒發佈（snapshot 是 null）：同資料涵蓋範圍，當成沒有載入成功。
    const noSnapshot = cubeData !== null && cubeData.snapshot === null;
    const ready = cubeData !== null && cubeData.snapshot !== null && namesData !== null;
    return (
      <TrendPage
        state={failed || noSnapshot ? "error" : ready ? "ready" : "loading"}
        snapshot={cubeData?.snapshot ?? null}
        data={ready && cubeData.snapshot !== null ? { rows: cubeData.rows, params: cubeData.params, snapshot: cubeData.snapshot } : null}
        names={namesData}
        params={params}
        onUpdate={(next: TrendSearch) => void navigate({ search: next, replace: true, resetScroll: false })}
        link={(target, children, className, name) => (
          <Link
            to="/search"
            search={{
              journal: target.journals === null ? undefined : target.journals.join(","),
              from: target.from,
              to: target.to,
              topic: target.topics.length === 0 ? undefined : target.topics.join(","),
              // 主題交集的兩個主題：同時符合（Story 3.20）。
              topic_match: target.topics.length >= 2 ? ("all" as const) : undefined,
            }}
            className={className}
            aria-label={name}
          >
            {children}
          </Link>
        )}
        stateLink={(next, children, className) => (
          <Link to="/trend" search={next} replace resetScroll={false} data-trend-back className={className}>
            {children}
          </Link>
        )}
        // 「重新整理」重讀沒讀到的；兩個都讀到了還是「沒有載入成功」（快照還沒發佈，或計數壞掉、stats 丟 RangeError）時重讀計數方塊
        // （審查 P1：按了一定有作用）。
        onRetry={() => {
          const failed = [cube, names].filter((query) => query.isError);
          for (const query of failed) void query.refetch({ cancelRefetch: false });
          if (failed.length === 0) void cube.refetch({ cancelRefetch: false });
        }}
      />
    );
  },
});

const searchRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/search",
  validateSearch: validateSearchParams,
  component: function SearchRoute() {
    const params = searchRoute.useSearch();
    const navigate = searchRoute.useNavigate();
    const queryClient = useQueryClient();
    const href = useLocation({ select: (location) => location.href });
    const memberChanged = useMemberCheckWhileHolding();
    // 寫入時後端說換了人（409，ADR-0055）的次數：和切回視窗確認到換人一樣，整頁重新掛上。
    const swaps = useMemberSwaps(queryClient);
    const { member } = searchRoute.useRouteContext();
    const follow = useFollowMemberChange();
    const paused = useMemberSwapPending(queryClient, member.member_id);
    return (
      <SearchPage
        // 換了人：整頁重新掛上（快取已經清掉，清單照新的人重讀；每一列按過的狀態也不留）。路由的成員換了（換網址時
        // 「我是誰」認到別人）也一樣：不留上一位的 placeholder 與列的狀態（審查 fix1 H1）。
        key={`${member.member_id}-${memberChanged}-${swaps}`}
        memberId={member.member_id}
        paused={paused}
        onMemberChanged={follow}
        params={params}
        // 篩選改了：換掉這一筆瀏覽紀錄（不是每勾一個就多一筆），捲動位置不動。下一組條件用函式從最新的網址算
        // （上一次換頁還在等「我是誰」時，畫面拿到的條件是舊的；審查 S1-4）。
        onUpdate={(change) =>
          void navigate({ search: (current: SearchParams) => change(current), replace: true, resetScroll: false })
        }
        onSignedOut={() =>
          void (async () => {
            await clearMemberQueries(queryClient);
            await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
          })()
        }
      />
    );
  },
});

/**
 * 換人進行中：快取裡「我是誰」已經是另一位（loadMember、換人流程問到的），路由的 context 還是上一位（路由還沒重跑完）。
 * 這段期間找論文、我的文獻庫不讀成員專屬的資料（清單是骨架）：用 context 的成員讀一定是 409，還會再觸發一輪換人流程
 * （審查 fix2 N1）。路由換成新的人之後頁面因 key 重新掛上，一掛上就用新的人讀。快取裡沒有「我是誰」（登出、清快取的途中）不算。
 */
function useMemberSwapPending(queryClient: QueryClient, memberId: string): boolean {
  const cached = useCachedMemberId(queryClient);
  return cached !== undefined && cached !== memberId;
}

/**
 * 範圍「我的文獻庫」有本頁移出暫留的列時，清單切回視窗不重讀（paperListQuery），所以另一個分頁換人登入時這一頁看不出來，
 * 暫留列的「加入我的文獻庫」會用新登入的人的身分加進他的文獻庫（Gemini 參考審查第 1 條；第 2 輪 G1）。
 * 切回這個分頁時，有暫留列就先問一次「我是誰」（loadMember，和每次進頁面一樣）：
 * - 還是同一位：不動，暫留列留著。
 * - 換了人（loadMember 清了快取）：找論文立刻重新掛上（同步重畫，上一位的清單馬上離開畫面、換成骨架，不等導覽列重問），
 *   再重跑路由的登入檢查（導覽列換成新的人）。
 * - 沒有人：和清單回 401 一樣清快取、回登入頁並帶 expired（登入過期；確認審查 D2）。
 * - 問不到（網路、伺服器錯誤）：不動。
 * 確認進行中這一頁的加入／移出先等結果，換了人或沒有人就不送（trackMemberCheck、sendLibraryChange；確認審查 D1）。
 */
function useMemberCheckWhileHolding(): number {
  const queryClient = useQueryClient();
  const router = useRouter();
  // 這個分頁看到換人幾次：給找論文當 key，換人就重新掛上（快取清掉之後，畫面上的查詢不會自己重讀）。
  const [changes, setChanges] = useState(0);
  useEffect(() => {
    const { confirm, leave } = memberCheckOnReturn(queryClient, {
      swap: () => flushSync(() => setChanges((count) => count + 1)),
      toLogin: async () => {
        await router.navigate({ to: "/login", search: { next: router.state.location.href, expired: true as const }, replace: true });
      },
      reload: () => router.invalidate(),
    });
    // confirm 不會 reject（見 memberCheckOnReturn）。
    const onFocus = () => void confirm("focus");
    const onVisibility = () => {
      if (document.visibilityState === "hidden") {
        leave();
        return;
      }
      // 視窗沒有被選取時變得看得見（例如蓋住它的視窗移開了）：之後點回來的 focus 要能算成新的一次（epic-3l C 確認 N2）。
      void confirm("visible", document.hasFocus());
    };
    // 和 TanStack Query 判斷「切回視窗」一樣聽 window 的 visibilitychange（document 發的會冒泡上來）。
    window.addEventListener("focus", onFocus);
    window.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("visibilitychange", onVisibility);
    };
  }, [queryClient, router]);
  return changes;
}

/**
 * 切回視窗時的確認（useMemberCheckWhileHolding 在 focus、分頁變回看得見時呼叫 `confirm`，分頁藏起來時呼叫 `leave`；
 * 拆出來是為了不靠畫面也能測）。
 * `swap`：換了人時同步重新掛上找論文；`toLogin`：沒有人時回登入頁；`reload`：重跑路由的登入檢查。
 * `confirm` 回一個 promise，確認（含收尾）做完才結束，**不會 reject**（中途的例外收在這裡：事件入口沒有人能處理，
 * 留著會變成沒接住的錯誤；epic-3l C 審查 X4）；畫面不等它。
 * - 同一次切回只確認一次（#114 收尾 S4）：分頁切回來時 focus 與「變回看得見」兩個事件都會來，不管一起來、或第二個晚到
 *   （第一次已經做完），都不再確認。怎麼認「新的一次切回」（epic-3l C 審查 X3）：分頁藏起來（`leave`）之後；或同一種事件又來了
 *   （視窗要先失焦才會再 focus、分頁要先藏起來才會再變回看得見，所以同一種事件第二次來表示中間離開過）；或「變回看得見」
 *   那一刻視窗沒有被選取（`focused` 是 false，入口傳 document.hasFocus()），那一次的確認做完之後才來的 focus（epic-3l C 確認 N2：
 *   視窗沒被選取時變得看得見，之後才點回來；做完之前就來的 focus 當成同一次，因為切分頁時 focus 可能比選取晚一點到）。
 *   不聽視窗失焦事件（blur）：建置檢查（tailwind-guard）把 "blur" 這個字當成不產生 CSS 的類別。
 *   還做不到的情況（epic-3l C 確認 N7）：「變回看得見」那一刻視窗本來就是選取狀態、而且沒有 focus（例如鎖螢幕再解鎖），之後切到別的
 *   瀏覽器視窗再點回來只來 focus，會被當成同一次而不確認；以及視窗沒被選取時變得看得見、那一次確認還在路上就切走再點回來。
 *   兩種都不會送錯人：寫入帶 readAs，後端回 409、跑換人流程。
 * - 新的一次就算上一次還沒做完也照常確認，而且**重新問一次**「我是誰」（epic-3l C 確認 N1）：上一次的請求還在路上時，
 *   TanStack 會把新的問題併進那個請求（那是在別的分頁換人之前送出的，答案可能是舊的），所以先取消它（取消後它的回應不寫進快取，
 *   也不會蓋掉新的答案）再問。上一次的確認改成跟著新的一次的結果（等著它的加入／移出也一樣），不自己收尾、不當成「問不到」。
 *   接手的是正在問的那一次（不一定是上一次：上一次可能只是在等它），它和等著它的每一次都跟著新的一次的結果。其他情況（上一次已經問到答案、正在清快取或
 *   重新掛上，或請求因為離線暫停）先等它做完：它認出換了人、也把換畫面或回登入頁做完了，這一次就沿用「換了人」、不再問
 *   （epic-3n C-5）；它的結果是同一位或問不到，或換人那一步中途失敗，才再問一次（後者等著的寫入一律不送；問到沒有人時補回登入頁，不再換一次畫面）。
 * - 確認途中丟例外（清快取、重新掛上失敗）：一律當成「換了人」收尾，等著的加入／移出不送、按鈕回到按之前的樣子
 *   （#114 收尾 G5：本來確認永遠沒有結果，按鈕一直停在送出中）。當成「換了人」是因為走到那裡時已經知道不是同一位，
 *   或是沒有人；不能當成同一位送出。
 * - 問「我是誰」那一步（loadMember）丟例外：世代號（換人就加 1）變了就是「換了人」——loadMember 認出別人、開始清上一位的
 *   快取時世代號先加 1，之後清快取才失敗；或是問的期間別的流程已經清過。沒變才是「問不到」（epic-3l C 審查 X1）。
 * 「我是誰」一直沒有回來（不是例外）時確認也一直沒有結果，按鈕會停在送出中：要修只能加計時器，這一輪不做（決定紀錄 C）；
 * 離開再切回來的那一次會重新問，問到了，上一次等著的也跟著有結果（N1）。
 */
export function memberCheckOnReturn(
  queryClient: QueryClient,
  actions: { swap: () => void; toLogin: () => Promise<void> | void; reload: () => Promise<void> | void },
): { confirm: (event: "focus" | "visible", focused?: boolean) => Promise<void>; leave: () => void } {
  // 這一次切回已經來過的事件（新的一次切回時清掉）。
  let seen = new Set<"focus" | "visible">();
  // 這一次切回是「變回看得見、視窗沒有被選取」開始的：那一次的確認做完了沒（N2）。
  let unfocusedStart: { done: boolean } | undefined;
  // 最近一次的確認：還沒有結果時，新的一次接手（`taker`：接手的那一次，結果照它的）。
  // `handled`：認出換人或登入過期之後，換畫面或回登入頁已經做完（照用別一次的結果時，也照用它的這個記號）。
  type Check = {
    verdict: Promise<MemberCheckVerdict>;
    settled: boolean;
    asked: boolean;
    handled: boolean;
    taker?: Check;
  };
  let latest: Check | undefined;
  // 現在正在問「我是誰」的那一次（不一定是最近一次：最近一次可能只是在等它）。
  let asker: Check | undefined;
  const check = async () => {
    let resolve: (verdict: MemberCheckVerdict) => void = () => {};
    const mine: Check = {
      verdict: new Promise<MemberCheckVerdict>((done) => (resolve = done)),
      settled: false,
      asked: false,
      handled: false,
    };
    trackMemberCheck(queryClient, mine.verdict);
    const previous = latest;
    latest = mine;
    const settle = (verdict: MemberCheckVerdict) => {
      if (mine.settled) return;
      mine.settled = true;
      resolve(verdict);
    };
    // 上一次認出換了人、但換畫面或回登入頁沒做完（中途丟例外）：這一次照樣再問；問到沒有人就回登入頁（補做），
    // 問到的是現在的人就不再換一次畫面。不管哪一種，等著的寫入一律當成「換了人」，不送（epic-3n PR D，Codex 審查中 1）。
    let carriedChange = false;
    try {
      if (previous !== undefined && !previous.settled) {
        // 接手的是「正在問的那一次」，不一定是上一次：上一次如果只是在等更早的那一次，路上的請求是更早那一次的；
        // 只把上一次當成正在問而取消請求，會讓更早那一次問不到答案、提早放行它等著的寫入（epic-3n PR D，Codex 審查中 2）；
        // 完全不接手，請求一直不回來時之後每一次都只能等（epic-3n PR D 確認審查）。
        const current = asker;
        if (current !== undefined && !current.settled && !current.asked && queryClient.getQueryState(meQuery.queryKey)?.fetchStatus === "fetching") {
          // 那一次的「我是誰」還在路上：它（以及等著它的每一次）跟著這一次的結果；取消那個請求（取消後回應不寫進快取），
          // 下面重新問（N1）。
          current.taker = mine;
          await queryClient.cancelQueries({ queryKey: meQuery.queryKey, exact: true });
        } else {
          // 上一次已經問到答案、正在清快取或重新掛上，或請求因為離線暫停（fetchStatus 是 "paused"）：等它做完。
          // 它認出換了人（或登入過期）時，這一次就是同一個結果，不再問：再問一次會因為快取已經是新的人而判成「同一個人」，
          // 讓等著的寫入照舊帶上一個人送出（epic-3n C-5）；登入過期時也不會再回登入頁一次。
          const verdict = await previous.verdict;
          // 上一次被更晚的一次接手了：結果就是接手那一次問到的，照用（連同它換畫面或回登入頁做完了沒）。
          if (previous.taker !== undefined) {
            mine.handled = previous.taker.handled;
            settle(verdict);
            return;
          }
          if (verdict === "changed") {
            if (previous.handled) {
              // 照用「已經處理過」：之後等著這一次的那一次也就不會再回登入頁一次（epic-3n PR D 確認審查）。
              mine.handled = true;
              settle("changed");
              return;
            }
            carriedChange = true;
          }
        }
      }
      const generation = memberGeneration(queryClient);
      let member;
      let failed = false;
      asker = mine;
      try {
        ({ member } = await loadMember(queryClient));
      } catch {
        failed = true;
      }
      mine.asked = true;
      if (asker === mine) asker = undefined;
      // 問的期間又切回來、新的一次接手了：這個答案（或例外）可能是舊的，不照它做（N1）。
      if (mine.taker !== undefined) {
        const verdict = await mine.taker.verdict;
        mine.handled = mine.taker.handled;
        settle(carriedChange ? "changed" : verdict);
        return;
      }
      if (failed) {
        settle(carriedChange || memberGeneration(queryClient) !== generation ? "changed" : "unknown");
        return;
      }
      if (member !== null && memberGeneration(queryClient) === generation) {
        settle(carriedChange ? "changed" : "same");
        return;
      }
      if (member === null) {
        // 本來在站內（有暫留列）才會走到這裡，所以是登入過期（和 SearchRoute 的 onSignedOut 一樣）。
        await clearMemberQueries(queryClient);
        // 先記「已經處理」再結算：等著這一次的下一次一醒來就看得到（回登入頁這一步本身不會失敗到需要重做）。
        mine.handled = true;
        settle("changed");
        await actions.toLogin();
        return;
      }
      // 換了人：先同步重畫（重新掛上），再讓等著的加入／移出知道結果，最後才重問導覽列的人。
      actions.swap();
      mine.handled = true;
      settle("changed");
      await actions.reload();
    } finally {
      // 上面已經有結果時這一行沒有作用。
      settle("changed");
    }
  };
  return {
    confirm: async (event, focused = true) => {
      const afterUnfocusedStart = event === "focus" && unfocusedStart?.done === true;
      const sameReturn = seen.size > 0 && !seen.has(event) && !afterUnfocusedStart;
      if (!sameReturn) {
        seen = new Set();
        unfocusedStart = undefined;
      }
      seen.add(event);
      if (sameReturn) return;
      const job = { done: false };
      if (event === "visible" && !focused) unfocusedStart = job;
      try {
        if (queryClient.getQueryCache().findAll({ queryKey: ["paper-list"], type: "active", predicate: hasHeldRows }).length === 0) return;
        await check();
      } catch {
        // 等著的加入／移出已經在 finally 收到結果；這裡只是不讓錯誤留在事件入口（見上面）。
      } finally {
        job.done = true;
      }
    },
    leave: () => {
      seen = new Set();
      unfocusedStart = undefined;
    },
  };
}

const libraryRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/library",
  validateSearch: validateLibrarySearch,
  component: function LibraryRoute() {
    const search = libraryRoute.useSearch();
    const navigate = libraryRoute.useNavigate();
    const queryClient = useQueryClient();
    const href = useLocation({ select: (location) => location.href });
    // 寫入時後端說換了人（409，ADR-0055）：整頁重新掛上，清單照現在的人重讀（移出留在原地的列也不留）。
    // 路由的成員換了（換網址時「我是誰」認到別人）也一樣：不留上一位的 placeholder、「已移出」與「復原」（審查 fix1 H1）。
    const swaps = useMemberSwaps(queryClient);
    const { member } = libraryRoute.useRouteContext();
    const follow = useFollowMemberChange();
    const paused = useMemberSwapPending(queryClient, member.member_id);
    return (
      <LibraryPage
        key={`${member.member_id}-${swaps}`}
        memberId={member.member_id}
        paused={paused}
        onMemberChanged={follow}
        shown={search.shown}
        onMore={(next) => void navigate({ search: { ...search, shown: next }, replace: true, resetScroll: false })}
        filters={libraryFiltersOf(search)}
        onFilters={(filters) => void navigate({ search: filters, replace: true, resetScroll: false })}
        onSignedOut={() =>
          void (async () => {
            await clearMemberQueries(queryClient);
            await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
          })()
        }
      />
    );
  },
});

// 上傳與匯入（Story 6.8）：資料在頁面裡讀；第一次讀就 401 照登入過期、409 照「發現換人」處理（輪詢再讀時不處理）。
// 換了人時整頁重新掛上（同我的文獻庫），上一位這一頁選的 PDF、勾選框都不留；換人進行中不讀（memberSwapInProgress，見下面）。
// 寫入（建批次、重試、刪除）回 409 時，換人流程已經做完之後才回來的舊回應不再跑一次（alreadyFollowed，同 useLibraryChange）；
// 收檔的 401、409 由外框（useUploadRefusals）接手。換人途中（paused）頁面不讀、不送寫入。
const uploadRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/upload",
  component: function UploadRoute() {
    const navigate = uploadRoute.useNavigate();
    const router = useRouter();
    const queryClient = useQueryClient();
    const href = useLocation({ select: (location) => location.href });
    const swaps = useMemberSwaps(queryClient);
    const { member } = uploadRoute.useRouteContext();
    const follow = useFollowMemberChange();
    // 換人途中：快取的「我是誰」不是路由的這一位。和 useMemberSwapPending 不同，快取裡暫時沒有「我是誰」也算（換人流程清快取
    // 之後、寫回新的人之前，畫面會先重畫一次；這時讀會用上一位的身分送出，PR 5 第二輪修正 G4 量到的）。
    // 共用的上傳排程發收檔前用同一個判斷（memberSwapInProgress）。
    const paused = memberSwapInProgress(useCachedMemberId(queryClient), member.member_id);
    const routeMember = () => (router.state.matches.at(-1)?.context as { member?: Member } | undefined)?.member?.member_id;
    return (
      <UploadPage
        key={`${member.member_id}-${swaps}`}
        memberId={member.member_id}
        paused={paused}
        onMemberChanged={() => (alreadyFollowed(queryClient, member.member_id, routeMember()) ? Promise.resolve() : follow())}
        onSignedOut={() =>
          void (async () => {
            await clearMemberQueries(queryClient);
            await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
          })()
        }
      />
    );
  },
});

/**
 * 問答頁的網址參數（Story 5.5）：`tab=history` 是手機的「紀錄」分頁（帳號選單與使用須知的「我的問答紀錄」）；`q`、`scope` 是
 * 找論文「把這句話帶到問答」帶來的（scope 的字和找論文相同，所有追蹤期刊不寫），頁面收下之後就從網址拿掉；`entry` 是回答區
 * 現在畫的那一筆紀錄的編號（2026-12-16），重新整理、按「返回」回得到同一題。看不懂的丟掉；`q` 與 `entry` 同時有就照 `q`。
 */
export interface QaSearch {
  tab?: "history";
  q?: string;
  scope?: "lab" | "personal";
  entry?: string;
}
/** 紀錄編號只收標準寫法的 UUID（小寫、有連字號），其他的不送請求。 */
const QA_ENTRY = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export function validateQaSearch(search: Record<string, unknown>): QaSearch {
  const { tab, q, scope, entry } = search;
  // 路由會把看起來像數字、true／false 的 q 先轉掉（同找論文）。
  const carried = ["string", "number", "boolean"].includes(typeof q) && String(q).trim() !== "" ? String(q) : undefined;
  // 看不懂的要明確寫成 undefined：只是不回傳的話，路由會把網址上原本的值接回來。
  return {
    tab: tab === "history" ? tab : undefined,
    q: carried,
    scope: scope === "lab" || scope === "personal" ? scope : undefined,
    entry: carried === undefined && typeof entry === "string" && QA_ENTRY.test(entry) ? entry : undefined,
  };
}

/** 網址這一刻的樣子。正要離開問答頁（位置在換頁一開始就換成目的地，頁面還在）是 null。路由比對網址不分大小寫。 */
function qaAddress({ pathname, search, state }: { pathname: string; search: Record<string, unknown>; state: { __TSR_index: number } }): QaAddress | null {
  if (!isQaPath(pathname)) return null;
  return { step: state.__TSR_index, entry: validateQaSearch(search).entry ?? null };
}

const qaRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/qa",
  validateSearch: validateQaSearch,
  component: function QaRoute() {
    const navigate = qaRoute.useNavigate();
    const router = useRouter();
    const queryClient = useQueryClient();
    const href = useLocation({ select: (location) => location.href });
    const address = useLocation({ select: qaAddress, structuralSharing: true });
    // 換了人（另一個分頁換人登入）：整頁重新掛上，上一位的問題與回答不留、還在讀的串流中止（同我的文獻庫）。
    const swaps = useMemberSwaps(queryClient);
    const { tab, q, scope } = qaRoute.useSearch();
    const { member } = qaRoute.useRouteContext();
    const follow = useFollowMemberChange();
    const paused = useMemberSwapPending(queryClient, member.member_id);
    const shownFor = `${member.member_id}-${swaps}`;
    const [arrivedAs] = useState(shownFor);
    // 最近一次換到別步是按連結還是上一頁、下一頁：步數看不出來（退一步再按連結，步數一樣）。改網址（replace）不算換步。
    const walked = useRef(false);
    useEffect(
      () =>
        router.history.subscribe(({ action }) => {
          if (action.type !== "REPLACE") walked.current = action.type !== "PUSH";
        }),
      [router],
    );
    return (
      <QaPage
        key={shownFor}
        memberId={member.member_id}
        paused={paused}
        onMemberChanged={follow}
        historyTab={tab === "history"}
        onHistoryTab={(history) =>
          void navigate({ search: (now: QaSearch) => ({ ...now, tab: history ? "history" : undefined }), replace: true, resetScroll: false })
        }
        carried={q === undefined ? null : { question: q, scope: scope ?? "tracked" }}
        onCarried={() => void navigate({ search: (now: QaSearch) => ({ ...now, q: undefined, scope: undefined }), replace: true, resetScroll: false })}
        address={address}
        // 在這一頁上換了人：網址上的是上一位的紀錄，不讀，頁面會把它拿掉。
        openAddress={shownFor === arrivedAs}
        walkedBack={() => walked.current}
        onEntry={(entry, step) => {
          // 照最新的位置再看一次：已經是這個編號、或使用者剛按了別的連結或上一頁，就不寫（會把那一次換頁取消掉）。
          const now = qaAddress(router.latestLocation);
          if (now === null || now.step !== step || now.entry === entry) return;
          void navigate({ search: (rest: QaSearch) => ({ ...rest, entry: entry ?? undefined }), replace: true, resetScroll: false });
        }}
        onSignedOut={() =>
          void (async () => {
            await clearMemberQueries(queryClient);
            await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
          })()
        }
      />
    );
  },
});

// 元件示範頁只在開發環境（Story 3.2）：正式建置時 import.meta.env.DEV 是 false，這一段連同動態 import
// 整個被拿掉，建置結果沒有這個路由、元件與示範頁的文字（e2e/dev-only.spec.ts 檢查）。不用登入。
function devRoutes() {
  const devLayout = createRoute({
    getParentRoute: () => rootRoute,
    id: "dev",
    component: function DevLayout() {
      return (
        <PlainMain>
          <Outlet />
        </PlainMain>
      );
    },
  });
  return [
    devLayout.addChildren([
      createRoute({
        getParentRoute: () => devLayout,
        path: "/dev/components",
        component: lazyRouteComponent(() => import("../pages/DevComponentsPage"), "DevComponentsPage"),
      }),
    ]),
  ] as const;
}

/**
 * 論文頁＋顯示名稱：顯示名稱沒讀到時只有分類那一行顯示訊息條；按「重試」回 401 時照登入過期處理。
 * `readAs`：這份論文頁資料是用誰的身分讀的（loader 記下的），加入／移出帶它（ADR-0055）。
 */
function PaperWithNames({ page, readAs }: { page: PaperPageData; readAs: ReadAs }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const href = useLocation({ select: (location) => location.href });
  const names = useQuery(displayNamesQuery);
  const signedOut = names.data?.kind === "signedOut";
  useEffect(() => {
    if (!signedOut) return;
    void (async () => {
      await clearMemberQueries(queryClient);
      await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
    })();
  }, [signedOut, queryClient, navigate, href]);
  const myPdf = usePaperMyPdf(page, readAs);
  const library = usePaperLibrary(page, readAs, removeBlockedBy(page, myPdf.pdfShown));
  const fix = useClassificationFix(page, readAs);
  const report = useSummaryReport(page, readAs);
  if (signedOut) {
    return null;
  }
  return (
    <PaperPage
      page={{ ...fix.page, zh_summary: report.zhSummary }}
      classificationFix={fix.control}
      summaryReport={report.control}
      names={names.data?.kind === "found" ? names.data.names : null}
      onRetryNames={() => void names.refetch({ cancelRefetch: false })}
      library={library}
      findSimilar
      myPdf={myPdf.control}
    />
  );
}

/**
 * 論文頁的「我的文獻庫」（Story 3.17）：照 API 的 `in_my_library` 顯示；按了之後送出，成功才換樣子
 * （快取裡這一篇也跟著改，見 useLibraryChange）。送出中再按不會再送一次。
 * 按過之後的結果只對「按的時候那一份論文頁資料」有效：路由換了一篇論文或重讀了（`page` 換成新的一份），
 * 就照新的 `in_my_library` 顯示，不沿用舊的狀態（審查 F9）。移出時已經不在（404）也算移出了。
 * 寫入帶 `readAs`（loader 讀這一頁時的成員），不是路由 context 現在的成員：409 之後路由先換成下一位、論文頁在背景重讀，
 * 重讀回來之前畫面還是上一位的資料，這時再按一次也要帶上一位（後端回 409，不會寫進下一位的文獻庫；審查 fix1 H2）。
 * `blockedBy`（Story 6.10）：有自己的 PDF、或是自己手填的書目時，「移出」不送出，只展開／收起原因；畫面以為可以移出、
 * 後端回 409 拒絕時（例如在別的分頁剛上傳了 PDF）也顯示那一句原因。
 */
function usePaperLibrary(page: PaperPageData, readAs: ReadAs, blockedBy: LibraryRemoveRefusal | null): LibraryControl {
  // 顯示中的原因，和顯示時的 `blockedBy`：擋下的理由變了（例如刪掉了 PDF）就不再顯示。後端拒絕的那一次 `blockedBy` 是 null。
  const [why, setWhy] = useState<{ reason: LibraryRemoveRefusal; blockedBy: LibraryRemoveRefusal | null } | null>(null);
  const onRefused = useCallback((reason: LibraryRemoveRefusal) => setWhy({ reason, blockedBy: null }), []);
  // 論文頁不套用「舊 409 不重跑」（#114 收尾 R3-3）：背景重讀失敗、畫面停在上一位的資料時，按下去照常跑換人流程。
  const change = useLibraryChange(readAs, { skipOld409: false, onRefused });
  const [changed, setChanged] = useState<{ page: PaperPageData; inLibrary: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [focusToken, setFocusToken] = useState(0);
  // 連點兩下時第二下還看不到 busy（同一次畫面），用 ref 擋。
  const sending = useRef(false);
  const run = (action: "add" | "remove") => {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    void change(page.paper.id, action).then((outcome) => {
      sending.current = false;
      setBusy(false);
      if (outcome !== "failed") {
        setChanged({ page, inLibrary: action === "add" });
        setFocusToken((token) => token + 1);
        setWhy(null);
      }
    });
  };
  return {
    inLibrary: libraryShown(page, changed),
    busy,
    focusToken,
    onAdd: () => run("add"),
    onRemove: () => {
      if (blockedBy !== null) {
        setWhy(why !== null && why.blockedBy === blockedBy ? null : { reason: blockedBy, blockedBy });
        return;
      }
      run("remove");
    },
    why: why !== null && why.blockedBy === blockedBy ? why.reason : null,
    removeBlocked: blockedBy !== null,
  };
}

/**
 * 論文頁的修正分類（Story 3.11）：送出帶 `readAs`（同 usePaperLibrary，ADR-0055）。成功之後這一份論文頁資料的分類區塊
 * 換成 API 回的（「◆ 已核對」＋人數，中文重點的標章因此改寫全文）；同 usePaperLibrary，只對按的時候那一份資料有效。
 * 歷史按「N 位成員修正過」才讀；讀到 401 照登入過期處理，409 照「發現換人」處理，其他沒讀到就不顯示（沒有設計稿，列給 Kevin）。
 */
function useClassificationFix(page: PaperPageData, readAs: ReadAs): { page: PaperPageData; control: ClassificationFixControl } {
  const sendFix = useSendClassificationFix(readAs);
  const follow = useFollowMemberChange();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const href = useLocation({ select: (location) => location.href });
  const [changed, setChanged] = useState<{ page: PaperPageData; classification: PaperPageData["classification"] } | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const history = useQuery({ ...classificationFixesQuery(page.paper.id, readAs), enabled: historyOpen && readAs !== undefined });
  const kind = history.data?.kind;
  useEffect(() => {
    if (kind === "memberChanged") {
      void follow();
    } else if (kind === "signedOut") {
      void (async () => {
        await clearMemberQueries(queryClient);
        await navigate({ to: "/login", search: { next: href, expired: true as const }, replace: true });
      })();
    }
  }, [kind, follow, queryClient, navigate, href]);
  const shown = changed !== null && changed.page === page ? { ...page, classification: changed.classification } : page;
  return {
    page: shown,
    control: {
      send: async (body) => {
        const fixes = await sendFix(page.paper.id, body);
        if (fixes === null) return false;
        setChanged({ page, classification: fixes.classification });
        return true;
      },
      historyOpen,
      onToggleHistory: () => setHistoryOpen((open) => !open),
      history: history.data?.kind === "found" ? history.data.fixes.history : null,
    },
  };
}

/**
 * 論文頁的回報錯誤（Story 3.12）：送出帶 `readAs`（同 useClassificationFix，ADR-0055）與草稿記下的那一筆中文重點的
 * `zh_summary_id`（ADR-0064；開始填的時候畫面上那一筆，由 SummaryReportArea 記，不在送出那一刻從畫面取，10-H1）。
 * 成功之後這一份論文頁資料的中文重點區塊換成 API 回的（那一欄多了「有成員回報可能有誤」）；
 * 同 usePaperLibrary，只對按的時候那一份資料有效。
 */
function useSummaryReport(page: PaperPageData, readAs: ReadAs): { zhSummary: PaperPageData["zh_summary"]; control: SummaryReportControl } {
  const sendReport = useSendSummaryReport(readAs);
  const [changed, setChanged] = useState<{ page: PaperPageData; zhSummary: PaperPageData["zh_summary"] } | null>(null);
  const shown = changed !== null && changed.page === page ? changed.zhSummary : page.zh_summary;
  return {
    zhSummary: shown,
    control: {
      send: async (body) => {
        const zhSummary = await sendReport(page.paper.id, body);
        if (zhSummary === null) return false;
        if (zhSummary === "summaryChanged") return "summaryChanged";
        setChanged({ page, zhSummary });
        return true;
      },
    },
  };
}

const paperRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/papers/$paperId",
  // 離開這一頁就丟掉路由記住的資料：登出再換人登入時，不會先顯示上一位看過的論文頁再重新讀。
  gcTime: 0,
  loader: async ({ params, context, location }) => {
    const { queryClient } = context;
    if (!isPaperId(params.paperId)) {
      return { kind: "notFound" as const };
    }
    // 兩個請求一起送。任一個回 401（登入過期）都回登入頁；論文其他錯誤是整頁「載入失敗」。
    // 顯示名稱的其他錯誤不擋整頁：結果留在查詢快取裡，畫面（PaperWithNames）讀它決定分類那一行怎麼顯示。
    const [paper, names] = await Promise.allSettled([
      queryClient.fetchQuery(paperQuery(params.paperId, context.member.member_id)),
      queryClient.fetchQuery(displayNamesQuery),
    ]);
    const paperSignedOut = paper.status === "fulfilled" && paper.value.kind === "signedOut";
    const namesSignedOut = names.status === "fulfilled" && names.value.kind === "signedOut";
    if (paperSignedOut || namesSignedOut) {
      await clearMemberQueries(queryClient);
      throw redirect({ to: "/login", search: { next: location.href, expired: true as const }, replace: true });
    }
    if (paper.status === "rejected") {
      throw paper.reason;
    }
    const result = paper.value;
    // 帶的預期成員和現在登入的人不同（409，ADR-0055）：畫面照「發現換人」處理（FollowMemberChange）。
    if (result.kind === "memberChanged") {
      return { kind: "memberChanged" as const };
    }
    // signedOut 上面已經處理，剩下的只有 notFound。
    if (result.kind !== "found") {
      return { kind: "notFound" as const };
    }
    // 記下這份資料是用誰的身分讀的（結果的 readAs；不是 context：快取裡同一篇可能是別次讀的）。
    return { kind: "found" as const, page: result.page, readAs: result.readAs };
  },
  // 載入中、載入失敗、找不到也有「返回」（Kevin 2026-12-10：每一種狀態同一條規則）；站內沒有上一頁時和全站共用的一樣。
  pendingComponent: function PaperPending() {
    return (
      <>
        <BackButton />
        <PageLoading />
      </>
    );
  },
  errorComponent: function PaperLoadFailed() {
    return (
      <>
        <BackButton />
        <LoadFailed />
      </>
    );
  },
  component: function PaperRoute() {
    const data = paperRoute.useLoaderData();
    if (data.kind === "notFound") {
      return (
        <>
          <BackButton />
          <NotFound />
        </>
      );
    }
    if (data.kind === "memberChanged") {
      return <FollowMemberChange result={data} />;
    }
    // 換一篇論文、或換成另一位讀的資料時整塊重新掛上（送出中、焦點等元件內的狀態不帶過去；審查 F9、fix1 H2）。
    return <PaperWithNames key={`${data.readAs ?? ""}-${data.page.paper.id}`} page={data.page} readAs={data.readAs} />;
  },
});

/**
 * 論文頁的讀取回 409 member_changed（ADR-0055）：照「發現換人」處理（和寫入的 409 同一個流程），等待期間是載入中。
 * 每拿到一次新的結果（`result` 換了一份）就處理一次。
 */
function FollowMemberChange({ result }: { result: object }) {
  const follow = useFollowMemberChange();
  const handled = useRef<object | null>(null);
  useEffect(() => {
    if (handled.current === result) return;
    handled.current = result;
    void follow();
  }, [result, follow]);
  // 等待期間也是論文頁的載入中，和 PaperPending 一樣放「返回」（審查 Opus 中 3）。
  return (
    <>
      <BackButton />
      <PageLoading />
    </>
  );
}

/** 「找不到這份 PDF」（Story 6.10）：開啟 PDF 的網址打不開時後端轉到這裡（不分原因）。 */
const pdfNotFoundRoute = createRoute({
  getParentRoute: () => appRoute,
  path: "/pdf-not-found",
  component: PdfNotFoundPage,
});

const appTree = appRoute.addChildren([indexRoute, noticeRoute, coverageRoute, trendRoute, searchRoute, libraryRoute, uploadRoute, qaRoute, paperRoute, pdfNotFoundRoute]);

export const routeTree = import.meta.env.DEV
  ? rootRoute.addChildren([loginRoute, appTree, ...devRoutes()])
  : rootRoute.addChildren([loginRoute, appTree]);
