import { withViewer } from "../../../lib/guard.js";
import { refreshState } from "../../../lib/runtime.js";

export const dynamic = "force-dynamic";

export async function GET(request) {
  return withViewer(request, async () => {
    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      async start(controller) {
        let last = "";
        try {
          for (let i = 0; i < 30; i += 1) {
            const payload = JSON.stringify(await refreshState());
            if (payload !== last) {
              controller.enqueue(encoder.encode(`data: ${payload}\n\n`));
              last = payload;
            }
            await new Promise((resolve) => setTimeout(resolve, 500));
          }
        } catch {
          // The page polls /api/state, so a closed stream is fine.
        } finally {
          controller.close();
        }
      },
    });
    return new Response(stream, {
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "private, no-store",
      },
    });
  });
}
