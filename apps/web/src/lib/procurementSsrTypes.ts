import type { ProcurementSummaryWorkspace, Session } from "@/lib/api";

export type ProcurementSsrInitial = {
  data: ProcurementSummaryWorkspace;
  displaySession: Session;
  fingerprint: string;
  needsCookie: boolean;
};
