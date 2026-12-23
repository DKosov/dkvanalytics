import { jsonError, pricesFor } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET(request) {
  try {
    const ticker = new URL(request.url).searchParams.get("ticker") || "";
    const payload = await pricesFor(ticker);
    return Response.json({ key: payload.key, venues: payload.venues });
  } catch (error) {
    return jsonError(error);
  }
}
