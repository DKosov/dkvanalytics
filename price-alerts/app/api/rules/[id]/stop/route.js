import { jsonError, stopAlertRules } from "../../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function POST(_request, { params }) {
  try {
    const { id } = await params;
    await stopAlertRules(id);
    return Response.json({ ok: true });
  } catch (error) {
    return jsonError(error);
  }
}
