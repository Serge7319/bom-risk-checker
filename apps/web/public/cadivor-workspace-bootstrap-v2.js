// Start authenticated workspace reads without waiting for stylesheets or React hydration.
// The API verifies the bearer and the response is kept only in memory.
if (!window.__cadivorWorkspaceBootstrapConsumed) {
(function(){
  if(location.pathname!=="/procurement"||window.__cadivorProcurementSummary)return;
  try {
    // An SSR document already contains the authorized Procurement summary.
    // This session flag only avoids a duplicate request and grants no access.
    if(sessionStorage.getItem("cadivor-procurement-ssr-ready")==="1")return;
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
})();
(function(){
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
})();
}
