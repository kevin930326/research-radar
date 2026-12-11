# 統計的驗收情境（AD-19、ADR-0011）

`web/src/stats/` 的函式都要通過這裡的資料檔；之後有第二份實作（例如 Python）也要通過同一批檔。
預期值是手算寫死的，不從實作產生。設定值（`params`）的形狀是 `TrendParams`（`radar/domain/contracts.py`）。

- `coverage-*.json`：摘要覆蓋率表（Story 3.15）。輸入是計數方塊的列、設定值、要列的期刊、快照的截止時間；
  預期是年份欄、當年度、每一格（篇數、有摘要篇數、比例、原因代碼、是否偏低）與全部的加總。
- `format-percent.json`：百分比的顯示位數（`web/src/stats/format.ts`）。輸入是有摘要的篇數與總篇數，
  預期是畫面上的字；總篇數是 0（算不出來）時是 null，畫面顯示「—」。
- `trend-NN-<簡短英文>.json`：趨勢（Story 9.1，`web/src/stats/trend.ts`，型別在 `trend-types.ts`）。NN 是 ADR-0011「測試情境」表的編號，
  一個情境一個檔。每個檔：
  - `description`：情境與手算的算式（預期值照 ADR-0011 手算寫死，不從實作產生）。
  - `params`（`TrendParams`）、`journals`（選的期刊，照這個順序算期刊等權）、`rows`（計數方塊的列，`key_a`、`key_b` 一律寫出來，沒有就是 null）。
  - `cases`：每個案例有 `name`、`as_of`（快照的截至時間，ISO 8601、UTC）、`call`、`expected`；可以另外給 `journals` 蓋掉檔案那一層的選擇。
    `call` 是下面其中一個：
    - `years` → `trendYears(rows, params, journals, as_of)`，預期是 `TrendYears`。
    - `series` → `trendSeries(rows, params, journals, as_of, subject, mode)`，案例另外給 `subject`、`mode`，預期是 `TrendSeries`。
    - `growth` → `growthRanking(rows, params, journals, as_of, subjects, mode)`，案例另外給 `subjects`（照設定檔的主題順序）、`mode`，
      預期是排好的 `GrowthEntry[]`（成長量由大到小，一樣大時照 `subjects` 的順序，算不出來的排最後、彼此照 `subjects` 的順序）。
    - `later` → `laterPapers(rows, journals, 當年度)`，當年度是 `as_of` 在 `params.timezone` 的那一年；預期是 `LaterPapers`，沒有這種論文時是 null。
    - `later_filter` → `laterPapersFilter(rows, journals, 當年度)`，預期是 `LaterPapersFilter` 或 null。
    - `coverage` → 既有的 `coverageTable(rows, params, journals, as_of)`（情境 13），預期是 `CoverageTable`。
  - 數字要和實作逐位元相等（測試用深度比對、不容許誤差），所以算式照 `trend-types.ts` 檔頭寫的運算順序；
    非整數的值照那個順序算出來的雙精度浮點數寫（例如 (0.1 + 0.2) / 2 寫 0.15000000000000002）。
  - 每個檔經成員版（模擬 `GET /api/v1/cube`）與示範站（模擬 `cube.json`）兩個資料來源層各跑一次，`as_of` 放在快照的截至時間裡。
- `v5-*.json`：第五版畫面用的五樣（`web/src/stats/v5.test.ts` 讀；要剛好是下面這 5 個檔）。檔名一律 `v5-` 開頭，
  才不會被 `trend-NN-`、`coverage-` 的找法撈到。型別在 `trend-types.ts`（`CoverageYear` 在 `coverage.ts`）。
  - `v5-pair-share.json`、`v5-pair-ranking.json`、`v5-coverage-by-year.json`、`v5-axis-totals.json`：和 `trend-NN-*.json` 同一種寫法
    （`description` 寫情境與手算的算式、`params`、`journals`、`rows`、`cases`）。案例有 `name`、`as_of`、`call`，
    以及 `expected` 或 `error`（只會有一個）；可以另外給 `journals`、`rows` 或 `params` 蓋掉檔案那一層的（`params` 用來測不同的設定值，例如 `growth_window_years`）。
    `call` 是下面其中一個：
    - `pair_share` → `pairShareOfTopics(rows, params, journals, as_of, keys)`，案例另外給 `keys`（兩個主題代號），
      預期是年份軸上每一年一筆的 `PairShareYear[]`（`sides` 照 `keys` 的順序）。
    - `pair_ranking` → `pairRanking(rows, params, journals, as_of, pairs)`，案例另外給 `pairs`（組合清單），預期是 `PairRanking`
      （篇數由多到少，一樣多時照 `pairs` 的順序）。
    - `coverage_by_year` → `coverageByYear(rows, params, journals, as_of)`，預期是年份軸上每一年一筆的 `CoverageYear[]`。
    - `axis_totals` → `axisTotals(rows, params, journals, as_of)`，預期是 `AxisTotals`。
  - `v5-format.json`：一位小數的百分比與百分點（`web/src/stats/format.ts`）。只有 `description` 與 `cases`；每個案例有 `name`、
    `call`（`percent1` → `formatPercent1(input)`，`points` → `formatPoints(input)`）、`input`（可以是 null），以及 `expected`（畫面上的字或 null）
    或 `error`（只會有一個）。百分點的負號是 U+2212「−」。
  - `error` 寫錯誤類別的名字（目前只有 `RangeError`），測試斷言丟出那一類的錯。
  - 和 `trend-NN-*.json` 一樣逐位元相等：算式照各函式註解寫的運算順序，非整數照那個順序算出來的雙精度浮點數寫（例如 1 ÷ 3 寫 0.3333333333333333）。
