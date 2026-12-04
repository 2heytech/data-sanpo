import { describe, expect, it } from "vitest";
import { ADSENSE_CLIENT, adsTxtBody, adsenseOnPage } from "../src/lib/ads";

describe("Google AdSense（#262）", () => {
  it("発行者ID は ca-pub- と16桁の数字", () => {
    expect(ADSENSE_CLIENT).toMatch(/^ca-pub-\d{16}$/);
  });

  it("ads.txt は Google の行を1行だけ出す", () => {
    expect(adsTxtBody("ca-pub-1234567890123456")).toBe("google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n");
    expect(adsTxtBody("")).toBe("# 広告は配信していません\n");
    expect(adsTxtBody("pub-123")).toBe("# 広告は配信していません\n");
  });

  it("地図のページにはコードを置かない（地図の上に広告を出さない）", () => {
    for (const path of ["/map/", "/map/index.html"]) expect(adsenseOnPage(ADSENSE_CLIENT, path), path).toBe(false);
    for (const path of ["/", "/areas/muni-17201/", "/indicators/population_total/", "/prefectures/13/", "/articles/water-fee/", "/about/"]) {
      expect(adsenseOnPage(ADSENSE_CLIENT, path), path).toBe(true);
    }
    expect(adsenseOnPage("", "/")).toBe(false);
  });
});
