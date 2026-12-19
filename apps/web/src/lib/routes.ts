export type NavItem = {
  href: string;
  label: string;
  id: string;
};

export type NavGroup = {
  label: string;
  items: NavItem[];
};

export function safeInternalReturnTo(value: string | null | undefined): string | null {
  const candidate = (value || "").trim();
  if (
    !candidate.startsWith("/") ||
    candidate.startsWith("//") ||
    candidate.includes("\\") ||
    /[\u0000-\u001f\u007f]/.test(candidate)
  ) {
    return null;
  }

  try {
    const target = new URL(candidate, "https://cadivor.invalid");
    if (target.origin !== "https://cadivor.invalid") return null;
    const pathname = target.pathname.toLocaleLowerCase();
    if (pathname === "/login" || pathname.startsWith("/login/")) return null;
    return `${target.pathname}${target.search}${target.hash}`;
  } catch {
    return null;
  }
}

export const NAV_GROUPS: NavGroup[] = [
  {
    label: "Workspace",
    items: [
      { id: "home", href: "/", label: "Home" },
      { id: "bom", href: "/bom-analyzer", label: "BOM Analyzer" },
      { id: "monitoring", href: "/monitoring", label: "Monitoring" },
      { id: "replacement", href: "/find-replacement", label: "Find a replacement" },
      { id: "reports", href: "/reports", label: "Reports" },
      { id: "decisions", href: "/decisions", label: "Engineering Decisions" },
      { id: "ask", href: "/ask-cadivor", label: "Ask Cadivor" },
    ],
  },
  {
    label: "Decision tools",
    items: [
      { id: "compare", href: "/compare-parts", label: "Compare Parts" },
      { id: "qa", href: "/datasheet-qa", label: "Datasheet Q&A" },
      { id: "procurement", href: "/procurement", label: "Procurement Advisor" },
      { id: "design", href: "/design-impact", label: "Component Impact" },
      { id: "cost", href: "/cost-optimization", label: "Cost Optimization" },
      { id: "supply", href: "/supply-risk", label: "Supply Risk Scenario" },
    ],
  },
  {
    label: "Intelligence",
    items: [
      { id: "portfolio", href: "/portfolio-intelligence", label: "Portfolio Intelligence" },
    ],
  },
  {
    label: "Developer",
    items: [
      { id: "api", href: "/apis", label: "APIs" },
    ],
  },
  {
    label: "Workspace admin",
    items: [
      { id: "reports", href: "/single-bom-report", label: "One-time BOM report" },
      { id: "settings", href: "/settings", label: "Settings" },
    ],
  },
];

// Primary sidebar groups follow the order of the workspace workflows.
export const SIDEBAR_GROUPS: NavGroup[] = [
  {
    label: "Workspace",
    items: [
      { id: "home", href: "/", label: "Home" },
      { id: "bom", href: "/bom-analyzer", label: "BOM Analyzer" },
      { id: "reports", href: "/reports", label: "Reports" },
      { id: "decisions", href: "/decisions", label: "Engineering Decisions" },
      { id: "monitoring", href: "/monitoring", label: "Monitoring" },
    ],
  },
  {
    label: "Decision tools",
    items: [
      { id: "procurement", href: "/procurement", label: "Procurement Advisor" },
      { id: "cost", href: "/cost-optimization", label: "Cost Optimization" },
      { id: "supply", href: "/supply-risk", label: "Supply Risk Scenario" },
      { id: "replacement", href: "/find-replacement", label: "Find a replacement" },
      { id: "compare", href: "/compare-parts", label: "Compare Parts" },
      { id: "ask", href: "/ask-cadivor", label: "Ask Cadivor" },
    ],
  },
  {
    label: "Portfolio & Admin",
    items: [
      { id: "portfolio", href: "/portfolio-intelligence", label: "Portfolio Intelligence" },
    ],
  },
];

export type PageMeta = {
  title: string;
  eyebrow: string;
  description: string;
  icon?: string;
};

