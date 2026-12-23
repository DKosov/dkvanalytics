import { privateJson, withViewer } from "../../../../lib/guard.js";
import { importAlertRules, jsonError } from "../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST(request) {
  return withViewer(request, async () => {
    try {
      const payload = await request.json();
      const imported = await importAlertRules(payload);
      return privateJson({ ok: true, count: imported.length, rules: imported });
    } catch (error) {
      return jsonError(error);
    }
  });
}
