import { workspaceRead } from "@/lib/workspaceReadProxy";
export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export async function GET(request: Request): Promise<Response> {
  return workspaceRead(request, "/report-directory");
}
