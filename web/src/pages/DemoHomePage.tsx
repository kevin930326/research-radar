import { Link, useNavigate } from "@tanstack/react-router";
import { useCallback, useMemo, useRef, useState, type MouseEvent, type PointerEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import galaxyImage from "../assets/galaxy.webp";
import { BrandLink } from "../components/Brand";
import { NEW_TAB_NOTE_ID, NewTabNote } from "../components/ExternalArrow";
import { GalaxyCanvas, GalaxyInstruments, StarMarker, canvasSupported, usePageSize } from "../components/galaxy/GalaxyView";
import { STATIC_IMAGE_SIDE, galaxyFrame, projectStars, starFinder, type Tier } from "../components/galaxy/frame";
import { DIM, buildGalaxy, citationsPerYear, type YearRange } from "../components/galaxy/galaxy";
import { PaperTitle, titleLang } from "../components/PaperText";
import { ErrorBar } from "../components/search/ListParts";
import { Offline } from "../components/states/Offline";
import { taipeiDate } from "../components/taipei-date";
import type { DemoGalaxy, DemoHome, DemoManifest, DemoTitles } from "../datasource/types";
import { DESKTOP_QUERY } from "../hooks/use-close-across-breakpoint";
import { useMediaQuery } from "../hooks/use-media-query";
import { formatPercent } from "../stats/format";
import { formatPerYear, matchingTitles } from "./demo-home";
import { formatCount, splitTemplate } from "./paper-format";

// 示範站首頁第一段：靜止版、沒有發現卡（Story 13.4；EXPERIENCE.md 畫面 1、ADR-0085；
// 設計稿 docs/ux/reference/screens/home-demo.html）。字級、間距照 ADR-0085 的數值表。
// - 自己的頁框：內容寬 1248、最寬 1440 置中；畫布與背景鋪滿視窗。導覽列與頁尾也是自己的，不用其他頁共用的外框。
// - 標題與按鈕不等資料；日期、讀數等 manifest，星系再等 home 與 galaxy，標題最後在背景載（讀檔在 routes/demo.tsx）。
// - 指星星：視窗 900 以上而且有滑鼠時。指到的那一顆在哪一列，標題、期刊、識別碼就用那一列；標題檔對不上就當成
//   標題沒有載入，不顯示標題、點了也沒有反應。

/** 一份資料讀到哪裡：還沒、好了、讀不到（或對不上）。 */
export type Loaded<T> = { state: "loading" } | { state: "failed" } | { state: "ready"; data: T };

const HOVER_QUERY = "(hover: hover) and (pointer: fine)";

/** 能不能指星星：視窗 900 以上、而且主要的輸入是滑鼠。窄的版面沒有位置放資訊區，觸控沒有「指到」這個動作。 */
export function useCanPoint(): boolean {
  const wide = useMediaQuery(DESKTOP_QUERY, false);
  const mouse = useMediaQuery(HOVER_QUERY, false);
  return wide && mouse;
}

function useTier(): Tier {
  const desktop = useMediaQuery("(min-width: 1200px)", true);
  const split = useMediaQuery(DESKTOP_QUERY, true);
  const tablet = useMediaQuery("(min-width: 768px)", true);
  return desktop ? "desktop" : split ? "tablet" : tablet ? "stacked" : "phone";
}

const GUTTER_CLASS = "px-gutter-mobile tablet:px-gutter-tablet desktop:px-gutter-desktop";
const HEADLINE_CLASS = "font-title-zh text-display-zh max-desktop:text-s44 max-tablet:text-s32";
/** 滑鼠在這些東西上面時不找星星。 */
const NOT_SKY = "a, button, header, [data-readouts]";
/** 按下到放開移動超過幾個像素算是拖曳，不是點擊時手抖。 */
const DRAG_DISTANCE = 4;

interface DemoHomePageProps {
  manifest: Loaded<DemoManifest>;
  home: Loaded<DemoHome>;
  galaxy: Loaded<DemoGalaxy>;
  titles: Loaded<DemoTitles>;
  canPoint: boolean;
  aboutUrl: string;
  onRetry: () => void;
}

export function DemoHomePage({ manifest, home, galaxy, titles, canPoint, aboutUrl, onRetry }: DemoHomePageProps) {
  const { t } = useTranslation(["demo", "common"]);
  const navigate = useNavigate();
  const pageRef = useRef<HTMLDivElement>(null);
  const slotRef = useRef<HTMLDivElement>(null);
  const [hasCanvas, setHasCanvas] = useState(canvasSupported);
  const canvasFailed = useCallback(() => setHasCanvas(false), []);
  const [pointed, setPointed] = useState<number | null>(null);
  const pressedAt = useRef({ x: 0, y: 0 });
  const size = usePageSize(pageRef, slotRef);
  const tier = useTier();
  const frame = useMemo(() => (size === null ? null : galaxyFrame(tier, size)), [size, tier]);

  const summary = manifest.state === "ready" ? manifest.data.summary : null;
  const date = manifest.state === "ready" ? taipeiDate(manifest.data.snapshot.as_of) : null;
  const firstYear = summary?.firstYear ?? null;
  const lastYear = summary?.lastYear ?? null;
  const years = useMemo<YearRange | null>(
    () => (firstYear === null || lastYear === null ? null : { first: firstYear, last: lastYear }),
    [firstYear, lastYear],
  );
  const asOfYear = date === null ? null : Number(date.slice(0, 4));
  // 星系要期刊清單與星系檔都到才畫；任何一個讀不到就是「星系沒有載入」。
  const sky = home.state === "failed" || galaxy.state === "failed" ? "failed" : home.state === "ready" && galaxy.state === "ready" ? "ready" : "loading";
  const homeData = home.state === "ready" ? home.data : null;
  const galaxyData = galaxy.state === "ready" ? galaxy.data : null;
  const ready = useMemo(() => (homeData === null || galaxyData === null ? null : { home: homeData, galaxy: galaxyData }), [homeData, galaxyData]);
  // 量到頁面大小（第一次畫出來之後）才算星星，標題與按鈕不等它。
  const measured = frame !== null;
  const stars = useMemo(
    () => (!measured || !hasCanvas || ready === null || asOfYear === null ? null : years === null ? [] : buildGalaxy(ready.galaxy, ready.home.journals.length, years, asOfYear)),
    [measured, hasCanvas, ready, years, asOfYear],
  );
  const drawn = useMemo(
    () => (stars === null || frame === null ? null : { frame, stars, positions: projectStars(stars, frame, DIM) }),
    [stars, frame],
  );

  // 一顆星都沒有時（整批論文都沒有年份或期刊）也沒有東西可以指。
  const pointing = canPoint && drawn !== null && drawn.stars.length > 0;
  const findStar = useMemo(() => (pointing && size !== null ? starFinder(drawn.positions, size.width) : null), [pointing, drawn, size]);
  const at = pointing ? pointed : null;
  const row = at === null ? null : (drawn?.stars[at]?.row ?? null);
  const matched = ready !== null && titles.state === "ready" ? matchingTitles(ready.galaxy, titles.data) : null;
  const titlesFailed = titles.state === "failed" || (titles.state === "ready" && matched === null);

  const point = (event: PointerEvent<HTMLDivElement>) => {
    // 觸控與觸控筆沒有「指到」；接著滑鼠又用手點時，不可以開滑鼠之前停著的那一顆。
    if (event.pointerType !== "mouse" || findStar === null || (event.target as Element).closest(NOT_SKY) !== null) {
      setPointed(null);
      return;
    }
    const box = event.currentTarget.getBoundingClientRect();
    setPointed(findStar(event.clientX - box.left, event.clientY - box.top));
  };
  const press = (event: PointerEvent<HTMLDivElement>) => {
    pressedAt.current = { x: event.clientX, y: event.clientY };
    point(event);
  };
  const open = (event: MouseEvent<HTMLDivElement>) => {
    const paperId = row === null ? undefined : matched?.id[row];
    if (paperId === undefined || (event.target as Element).closest(NOT_SKY) !== null) return;
    // 拖著選文字、放開時剛好停在星星旁邊，瀏覽器也算一次點擊：這不是要開論文。
    // 不能只看有沒有選著的字：Safari 在點擊之後才清掉之前選的，那樣要點兩次才打得開。
    const { x, y } = pressedAt.current;
    if (Math.hypot(event.clientX - x, event.clientY - y) > DRAG_DISTANCE && window.getSelection()?.isCollapsed === false) return;
    void navigate({ to: "/papers/$paperId", params: { paperId } });
  };

  const alt =
    ready === null || summary === null || date === null
      ? null
      : t("demo.home.galaxyAlt", {
          journals: ready.home.journals.length,
          papers: formatCount(summary.paperCount),
          withAbstract: formatCount(summary.withAbstractCount),
          date,
        });

  return (
    <div
      ref={pageRef}
      data-demo-home
      data-sky={sky === "ready" && !hasCanvas ? "image" : sky}
      onPointerMove={point}
      onPointerDown={press}
      onPointerLeave={() => setPointed(null)}
      onClick={open}
      className={`@container relative isolate flex min-h-screen flex-col overflow-clip leading-normal tracking-0 text-text-primary desktop:min-h-[max(960px,100vh)] ${row !== null && matched !== null ? "cursor-pointer" : ""}`}
      style={
        frame === null
          ? undefined
          : {
              backgroundImage: `radial-gradient(ellipse ${frame.radius * 1.747}px ${frame.radius * 1.089}px at ${frame.cx - frame.radius * 0.028}px ${frame.cy + frame.radius * 0.085}px, var(--color-background-glow-inner) 0%, var(--color-background-glow-mid) 45%, var(--color-background) 78%)`,
            }
      }
    >
      {hasCanvas ? <GalaxyCanvas size={size} galaxy={drawn} onFailed={canvasFailed} /> : null}
      {/* 讀資料的時候只有背景小星；星系好了、或確定沒有載入，才放掃描線與時間軸。 */}
      {frame === null || sky === "loading" || manifest.state !== "ready" ? null : <GalaxyInstruments frame={frame} years={years} />}
      {drawn === null || at === null || row === null || size === null || ready === null ? null : (
        <StarMarker
          x={drawn.positions.x[at]!}
          y={drawn.positions.y[at]!}
          radius={drawn.positions.radius[at]!}
          pageWidth={size.width}
          label={t("demo.home.star", { journal: ready.home.journals[ready.galaxy.journal[row]!]!.shortName, year: ready.galaxy.year[row] })}
        />
      )}

      <div data-home-frame className="relative mx-auto flex w-full max-w-[1440px] flex-col desktop:grow">
        <header className={`flex items-center justify-between gap-4 pt-[14px] pb-[2px] split:pt-[30px] split:pb-[0px] ${GUTTER_CLASS}`}>
          <BrandLink />
          <nav className="text-nav leading-normal">
            <a
              href={aboutUrl}
              target="_blank"
              rel="noopener noreferrer"
              aria-describedby={NEW_TAB_NOTE_ID}
              className="inline-flex min-h-[46px] items-center pl-4 whitespace-nowrap text-text-secondary no-underline transition-[color] duration-200 hover:text-text-primary"
            >
              {t("demo.home.about")}
            </a>
          </nav>
          <NewTabNote />
        </header>

        <main className="flex flex-col desktop:grow">
          <div data-hero className={`flex flex-col items-start pt-8 tablet:pt-12 split:max-desktop:min-h-[calc(38.64cqw-50px)] desktop:grow desktop:pt-[86px] ${GUTTER_CLASS}`}>
            <Offline />
            {/* 日期還沒讀到時留著這一行的位置，讀到之後下面的標題才不會跳。 */}
            <div className={`flex items-center gap-3 font-mono text-label-mono leading-normal text-text-secondary ${date === null ? "invisible" : ""}`}>
              <span aria-hidden="true" className="size-[5px] shrink-0 rounded-full bg-accent-gold" />
              <span data-data-date>{t("common:dataDate.bar.asOf", { date: date ?? "" })}</span>
            </div>
            <h1 className={`mt-4 text-balance tablet:mt-6 desktop:mt-[30px] ${HEADLINE_CLASS}`}>{t("demo.home.title")}</h1>
            <p className={`text-accent-gold ${HEADLINE_CLASS}`}>
              <span className="inline-block">{t("demo.home.promiseLead")}</span>
              <span className="inline-block">{t("demo.home.promiseRest")}</span>
            </p>
            <p lang="en" className="mt-3 font-display text-subtitle-en text-text-secondary italic max-tablet:text-s20 tablet:mt-4">
              {t("demo.home.english")}
            </p>
            <p className="mt-4 max-w-[440px] text-body text-text-secondary tablet:mt-[22px]">
              <span className="inline-block">{t("demo.home.storyLead")}</span>
              <span className="inline-block">{t("demo.home.storyRest")}</span>
            </p>
            <div className="relative mt-6 flex tablet:mt-8 desktop:mt-[40px]">
              <Link
                to="/trend"
                data-explore
                className="group inline-flex h-button-height items-center gap-[14px] rounded-full bg-text-primary pr-[26px] pl-[30px] text-button leading-normal text-on-button no-underline transition-transform duration-250 hover:-translate-y-px"
              >
                {t("demo.home.explore")}
                <svg width="18" height="10" viewBox="0 0 18 10" fill="none" aria-hidden="true" className="transition-transform duration-250 group-hover:translate-x-1">
                  <path d="M0 5h16M12 1l4 4-4 4" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </Link>
              {/* 平常用裁切藏起來（框仍然是 44 高），鍵盤聚焦才出現在按鈕右邊；不佔位置，出現時別的東西不動（ADR-0085 決定 9）。 */}
              <Link
                to="/papers"
                search={{}}
                data-list-link
                className="absolute top-[3px] left-full ml-[22px] inline-flex min-h-tap-target items-center px-2 text-nav leading-normal whitespace-nowrap text-accent-gold no-underline decoration-1 underline-offset-4 [clip-path:inset(50%)] hover:underline focus:[clip-path:none]"
              >
                {t("demo.home.list")}
              </Link>
            </div>
          </div>

          {/* 899 以下：星系自己一塊，在按鈕下面。高度＝半徑×1.12＋24，半徑是頁寬的 56%、最大 400。 */}
          <div ref={slotRef} data-galaxy-slot className="h-[calc(min(56cqw,400px)*1.12+24px)] split:hidden" />
          {/* 星系的一句說明，放在標題與按鈕後面唸：有畫布時是畫面外的字，沒有畫布時是靜態星系圖的替代文字。 */}
          {alt === null || !hasCanvas ? null : <p className="sr-only">{alt}</p>}
          {/* 圖墊在整頁最下面（-z-1，在外層的 isolate 裡）；位置從頁框的中線算起，和畫布畫的是同一個地方。 */}
          {alt === null || hasCanvas || frame === null || size === null ? null : (
            <img
              src={galaxyImage}
              alt={alt}
              className="pointer-events-none absolute -z-1 aspect-square max-w-none"
              style={{
                left: `calc(50% + ${frame.cx - size.width / 2}px)`,
                top: frame.cy,
                width: frame.radius * STATIC_IMAGE_SIDE,
                transform: "translate(-50%, -50%)",
              }}
            />
          )}

          {manifest.state === "failed" ? null : (
            <div
              data-legend
              className={`mt-2 flex flex-col items-start gap-2 font-mono text-label-mono leading-normal text-text-tertiary split:absolute split:top-[108px] split:right-[0px] split:mt-[0px] split:items-end ${GUTTER_CLASS}`}
            >
              {sky === "failed" ? (
                <p className="font-body text-caption leading-normal text-text-secondary">{t("demo.home.galaxyFailed")}</p>
              ) : (
                <Legend />
              )}
            </div>
          )}

          <div className={`flex flex-col pt-6 pb-6 tablet:pt-8 tablet:pb-[30px] split:gap-[26px] split:pt-[28px] ${GUTTER_CLASS}`}>
            <div
              role="status"
              data-star-info
              className={`hidden h-[118px] w-[510px] max-w-full flex-col gap-3 split:flex ${pointing ? "" : "invisible"}`}
            >
              <div className="flex items-center gap-[10px] font-mono text-label-mono leading-normal whitespace-nowrap text-accent-gold">
                <TargetIcon />
                <span>{t(row !== null ? "demo.home.pointed" : titlesFailed ? "demo.home.titlesFailed" : "demo.home.hint")}</span>
                {row === null || ready === null || asOfYear === null ? null : <Citations galaxy={ready.galaxy} row={row} asOfYear={asOfYear} />}
              </div>
              {row === null || ready === null ? null : (
                <div className="flex flex-col gap-[10px]">
                  {titlesFailed ? null : matched === null ? (
                    <p className="flex h-[31px] items-center text-caption leading-normal text-text-secondary">{t("demo.home.titleLoading")}</p>
                  ) : (
                    <StarTitle title={matched.title[row]!} />
                  )}
                  <div className="flex items-center gap-[10px] text-caption leading-normal whitespace-nowrap text-text-secondary">
                    <span className="min-w-[0px] truncate">{ready.home.journals[ready.galaxy.journal[row]!]!.name}</span>
                    <Dash />
                    <span className="font-mono">{ready.galaxy.year[row]}</span>
                    <Dash />
                    <span aria-hidden="true" className={`size-[7px] shrink-0 rounded-full border border-text-primary ${ready.galaxy.hasAbstract[row]! ? "bg-text-primary" : ""}`} />
                    <span>{t(ready.galaxy.hasAbstract[row]! ? "demo.home.withAbstract" : "demo.home.withoutAbstract")}</span>
                  </div>
                </div>
              )}
            </div>
            {manifest.state === "failed" ? (
              // 高度和讀數列一樣，按了「重新整理」讀到之後上面的東西不會跳。
              <div className="tablet:min-h-[133px] desktop:min-h-[141px]">
                <ErrorBar message={t("common:states.loadFailed.message")} action={t("common:states.loadFailed.action")} onRetry={onRetry} />
              </div>
            ) : (
              <Readouts summary={summary} journals={homeData?.journals.length ?? null} />
            )}
          </div>
        </main>

        <footer
          data-home-footer
          className={`flex flex-wrap items-center justify-between gap-x-6 gap-y-2 pb-[22px] font-mono text-micro-mono leading-normal text-text-tertiary ${GUTTER_CLASS}`}
        >
          <span>{t("common:footer.source.text")}</span>
          <span>{t("demo.home.footer")}</span>
        </footer>
      </div>
    </div>
  );
}

function Legend() {
  const { t } = useTranslation("demo");
  const item = "flex items-center gap-2 whitespace-nowrap";
  return (
    <>
      <span>{t("demo.home.legend")}</span>
      <span className="flex flex-wrap items-center gap-x-3 gap-y-[6px] split:justify-end">
        <span className={item}>
          <span aria-hidden="true" className="size-[6px] rounded-full bg-text-primary" />
          {t("demo.home.withAbstract")}
        </span>
        <span className={item}>
          <span aria-hidden="true" className="size-[6px] rounded-full bg-data-dim/90" />
          {t("demo.home.withoutAbstract")}
        </span>
        <span className={item}>
          <span aria-hidden="true" className="flex items-center gap-[5px]">
            <span className="size-[2px] rounded-full bg-text-primary" />
            <span className="size-[4px] rounded-full bg-text-primary" />
            <span className="size-[7px] rounded-full bg-text-primary" />
          </span>
          {t("demo.home.size")}
        </span>
      </span>
    </>
  );
}

function TargetIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 15 15" fill="none" stroke="currentColor" strokeWidth="1" aria-hidden="true" className="shrink-0">
      <circle cx="7.5" cy="7.5" r="3.4" />
      <path d="M7.5 0v2.6M7.5 12.4V15M0 7.5h2.6M12.4 7.5H15" />
    </svg>
  );
}

