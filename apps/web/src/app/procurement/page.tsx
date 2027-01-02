import { cookies } from "next/headers";
import { loadProcurementSsr } from "@/lib/procurementSsrLoader";
import { legacyProcurementCookieName, procurementBearer, procurementCookieName } from "@/lib/procurementSsrSession";
import { PROCUREMENT_PREFERENCE } from "@/lib/procurementPreference";
import ProcurementPageClient from "./ProcurementPageClient";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export default async function ProcurementPage({ searchParams }: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const requested = typeof params.analysis_id === "string" ? params.analysis_id.trim() : "";
  const jar = await cookies();
  const production = process.env.NODE_ENV === "production";
  const current = procurementBearer(jar.get(procurementCookieName(production))?.value);
  const legacy = procurementBearer(jar.get(legacyProcurementCookieName(production))?.value);
  const token = current || legacy;
  const loaded = token && requested.length <= 256
    ? await loadProcurementSsr(token, requested, jar.get(PROCUREMENT_PREFERENCE)?.value)
    : null;
  return <ProcurementPageClient initial={loaded ? { ...loaded, needsCookie: !current } : null} />;
}
