"use client";

import { useState } from "react";
import { getSupabaseBrowserClient } from "@/lib/supabase";
import { captureMarketingAttribution } from "@/lib/marketingAnalytics";
import { PRIVACY_VERSION, TERMS_VERSION } from "@/lib/legalTerms";

export function GoogleSignupButton({ workspaceName, acceptedTerms, disabled, onError }: {
  workspaceName: string; acceptedTerms: boolean; disabled: boolean; onError: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  async function start() {
    const name = workspaceName.trim();
    if (!name || name.length > 80 || !acceptedTerms) {
      onError("Enter a workspace name and accept the terms to continue.");
      return;
    }
    const client = getSupabaseBrowserClient();
    if (!client) { onError("Google sign-up is unavailable."); return; }
    setBusy(true);
    onError("");
    try {
      sessionStorage.setItem("cadivor_google_signup", JSON.stringify({
        workspace_name: name, accepted_terms: true, terms_version: TERMS_VERSION,
        privacy_version: PRIVACY_VERSION, marketing_attribution: captureMarketingAttribution(),
      }));
      const { error } = await client.auth.signInWithOAuth({
        provider: "google",
        options: { redirectTo: `${window.location.origin}/signup/google-callback` },
      });
      if (error) throw error;
    } catch {
      sessionStorage.removeItem("cadivor_google_signup");
      onError("Google sign-up could not be started.");
      setBusy(false);
    }
  }
  return <button type="button" className="cv-button" style={{ width: "100%", marginTop: 10 }}
    disabled={disabled || busy || !acceptedTerms} onClick={() => void start()}>
    {busy ? "Opening Google…" : "Continue with Google"}
  </button>;
}
