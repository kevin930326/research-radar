import { queryOptions, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link, Outlet, createRoute } from "@tanstack/react-router";
import { useState, type ReactNode } from "react";

import { BackButton, BackProvider } from "../components/BackButton";
import { DemoHeader } from "../components/DemoHeader";
import { SiteFooter } from "../components/SiteFooter";
import { LoadFailed } from "../components/states/LoadFailed";
import { NotFound } from "../components/states/NotFound";
import { Offline } from "../components/states/Offline";
import { PageLoading } from "../components/states/PageLoading";
import { datasource } from "../datasource";
import type { DemoHome, DemoManifest, DemoPaperIndex } from "../datasource/types";
import { CoveragePage, NUMBER_LINK_CLASS } from "../pages/CoveragePage";
import { DemoHomePage, useCanPoint, type Loaded } from "../pages/DemoHomePage";
import { DEMO_PAPERS_QUERY_KEY, DemoPapersPage } from "../pages/DemoPapersPage";
import { DemoPaperPage } from "../pages/DemoPaperPage";
import { TrendPage } from "../pages/TrendPage";
import { validateDemoPapersParams, type DemoPapersParams } from "../pages/demo-papers-filters";
import { isPaperId } from "../pages/paper-format";
import { validateTrendParams, type TrendSearch } from "../pages/trend-params";
import { PAGE_FRAME_CLASS, rootRoute } from "./root";

// 示範站的路由表：使用須知是成員版的頁面，不放。
// - /：首頁（Story 13.4 第一段：靜止版、沒有發現卡，ADR-0085）。有自己的頁框，不套下面的 demoLayout。
// - /papers：論文清單（Story 3.14 示範站）。篩選與目前顯示幾篇都寫進網址（AD-21），路由驗證網址參數。
// - /papers/$paperId：論文頁（Story 3.9）。ID 不是 UUID、或這次匯出的索引裡沒有這一篇：導覽列下方顯示
//   全站共用的「找不到這一頁」。manifest、索引、分片任一個讀不到或形狀不對：整頁「載入失敗」（導覽列照常）。
//   manifest 與索引和論文清單用同一份快取（從清單點進來不再讀一次）。
// - /coverage：資料涵蓋範圍（Story 3.15）。
// - /trend：趨勢（Story 9.6 的示範站那一半，2026-12-12 epic-9e）。和成員版同一個頁面（TrendPage），資料是這次匯出的
//   cube.json 與 taxonomy.json，和資料涵蓋範圍同一份快取。篇數連到論文清單。
// - 其他網址都是「找不到這一頁」。
// 外框和成員版登入後的頁面一樣（ADR-0054 的 PAGE_FRAME_CLASS）：導覽列＋這一頁的內容＋全站頁尾（Story 3.15）。
// 首頁以外的每一頁共用外框（demoLayout）：載入中、載入失敗也畫在導覽列下面（和成員版的論文頁一樣）。
// 899px 以下的滿版選單打開時，頁面本身藏起來（同成員版的外框 routes/member.tsx；選單畫在 Portal 裡，不受影響）。

const demoLayout = createRoute({
  getParentRoute: () => rootRoute,
  id: "demo",
  component: function DemoLayout() {
    const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
    return (
      <div className={`${PAGE_FRAME_CLASS} flex min-h-screen flex-col ${mobileMenuOpen ? "max-split:hidden" : ""}`}>
        <DemoHeader mobileMenuOpen={mobileMenuOpen} onMobileMenuChange={setMobileMenuOpen} />
        {/* 標題離導覽列：900px 以上 72px、899px 以下 40px（設計稿）。下內距是內容到頁尾的距離：899px 以下 64px、900px 以上 96px。 */}
        <main className="flex flex-1 flex-col px-gutter-mobile pt-[40px] pb-[64px] tablet:px-gutter-tablet split:pt-[72px] split:pb-24 wide:px-gutter-desktop">
          <Offline />
          {/* 站內有沒有上一頁（「返回」，components/BackButton.tsx）：論文頁、資料涵蓋範圍讀它。 */}
          <BackProvider>
            <Outlet />
          </BackProvider>
        </main>
        {/* 全站頁尾（Story 3.15）：示範站首頁以外的每一頁都有（首頁有自己的頁尾），和導覽列、內容同一個外框（ADR-0054）。 */}
        <SiteFooter site="demo" />
      </div>
    );
  },
});

const papersRoute = createRoute({
  getParentRoute: () => demoLayout,
  path: "/papers",
  validateSearch: (search: Record<string, unknown>) => validateDemoPapersParams(search),
  component: function DemoPapersRoute() {
    const params = papersRoute.useSearch();
    const navigate = papersRoute.useNavigate();
    return (
      <DemoPapersPage
        params={params}
        // 篩選改了：換掉這一筆瀏覽紀錄（不是每勾一個就多一筆），捲動位置不動。
        onUpdate={(change) =>
          void navigate({ search: (current: DemoPapersParams) => change(current), replace: true, resetScroll: false })
        }
      />
    );
  },
});

function demoSource() {
  const source = datasource.demoPapers;
  if (source === null) throw new Error("demoPapers is only available in the demo build");
  return source;
}

