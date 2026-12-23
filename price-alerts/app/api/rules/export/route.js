import { withViewer } from "../../../../lib/guard.js";
import { exportAlertRules, jsonError } from "../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET(request) {
  return withViewer(request, async () => {
    try {
      const payload = await exportAlertRules();
      return new Response(JSON.stringify(payload, null, 2), {
        headers: {
          "Content-Type": "application/json",
          "Content-Disposition": 'attachment; filename="alert-rules.json"',
          "Cache-Control": "private, no-store",
        },
      });
    } catch (error) {
      return jsonError(error);
    }
  });
}
