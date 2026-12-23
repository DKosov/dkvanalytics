import { privateJson, withViewer } from "../../../lib/guard.js";
import { jsonError, refreshState } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET(request) {
  return withViewer(request, async () => {
    try {
      return privateJson(await refreshState());
    } catch (error) {
      return jsonError(error, "Could not load prices");
    }
  });
}