function Dash() {
  return <span aria-hidden="true" className="h-px w-[14px] shrink-0 bg-text-primary/30" />;
}

/** 「被引用 N 次 · 年均 N 次」；OpenAlex 沒有這一篇的被引用次數時整段不顯示，不寫成 0 次。 */
function Citations({ galaxy, row, asOfYear }: { galaxy: DemoGalaxy; row: number; asOfYear: number }) {
  const { t } = useTranslation("demo");
  const citations = galaxy.citedByCount[row] ?? null;
  const perYear = citationsPerYear(galaxy, row, asOfYear);
  if (citations === null || perYear === null) return null;
  const values: Record<string, string> = { citations: formatCount(citations), perYear: formatPerYear(perYear) };
  return (
    <>
      <Dash />
      <span className="font-body text-caption leading-normal text-text-secondary">
        {splitTemplate(t("demo.home.cited")).map(({ text, slot }, at) =>
          slot === null ? text : (
            <span key={at} className="font-mono text-text-primary">
              {values[slot]}
            </span>
          ),
        )}
      </span>
    </>
  );
}

function StarTitle({ title }: { title: string }) {
  const { t } = useTranslation("demo");
  const shown = title === "" ? t("demo.home.titleEmpty") : title;
  return (
    <PaperTitle size="hover" wrap="pretty" lang={titleLang(shown)} className="line-clamp-2">
      {shown}
    </PaperTitle>
  );
}

