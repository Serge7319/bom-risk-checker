type SummaryBootstrap = { token: string; analysisId: string; startedAt: number; response: Promise<Response | null> };

declare global {
  interface Window { __cadivorProcurementSummary?: SummaryBootstrap }
}

/** Start the signed-in summary request before the page JavaScript hydrates. */
export const procurementBootstrapScript = `(function(){
  if(location.pathname!=="/procurement"||window.__cadivorProcurementSummary)return;
  try {
    var raw=localStorage.getItem("cadivor_next_session")||localStorage.getItem("cadivor_next_sandbox_session");
    if(!raw)return;
    var session=JSON.parse(raw), token=session.access_token;
    if(typeof token!=="string")return;
    var segments=token.split("."); if(segments.length!==3)return;
    var b64=segments[1].replace(/-/g,"+").replace(/_/g,"/");
    var claims=JSON.parse(atob(b64.padEnd(Math.ceil(b64.length/4)*4,"=")));
    if(!Number.isFinite(claims.exp)||claims.exp<=Date.now()/1000+45)return;
    if(session.user_id&&claims.sub!==session.user_id)return;
    var id=new URLSearchParams(location.search).get("analysis_id")||"";
    if(!id) {
      var identity=session.user_id||String(session.email||"").trim().toLowerCase();
      var last=localStorage.getItem(identity?"cadivor_next_last_analysis:"+identity:"cadivor_next_last_analysis");
      if(last)id=JSON.parse(last).analysis_id||"";
    }
    if(typeof id!=="string"||id.length>256)return;
    var path="/api/procurement-summary"+(id?"?analysis_id="+encodeURIComponent(id):"");
    var response=fetch(path,{headers:{Authorization:"Bearer "+token},cache:"no-store",redirect:"error"})
      .then(function(res){return res.ok?res:null;}).catch(function(){return null;});
    window.__cadivorProcurementSummary={token:token,analysisId:id,startedAt:Date.now(),response:response};
  } catch (_) {}
})();`;

export function takeProcurementSummaryBootstrap(token: string, analysisId: string): Promise<Response | null> | null {
  if (typeof window === "undefined") return null;
  const entry = window.__cadivorProcurementSummary;
  delete window.__cadivorProcurementSummary;
  if (!entry || entry.token !== token || entry.analysisId !== analysisId || Date.now() - entry.startedAt > 15_000) return null;
  return entry.response;
}
