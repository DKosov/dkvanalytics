import { AsyncLocalStorage } from "node:async_hooks";
import { requireIdentity } from "../cursor/identity.js";

const viewers = new AsyncLocalStorage();

export function isPreview() {
  return viewers.getStore()?.stage === "preview";
}

export async function withViewer(request, handler) {
  const identity = await requireIdentity(request);
  if (identity instanceof Response) return identity;
  const stage = identity.stage === "preview" ? "preview" : "production";
  return viewers.run({ stage }, () => handler(identity));
}

export function privateJson(body, status = 200) {
  return Response.json(body, {
    status,
    headers: { "cache-control": "private, no-store" },
  });
}
