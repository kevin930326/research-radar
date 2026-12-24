// 示範站首頁的星系：資料怎麼變成星星（首頁規格 §5、ADR-0085 決定 6）。只算，不碰畫面；畫在 paint.ts，投影在 frame.ts。
// 一篇論文一顆星、一本期刊一條旋臂；離中心的距離是出版年，亮暗是有沒有摘要，大小是平均每年被引用次數的排名。
// - 算式與常數照 docs/ux/reference/homepage-prototype.html 的 build() 與 sizeByCites()，亂數的種子與抽號的順序也一樣，
//   所以同一份資料每次畫出來一樣，拿原型的資料算出來也和設計稿同一個星系。
// - 和原型不同的只有圈數：原型寫死 2016 起 10 圈，這裡一年一圈，從資料最早的年到最晚的年（§10 第 5 項）。
// - 沒有出版年或沒有對到追蹤期刊的論文沒有圈、沒有旋臂可以放：不畫（篇數的讀數照樣算它）。

/** 星系要用的資料：一欄一個陣列，第 i 個值是同一篇（datasource 的 DemoGalaxy）。 */
export interface GalaxyData {
  year: readonly (number | null)[];
  hasAbstract: readonly boolean[];
  citedByCount: readonly (number | null)[];
  /** 這一篇的期刊是第幾條旋臂。 */
  journal: readonly (number | null)[];
}

/** 資料最早與最晚的出版年。 */
export interface YearRange {
  first: number;
  last: number;
}

export interface Star {
  /** 這顆星是資料的第幾列（標題、被引用次數、期刊都用它查）。 */
  row: number;
  /** 離中心多遠：0 是中心、1 是最外圈；隨機偏移會讓少數超過 1。 */
  distance: number;
  /** 在星系平面上的方向（單位向量）。 */
  cos: number;
  sin: number;
  /** 離開星系平面一點點，讓星系有厚度。 */
  lift: number;
  /** 半徑（像素，還沒乘星系大小的倍率）。 */
  radius: number;
  /** 亮度的排名（0 到 1），超過 GLOW_FROM 的多畫一圈柔光。 */
  bright: number;
  /** 柔光的明暗（弧度）；靜止版停在這個相位。 */
  phase: number;
  /** 有摘要的星分 5 段顏色、每段 2 種不透明度，共 10 組；沒有摘要的是第 DIM 組。同一組一次畫完。 */
  group: number;
  /** 柔光與光霧的顏色：0 內圈、1 中段、2 外圈。 */
  tint: 0 | 1 | 2;
  /** 沒有摘要、但平均每年被引用次數最前面的 RINGS 篇：畫成空心圈。 */
  ring: boolean;
}

/** 沒有摘要的那一組（畫在所有亮點的下層）。 */
export const DIM = 10;
/** 空心圈有幾顆（首頁規格 §5.4）。 */
export const RINGS = 30;
export const GLOW_FROM = 0.6;