// 和論文清單（DemoPapersPage）同一組快取鍵與設定：匯出不會在頁面開著的時候變，讀過就不再讀。
const CACHED = { retry: false, staleTime: Infinity } as const;
const manifestQuery = queryOptions({
  queryKey: [...DEMO_PAPERS_QUERY_KEY, "manifest"],
  queryFn: () => demoSource().manifest(),
  ...CACHED,
});
const indexQuery = (manifest: DemoManifest) =>
  queryOptions({
    queryKey: [...DEMO_PAPERS_QUERY_KEY, "index", manifest.exportId],
    queryFn: () => demoSource().index(manifest),
    ...CACHED,
  });
const paperQuery = (manifest: DemoManifest, index: DemoPaperIndex, paperId: string) =>
  queryOptions({
    queryKey: [...DEMO_PAPERS_QUERY_KEY, "paper", manifest.exportId, paperId.toLowerCase()],
    queryFn: () => demoSource().paper(manifest, index, paperId),
    ...CACHED,
  });

const paperRoute = createRoute({
  getParentRoute: () => demoLayout,
  path: "/papers/$paperId",
  loader: async ({ params, context }) => {
    if (!isPaperId(params.paperId)) {
      return { kind: "notFound" as const };
    }
    const { queryClient } = context;
    const manifest = await queryClient.fetchQuery(manifestQuery);
    const index = await queryClient.fetchQuery(indexQuery(manifest));
    const paper = await queryClient.fetchQuery(paperQuery(manifest, index, params.paperId));
    if (paper === null) {
      return { kind: "notFound" as const };
    }
    return { kind: "found" as const, paper, names: index.names };
  },
  // 載入中、載入失敗、找不到也有「返回」（同成員版的論文頁）；站內沒有上一頁時和全站共用的一樣。
  pendingComponent: function DemoPaperPending() {
    return (
      <>
        <BackButton />
        <PageLoading />
      </>
    );
  },
  errorComponent: function DemoPaperLoadFailed() {
    return (
      <>
        <BackButton />
        <LoadFailed />
      </>
    );
  },
  component: function DemoPaperRoute() {
    const data = paperRoute.useLoaderData();
    if (data.kind === "notFound") {
      return (
        <>
          <BackButton />
          <NotFound />
        </>
      );
    }
    return <DemoPaperPage key={data.paper.page.paper.id} paper={data.paper} names={data.names} />;
  },
});

// 這次匯出的 cube.json 與 taxonomy.json（manifest 和論文清單同一份快取）：資料涵蓋範圍與趨勢共用這一個查詢
// （同一組快取鍵與 queryFn，從一頁換到另一頁不再讀一次）。快取鍵裡的 "coverage" 是 Story 3.15 先用的名字，沒改。
const coverageQuery = (manifest: DemoManifest) =>
  queryOptions({
    queryKey: [...DEMO_PAPERS_QUERY_KEY, "coverage", manifest.exportId],
    queryFn: () => demoSource().coverage(manifest),
    ...CACHED,
  });

// 資料涵蓋範圍（Story 3.15）：第三個讀數是 manifest 的「有完整內容」篇數。三個讀數的數字連到論文清單並帶入條件
// （數字是 0 時不是連結）。
const coverageRoute = createRoute({
  getParentRoute: () => demoLayout,
  path: "/coverage",
  component: function DemoCoverageRoute() {
    const manifest = useQuery(manifestQuery);
    const coverage = useQuery({ ...coverageQuery(manifest.data ?? EMPTY_MANIFEST), enabled: manifest.data !== undefined });
    const failed = manifest.isError || coverage.isError;
    const data =
      manifest.data !== undefined && coverage.data !== undefined
        ? {
            rows: coverage.data.cube.rows,
            params: coverage.data.cube.params,
            names: coverage.data.names,
            snapshot: manifest.data.snapshot,
            third: manifest.data.summary.fullContentCount,
          }
        : null;
    const link = (search: DemoPapersParams) => (children: ReactNode) => (
      <Link to="/papers" search={search} className={NUMBER_LINK_CLASS}>
        {children}
      </Link>
    );
    return (
      <CoveragePage
        site="demo"
        state={failed ? "error" : data !== null ? "ready" : "loading"}
        snapshot={manifest.data?.snapshot ?? null}
        data={data}
        links={{ total: link({}), withAbstract: link({ abstract: true }), third: link({ full: true }) }}
        onRetry={() => void (manifest.isError ? manifest.refetch() : coverage.refetch())}
      />
    );
  },
});

