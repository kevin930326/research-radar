// i18next 初始化（AD-21）：介面文字只放 zh-TW/ 底下的 JSON，一個命名空間一個檔；
// 同步載入、不做語言偵測。
import i18n from "i18next";
import { initReactI18next } from "react-i18next";

import ai from "./zh-TW/ai.json";
import caveat from "./zh-TW/caveat.json";
import common from "./zh-TW/common.json";
import coverage from "./zh-TW/coverage.json";
import demo from "./zh-TW/demo.json";
import errors from "./zh-TW/errors.json";
import home from "./zh-TW/home.json";
import library from "./zh-TW/library.json";
import login from "./zh-TW/login.json";
import nav from "./zh-TW/nav.json";
import notice from "./zh-TW/notice.json";
import paper from "./zh-TW/paper.json";
import qa from "./zh-TW/qa.json";
import search from "./zh-TW/search.json";
import trend from "./zh-TW/trend.json";
import upload from "./zh-TW/upload.json";

export const LANGUAGE = "zh-TW";

export const resources = {
  [LANGUAGE]: { common, notice, caveat, ai, errors, login, nav, paper, search, library, demo, coverage, home, trend, qa, upload },
} as const;

export const NAMESPACES = ["common", "notice", "caveat", "ai", "errors", "login", "nav", "paper", "search", "library", "demo", "coverage", "home", "trend", "qa", "upload"] as const;

void i18n.use(initReactI18next).init({
  lng: LANGUAGE,
  fallbackLng: false,
  resources,
  ns: NAMESPACES,
  defaultNS: "common",
  // React 本身會跳脫輸出，這裡不再跳脫一次。
  interpolation: { escapeValue: false },
  initAsync: false,
  returnNull: false,
});

export default i18n;
