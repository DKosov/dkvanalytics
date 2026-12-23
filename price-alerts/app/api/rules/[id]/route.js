import { privateJson, withViewer } from "../../../../lib/guard.js";
import { deleteAlertRule, jsonError } from "../../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function DELETE(request, { params }) {
  return withViewer(request, async () => {
    try {
      const { id } = await params;
      await deleteAlertRule(id);
      return privateJson({ ok: true });
    } catch (error) {
      return jsonError(error);
    }
  });
}
