// Defer optional shell requests until the current workspace has painted.
let readyPath = "";
const EVENT = "cadivor-workspace-ready";

export function isPriorityWorkspace(path: string) {
  return path === "/procurement" || path === "/reports" || path.startsWith("/reports/");
}

export function resetWorkspaceReady() {
  readyPath = "";
}

export function markWorkspaceReady(path: string) {
  if (typeof window === "undefined" || window.location.pathname !== path) return;
  readyPath = path;
  window.dispatchEvent(new Event(EVENT));
}

export function afterWorkspaceReady(path: string, callback: () => void): () => void {
  if (typeof window === "undefined") return () => {};
  let done = false;
  const run = () => {
    if (done) return;
    done = true;
    window.clearTimeout(timer);
    window.removeEventListener(EVENT, onReady);
    callback();
  };
  const onReady = () => { if (readyPath === path) run(); };
  const timer = window.setTimeout(run, 4000);
  window.addEventListener(EVENT, onReady);
  if (readyPath === path) run();
  return () => {
    done = true;
    window.clearTimeout(timer);
    window.removeEventListener(EVENT, onReady);
  };
}
