import { useId, useRef, useState, type KeyboardEvent } from "react";
import { useTranslation } from "react-i18next";

import { formatCount } from "../../pages/paper-format";
import type { PairModel, PairTrend } from "../../pages/trend-model";
import type { PairRankingEntry } from "../../stats/trend-types";
import { Caret } from "../search/parts";
import { FocusMain, Readout, TITLE_CLASS, useFocusYear, type FocusData, type FocusSubject } from "./TopicFocus";
import { MISSING, allSelected, type TrendView } from "./trend-view";
import { Mono, TREND_LINK_LOOK, TREND_LINK_TEXT_CLASS } from "./trend-ui";

// 主題交集（Story 9.5；EXPERIENCE 畫面 5「主題交集」；設計稿 trend_v5.js 的 crossTab()、pairList()）：
// 說明句「只算同時有這兩個主題的論文」；桌機左右兩欄：左邊 15 個組合的清單（pairRanking：照最近三年的篇數由多到少，
// 一樣多照六個主題的設定順序；一進來選第一名），右邊是和主題趨勢放大後同一套的主圖區（FocusMain：標題、讀數三行、主圖或表格、
// 展開各期刊）。左欄 320px、欄距 64；視窗 1231px 以下 280、欄距 40（ADR-0010 的 1232 斷點，設計稿 @media (max-width:1231px)）。
// 手機：說明句下面一顆全寬按鈕（兩個主題名加小箭頭，不寫篇數），點開在原地展開同一張清單（篇數不是連結，整列都點得到），
// 選一個或按 Esc 就收起來。
// 整段期間都是 0 篇的組合：右邊不畫圖、不放讀數與展開各期刊，標題下面一行「這 14 本期刊 2016–2026 年沒有同時有這兩個主題的論文」。

/**
 * 標題裡「與」的字級：設計稿是標題的 0.6 倍（桌機 28px 的 16.8px、手機 24px 的 14.4px），DESIGN.md 的字級尺度沒有這兩級，
 * 先用最接近的 17px／14px（impl2-decisions 的決定；改這一個常數就換掉）。
 */
const TITLE_AND_SIZE = "text-s14 split:text-s17";

/** 「與」前後的空白（設計稿 padding: 0 0.5em）：看得到的寬度是 0.5em，裡面放一個不換行空白，報讀器與 axe 讀到的是「電子商務 與 AI／資料分析」。 */
function Gap() {
  return <span className="inline-block w-[0.5em]">{" "}</span>;
}

/** 組合的名稱（設計稿 pairName()）：「電子商務與AI／資料分析」，「與」前後留 0.5em；標題裡「與」小一號、次要文字色，清單裡是暗一階的同樣大小。 */
function PairName({ names, title }: { names: readonly [string, string]; title: boolean }) {
  const { t } = useTranslation("trend");
  return (
    <>
      {names[0]}
      <span className={title ? `font-body ${TITLE_AND_SIZE} text-text-secondary` : "text-text-tertiary"}>
        <Gap />
        {t("trend.pairs.and")}
        <Gap />
      </span>
      {names[1]}
    </>
  );
}

