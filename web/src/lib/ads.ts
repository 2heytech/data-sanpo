// 広告（Google AdSense。設計変更記録 #262、#189 で外した AdSense の部分を戻した）。
// 発行者ID（サイト運営者 ID）は ads.txt やページに載る公開値なので、ここに書く（GA の測定 ID と同じ扱い、#255）。空なら何も出さない。
export const ADSENSE_CLIENT = "ca-pub-9366462789399564";

/** ads.txt に書く発行者ID（ca- を除いた pub-…）。Google の認証機関ID f08c47fec0942fa0 は AdSense ヘルプの指定どおり */
export function adsTxtBody(client: string): string {
  return /^ca-pub-\d{16}$/.test(client)
    ? `google.com, ${client.replace(/^ca-/, "")}, DIRECT, f08c47fec0942fa0\n`
    : "# 広告は配信していません\n";
}

/**
 * AdSense のコードを読み込むページか。地図のページ（/map/）では読み込まない。
 * 地図の上には広告を出さない決まり（#51・#194）を、自動広告（画面の下端に出る広告・全画面の広告）を含めて守るため。
 */
export function adsenseOnPage(client: string, pathname: string): boolean {
  return /^ca-pub-\d{16}$/.test(client) && !pathname.startsWith("/map/");
}
