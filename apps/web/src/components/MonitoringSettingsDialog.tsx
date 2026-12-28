"use client";

import { useEffect, useState } from "react";
import {
  fetchMonitoring,
  fetchMonitoringSlack,
  updateMonitoringPreferences,
  updateMonitoringSlack,
  type Session,
} from "@/lib/api";

type Preferences = {
  supplier_checks: boolean;
  email_alerts: boolean;
  weekly_digest: boolean;
  email: string;
  email_delivery_enabled: boolean;
  email_transport_ready: boolean;
};

type SlackIntegration = {
  enabled: boolean;
  configured: boolean;
  encryption_ready: boolean;
  can_manage: boolean;
};

const DEFAULT_PREFERENCES: Preferences = {
  supplier_checks: false,
  email_alerts: false,
  weekly_digest: false,
  email: "",
  email_delivery_enabled: false,
  email_transport_ready: false,
};

export function MonitoringSettingsDialog({
  open,
  session,
  analysisId,
  onClose,
  onSaved,
}: {
  open: boolean;
  session: Session;
  analysisId?: string;
  onClose: () => void;
  onSaved?: () => void;
}) {
  const [loading, setLoading] = useState(false);
  const [savingPreferences, setSavingPreferences] = useState(false);
  const [savingSlack, setSavingSlack] = useState(false);
  const [savedPreferences, setSavedPreferences] = useState(DEFAULT_PREFERENCES);
  const [draftPreferences, setDraftPreferences] = useState(DEFAULT_PREFERENCES);
  const [slackIntegration, setSlackIntegration] = useState<SlackIntegration | null>(null);
  const [slackEnabled, setSlackEnabled] = useState(false);
  const [slackWebhookUrl, setSlackWebhookUrl] = useState("");
  const [schedulerReady, setSchedulerReady] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoading(true);
    setError("");
    setNotice("");
    setSlackWebhookUrl("");

    Promise.allSettled([
      fetchMonitoring(session.access_token, analysisId),
      fetchMonitoringSlack(session.access_token),
    ]).then(([monitoringResult, slackResult]) => {
      if (!active) return;
      if (monitoringResult.status === "fulfilled") {
        const payload = monitoringResult.value;
        const raw = (payload.preferences || {}) as Partial<Preferences>;
        const next: Preferences = {
          supplier_checks: Boolean(raw.supplier_checks),
          email_alerts: Boolean(raw.email_alerts),
          weekly_digest: Boolean(raw.weekly_digest),
          email: String(raw.email || session.email),
          email_delivery_enabled: Boolean(raw.email_delivery_enabled),
          email_transport_ready: Boolean(raw.email_transport_ready),
        };
        setSavedPreferences(next);
        setDraftPreferences(next);
        const scheduler = (payload.scheduler || {}) as { status?: string };
        setSchedulerReady(scheduler.status === "ready");
      } else {
        setError(monitoringResult.reason instanceof Error
          ? monitoringResult.reason.message
          : "Monitoring preferences could not be loaded.");
      }

      if (slackResult.status === "fulfilled") {
        setSlackIntegration(slackResult.value.integration);
        setSlackEnabled(Boolean(slackResult.value.integration.enabled));
      } else {
        setSlackIntegration(null);
      }
      setLoading(false);
    });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.addEventListener("keydown", handleKeyDown);

    return () => {
      active = false;
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [open, session.access_token, session.email, analysisId, onClose]);

  if (!open) return null;

  const updateDraft = (key: "supplier_checks" | "email_alerts" | "weekly_digest", value: boolean) => {
    setDraftPreferences((current) => ({ ...current, [key]: value }));
  };

  async function savePreferences() {
    const changes: Record<string, boolean> = {};
    for (const key of ["supplier_checks", "email_alerts", "weekly_digest"] as const) {
      if (draftPreferences[key] !== savedPreferences[key]) changes[key] = draftPreferences[key];
    }
    if (!Object.keys(changes).length) {
      setNotice("Your monitoring preferences are up to date.");
      return;
    }
    setSavingPreferences(true);
    setError("");
    setNotice("");
    try {
      const result = await updateMonitoringPreferences(session.access_token, changes);
      const raw = (result.preferences || {}) as Partial<Preferences>;
      const saved: Preferences = {
        ...draftPreferences,
        ...raw,
        email: String(raw.email || draftPreferences.email || session.email),
        email_delivery_enabled: Boolean(raw.email_delivery_enabled),
        email_transport_ready: Boolean(raw.email_transport_ready),
      };
      setSavedPreferences(saved);
      setDraftPreferences(saved);
      setNotice("Monitoring preferences saved.");
      onSaved?.();
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "Monitoring preferences could not be saved.");
    } finally {
      setSavingPreferences(false);
    }
  }

  async function saveSlack(clear = false) {
    if (!slackIntegration?.can_manage || savingSlack) return;
    setSavingSlack(true);
    setError("");
    setNotice("");
    try {
      const result = await updateMonitoringSlack(session.access_token, {
        enabled: clear ? false : slackEnabled,
        ...(clear ? { clear: true } : {}),
        ...(!clear && slackWebhookUrl.trim() ? { webhook_url: slackWebhookUrl.trim() } : {}),
      });
      setSlackIntegration(result.integration);
      setSlackEnabled(Boolean(result.integration.enabled));
      setSlackWebhookUrl("");
      setNotice(clear ? "Slack connection removed." : "Slack alert settings saved.");
      onSaved?.();
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "Slack settings could not be saved.");
    } finally {
      setSavingSlack(false);
    }
  }

  const emailStatus = draftPreferences.email_alerts
    ? draftPreferences.email_delivery_enabled && draftPreferences.email_transport_ready
      ? "Email alerts are ready to send when new alerts are found."
      : "Email alerts are enabled, but the delivery service is not ready yet."
    : "Email alerts are off. Turn them on to receive new-alert messages.";

  return (
    <div
      className="cv-modal-backdrop cv-monitoring-dialog-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className="cv-modal-card cv-monitoring-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="monitoring-settings-title"
        aria-describedby="monitoring-settings-description"
      >
        <div className="cv-modal-heading cv-monitoring-dialog-heading">
          <div>
            <span className="cv-eyebrow">Alerts &amp; monitoring</span>
            <h2 id="monitoring-settings-title">Monitoring settings</h2>
            <p id="monitoring-settings-description">Choose which supplier checks and alert messages Cadivor sends for this workspace.</p>
          </div>
          <button className="cv-button cv-monitoring-dialog-close" type="button" onClick={onClose} aria-label="Close monitoring settings">×</button>
        </div>

        {loading ? <p className="cv-small-note" role="status">Loading monitoring preferences…</p> : null}
        {error ? <div className="cv-error" role="alert">{error}</div> : null}

        {!loading ? (
          <>
            <div className="cv-monitoring-account">
              <span className="cv-monitoring-account-icon" aria-hidden="true">@</span>
              <span><strong>Email account</strong><small>{draftPreferences.email || session.email}</small></span>
              <span className="cv-badge blue">Cadivor account</span>
            </div>

            <div className="cv-monitoring-setting-list">
              <label className="cv-monitoring-setting">
                <span><strong>{schedulerReady ? "Automatically check supplier data" : "Enable automatic checks when available"}</strong><small>{schedulerReady ? "Checks run weekly by default. Explicitly flagged high-risk or obsolete parts can be checked daily." : "Your choice is saved, but scheduled supplier checks are not currently ready."} Only exact, identity-matched results update Monitoring.</small></span>
                <input type="checkbox" checked={draftPreferences.supplier_checks} onChange={(event) => updateDraft("supplier_checks", event.target.checked)} />
              </label>
              <label className="cv-monitoring-setting">
                <span><strong>Email me when a new monitoring alert is found</strong><small>{emailStatus}</small></span>
                <input type="checkbox" checked={draftPreferences.email_alerts} onChange={(event) => updateDraft("email_alerts", event.target.checked)} />
              </label>
              <label className="cv-monitoring-setting">
                <span><strong>Send me a weekly monitoring digest</strong><small>The digest includes active changes from the prior week and is sent at most once every seven days.</small></span>
                <input type="checkbox" checked={draftPreferences.weekly_digest} disabled={!draftPreferences.email_alerts} onChange={(event) => updateDraft("weekly_digest", event.target.checked)} />
              </label>
            </div>

            <section className="cv-monitoring-slack" aria-labelledby="monitoring-slack-title">
              <div className="cv-monitoring-slack-heading">
                <div><h3 id="monitoring-slack-title">Slack alerts</h3><p>Send alert summaries to a channel when a scheduled check finds a change. Part details stay in Cadivor.</p></div>
                {slackIntegration?.configured ? <span className="cv-badge green">Connected</span> : <span className="cv-badge gray">Not connected</span>}
              </div>
              {!slackIntegration ? <p className="cv-small-note">Slack connection status is unavailable.</p> : slackIntegration.can_manage ? (
                <>
                  <label className="cv-monitoring-setting cv-monitoring-setting--compact">
                    <span><strong>Enable Slack alert delivery</strong><small>{slackIntegration.configured ? "A workspace webhook is saved." : "Connect a webhook to enable channel alerts."}</small></span>
                    <input type="checkbox" checked={slackEnabled} disabled={!slackIntegration.encryption_ready} onChange={(event) => setSlackEnabled(event.target.checked)} />
                  </label>
                  <label className="cv-field cv-monitoring-webhook" htmlFor="monitoring-settings-slack-webhook">
                    <span>Slack incoming webhook URL</span>
                    <input id="monitoring-settings-slack-webhook" type="password" autoComplete="new-password" value={slackWebhookUrl} onChange={(event) => setSlackWebhookUrl(event.target.value)} placeholder={slackIntegration.configured ? "Saved securely · enter a new URL to replace" : "https://hooks.slack.com/services/…"} />
                  </label>
                  {!slackIntegration.encryption_ready ? <p className="cv-small-note">Slack webhook encryption is not configured on this Cadivor deployment.</p> : null}
                  <div className="cv-monitoring-slack-actions">
                    <button className="cv-button small" type="button" disabled={savingSlack || !slackIntegration.encryption_ready} onClick={() => void saveSlack()}>{savingSlack ? "Saving…" : "Save Slack settings"}</button>
                    {slackIntegration.configured ? <button className="cv-button small cv-api-danger" type="button" disabled={savingSlack} onClick={() => void saveSlack(true)}>Disconnect Slack</button> : null}
                  </div>
                </>
              ) : (
                <p className="cv-small-note">Only a workspace owner or admin can manage Slack delivery.</p>
              )}
            </section>

            {notice ? <p className="cv-api-notice" role="status">{notice}</p> : null}
            <div className="cv-modal-actions cv-monitoring-dialog-actions">
              <button className="cv-button" type="button" onClick={onClose}>Done</button>
              <button className="cv-button primary" type="button" disabled={savingPreferences || loading} onClick={() => void savePreferences()}>{savingPreferences ? "Saving…" : "Save monitoring settings"}</button>
            </div>
          </>
        ) : null}
      </section>
    </div>
  );
}
