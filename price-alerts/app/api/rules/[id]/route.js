import { deleteAlertRule, jsonError } from "../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function DELETE(_request, { params }) {
  try {
    const { id } = await params;
    await deleteAlertRule(id);
    return Response.json({ ok: true });
  } catch (error) {
    return jsonError(error);
  }
}