/** 32 位元的固定種子亂數（mulberry32）：0 以上、1 以下。 */
export function seededRandom(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** 平均每年被引用幾次：累計 ÷（資料截止的年 − 出版年，最少 1 年）；沒有被引用次數或出版年時是 null。 */
export function citationsPerYear(data: GalaxyData, row: number, asOfYear: number): number | null {
  const citations = data.citedByCount[row] ?? null;
  const year = data.year[row] ?? null;
  return citations === null || year === null ? null : citations / Math.max(1, asOfYear - year);
}

/** 一條旋臂上的論文（列號，照資料的順序）。 */
function rowsByJournal(data: GalaxyData, journalCount: number): number[][] {
  const arms = Array.from({ length: journalCount }, (): number[] => []);
  data.journal.forEach((journal, row) => {
    if (journal !== null && data.year[row] !== null) arms[journal]?.push(row);
  });
  return arms;
}

/** 大小與亮度：全體排名 u（同分取平均）。沒有被引用次數的當 0 次排。 */
function rankSizes(stars: Star[], rates: ReadonlyMap<Star, number>): void {
  const order = [...stars].sort((a, b) => rates.get(a)! - rates.get(b)!);
  let start = 0;
  while (start < order.length) {
    let end = start;
    while (end + 1 < order.length && rates.get(order[end + 1]!) === rates.get(order[start]!)) end += 1;
    const rank = ((start + end) / 2 + 0.5) / order.length;
    for (let at = start; at <= end; at += 1) {
      const star = order[at]!;
      star.bright = Math.pow(rank, 11);
      star.radius = 0.62 + 0.45 * rank + 1.8 * Math.pow(rank, 20);
    }
    start = end + 1;
  }
}

/**
 * 資料 → 每顆星的位置、大小、顏色組。`journalCount` 是旋臂的數量（資料的 `journal` 是 0 到它減 1），
 * `asOfYear` 是資料截止的年。同樣的輸入每次結果相同。
 */
export function buildGalaxy(data: GalaxyData, journalCount: number, years: YearRange, asOfYear: number): Star[] {
  const random = seededRandom(9643);
  const gauss = () => (random() + random() + random() + random() - 2) / 0.577;
  const ringCount = years.last - years.first + 1;
  const arms = rowsByJournal(data, journalCount);
  // 旋臂的寬度和論文數的平方根成正比，大期刊才不會佔掉整張圖。
  const weights = arms.map((rows) => Math.sqrt(rows.length));
  const total = weights.reduce((sum, weight) => sum + weight, 0);
  const stars: Star[] = [];
  const rates = new Map<Star, number>();
  let start = 0;
  arms.forEach((rows, arm) => {
    if (rows.length === 0) return;
    const halfWidth = (Math.PI * weights[arm]!) / total;
    const center = start + halfWidth;
    start += 2 * halfWidth;
    const wavePhase = random() * 6.28;
    const wave = 0.07 + random() * 0.09;
    const pitch = 3 + random() * 0.5;
    // 每一圈三個小群的中心：[離中心多遠, 離旋臂中線多遠]。
    const clusters = Array.from({ length: ringCount }, (_, ring) =>
      Array.from({ length: 3 }, (): [number, number] => [(ring + random()) / ringCount, gauss() * 0.5]),
    );
    for (const row of rows) {
      const ring = Math.max(0, Math.min(ringCount - 1, data.year[row]! - years.first));
      // 四成聚成小群、五成三均勻分布、百分之七散到旋臂之間。
      const kind = random();
      let distance: number;
      let offset: number;
      if (kind < 0.4) {
        const cluster = clusters[ring]![Math.floor(random() * 3) % 3]!;
        distance = cluster[0] + gauss() * 0.03;
        offset = cluster[1] + gauss() * 0.42;
      } else {
        distance = (ring + random()) / ringCount;
        offset = gauss() * (kind < 0.93 ? 0.42 : 1.9);
      }
      distance = Math.abs(distance + gauss() * (0.012 + 0.03 * distance));
      const inside = Math.min(1, distance);
      const angle =
        center + offset * halfWidth * (0.3 + 0.85 * (1 - inside)) + pitch * Math.pow(distance, 0.8) + wave * Math.sin(6 * distance + wavePhase);
      const hasAbstract = data.hasAbstract[row]!;
      random(); // 原型第一版用來決定大小的一次抽號，現在的大小由資料決定；留著，後面的星位置才和設計稿相同。
      const opaque = random() >= 0.5;
      const lift = gauss() * 0.004;
      random(); // 同上。
      const star: Star = {
        row,
        distance,
        cos: Math.cos(angle),
        sin: Math.sin(angle),
        lift,
        radius: 0,
        bright: 0,
        phase: random() * 6.28,
        group: hasAbstract ? Math.min(4, Math.floor(inside * 5)) * 2 + (opaque ? 1 : 0) : DIM,
        tint: inside < 0.3 ? 0 : inside < 0.62 ? 1 : 2,
        ring: false,
      };
      stars.push(star);
      rates.set(star, citationsPerYear(data, row, asOfYear) ?? 0);
    }
  });
  rankSizes(stars, rates);
  // 沒有人引用過的不畫成空心圈（空心圈說的是「被引用很多、只是沒有摘要」）。
  stars
    .filter((star) => star.group === DIM && rates.get(star)! > 0)
    .sort((a, b) => rates.get(b)! - rates.get(a)!)
    .slice(0, RINGS)
    .forEach((star) => {
      star.ring = true;
    });
  return stars;
}