function Readouts({ summary, journals }: { summary: DemoManifest["summary"] | null; journals: number | null }) {
  const { t } = useTranslation(["demo", "common"]);
  const total = summary?.paperCount ?? 0;
  const withAbstract = summary?.withAbstractCount ?? 0;
  const newThisWeek = summary?.newThisWeekCount ?? 0;
  const year = summary?.firstYear ?? null;
  const since = year === null ? null : journals === null ? t("demo.home.since", { year }) : t("demo.home.journalsSince", { journals, year });
  const share = formatPercent(total === 0 ? null : withAbstract / total);
  return (
    <div data-readouts data-state={summary === null ? "loading" : "ready"} className="border-t border-hairline tablet:flex">
      <Readout id="total" label={t("demo.home.total")} count={total} search={{}} caption={since} />
      <Readout id="abstracts" label={t("demo.home.abstracts")} count={withAbstract} search={{ abstract: true }} caption={share === null ? null : t("demo.home.share", { percent: share })} />
      <Readout id="new" label={t("demo.home.newThisWeek")} count={newThisWeek} search={newThisWeek === 0 ? null : { this_week: true }} caption={t("common:footer.update.frequency")} />
    </div>
  );
}

interface ReadoutProps {
  id: string;
  label: string;
  count: number;
  /** 連到論文清單時帶的條件；null 是不能點（本週新增 0 篇或還在載入）。 */
  search: { abstract?: true; this_week?: true } | null;
  /** 還不知道時是 null，位置留著。 */
  caption: string | null;
}

