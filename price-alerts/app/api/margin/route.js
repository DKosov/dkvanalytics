import { jsonError, marginFor, watchAddress } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET(request) {
  try {
    const address = new URL(request.url).searchParams.get("address") || "";
    return Response.json(await marginFor(address));
  } catch (error) {
    return jsonError(error);
  }
}

export async function POST(request) {
  try {
    const payload = await request.json();
    const watched = await watchAddress(String(payload.address || ""));
    return Response.json(await marginFor(watched));
  } catch (error) {
    return jsonError(error);
  }
}