// 趨勢（Story 9.6 的示範站那一半；EXPERIENCE 畫面 5 的示範站版本、State Patterns「5. 趨勢」）：manifest → cube.json 與
// taxonomy.json（和資料涵蓋範圍同一份快取）。都讀到才顯示；任一個讀不到或形狀不對是「沒有載入成功」＋「重新整理」（篩選列留著）。
// 示範站沒有登入，所以沒有登入過期這一種。看的狀態和成員版一樣寫進網址（trend-params.ts 的 validateTrendParams）；
// 換狀態時換掉這一筆瀏覽紀錄（不多一筆），捲動位置不動。篇數連到論文清單（H6：列出全部論文的書目與分類標籤），
// 帶期刊（全部時不帶）、那一年（from＝to）、主題（主題交集是兩個主題加 topic_match=all）；0 篇不是連結（TrendPage）。
const trendRoute = createRoute({
  getParentRoute: () => demoLayout,
  path: "/trend",
  validateSearch: validateTrendParams,
  component: function DemoTrendRoute() {
    const params = trendRoute.useSearch();
    const navigate = trendRoute.useNavigate();
    const manifest = useQuery(manifestQuery);
    const coverage = useQuery({ ...coverageQuery(manifest.data ?? EMPTY_MANIFEST), enabled: manifest.data !== undefined });
    const failed = manifest.isError || coverage.isError;
    const ready = manifest.data !== undefined && coverage.data !== undefined;
    return (
      <TrendPage
        state={failed ? "error" : ready ? "ready" : "loading"}
        snapshot={manifest.data?.snapshot ?? null}
        data={ready ? { rows: coverage.data.cube.rows, params: coverage.data.cube.params, snapshot: manifest.data.snapshot } : null}
        names={coverage.data?.names ?? null}
        params={params}
        onUpdate={(next: TrendSearch) => void navigate({ search: next, replace: true, resetScroll: false })}
        link={(target, children, className, name) => (
          <Link
            to="/papers"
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
        // 「重新整理」重讀沒讀到的（manifest 沒讀到就先讀 manifest，讀到後 cube.json 與 taxonomy.json 自動跟著讀）；
        // 都讀到了還是「沒有載入成功」（計數壞掉、stats 丟 RangeError）時重讀 cube.json 與 taxonomy.json（同成員版：按了一定有作用）。
        onRetry={() => void (manifest.isError ? manifest.refetch({ cancelRefetch: false }) : coverage.refetch({ cancelRefetch: false }))}
      />
    );
  },
});

// 首頁（Story 13.4）：先 manifest（日期與三個讀數），再 home.json（期刊），再 galaxy.json（星系），標題最後在背景讀。
// 後面三個檔的快取鍵都帶匯出編號，讀檔時各自和 manifest 比過批次與列數。標題只給指星星用：不能指星星的裝置不讀。
const homeQuery = (manifest: DemoManifest) =>
  queryOptions({
    queryKey: [...DEMO_PAPERS_QUERY_KEY, "home", manifest.exportId],
    queryFn: () => demoSource().home(manifest),
    ...CACHED,
  });
const galaxyQuery = (manifest: DemoManifest, home: DemoHome) =>
  queryOptions({
    queryKey: [...DEMO_PAPERS_QUERY_KEY, "galaxy", manifest.exportId],
    queryFn: () => demoSource().galaxy(manifest, home),
    ...CACHED,
  });
const titlesQuery = (manifest: DemoManifest) =>
  queryOptions({
    queryKey: [...DEMO_PAPERS_QUERY_KEY, "titles", manifest.exportId],
    queryFn: () => demoSource().titles(manifest),
    ...CACHED,
  });

/** 首頁「架構與評估」連到的網址；建置時由 vite.config.ts 換成固定的字串（`VITE_DEMO_ABOUT_URL`）。 */
declare const __DEMO_ABOUT_URL__: string;

function loaded<T>(query: UseQueryResult<T>): Loaded<T> {
  if (query.data !== undefined) return { state: "ready", data: query.data };
  return { state: query.isError ? "failed" : "loading" };
}

const homeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  component: function DemoHomeRoute() {
    const canPoint = useCanPoint();
    const manifest = useQuery(manifestQuery);
    const known = manifest.data ?? EMPTY_MANIFEST;
    const home = useQuery({ ...homeQuery(known), enabled: manifest.data !== undefined });
    const galaxy = useQuery({ ...galaxyQuery(known, home.data ?? EMPTY_HOME), enabled: home.data !== undefined });
    const titles = useQuery({ ...titlesQuery(known), enabled: galaxy.data !== undefined && canPoint });
    return (
      <DemoHomePage
        manifest={loaded(manifest)}
        home={loaded(home)}
        galaxy={loaded(galaxy)}
        titles={loaded(titles)}
        canPoint={canPoint}
        aboutUrl={__DEMO_ABOUT_URL__}
        onRetry={() => void manifest.refetch({ cancelRefetch: false })}
      />
    );
  },
});

// 還沒讀到 manifest（或期刊清單）時查詢用的佔位（enabled 是 false，不會真的讀）。
const EMPTY_HOME: DemoHome = { exportId: "", journals: [] };
const EMPTY_MANIFEST: DemoManifest = {
  snapshot: { number: 1, as_of: "1970-01-01T00:00:00Z" },
  exportId: "",
  pageSize: 1,
  files: [],
  summary: { paperCount: 0, withAbstractCount: 0, fullContentCount: 0, newThisWeekCount: 0, firstYear: null, lastYear: null },
};

export const routeTree = rootRoute.addChildren([homeRoute, demoLayout.addChildren([papersRoute, paperRoute, coverageRoute, trendRoute])]);
