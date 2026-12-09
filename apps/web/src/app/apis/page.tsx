"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { Shell } from "@/components/Shell";
import { LoadingCard } from "@/components/GapBanner";
import { PageHeader, PrimaryLink, SecondaryLink } from "@/components/PageHeader";
import {
  ApiError,
  createDeveloperApiKey,
  fetchDeveloperApiKeys,
  revokeDeveloperApiKey,
  type DeveloperApiKey,
} from "@/lib/api";
import { PAGE_META } from "@/lib/routes";
import { useRequireSession } from "@/lib/session";
import { cleanUserText } from "@/lib/display";

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const detail = String(error.payload.detail || error.message);
    if (/not active/i.test(detail)) {
      return "Developer API access is not active for this workspace. Review the plan or ask the workspace owner to enable access.";
    }
    if (/only workspace owners and admins/i.test(detail)) {
      return "Only workspace owners and admins can create or revoke API keys. Ask a workspace owner or admin to manage keys.";
    }
    return detail;
  }
  if (error instanceof Error && /failed to fetch|networkerror/i.test(error.message)) {
    return "Cadivor could not be reached. Check your connection and try again.";
  }
  return error instanceof Error ? error.message : "API keys could not be loaded.";
}

export default function APIsPage() {
  const session = useRequireSession();
  const [keys, setKeys] = useState<DeveloperApiKey[]>([]);
  const [keyName, setKeyName] = useState("");
  const [secret, setSecret] = useState("");
  const [secretKeyId, setSecretKeyId] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [action, setAction] = useState("");
  const [confirmingRevoke, setConfirmingRevoke] = useState("");

  const loadKeys = useCallback(async () => {
    if (!session) return;
    setLoading(true);
    setError("");
    try {
      const result = await fetchDeveloperApiKeys(session.access_token);
      setKeys(result.keys || []);
    } catch (err) {
      setKeys([]);
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    void loadKeys();
  }, [loadKeys]);

  async function handleCreateKey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || !keyName.trim()) return;
    setAction("create");
    setError("");
    setNotice("");
    setSecret("");
    try {
      const result = await createDeveloperApiKey(session.access_token, keyName.trim());
      const { secret: newSecret, ...key } = result.key;
      setKeys((current) => [key, ...current]);
      setKeyName("");
      setSecret(newSecret);
      setSecretKeyId(key.id);
      setNotice("Copy this secret now. Cadivor cannot display it again.");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setAction("");
    }
  }

  async function handleRevoke(keyId: string) {
    if (!session) return;
    setAction(`revoke:${keyId}`);
    setError("");
    setNotice("");
    try {
      await revokeDeveloperApiKey(session.access_token, keyId);
      setKeys((current) => current.filter((key) => key.id !== keyId));
      if (secretKeyId === keyId) {
        setSecret("");
        setSecretKeyId("");
      }
      setConfirmingRevoke("");
      setNotice("API key revoked. Requests using it will stop working immediately.");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setAction("");
    }
  }

  async function copySecret() {
    if (!secret) return;
    try {
      await navigator.clipboard.writeText(secret);
      setNotice("API key copied. Store it in the integration’s secure credential store.");
    } catch {
      setError("Clipboard access is unavailable. Select and copy the key manually.");
    }
  }

  if (!session) return null;

  return (
    <Shell session={session}>
      <PageHeader
        meta={PAGE_META.apis}
        actions={
          <>
            <PrimaryLink href="https://www.cadivor.com/downloads/cadivor-kicad-plugin.zip">
              Download KiCad plugin
            </PrimaryLink>
            <SecondaryLink href="https://www.cadivor.com/developers/">
              API guide
            </SecondaryLink>
          </>
        }
      />

      {error ? (
        <div className="cv-error" role="alert">
          {error}
          {/not active/i.test(error) ? <> <a href="/settings">Review workspace plan and billing</a>.</> : null}
        </div>
      ) : null}
      {notice ? <p className="cv-api-notice" role="status">{notice}</p> : null}

      <div className="cv-api-workspace">
        <section className="cv-card pad cv-api-keys-panel" aria-labelledby="api-keys-title">
          <div className="cv-api-section-heading">
            <div>
              <span className="cv-eyebrow">Access management</span>
              <h2 className="cv-card-title" id="api-keys-title">Workspace API keys</h2>
              <p className="cv-card-subtitle">Create and manage keys for integrations that connect to this Cadivor workspace.</p>
            </div>
            <button className="cv-button" type="button" onClick={() => void loadKeys()} disabled={loading || Boolean(action)}>
              {loading ? "Refreshing…" : "Refresh keys"}
            </button>
          </div>

          <div className="cv-api-key-note">
            <span className="cv-api-key-note-icon" aria-hidden="true">⌁</span>
            <div><strong>Keep each key private</strong><p>The full secret appears only once when created. Cadivor stores a hash and cannot show it again after this screen closes.</p></div>
          </div>

          <form className="cv-api-create-form" onSubmit={(event) => void handleCreateKey(event)}>
            <div className="cv-field">
              <label htmlFor="api-key-name">Key name</label>
              <input id="api-key-name" value={keyName} maxLength={80} onChange={(event) => setKeyName(event.target.value)} placeholder="e.g. KiCad on my workstation" required />
            </div>
            <button className="cv-button primary" type="submit" disabled={Boolean(action) || !keyName.trim()}>
              {action === "create" ? "Creating key…" : "Create API key"}
            </button>
          </form>

          {secret ? (
            <div className="cv-api-key-secret" role="status">
              <div><strong>Copy your new API key now</strong><span>It will not be shown again after you leave this page.</span></div>
              <code>{secret}</code>
              <button className="cv-button small" type="button" onClick={() => void copySecret()}>Copy key</button>
            </div>
          ) : null}

          {loading ? <LoadingCard label="Loading workspace API keys…" /> : null}
          {!loading && !error && keys.length === 0 ? (
            <div className="cv-api-empty"><strong>No API keys yet</strong><span>Create your first key when you are ready to connect an approved integration.</span></div>
          ) : null}
          {!loading && keys.length > 0 ? (
            <div className="cv-table-wrap cv-api-table-wrap">
              <table className="cv-table cv-api-table">
                <thead><tr><th>Name</th><th>Key prefix</th><th>Created</th><th>Last used</th><th>Status</th><th>Actions</th></tr></thead>
                <tbody>
                  {keys.map((key) => (
                    <tr key={key.id}>
                      <td><strong>{cleanUserText(key.name || "API key")}</strong></td>
                      <td><code>{key.key_prefix}…</code></td>
                      <td>{key.created_at ? new Date(key.created_at).toLocaleDateString() : "—"}</td>
                      <td>{key.last_used_at ? new Date(key.last_used_at).toLocaleDateString() : "Not used yet"}</td>
                      <td><span className="cv-badge green">Active</span></td>
                      <td>
                        {confirmingRevoke === key.id ? (
                          <div className="cv-api-revoke-confirm"><span>Revoke this key?</span><button className="cv-button small" type="button" onClick={() => setConfirmingRevoke("")} disabled={Boolean(action)}>Cancel</button><button className="cv-button small cv-api-danger" type="button" onClick={() => void handleRevoke(key.id)} disabled={Boolean(action)}>{action === `revoke:${key.id}` ? "Revoking…" : "Confirm"}</button></div>
                        ) : <button className="cv-button small cv-api-danger" type="button" onClick={() => setConfirmingRevoke(key.id)} disabled={Boolean(action)}>Revoke</button>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </section>

        <section className="cv-api-resource-section" aria-labelledby="api-resources-title">
          <div className="cv-home-section-heading"><div><span className="cv-eyebrow">Connect your workflow</span><h2 id="api-resources-title">Developer resources</h2><p>Use the existing integration guides and security controls to connect Cadivor.</p></div></div>
          <div className="cv-api-resource-grid">
            <article className="cv-card pad cv-api-resource-card">
              <span className="cv-api-resource-icon" aria-hidden="true">⌘</span><span className="cv-eyebrow">Desktop integration</span>
              <h3>Cadivor for KiCad</h3><p>Analyze component lists from KiCad and reopen the saved report in Cadivor. The plugin does not upload board layout, nets, or routing.</p>
              <div className="cv-api-resource-actions"><a className="cv-button primary" href="https://www.cadivor.com/downloads/cadivor-kicad-plugin.zip">Download plugin</a><a href="https://www.cadivor.com/developers/#kicad">Setup guide →</a></div>
            </article>
            <article className="cv-card pad cv-api-resource-card">
              <span className="cv-api-resource-icon is-blue" aria-hidden="true">{`</>`}</span><span className="cv-eyebrow">Reference</span>
              <h3>API guide</h3><p>Review the documented endpoints, access requirements, and integration details before building a connection.</p>
              <div className="cv-api-resource-actions"><a className="cv-button" href="https://www.cadivor.com/developers/">Open developer guide</a></div>
            </article>
            <article className="cv-card pad cv-api-resource-card">
              <span className="cv-api-resource-icon is-green" aria-hidden="true">✓</span><span className="cv-eyebrow">Key security</span>
              <h3>Rotate keys safely</h3><p>Create and install a replacement key first. Confirm the integration works, then revoke the previous key to stop its requests.</p>
              <div className="cv-api-resource-actions"><a href="https://www.cadivor.com/developers/">Read API security details →</a></div>
            </article>
          </div>
        </section>
      </div>
    </Shell>
  );
}
