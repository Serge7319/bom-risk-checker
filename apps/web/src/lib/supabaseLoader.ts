// Keep the Auth SDK out of the initial Home JavaScript bundle.
export async function loadSupabaseBrowserClient() {
  const { getSupabaseBrowserClient } = await import("@/lib/supabase");
  return getSupabaseBrowserClient();
}

let homeReady = false;
export function notifyHomeReady() {
  homeReady = true;
  window.dispatchEvent(new Event("cadivor-home-ready"));
}

/** Defer optional startup work until Home has rendered. Always recover on errors. */
export function afterHomeReady(callback: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  if (window.location.pathname !== "/" || homeReady) {
    callback();
    return () => {};
  }
  const run = () => {
    window.clearTimeout(timer);
    window.removeEventListener("cadivor-home-ready", run);
    callback();
  };
  const timer = window.setTimeout(run, 5000);
  window.addEventListener("cadivor-home-ready", run, { once: true });
  return () => {
    window.clearTimeout(timer);
    window.removeEventListener("cadivor-home-ready", run);
  };
}
