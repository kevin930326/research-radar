// 空間的數字與單位分開（Story 6.11：我的文獻庫右欄「已用 N MB，上限 1.5 GB」）：和上傳頁的 formatBytes 是同一個寫法；
// 用量條的長度（storageRatio）兩頁共用。期望值都寫死（不拿另一個函式的結果來比，換算改錯時兩個會一起錯）。
import { describe, expect, it } from "vitest";

import { bytesParts, formatBytes, storageRatio } from "./upload-rows";

const MiB = 1024 * 1024;
const GiB = 1024 * MiB;

describe("bytesParts and formatBytes", () => {
  it.each([
    [0, "0", "MB"],
    [5, "0", "MB"],
    [212 * MiB + 5, "212", "MB"],
    [GiB - 1, "1023", "MB"],
    [GiB, "1", "GB"],
    [1.41 * GiB, "1.41", "GB"],
    [1.5 * GiB, "1.5", "GB"],
    // config/uploads.yaml 的上限 quota_mib: 1500（決定紀錄第 6 題）。
    [1572864000, "1.46", "GB"],
  ] as const)("%s bytes: %s %s", (bytes, value, unit) => {
    expect(bytesParts(bytes)).toEqual({ value, unit });
    expect(formatBytes(bytes)).toBe(`${value} ${unit}`);
  });
});

describe("storageRatio", () => {
  it("used over limit, capped at full; a zero limit is full", () => {
    expect(storageRatio(0, 1.5 * GiB)).toBe(0);
    expect(storageRatio(0.75 * GiB, 1.5 * GiB)).toBe(0.5);
    expect(storageRatio(1.5 * GiB, 1.5 * GiB)).toBe(1);
    expect(storageRatio(2 * GiB, 1.5 * GiB)).toBe(1);
    expect(storageRatio(0, 0)).toBe(1);
  });
});
