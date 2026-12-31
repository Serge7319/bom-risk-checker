import { workspaceRead } from "@/lib/workspaceReadProxy";
export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export async function GET(request: Request): Promise<Response> {
  const id = new URL(request.url).searchParams.get("id") || "";
  if (!/^[A-Za-z0-9_-]{1,256}$/.test(id)) return Response.json({ detail: "Invalid report identifier" }, { status: 400 });
  return workspaceRead(request, "/reports/" + encodeURIComponent(id) + "/summary");
}
