// 示範站首頁「架構與評估」連到哪裡（`VITE_DEMO_ABOUT_URL`）：判斷的規則，以及 vite.config.ts 把哪個值交給程式。
import { fileURLToPath } from "node:url";

import { loadConfigFromFile } from "vite";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DEMO_ABOUT_URL, resolveDemoAboutUrl } from "./build-target.ts";

const CONFIG = fileURLToPath(new URL("./vite.config.ts", import.meta.url));

afterEach(() => {
  vi.unstubAllEnvs();
});

/** 用專案的 vite.config.ts 建置示範站時，`__DEMO_ABOUT_URL__` 會被換成哪一段程式碼。 */
async function definedAboutUrl(url: string | undefined): Promise<unknown> {
  vi.stubEnv("VITE_BUILD_TARGET", "demo");
  vi.stubEnv("VITE_DEMO_ABOUT_URL", url);
  const loaded = await loadConfigFromFile({ command: "build", mode: "production" }, CONFIG, undefined, "silent");
  return loaded?.config.define?.__DEMO_ABOUT_URL__;
}

describe("resolveDemoAboutUrl", () => {
  it.each([undefined, ""])("goes to the README section on GitHub when it is %j", (raw) => {
    expect(resolveDemoAboutUrl(raw)).toBe(DEMO_ABOUT_URL);
    expect(DEMO_ABOUT_URL).toMatch(/^https:\/\/github\.com\/kevin930326\/research-radar#.+$/);
  });

  it("accepts another https address", () => {
    expect(resolveDemoAboutUrl("https://example.com/about")).toBe("https://example.com/about");
  });

  it.each(["http://example.com/", "javascript:alert(1)", "/about", "example.com", " ", "https:example.com", "https:/example.com", "https://"])("rejects %j", (raw) => {
    expect(() => resolveDemoAboutUrl(raw)).toThrow("VITE_DEMO_ABOUT_URL");
  });
});

describe("the build config", () => {
  it.each([
    { given: "https://example.com/about", used: "https://example.com/about" },
    { given: undefined, used: DEMO_ABOUT_URL },
  ])("makes the home page link to $used when the variable is $given", async ({ given, used }) => {
    expect(await definedAboutUrl(given)).toBe(JSON.stringify(used));
  });

  it("fails the build on anything else", async () => {
    await expect(definedAboutUrl("http://example.com/")).rejects.toThrow("VITE_DEMO_ABOUT_URL");
  });
});
