"use client";

import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { getSession, LEGACY_SESSION_KEY, SESSION_KEY, type Session } from "@/lib/api";
import { afterHomeReady, loadSupabaseBrowserClient } from "@/lib/supabaseLoader";
import { clearProcurementSsrSession } from "@/lib/procurementSsrClient";
import { clearProcurementPreference } from "@/lib/procurementPreference";

type SessionState = { session: Session | null; initialized: boolean; reason?: string };
const SessionContext = createContext<SessionState>({ session: null, initialized: false });

export function WorkspaceSessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<SessionState>({ session: null, initialized: false });
  useEffect(() => {
    const sync = () => setState({ session: getSession(), initialized: true });
    sync();
    const storage = (event: StorageEvent) => {
      if (event.key === null || event.key === SESSION_KEY || event.key === LEGACY_SESSION_KEY) sync();
    };
    window.addEventListener("storage", storage);
    window.addEventListener("cadivor-session-updated", sync);
    return () => {
      window.removeEventListener("storage", storage);
      window.removeEventListener("cadivor-session-updated", sync);
    };
  }, []);
  const signedIn = Boolean(state.session);
  useEffect(() => {
    if (!signedIn) return;
    let active = true;
    let unsubscribe: (() => void) | undefined;
    const cancel = afterHomeReady(() => {
      void loadSupabaseBrowserClient().then(client => {
        if (!active || !client) return;
      const { data } = client.auth.onAuthStateChange((_event, authSession) => {
      window.setTimeout(() => {
        const current = getSession();
        if (!current) {
          setState({ session: null, initialized: true });
          return;
        }
        const authUser = authSession?.user;
        const matches = Boolean(authUser && (current.user_id
          ? current.user_id === authUser.id
          : current.email.trim().toLowerCase() === (authUser.email || "").trim().toLowerCase()));
        if (matches) return;
        window.localStorage.removeItem(SESSION_KEY);
        window.localStorage.removeItem(LEGACY_SESSION_KEY);
        clearProcurementPreference();
        void clearProcurementSsrSession();
        setState({ session: null, initialized: true, reason: "session-refresh" });
      }, 0);
    });
        unsubscribe = () => data.subscription.unsubscribe();
      }).catch(() => undefined);
    });
    return () => { active = false; cancel(); unsubscribe?.(); };
  }, [signedIn]);
  const value = useMemo(() => state, [state]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useWorkspaceSession() {
  return useContext(SessionContext);
}
