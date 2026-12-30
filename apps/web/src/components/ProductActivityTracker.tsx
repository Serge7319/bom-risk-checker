"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { getSession, sendProductActivity } from "@/lib/api";
import { afterHomeReady, loadSupabaseBrowserClient } from "@/lib/supabaseLoader";

function safePage(path: string): string {
  return "/" + path.split("/").filter(Boolean)
    .map(segment => segment.length > 24 || /^[0-9a-f-]{12,}$/i.test(segment) ? "_id" :
      segment.replace(/[^a-zA-Z0-9_-]/g, "_"))
    .join("/").slice(0, 159);
}

export function ProductActivityTracker() {
  const path = usePathname();
  const [token, setToken] = useState("");
  const pending = useRef<Array<Record<string, unknown>>>([]);
  useEffect(() => {
    if (!token) return;
    const flush = () => {
      if (!pending.current.length) return;
      try {
        const last = Number(sessionStorage.getItem("cadivor_activity_last_flush") || 0);
        if (Date.now() - last < 30_000) return;
        sessionStorage.setItem("cadivor_activity_last_flush", String(Date.now()));
      } catch { /* Storage may be unavailable. */ }
      const events = pending.current.splice(0, 50);
      if (events.length) sendProductActivity(token, { events });
    };
    const hidden = () => { if (document.visibilityState === "hidden") flush(); };
    const timer = window.setInterval(flush, 30_000);
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("pagehide", flush);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("pagehide", flush);
      flush();
      pending.current = [];
    };
  }, [token]);
  useEffect(() => {
    const sync = () => setToken(getSession()?.access_token || "");
    sync();
    window.addEventListener("cadivor-session-updated", sync);
    window.addEventListener("storage", sync);
    let active = true;
    let unsubscribe: (() => void) | undefined;
    const cancel = afterHomeReady(() => {
      if (!getSession()) return;
      void loadSupabaseBrowserClient().then(client => {
        if (!active || !client) return;
        const subscription = client.auth.onAuthStateChange((_event, session) => {
          if (session && getSession()) setToken(session.access_token);
        }).data.subscription;
        unsubscribe = () => subscription.unsubscribe();
      }).catch(() => undefined);
    });
    return () => {
      active = false;
      cancel();
      unsubscribe?.();
      window.removeEventListener("cadivor-session-updated", sync);
      window.removeEventListener("storage", sync);
    };
  }, []);
  useEffect(() => {
    if (!token || !path) return;
    let session = "";
    try {
      session = sessionStorage.getItem("cadivor_product_session") || crypto.randomUUID();
      sessionStorage.setItem("cadivor_product_session", session);
    } catch { return; }
    const page = safePage(path);
    const send = (event: string, duration_ms = 0) => {
      if (pending.current.length < 200) pending.current.push({ event, page, session_id: session, duration_ms });
    };
    const cancelInitial = afterHomeReady(() => {
      send("page_view");
      if (/cost-optimization|supply-risk|procurement|reports|bom-analyzer/i.test(page)) send("feature_opened");
    });
    let since = document.visibilityState === "visible" ? Date.now() : 0;
    const flush = () => {
      if (since) send("page_duration", Date.now() - since);
      since = document.visibilityState === "visible" ? Date.now() : 0;
    };
    const timer = window.setInterval(flush, 30000);
    const hide = () => { if (since) send("page_duration", Date.now() - since); since = 0; };
    document.addEventListener("visibilitychange", flush);
    window.addEventListener("pagehide", hide);
    return () => {
      cancelInitial();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", flush);
      window.removeEventListener("pagehide", hide);
      hide();
    };
  }, [path, token]);
  return null;
}
