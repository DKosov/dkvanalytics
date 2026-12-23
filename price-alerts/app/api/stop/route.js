import { privateJson, withViewer } from "../../../lib/guard.js";
import { jsonError, stopAlertRules } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST(request) {
  return withViewer(request, async () => {
    try {
      await stopAlertRules();
      return privateJson({ ok: true });
    } catch (error) {
      return jsonError(error);
    }
  });
}
