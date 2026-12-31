// Start protected report reads during document parsing. The API verifies the bearer.
type ReportBootstrap = { token: string; path: string; startedAt: number; response: Promise<Response | null> };
declare global {
  interface Window { __cadivorReportBootstrap?: ReportBootstrap }
}
export const reportBootstrapScript = `(function(){
  var locationPath=location.pathname, path, endpoint;
  if(locationPath==="/reports"){path="/report-directory";endpoint="/api/report-directory";}
  else {
    var segments=locationPath.split("/");
    if(segments.length===4&&segments[3]==="")segments.pop();
    if(segments.length!==3||segments[1]!=="reports"||!(/^[A-Za-z0-9_-]{1,256}$/).test(segments[2]))return;
    path="/reports/"+segments[2]+"/summary";endpoint="/api/report-summary?id="+encodeURIComponent(segments[2]);
  }
  if(window.__cadivorReportBootstrap)return;
  try {
    var raw=localStorage.getItem("cadivor_next_session")||localStorage.getItem("cadivor_next_sandbox_session");
    if(!raw)return;
    var session=JSON.parse(raw),token=session.access_token;
    if(typeof token!=="string")return;
    var segments=token.split(".");if(segments.length!==3)return;
    var b64=segments[1].replace(/-/g,"+").replace(/_/g,"/");
    var claims=JSON.parse(atob(b64.padEnd(Math.ceil(b64.length/4)*4,"=")));
    if(!Number.isFinite(claims.exp)||claims.exp<=Date.now()/1000+45)return;
    if(session.user_id&&claims.sub!==session.user_id)return;
    var response=fetch(endpoint,{headers:{Authorization:"Bearer "+token},cache:"no-store",redirect:"error"})
      .then(function(res){return res.ok?res:null;}).catch(function(){return null;});
    window.__cadivorReportBootstrap={token:token,path:path,startedAt:Date.now(),response:response};
  } catch (_) {}
})();`;
export function takeReportBootstrap(token: string, path: string): Promise<Response | null> | null {
  if (typeof window === "undefined") return null;
  const entry = window.__cadivorReportBootstrap;
  delete window.__cadivorReportBootstrap;
  if (!entry || entry.token !== token || entry.path !== path || Date.now() - entry.startedAt > 15000) return null;
  return entry.response;
}
