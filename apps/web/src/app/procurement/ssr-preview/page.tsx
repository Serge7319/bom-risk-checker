import { cookies } from "next/headers";
import { previewBearer, previewCookieName } from "@/lib/procurementSsrSession";
import { loadProcurementPreview } from "@/lib/procurementSsrLoader";
import { formatPlanMoney } from "@/lib/workbenchEvidence";
import { userFacingLabel } from "@/lib/display";
import { PreviewSetup, PreviewTiming } from "./PreviewControls";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
type Search = Record<string, string | string[] | undefined>;

export default async function ProcurementSsrPreview({ searchParams }: { searchParams: Promise<Search> }) {
  const params = await searchParams;
  const rawId = typeof params.analysis_id === "string" ? params.analysis_id.trim() : "";
  if (rawId.length > 256) return <PreviewSetup message="Invalid analysis selection." />;
  const jar = await cookies();
  const token = previewBearer(jar.get(previewCookieName(process.env.NODE_ENV === "production"))?.value);
  if (!token) return <PreviewSetup />;
  const query = new URLSearchParams({ view: "summary" });
  if (rawId) query.set("analysis_id", rawId);
  const loaded = await loadProcurementPreview(token, query);
  if (!loaded.ok) return <PreviewSetup message={loaded.message} />;
  const { data, server } = loaded;
  const summary = data.summary;
  const standard = "/procurement" + (data.analysis_id ? "?analysis_id=" + encodeURIComponent(data.analysis_id) : "");
  if (!data.ok || !summary || summary.requires_full) return <main className="cv-cost-page">
    <section className="cv-card pad"><h1>Procurement server-rendered preview</h1>
      <p>This analysis requires the full buying workspace.</p><a className="cv-button primary" href={standard}>Open workspace</a>
    </section><PreviewTiming server={server} />
  </main>;
  const parts = Array.isArray(summary.parts) ? summary.parts : [];
  const labels = [["low-cost", "Low-Cost Plan"], ["fastest", "Fastest-Delivery Plan"], ["resilient", "Supply-Resilient Plan"]];
  return <main className="cv-cost-page">
    <header className="cv-card pad">
      <h1>Procurement Advisor</h1>
      <p>Server-rendered preview · {userFacingLabel(summary.bom_name || summary.filename, "Saved analysis")}</p>
      <a className="cv-button secondary" href={standard}>Open interactive workspace</a>
    </header>
    <form className="cv-cost-toolbar cv-card pad" method="get">
      <label className="cv-field"><span>BOM Analysis</span>
        <select name="analysis_id" defaultValue={data.analysis_id}>
          {(data.reports || []).map(row => <option key={String(row.id)} value={String(row.id)}>
            {[row.project_name, row.bom_name || row.filename, row.revision && "rev " + row.revision].filter(Boolean).join(" · ") || "Saved analysis"}
          </option>)}
        </select>
      </label><button className="cv-button secondary" type="submit">Load analysis</button>
    </form>
    <section className="cv-card pad cv-buying-strategies"><h2>Compare 3 Buying Plans</h2>
      <p>Compare eligible saved offers for 1 build. Totals cover ready lines only.</p>
      <div className="cv-buying-strategy-grid">{labels.map(([key, label]) => {
        const plan = summary.plans?.[key];
        const total = Object.entries(plan?.totals || {}).map(([currency, value]) => formatPlanMoney(value, currency)).join(" + ");
        return <article className="cv-cost-kpi cv-plan-card" key={key}>
          <span className="cv-cost-kpi-label">{label}</span><strong className="cv-cost-kpi-value">{total || "No priced lines"}</strong>
          <p>{plan?.ready || 0} of {parts.length} lines ready · {plan?.suppliers || 0} suppliers</p>
        </article>;
      })}</div>
    </section>
    <section className="cv-card pad"><h2>Procurement lines</h2>
      <div className="cv-cost-table-wrap"><table className="cv-cost-table">
        <thead><tr><th>Part</th><th>Quantity</th><th>Lifecycle</th><th>Lowest-cost source</th></tr></thead>
        <tbody>{parts.slice(0, 25).map((part, i) => {
          const offer = part.offer as Record<string, unknown> | null;
          return <tr key={i}><td><strong>{userFacingLabel(part.mpn, "Unknown part")}</strong>
            <small>{userFacingLabel(part.manufacturer, "")}</small></td>
            <td>{String(part.quantity ?? "—")}</td><td>{userFacingLabel(part.lifecycle, "Unknown")}</td>
            <td>{offer ? String(offer.supplier) + " · " + formatPlanMoney(Number(offer.extendedPrice), String(offer.currency)) : "Needs confirmation"}</td>
          </tr>;
        })}</tbody>
      </table></div>
      <p>Showing {Math.min(25, parts.length)} of {parts.length} lines. <a href={standard}>Open the interactive workspace</a> for filtering, quotes and additional pages.</p>
    </section>
    <PreviewTiming server={server} />
  </main>;
}
