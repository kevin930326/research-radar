// 空間的數字與單位分開（Story 6.11：我的文獻庫右欄「已用 N MB，上限 1.5 GB」）：和上傳頁的 formatBytes 是同一個寫法。
import { describe, expect, it } from "vitest";

import { bytesParts, formatBytes } from "./upload-rows";

const MiB = 1024 * 1024;
const GiB = 1024 * MiB;

describe("bytesParts", () => {
  it.each([0, 5, 212 * MiB + 5, GiB - 1, GiB, 1.41 * GiB, 1.5 * GiB, 1572864000])("%s: the same as formatBytes", (bytes) => {
    const { value, unit } = bytesParts(bytes);
    expect(`${value} ${unit}`).toBe(formatBytes(bytes));
  });

  it("splits the number from the unit", () => {
    expect(bytesParts(212 * MiB)).toEqual({ value: "212", unit: "MB" });
    expect(bytesParts(1.5 * GiB)).toEqual({ value: "1.5", unit: "GB" });
  });
});
