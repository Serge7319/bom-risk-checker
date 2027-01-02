import { redirect } from "next/navigation";

// Keep links to the original spike working after its promotion.
export default async function ProcurementPreviewRedirect({ searchParams }: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const id = typeof params.analysis_id === "string" && params.analysis_id.length <= 256 ? params.analysis_id : "";
  redirect("/procurement" + (id ? "?analysis_id=" + encodeURIComponent(id) : ""));
}
