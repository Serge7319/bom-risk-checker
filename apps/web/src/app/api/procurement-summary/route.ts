import { workspaceRead } from "@/lib/workspaceReadProxy";
export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export async function GET(request: Request): Promise<Response> {
  const id = new URL(request.url).searchParams.get("analysis_id") || "";
  if (id.length > 256) return Response.json({ detail: "Invalid analysis identifier" }, { status: 400 });
  const query = new URLSearchParams({ view: "summary" });
  if (id) query.set("analysis_id", id);
  return workspaceRead(request, "/tools/procurement/workspace?" + query);
}
