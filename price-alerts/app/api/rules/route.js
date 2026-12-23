import { privateJson, withViewer } from "../../../lib/guard.js";
import { addAlertRule, jsonError } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST(request) {
  return withViewer(request, async () => {
    try {
      const payload = await request.json();
      return privateJson(await addAlertRule(payload));
    } catch (error) {
      return jsonError(error);
    }
  });
}
