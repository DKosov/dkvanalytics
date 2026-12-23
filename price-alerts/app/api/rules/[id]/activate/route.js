import { privateJson, withViewer } from "../../../../../lib/guard.js";
import { activateAlertRules, jsonError } from "../../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST(request, { params }) {
  return withViewer(request, async () => {
    try {
      const { id } = await params;
      await activateAlertRules(id);
      return privateJson({ ok: true });
    } catch (error) {
      return jsonError(error);
    }
  });
}
