import { NextRequest } from "next/server";
import { proxyAdminHistory } from "@/lib/adminHistoryProxy";

export const dynamic = "force-dynamic";
export async function GET(request: NextRequest, context: { params: Promise<{ userId: string; reportId: string }> }) {
  const { userId, reportId } = await context.params;
  return proxyAdminHistory(request, userId, reportId);
}
