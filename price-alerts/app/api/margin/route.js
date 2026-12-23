import { privateJson, withViewer } from "../../../lib/guard.js";
import { jsonError, marginFor, watchAddress } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET(request) {
  return withViewer(request, async () => {
    try {
      const address = new URL(request.url).searchParams.get("address") || "";
      return privateJson(await marginFor(address));
    } catch (error) {
      return jsonError(error);
    }
  });
}

export async function POST(request) {
  return withViewer(request, async () => {
    try {
      const payload = await request.json();
      const watched = await watchAddress(String(payload.address || ""));
      return privateJson(await marginFor(watched));
    } catch (error) {
      return jsonError(error);
    }
  });
}
