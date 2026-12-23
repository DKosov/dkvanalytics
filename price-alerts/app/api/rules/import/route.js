import { importAlertRules, jsonError } from "../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST(request) {
  try {
    const payload = await request.json();
    const imported = await importAlertRules(payload);
    return Response.json({ ok: true, count: imported.length, rules: imported });
  } catch (error) {
    return jsonError(error);
  }
}
