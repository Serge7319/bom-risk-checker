"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { completeGoogleSignup, setSession, validateWorkEmail } from "@/lib/api";
import { getSupabaseBrowserClient } from "@/lib/supabase";

export default function GoogleSignupCallback() {
  const router = useRouter();
  const started = useRef(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void (async () => {
      const params = new URLSearchParams(window.location.search);
      if (!params.get("code")) {
        const fragment = new URLSearchParams(window.location.hash.slice(1));
        const description = (params.get("error_description") || fragment.get("error_description") || "").toLowerCase();
        const workEmailRejected = description.includes("valid work email")
          || description.includes("database error saving new user");
        sessionStorage.removeItem("cadivor_google_signup");
        setError(workEmailRejected
          ? "Please enter a valid work email address to unlock full audit details or create a workspace."
          : "Google signup was not completed. Please use a valid work email address and try again.");
        return;
      }
      const client = getSupabaseBrowserClient();
      try {
        const raw = sessionStorage.getItem("cadivor_google_signup");
        if (!client || !raw) throw new Error("Start Google sign-up from the workspace registration page.");
        const details = JSON.parse(raw) as Record<string, unknown>;
        const { data, error: authError } = await client.auth.getSession();
        if (authError || !data.session?.user.email) {
          throw new Error("Please enter a valid work email address to unlock full audit details or create a workspace.");
        }
        await validateWorkEmail(data.session.user.email);
        const result = await completeGoogleSignup(data.session.access_token, details);
        if ("mfa_required" in result) throw new Error("Please sign in again to complete multi-factor authentication.");
        await setSession({ ...result, refresh_token: data.session.refresh_token });
        sessionStorage.removeItem("cadivor_google_signup");
        router.replace("/");
      } catch (cause) {
        sessionStorage.removeItem("cadivor_google_signup");
        if (client) await client.auth.signOut({ scope: "local" }).catch(() => undefined);
        setError(cause instanceof Error ? cause.message : "Google signup could not be completed.");
      }
    })();
  }, [router]);
  return <main className="cv-login"><section className="cv-card cv-login-card">
    {error ? <><p role="alert" className="cv-error">{error}</p><Link href="/signup">Return to signup</Link></>
      : <p role="status">Completing workspace signup…</p>}
  </section></main>;
}
