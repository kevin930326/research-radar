// 論文頁「我的 PDF」的焦點：記著的元素還拿不拿得住焦點（Story 6.10；第二輪修正 Q7、第三輪修正 R3）。單元測試沒有瀏覽器，
// 元素是只帶這幾樣的假物件；畫面上的焦點移動在 e2e/paper-my-pdf.spec.ts「my PDF: focus after each keyboard step」。
import { afterEach, describe, expect, it, vi } from "vitest";

import { holdsFocus } from "./MyPdfBlock";

interface Fake {
  isConnected: boolean;
  rects: number;
  visibility: string;
  disabled: boolean;
}

function element(over: Partial<Fake> = {}): HTMLElement {
  const fake: Fake = { isConnected: true, rects: 1, visibility: "visible", disabled: false, ...over };
  return {
    isConnected: fake.isConnected,
    getClientRects: () => ({ length: fake.rects }),
    matches: (selector: string) => selector === ":disabled" && fake.disabled,
    fake,
  } as unknown as HTMLElement;
}

describe("holdsFocus", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("only a connected, laid out, visible, enabled element still holds focus", () => {
    vi.stubGlobal("getComputedStyle", (target: { fake: Fake }) => ({ visibility: target.fake.visibility }));
    expect(holdsFocus(element())).toBe(true);
    expect(holdsFocus(element({ isConnected: false }))).toBe(false);
    expect(holdsFocus(element({ rects: 0 }))).toBe(false);
    // visibility: hidden 還有版面矩形（第三輪修正 R3）。
    expect(holdsFocus(element({ visibility: "hidden" }))).toBe(false);
    expect(holdsFocus(element({ visibility: "collapse" }))).toBe(false);
    expect(holdsFocus(element({ disabled: true }))).toBe(false);
  });
});
