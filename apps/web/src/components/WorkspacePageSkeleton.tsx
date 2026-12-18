import Link from "next/link";
import styles from "./WorkspacePageSkeleton.module.css";

/** Public, data-free shell rendered in the initial document while the session loads. */
export function WorkspacePageSkeleton({ title }: { title: string }) {
  const groups = [
    ["Workspace", [["Home", "/"], ["BOM Analyzer", "/bom-analyzer"], ["Reports", "/reports"], ["Engineering Decisions", "/engineering-decisions"], ["Monitoring", "/monitoring"]]],
    ["Decision tools", [["Procurement Advisor", "/procurement"], ["Cost Optimization", "/cost-optimization"], ["Supply Risk Scenario", "/supply-risk"], ["Find a replacement", "/find-replacement"], ["Compare Parts", "/compare-parts"], ["Ask Cadivor", "/ask-cadivor"]]],
    ["Portfolio & Admin", []],
  ] as const;
  return <div className={styles.layout} aria-busy="true">
    <aside className={styles.rail} aria-label="Workspace navigation">
      <div className={styles.brand}>Cadivor</div>
      <Link className={styles.create} href="/bom-analyzer" prefetch={false}>+ New BOM analysis</Link>
      <nav className={styles.nav}>{groups.map(([label, links]) => <div key={label}>
        <div className={styles.label}>{label}</div>
        {links.map(([name, href]) => <Link key={href} href={href} prefetch={false}>{name}</Link>)}
      </div>)}</nav>
      <div className={styles.footer}>Workspace</div>
    </aside>
    <main className={styles.main}>
      <h1>{title}</h1>
      <div className={styles.cards} aria-label="Loading workspace data" role="status">
        {Array.from({ length: 6 }, (_, i) => <div className={styles.card} key={i}><i/><i/><i/></div>)}
      </div>
    </main>
  </div>;
}