export function PairTab({
  view,
  data,
  pairs,
  table,
  byJournal,
  onPair,
  onByJournal,
}: {
  view: TrendView;
  data: FocusData;
  pairs: PairModel;
  table: boolean;
  byJournal: boolean;
  onPair: (keys: [string, string]) => void;
  onByJournal: (open: boolean) => void;
}) {
  const { t } = useTranslation("trend");
  const { phone } = view;
  const [open, setOpen] = useState(false);
  const listId = useId();
  const toggleRef = useRef<HTMLButtonElement>(null);
  const current = pairs.current;
  const names = (keys: readonly [string, string]): [string, string] => [view.topicName(keys[0]), view.topicName(keys[1])];
  const caption = <p className="text-s14 leading-170 tracking-002 text-text-reading">{t("trend.pairs.caption")}</p>;
  const focus = <PairFocus view={view} data={data} pair={current} names={names(current.keys)} table={table} byJournal={byJournal} onByJournal={onByJournal} />;
  if (phone) {
    const [first, second] = names(current.keys);
    // 收起來，焦點回到按鈕（選的那一列已經不在畫面上；按 Esc 時焦點可能在清單裡）。
    const close = () => {
      setOpen(false);
      toggleRef.current?.focus();
    };
    // 清單打開時按 Esc 收起來（焦點在按鈕或清單裡都一樣；審查 Q7）。
    const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
      if (event.key !== "Escape" || !open) return;
      event.preventDefault();
      close();
    };
    return (
      <div data-trend-pairs>
        {caption}
        <div className="mt-[16px]" onKeyDown={onKey}>
          <button
            ref={toggleRef}
            type="button"
            aria-expanded={open}
            // 收起來時清單不在畫面上：不指向不存在的 id（審查 Q7）。
            aria-controls={open ? listId : undefined}
            data-trend-pair-toggle
            onClick={() => setOpen(!open)}
            className={`group flex h-tap-target w-full cursor-pointer items-center justify-between gap-[8px] rounded-full border bg-transparent px-[14px] text-s13 leading-normal tracking-004 whitespace-nowrap transition-[border-color,color] duration-200 hover:border-text-primary ${
              open ? "border-text-primary text-text-primary" : "border-border text-text-reading"
            }`}
          >
            <span className="min-w-[0px] truncate">{t("trend.pairs.plain", { a: first, b: second })}</span>
            <Caret className="transition-transform duration-200 group-aria-expanded:rotate-180" />
          </button>
          {open ? (
            <div id={listId} className="mt-[16px]">
              <PairList
                view={view}
                pairs={pairs}
                names={names}
                onPair={(keys) => {
                  onPair(keys);
                  close();
                }}
              />
            </div>
          ) : null}
        </div>
        <div className="mt-[32px]">{focus}</div>
      </div>
    );
  }
  return (
    <div data-trend-pairs>
      {caption}
      <div className="mt-[32px] grid grid-cols-[280px_minmax(0,1fr)] items-start gap-x-[40px] wide:grid-cols-[320px_minmax(0,1fr)] wide:gap-x-[64px]">
        <div data-trend-pair-list>
          <PairList view={view} pairs={pairs} names={names} onPair={onPair} />
        </div>
        <div className="min-w-[0px]">{focus}</div>
      </div>
    </div>
  );
}

/**
 * 15 個組合的清單（設計稿 pairList()）：表頭「組合」「2024–2026 篇數」（pairRanking 的年份）；每列是選組合的按鈕
 * （報讀器的名稱「電子商務 與 AI／資料分析，看這個組合」）與那幾年的篇數。桌機篇數是連結（帶兩個主題、那幾年、topic_match=all）；
 * 手機的篇數不是連結（整列是用來選組合的：按鈕的可點範圍用看不見的 ::after 撐到整列，點篇數那一側也選得到；審查 Q1）。
 * 0 篇寫暗一階的「0」、不是連結。選中的那一列名稱是主要文字色、左邊一條 2px 金色直線。
 * 桌機篇數連結的報讀名稱是「19 篇 電子商務 與 AI／資料分析」（看得到的字在前，兩組同篇數分得出來；審查 Q5）。
 * 表頭與連結的起始年不早於追蹤起始年（篇數只算追蹤之後；審查 Q8）。
 */
