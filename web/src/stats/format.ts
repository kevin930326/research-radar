// 顯示位數只由這裡決定（AD-19、ADR-0011 規則 7）：統計函式回傳不四捨五入的比例，畫面要顯示時才經過這裡。
// 圖、表格、說明框的數字因此一致。驗收情境在 tests/golden/stats/format-percent.json（format.test.ts 讀）；
// formatPercent1、formatPoints 的在 v5-format.json（v5.test.ts 讀）；formatBaselineCount 的在 baseline-count.json（baseline-count.test.ts 讀；不用 v5- 開頭，因為 v5.test.ts 鎖住 v5- 開頭只有那五個檔）。

/**
 * 0 到 1 的比例 → 整數百分比的文字（例如 0.725 → "73%"）。
 * 四捨五入是「.5 進位」：先用 12 位有效數字消掉浮點誤差（0.575 × 100 在浮點是 57.49999…，要當成 57.5），
 * 再進位，所以 39 ÷ 40 是 "98%"、9 ÷ 24 是 "38%"。比例是 null（算不出來）時回 null，由畫面顯示「—」。
 */
export function formatPercent(ratio: number | null): string | null {
  if (ratio === null) return null;
  if (!Number.isFinite(ratio) || ratio < 0 || ratio > 1) throw new RangeError(`ratio out of range: ${ratio}`);
  const percent = Number((ratio * 100).toPrecision(12));
  return `${Math.floor(percent + 0.5)}%`;
}

/** 比例 × 1000 先用 12 位有效數字消掉浮點誤差，再 .5 進位（和 formatPercent 同一套），得到「十分之一個百分點」的整數。 */
function tenthsOfPercent(ratio: number): number {
  return Math.floor(Number((ratio * 1000).toPrecision(12)) + 0.5);
}

/**
 * 0 到 1 的比例 → 一位小數的百分比文字（0.183 → "18.3%"、0.005 → "0.5%"、0 → "0.0%"、1 → "100.0%"）。
 * 運算順序（寫死）：`tenths = Math.floor(Number((ratio * 1000).toPrecision(12)) + 0.5)`，輸出 `(tenths / 10).toFixed(1) + "%"`。
 * 先用 12 位有效數字消掉浮點誤差再 .5 進位，和 formatPercent 同一套（201 ÷ 400 × 1000 在浮點是 502.49999…，要當成 502.5 → "50.3%"）。
 * 比例是 null（算不出來）時回 null。不是有限數字或不在 0～1 時丟 RangeError。
 */
export function formatPercent1(ratio: number | null): string | null {
  if (ratio === null) return null;
  // 錯誤訊息不放輸入值：從 JavaScript 傳進 Symbol 之類的值時，組字串本身會先丟 TypeError。
  if (!Number.isFinite(ratio) || ratio < 0 || ratio > 1) throw new RangeError("ratio must be a finite number from 0 to 1");
  return `${(tenthsOfPercent(ratio) / 10).toFixed(1)}%`;
}

/**
 * 兩個比例的差（−1 到 1）→ 帶正負號、一位小數的百分點數字，不含單位（0.067 → "+6.7"、−0.012 → "−1.2"）。
 * 負號是 U+2212「−」，不是連字號。
 * 運算順序（寫死）：先取絕對值，`tenths = Math.floor(Number((|diff| * 1000).toPrecision(12)) + 0.5)`；先四捨五入再決定正負號：
 * `tenths === 0` → "0.0"（沒有正負號，0.0004 與 −0.0004 都是）；`diff > 0` → "+" ＋ `(tenths / 10).toFixed(1)`；
 * `diff < 0` → "−" ＋ 同一段。因為先取絕對值，.5 一律往遠離 0 的方向進位，正負對稱（−0.0015 → "−0.2"）。
 * 差是 null（算不出來）時回 null。不是有限數字或不在 −1～1 時丟 RangeError。
 */
export function formatPoints(diff: number | null): string | null {
  if (diff === null) return null;
  // 錯誤訊息不放輸入值（同 formatPercent1）。
  if (!Number.isFinite(diff) || diff < -1 || diff > 1) throw new RangeError("difference must be a finite number from -1 to 1");
  const tenths = tenthsOfPercent(Math.abs(diff));
  if (tenths === 0) return "0.0";
  return `${diff > 0 ? "+" : "−"}${(tenths / 10).toFixed(1)}`;
}

/**
 * 對照值（帶小數的篇數，規則 5）→ 整數篇數的文字，每三位加半形逗號（198.6222 → "199"、1004.5 → "1,005"）。
 * 運算順序（寫死）：`n = Math.floor(Number(value.toPrecision(12)) + 0.5)`，先用 12 位有效數字消掉浮點誤差再 .5 進位，
 * 和 formatPercent 同一套（14.499999999999998 要當成 14.5 → "15"）；輸出 n 的十進位整數文字加逗號，沒有小數點、單位、正負號。
 * 值是 null（算不出來，例如 baseline_all_empty）時回 null，由畫面顯示「–」。不是有限數字或小於 0 時丟 RangeError。
 */
export function formatBaselineCount(value: number | null): string | null {
  if (value === null) return null;
  // 錯誤訊息不放輸入值（同 formatPercent1）。
  if (!Number.isFinite(value) || value < 0) throw new RangeError("count must be a finite number from 0");
  const n = Math.floor(Number(value.toPrecision(12)) + 0.5);
  // BigInt 才不會在很大的數變成 1e+21 這種寫法；n 一定是整數。
  return BigInt(n)
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}
