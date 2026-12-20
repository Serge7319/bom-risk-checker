(function(){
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
      var response=fetch("/api/home-dashboard",{headers:{Authorization:"Bearer "+token},cache:"no-store",redirect:"error"})
        .then(function(res){performance.mark("cadivor:home-fetch-headers");return res.ok?res:null;}).catch(function(){return null;});
      window.__cadivorHomeBootstrap={token:token,startedAt:Date.now(),response:response};
      var summary=fetch("/api/home-dashboard?view=summary",{headers:{Authorization:"Bearer "+token},cache:"no-store",redirect:"error"})
        .then(function(res){return res.ok?res:null;}).catch(function(){return null;});
      window.__cadivorHomeSummaryBootstrap={token:token,startedAt:Date.now(),response:summary};
    } catch (_) {}
  })();
