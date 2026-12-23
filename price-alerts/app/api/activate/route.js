import { activateAlertRules, jsonError } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST() {
  try {
    await activateAlertRules();
    return Response.json({ ok: true });
  } catch (error) {
    return jsonError(error);
  }
}
