// 登入之後去哪裡（Story 6.10；routes/session.ts 的 loginDestination）：沒登入就按「開啟 PDF」，後端送到
// /login?next=/api/v1/pdf-files/<id>/content；登入後只有這個網址整頁換過去，其他 /api/… 一律回第一頁。
// 第一輪修正 P10：從 session.test.ts 搬過來（那一份不在准改表上，還原成 main 的樣子）。
import { describe, expect, it } from "vitest";

import { loginDestination } from "./session";

describe("loginDestination", () => {
  const PDF = "/api/v1/pdf-files/0b6f3c2e-7d41-4a8e-9c35-1f2a3b4c5d6e/content";

  it("opens the PDF address with a full-page load", () => {
    expect(loginDestination(PDF)).toEqual({ href: PDF, fullPage: true });
  });

  it("keeps ordinary pages inside the app", () => {
    expect(loginDestination("/library")).toEqual({ href: "/library", fullPage: false });
    expect(loginDestination("/papers/p-1")).toEqual({ href: "/papers/p-1", fullPage: false });
  });

  it("goes to the first page when next is missing or unsafe", () => {
    for (const value of [undefined, "", "https://evil.example/", "//evil.example/x", "/login"]) {
      expect(loginDestination(value)).toEqual({ href: "/", fullPage: false });
    }
  });

  it.each([
    ["the api root", "/api"],
    ["another api path", "/api/v1/me"],
    ["the PDF list", "/api/v1/pdf-files"],
    ["deleting a PDF", "/api/v1/pdf-files/0b6f3c2e-7d41-4a8e-9c35-1f2a3b4c5d6e"],
    ["not a UUID", "/api/v1/pdf-files/abc/content"],
    ["a UUID without dashes", "/api/v1/pdf-files/0b6f3c2e7d414a8e9c351f2a3b4c5d6e/content"],
    ["capital letters in the UUID", "/api/v1/pdf-files/0B6F3C2E-7D41-4A8E-9C35-1F2A3B4C5D6E/content"],
    ["a query string", `${PDF}?download=1`],
    ["a fragment", `${PDF}#page=2`],
    ["a trailing slash", `${PDF}/`],
    ["an extra segment", `${PDF}/x`],
    ["dot segments", "/api/v1/pdf-files/0b6f3c2e-7d41-4a8e-9c35-1f2a3b4c5d6e/content/../../../me"],
    ["capital API", "/API/v1/me"],
    ["percent-encoded api", "/%61pi/v1/me"],
    ["percent-encoded slash in the PDF path", "/api/v1/pdf-files%2F0b6f3c2e-7d41-4a8e-9c35-1f2a3b4c5d6e/content"],
  ])("sends %s to the first page", (_label, value) => {
    expect(loginDestination(value)).toEqual({ href: "/", fullPage: false });
  });

  it("does not treat pages that only start like api as api", () => {
    expect(loginDestination("/apiary")).toEqual({ href: "/apiary", fullPage: false });
  });
});