function PairList({
  view,
  pairs,
  names,
  onPair,
}: {
  view: TrendView;
  pairs: PairModel;
  names: (keys: readonly [string, string]) => [string, string];
  onPair: (keys: [string, string]) => void;
}) {
  const { t } = useTranslation("trend");
  const { years, entries } = pairs.ranking;
  // 表頭照 pairRanking 的三年寫（EXPERIENCE：年份和成長排序同一組）。篇數連結的起始年取 pairRanking 第一年與年份軸第一年
  // （追蹤起始年）較大的那個：pairRanking 的篇數只算追蹤之後的年份，連過去的清單篇數才相等（審查 Q8）。算不出來時是 null：
  // 表頭寫「–」、篇數不畫連結。
  const axisFirst = view.model.years.years[0];
  const first = years[0] ?? null;
  const from = first === null || axisFirst === undefined ? null : Math.max(first, axisFirst);
  const to = years.length === 0 ? null : years[years.length - 1]!;
  const current = pairs.current.keys;
  const count = (entry: PairRankingEntry, name: string) => {
    if (entry.count === 0) return <Mono className="text-s13 text-text-tertiary">0</Mono>;
    const text = t("trend.card.papers", { count: formatCount(entry.count) });
    if (view.phone || from === null || to === null) return <Mono className="text-s13 whitespace-nowrap text-text-reading">{text}</Mono>;
    // 連結本身至少 44×44（左右各 8px 內距、負外距抵掉）；字那一層上下撐到 44 高（設計稿 a.cnt 的 min-height: 44px，
    // 比對工具量的是有字的那一層），底線畫在字那一層（LinkText 的寫法）。
    // 報讀名稱：看得到的「19 篇」在前，接著這一列的組合名稱（兩組同篇數時分得出來）。
    return view.link(
      { journals: allSelected(view) ? null : view.journals, from, to, topics: entry.keys },
      <span className={`${TREND_LINK_TEXT_CLASS} py-[12.25px]`}>{text}</span>,
      `${TREND_LINK_LOOK} -mx-[8px] inline-flex min-h-tap-target min-w-tap-target justify-end px-[8px] font-mono text-s13 tracking-002 whitespace-nowrap text-text-reading`,
      `${text} ${name}`,
    );
  };
  return (
    <div data-trend-pair-rows>
      <div className="flex items-baseline justify-between pb-[10px] pl-[14px]">
        <Mono className="text-s12 text-text-tertiary">{t("trend.pairs.head")}</Mono>
        <Mono className="text-s12 text-text-tertiary">{first === null || to === null ? MISSING : t("trend.pairs.years", { from: first, to })}</Mono>
      </div>
      <div className="border-b border-hairline">
        {entries.map((entry) => {
          const on = entry.keys[0] === current[0] && entry.keys[1] === current[1];
          const [first, second] = names(entry.keys);
          return (
            <div key={entry.keys.join(",")} data-pair={entry.keys.join(",")} className="relative flex items-center justify-between gap-[12px] border-t border-hairline pl-[14px]">
              {/* 選中的那一列左邊一條 2px 金色直線（設計稿 .prw.on 的 inset box-shadow）。 */}
              {on ? <span aria-hidden="true" className="absolute inset-y-[0px] left-[0px] w-[2px] bg-accent-gold" /> : null}
              <button
                type="button"
                aria-pressed={on}
                aria-label={t("trend.pairs.pick", { a: first, b: second })}
                onClick={() => onPair(entry.keys)}
                // 手機：看不見的 ::after 蓋住整列（這一列是 relative），點篇數那一側也是按這顆按鈕；滑過時名稱照樣變亮。
                className={`min-h-[46px] min-w-[0px] flex-1 cursor-pointer bg-transparent p-[0px] text-left text-s14 leading-140 tracking-002 transition-[color] duration-200 hover:text-text-primary ${
                  view.phone ? "after:absolute after:inset-[0px] after:content-['']" : ""
                } ${on ? "text-text-primary" : "text-text-reading"}`}
              >
                <PairName names={[first, second]} title={false} />
              </button>
              {count(entry, t("trend.pairs.plain", { a: first, b: second }))}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/**
 * 右邊的主圖區（設計稿 focusBlock()，主題交集的寫法）：標題「電子商務與AI／資料分析」；標題下面靠左是讀數三行（桌機、手機一樣），
 * 接著和主題趨勢放大後同一套的主圖或表格、展開各期刊（FocusMain）。整段期間都是 0 篇：標題下面那一句，其他都不放。
 */
function PairFocus({
  view,
  data,
  pair,
  names,
  table,
  byJournal,
  onByJournal,
}: {
  view: TrendView;
  data: FocusData;
  pair: PairTrend;
  names: [string, string];
  table: boolean;
  byJournal: boolean;
  onByJournal: (open: boolean) => void;
}) {
  const { t } = useTranslation("trend");
  const titleId = useId();
  const subject: FocusSubject = {
    key: pair.keys.join(","),
    topics: pair.keys,
    name: t("trend.pairs.plain", { a: names[0], b: names[1] }),
    weighted: pair.weighted,
    pooled: pair.pooled,
    pair: { shares: pair.shares, names },
  };
  // 選的期刊整段都沒有論文：「沒有符合的論文」優先（State Patterns）；期刊有論文、只是這個組合一篇都沒有：那一句。
  const noPapers = pair.pooled.reason === "no_papers";
  const zero = !noPapers && pair.pooled.points.every((point) => point.count === 0);
  const year = useFocusYear(view, subject.key, noPapers);
  const years = view.model.years.years;
  const span = { count: view.journals.length, from: years[0], to: years[years.length - 1] };
  return (
    <div data-trend-pair={subject.key}>
      <h2 id={titleId} data-trend-title tabIndex={-1} className={TITLE_CLASS}>
        <PairName names={names} title />
      </h2>
      {zero ? (
        <p data-trend-pair-zero className="mt-[24px] text-s15 leading-170 text-text-reading">
          {allSelected(view) ? t("trend.pairs.zeroAll", span) : t("trend.pairs.zeroSome", span)}
        </p>
      ) : (
        <>
          {table || year.selected === null ? null : (
            <Readout view={view} subject={subject} index={year.selected} live={year.live} placement={view.phone ? "phone" : "below"} />
          )}
          <FocusMain
            view={view}
            data={data}
            subject={subject}
            year={year}
            noPapers={noPapers}
            table={table}
            byJournal={byJournal}
            onByJournal={onByJournal}
            titleId={titleId}
            swipe
          />
        </>
      )}
    </div>
  );
}
