import { privateJson, withViewer } from "../../../lib/guard.js";
import { jsonError, pricesFor } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET(request) {
  return withViewer(request, async () => {
    try {
      const ticker = new URL(request.url).searchParams.get("ticker") || "";
      const payload = await pricesFor(ticker);
      return privateJson({ key: payload.key, venues: payload.venues });
    } catch (error) {
      return jsonError(error);
    }
  });
}
