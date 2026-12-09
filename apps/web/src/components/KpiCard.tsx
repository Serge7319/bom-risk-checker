import type { ReactNode } from "react";
import { Icon, type IconName } from "@/components/Icons";

type Tone = "default" | "blue" | "amber" | "red" | "green";
type ChipTone = "blue" | "amber" | "red" | "green" | "gray";
type IconTone = "blue" | "amber" | "red" | "green" | "purple";

export function KpiCard({
  label,
  value,
  detail,
  icon,
  tone = "default",
  iconTone,
  layout = "default",
  status,
}: {
  label: string;
  value: ReactNode;
  detail?: ReactNode;
  icon: IconName;
  tone?: Tone;
  iconTone?: IconTone;
  layout?: "default" | "dashboard";
  status?: { label: string; tone: ChipTone };
}) {
  const toneClass = tone === "default" ? "" : ` tone-${tone}`;
  const dashboardIcon = <span className={`cv-kpi-icon${iconTone ? ` cv-kpi-icon--${iconTone}` : ""}`} aria-hidden="true"><Icon name={icon} /></span>;

  if (layout === "dashboard") {
    return (
      <div className={`cv-kpi cv-kpi--dashboard${toneClass}`}>
        <div className="cv-kpi-dashboard-main">
          {dashboardIcon}
          <div className="cv-kpi-dashboard-copy">
            <span className="cv-kpi-dashboard-label">{label}</span>
            <strong>{value}</strong>
          </div>
        </div>
        {status ? (
          <em className="cv-kpi-footnote cv-kpi-footnote--status">
            <span className={`cv-kpi-status-chip cv-kpi-status-chip--${status.tone}`}>{status.label}</span>
            {detail != null ? <span className="cv-kpi-detail-text">{detail}</span> : null}
          </em>
        ) : detail != null ? <em>{detail}</em> : null}
      </div>
    );
  }

  return (
    <div className={`cv-kpi${toneClass}`}>
      <div className="cv-kpi-head">
        <span>{label}</span>
        {dashboardIcon}
      </div>
      <strong>{value}</strong>
      {status ? (
        <em className="cv-kpi-footnote cv-kpi-footnote--status">
          <span className={`cv-kpi-status-chip cv-kpi-status-chip--${status.tone}`}>{status.label}</span>
          {detail != null ? <span className="cv-kpi-detail-text">{detail}</span> : null}
        </em>
      ) : detail != null ? <em>{detail}</em> : null}
    </div>
  );
}
