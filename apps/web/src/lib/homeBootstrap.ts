// Start the authenticated Home request while the browser parses the document.
// The server still verifies the bearer token. No response is persisted.
type HomeBootstrap = { token: string; startedAt: number; response: Promise<Response | null> };

declare global {
  interface Window {
    __cadivorHomeBootstrap?: HomeBootstrap;
    __cadivorHomeBootstrapStarted?: boolean;
    __cadivorHomeSummaryBootstrap?: HomeBootstrap;
  }
}

export function homeBootstrapScript(apiBase: string, allowLocal: boolean): string {
  const base = apiBase.trim().replace(/\/$/, "");
  if (!base) return "";
  try {
    const url = new URL(base);
    const local = ["localhost", "127.0.0.1"].includes(url.hostname);
    if (url.username || url.password || (local && !allowLocal) ||
        (url.protocol !== "https:" && !(local && allowLocal && url.protocol === "http:"))) return "";
  } catch {
    return "";
  }
  const endpoint = JSON.stringify("/api/home-dashboard");
  return `(function(){
    if(location.pathname!=="/"||window.__cadivorHomeBootstrapStarted)return;
    try {
      var raw=localStorage.getItem("cadivor_next_session")||localStorage.getItem("cadivor_next_sandbox_session");
      if(!raw)return;
      var session=JSON.parse(raw), token=session.access_token;
      if(typeof token!=="string")return;
      var segments=token.split(".");
      if(segments.length!==3)return;
      var b64=segments[1].replace(/-/g,"+").replace(/_/g,"/");
      var claims=JSON.parse(atob(b64.padEnd(Math.ceil(b64.length/4)*4,"=")));
      if(!Number.isFinite(claims.exp)||claims.exp<=Date.now()/1000+45)return;
      if(session.user_id && claims.sub!==session.user_id)return;
      window.__cadivorHomeBootstrapStarted=true;
      performance.mark("cadivor:home-fetch-start");
      var response=fetch(${endpoint},{headers:{Authorization:"Bearer "+token},cache:"no-store",redirect:"error"})
        .then(function(res){performance.mark("cadivor:home-fetch-headers");return res.ok?res:null;}).catch(function(){return null;});
      window.__cadivorHomeBootstrap={token:token,startedAt:Date.now(),response:response};
      var summary=fetch("/api/home-dashboard?view=summary",{headers:{Authorization:"Bearer "+token},cache:"no-store",redirect:"error"})
        .then(function(res){return res.ok?res:null;}).catch(function(){return null;});
      window.__cadivorHomeSummaryBootstrap={token:token,startedAt:Date.now(),response:summary};
    } catch (_) {}
  })();`;
}

/** Consume once, and only for the same current account and a recent request. */
export function takeHomeBootstrap(token: string): Promise<Response | null> | null {
  if (typeof window === "undefined") return null;
  const entry = window.__cadivorHomeBootstrap;
  delete window.__cadivorHomeBootstrap;
  if (!entry || entry.token !== token || Date.now() - entry.startedAt > 15_000) return null;
  return entry.response;
}

/** Consume the lightweight Home summary only for the current account. */
export function takeHomeSummaryBootstrap(token: string): Promise<Response | null> | null {
  if (typeof window === "undefined") return null;
  const entry = window.__cadivorHomeSummaryBootstrap;
  delete window.__cadivorHomeSummaryBootstrap;
  if (!entry || entry.token !== token || Date.now() - entry.startedAt > 15_000) return null;
  return entry.response;
}
