import { jsonError, refreshState } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    return Response.json(await refreshState());
  } catch (error) {
    return jsonError(error, "Could not load prices");
  }
}