const NUMBER_CLASS = "inline-flex min-w-tap-target items-baseline gap-2 self-start text-text-primary max-tablet:col-start-1 max-tablet:row-start-2 max-tablet:self-baseline tablet:gap-[10px]";
/** 常駐的細底線放在數字框的最下緣，避開千分位逗號（ADR-0080、ADR-0085）。 */
const NUMBER_LINE_CLASS =
  "relative no-underline after:absolute after:inset-x-[0px] after:-bottom-px after:h-px after:bg-text-primary/38 after:transition-[background-color] after:duration-200 after:content-[''] hover:after:bg-text-primary focus-visible:after:bg-text-primary";

function Readout({ id, label, count, search, caption }: ReadoutProps) {
  const { t } = useTranslation("demo");
  const number: ReactNode = splitTemplate(t("demo.home.papers")).map(({ text, slot }) =>
    slot === null ? (
      <span key="unit" className="font-title-zh text-unit-zh leading-normal text-text-secondary max-tablet:text-s17">
        {text.trim()}
      </span>
    ) : (
      <span key="count" data-count className="font-display text-readout-number tabular-nums max-desktop:text-s60 max-tablet:text-s44">
        {formatCount(count)}
      </span>
    ),
  );
  return (
    <div
      data-readout={id}
      className="flex-col gap-[6px] border-hairline not-first:border-t max-tablet:grid max-tablet:grid-cols-[auto_1fr] max-tablet:items-baseline max-tablet:gap-x-4 max-tablet:gap-y-1 max-tablet:py-4 tablet:flex tablet:flex-[1_1_150px] tablet:pt-[22px] tablet:pr-[20px] tablet:not-first:border-t-0 tablet:not-first:border-l tablet:not-first:pl-6"
    >
      <span id={`readout-${id}`} className="font-mono text-label-mono leading-normal text-text-tertiary max-tablet:col-span-2">
        {label}
      </span>
      {search === null ? (
        <span className={NUMBER_CLASS}>{number}</span>
      ) : (
        // 連結的名稱連小標一起唸，報讀器列出連結時才分得出三個數字。
        <Link to="/papers" search={search} id={`readout-${id}-link`} aria-labelledby={`readout-${id} readout-${id}-link`} className={`${NUMBER_CLASS} ${NUMBER_LINE_CLASS}`}>
          {number}
        </Link>
      )}
      <span className={`text-caption leading-normal text-text-secondary max-tablet:col-start-2 max-tablet:row-start-2 max-tablet:justify-self-end max-tablet:text-right ${caption === null ? "invisible" : ""}`}>
        {caption ?? label}
      </span>
    </div>
  );
}
