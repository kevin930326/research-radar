import { useTranslation } from "react-i18next";

// 導覽列的金色小圓點（Story 6.8；EXPERIENCE.md Interaction Primitives「背景工作」、第 185、186 項；設計稿
// docs/ux/reference/screens/login-account.html 的 .updot）：有上傳做完還沒看時，桌機在「我的文獻庫」右上、手機在「選單」按鈕右上、
// 滿版選單在「我的文獻庫」後面。不是連結；圓點本身不念，旁邊一段只給報讀器的「有上傳做完了」。只有成員版用（示範站沒有上傳）。

const PLACE_CLASS = {
  // a.nav.haslib .updot：top 12px、right 7px，5px。
  nav: "absolute top-[12px] right-[7px] size-[5px]",
  // button.hasdot .updot：top 10px、right 5px，5px。
  menuButton: "absolute top-[10px] right-[5px] size-[5px]",
  // .big .updot：跟在字後面，6px、左邊 10px、往上 10px。
  menu: "ml-[10px] inline-block size-[6px] align-[10px]",
} as const;

/** `id`：給報讀器那一段的 id（手機「選單」按鈕的名稱是 aria-label，蓋掉裡面的字，所以用 aria-describedby 指到這一段）。 */
export function UploadDot({ place, id }: { place: keyof typeof PLACE_CLASS; id?: string }) {
  const { t } = useTranslation("nav");
  return (
    <>
      <span data-upload-dot aria-hidden="true" className={`pointer-events-none rounded-full bg-accent-gold ${PLACE_CLASS[place]}`} />
      <span id={id} className="sr-only">
        {t("nav.uploads.done")}
      </span>
    </>
  );
}
