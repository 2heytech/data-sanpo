import type { APIRoute } from "astro";
import { ADSENSE_CLIENT, adsTxtBody } from "../lib/ads";

// 広告の販売者を宣言する ads.txt（設計変更記録 #62・#262）。
export const GET: APIRoute = () =>
  new Response(adsTxtBody(ADSENSE_CLIENT), { headers: { "Content-Type": "text/plain; charset=utf-8" } });
