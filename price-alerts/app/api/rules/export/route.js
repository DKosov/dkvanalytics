import { exportAlertRules, jsonError } from "../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const payload = await exportAlertRules();
    return new Response(JSON.stringify(payload, null, 2), {
      headers: {
        "Content-Type": "application/json",
        "Content-Disposition": 'attachment; filename="alert-rules.json"',
      },
    });
  } catch (error) {
    return jsonError(error);
  }
}
