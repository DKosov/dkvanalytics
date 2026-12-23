import { jsonError, stopAlertRules } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST() {
  try {
    await stopAlertRules();
    return Response.json({ ok: true });
  } catch (error) {
    return jsonError(error);
  }
}
