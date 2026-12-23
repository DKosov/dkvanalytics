import { addAlertRule, jsonError } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST(request) {
  try {
    const payload = await request.json();
    return Response.json(await addAlertRule(payload));
  } catch (error) {
    return jsonError(error);
  }
}
