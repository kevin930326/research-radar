// 建置目標（AD-21、ADR-0010 第 3 點）：成員版 member 或示範站 demo；以及示範站的資料檔放在哪個路徑、
// 首頁「架構與評估」連到哪裡。
// vite.config.ts 與它的單元測試共用這一份判斷。

export type BuildTarget = "member" | "demo";

const TARGETS: readonly BuildTarget[] = ["member", "demo"];

/** 每種建置的輸出資料夾。 */
export const OUT_DIRS: Record<BuildTarget, string> = {
  member: "dist",
  demo: "dist-demo",
};

/**
 * 讀 `VITE_BUILD_TARGET`。建置（`vite build`）一定要明講是哪一種；開發伺服器與測試沒給時用 member。
 * 給了但不是 member／demo 一律失敗，不默默改用預設值。
 */
export function resolveBuildTarget(raw: string | undefined, isBuild: boolean): BuildTarget {
  if (raw === undefined || raw === "") {
    if (isBuild) {
      throw new Error("VITE_BUILD_TARGET 必須是 member 或 demo（建置時一定要指定）");
    }
    return "member";
  }
  if ((TARGETS as readonly string[]).includes(raw)) {
    return raw as BuildTarget;
  }
  throw new Error(`VITE_BUILD_TARGET 只接受 member 或 demo，收到：${raw}`);
}

/** 示範站首頁「架構與評估」沒有另外設定時連到的地方：GitHub 上 README 的那一段。 */
export const DEMO_ABOUT_URL = "https://github.com/kevin930326/research-radar#架構與評估";

/** 讀 `VITE_DEMO_ABOUT_URL`。沒給時用 README 的那一段；只收 https 的網址，寫錯就不建置。 */
export function resolveDemoAboutUrl(raw: string | undefined): string {
  if (raw === undefined || raw === "") return DEMO_ABOUT_URL;
  // 看原字串的開頭，不只看解析出來的協定：`https:example.com` 解析得過，放進連結卻會變成站內的路徑。
  if (!raw.startsWith("https://") || !URL.canParse(raw)) {
    throw new Error(`VITE_DEMO_ABOUT_URL 只接受 https:// 開頭的網址，收到：${raw}`);
  }
  return raw;
}

/** 示範站的資料檔放在網站的哪個位置：開發預覽與測試是 `/preview/`，公開站的 Worker 只送 `/data/`（ADR-0086）。 */
const DEMO_DATA_BASES = ["/preview/", "/data/"] as const;

export type DemoDataBase = (typeof DEMO_DATA_BASES)[number];

/**
 * 讀 `VITE_DEMO_DATA_BASE`。沒給時用 `/preview/`；部署公開站時一定要給 `/data/`。
 * 只收這兩個，不收任意網址：資料只能從自己的網站讀。
 */
export function resolveDemoDataBase(raw: string | undefined): DemoDataBase {
  if (raw === undefined || raw === "") return "/preview/";
  const base = DEMO_DATA_BASES.find((candidate) => candidate === raw);
  if (base === undefined) throw new Error(`VITE_DEMO_DATA_BASE 只接受 /preview/ 或 /data/，收到：${raw}`);
  return base;
}