export const PAGE_META: Record<string, PageMeta> = {
  home: {
    icon: "home",
    title: "Home",
    eyebrow: "Portfolio overview",
    description:
      "A clear view of engineering priorities across your saved BOMs.",
  },
  priorityQueue: {
    icon: "risk",
    title: "Priority queue",
    eyebrow: "Workspace risk review",
    description:
      "Review current high, medium, and unverified component findings across saved analyses.",
  },
  ask: {
    icon: "spark",
    title: "Ask Cadivor",
    eyebrow: "Engineering Q&A",
    description:
      "Ask questions about a saved BOM or get step-by-step directions to the right Cadivor workspace.",
  },
  bom: {
    icon: "bom",
    title: "BOM Analyzer",
    eyebrow: "Analysis workspace",
    description:
      "Upload a BOM, review evidence quality, and open a traceable engineering report.",
  },
  monitoring: {
    icon: "monitoring",
    title: "Monitoring",
    eyebrow: "Alerts & monitoring",
    description:
      "Review lifecycle and risk signals from saved BOM analyses. Use Refresh supplier data to query configured sources for exact MPNs; opening this page does not refresh supplier data or send email.",
  },
  evidence: {
    icon: "shield",
    title: "Evidence review",
    eyebrow: "Saved analysis · evidence",
    description:
      "Review the source and verification status recorded for each component.",
  },
  replacement: {
    icon: "replacement",
    title: "Find a replacement",
    eyebrow: "Replacement search",
    description:
      "Find candidate parts and see which fit requirements are supported by evidence.",
  },
  reports: {
    icon: "reports",
    title: "Reports",
    eyebrow: "Saved reports",
    description:
      "Open saved BOM analyses, review component evidence, and download a CSV report.",
  },
  compare: {
    icon: "compare",
    title: "Compare Parts",
    eyebrow: "Side-by-side comparison",
    description:
      "Compare two parts using saved analysis fields and clearly labeled offline catalog evidence.",
  },
  qa: {
    icon: "qa",
    title: "Datasheet Q&A",
    eyebrow: "Datasheet workspace",
    description:
      "Ask focused questions and inspect the page citations behind each answer.",
  },
  procurement: {
    icon: "procurement",
    title: "Procurement Advisor",
    eyebrow: "Sourcing workspace",
    description:
      "Review recorded supplier coverage, availability, and pricing from saved evidence. Figures are not live quotes.",
  },
  design: {
    icon: "design",
    title: "Where is this part used?",
    eyebrow: "Component impact",
    description:
      "See which saved BOMs include a part, then review the designs that may need attention if it changes.",
  },
  cost: {
    icon: "cost",
    title: "Cost Optimization",
    eyebrow: "Price harmonization",
    description:
      "Find savings at your build volume while keeping sourcing risk visible.",
  },
  supply: {
    icon: "supply",
    title: "Supply Risk Scenario",
    eyebrow: "Supply scenario",
    description:
      "Model a supplier or inventory disruption against recorded portfolio evidence.",
  },
  portfolio: {
    icon: "portfolio",
    title: "Portfolio Intelligence",
    eyebrow: "Portfolio intelligence",
    description:
      "Understand lifecycle exposure, evidence coverage, and decision readiness across BOMs.",
  },
  risk: {
    icon: "risk",
    title: "Component risk evidence",
    eyebrow: "Saved report · risk detail",
    description:
      "Inspect field-level risk signals and source quality for one saved report revision.",
  },
  ei: {
    icon: "ei",
    title: "Saved BOM report",
    eyebrow: "Saved analysis",
    description:
      "Review the risk summary, component evidence, revision history, and linked review workflow.",
  },
  settings: {
    icon: "settings",
    title: "Settings",
    eyebrow: "Workspace settings",
    description:
      "Review account, plan usage, and integration readiness.",
  },
  platform: {
    icon: "settings",
    title: "Maintenance mode",
    eyebrow: "Platform administration",
    description: "Review platform availability and manage the maintenance notice shown to customers.",
  },
  apis: {
    icon: "api",
    title: "APIs",
    eyebrow: "Developer tools",
    description:
      "Manage workspace API keys and connect Cadivor to KiCad or your own tools.",
  },
  single_bom_report: {
    icon: "reports",
    title: "One-time BOM report",
    eyebrow: "Single report purchase",
    description:
      "Purchase one complete BOM analysis without starting a recurring subscription.",
  },
  record: {
    title: "Engineering decision record",
    eyebrow: "Decision record",
    description:
      "A durable record of the evidence, reviewer decision, rationale, and release impact.",
  },
};
