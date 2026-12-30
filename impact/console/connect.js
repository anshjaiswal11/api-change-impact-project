import {tenant,service,serviceId,environment} from './sandbox.js';
import {github,source,parseContract} from './github.js';

const $=id=>document.getElementById(id);
const configPath=()=>tenant+'/connection';
const reportPath=id=>service+'/impact-reports'+(id?'/'+id:'');
const gitLink=c=>'https://github.com/'+c.repository+(c.pull?'/pull/'+c.pull:'');
const primary=(name,text)=>`<button class="primary" data-cmd="live:${name}">${text}</button>`;
const tokenInput=id=>`<label>GitHub token<input type="password" autocomplete="off" id="${id}" placeholder="Fine-grained access token" spellcheck="false"></label>`;

const count=(n,noun)=>n+' '+noun+(n===1?'':'s');
export function summary(report, test=false, reviewId=null) {
  const affected=report.findings.filter(f=>f.change.breaking);
  const exposed=affected.filter(f=>f.change.schema_location==='response' && f.coverage.consumers_with_field_exposure>0);
  const sent=affected.filter(f=>f.field_evidence?.observed_in_request>0);
  const c=report.review_counts;
  const confirmed=affected.filter(f=>f.coverage.consumers_with_confirmed_dependencies>0);
  return `### API impact · advisory${test?'\n\n**Verification run with controlled test traffic.**':''}

Deployed contract vs PR head ${report.candidate_git_sha.slice(0,12)} · ${count(report.finding_count,'change')} · ${affected.length} breaking or potentially breaking

**${report.analysis_status||'unassessed'} analysis** · ${report.analysis_gaps?.length||0} coverage warnings

- Changes with request senders — ${sent.length}
- Changes with response recipients — ${exposed.length}
- Distinct request senders / response recipients / confirmed consumers — ${c?.request_senders??'unknown'} / ${c?.response_recipients??'unknown'} / ${c?.confirmed_consumers??'unknown'}
- Risky changes with incomplete capture — ${c?.evidence_gaps??'unknown'}
- Changes with explicit dependency confirmations — ${confirmed.length}
- Consumers observed across this service in the 14-day window — ${report.observed_consumers_in_window}

Exposure alone does not prove dependency. Missing evidence cannot establish safety.

Impact report ${report.report_id} · ${report.analyzed_at}${reviewId?'\n\n[Private release report (sign in)]('+location.origin+'/#review='+reviewId+')':''}`;
}

function operations(doc) {
  const routes=[];
  for (const [path,item] of Object.entries(doc.paths)) {
    for(const [method,op] of Object.entries(item||{})) {
      if (!/^(get|head|post|put|patch|delete|options|trace)$/.test(method)) continue;
      for(const status of Object.keys(op?.responses||{})) {
        if (/^2\d\d$/.test(status)) routes.push([method.toUpperCase(),path,status]);
      }
    }
  }
  return routes;
}

export function snippet(stack,[method,path,status],field,requestField) {
  const quote=JSON.stringify;
  const fields=quote(field?[field]:[]);
  const request=quote(requestField?[requestField]:[]);
  const op=quote(method)+', '+quote(path);
  if (stack==='express') return `// npm install @vercel/functions
// Set API_IMPACT_SERVICE_ID=${serviceId}
// Keep API_IMPACT_INGEST_TOKEN and a random, stable API_IMPACT_IDENTITY_KEY in server secrets.
const { observeInteractionJson, observeRuntime } = require('./express/apiImpact.js');
const route = {
  impactUrl: ${quote(location.origin)}, environment: 'production',
  method: ${quote(method)}, path: ${quote(path)},
  accountId: req => req.user?.accountId == null ? undefined : String(req.user.accountId)
};
// In your existing authenticated route, before your handler
app.${method.toLowerCase()}(${quote(path.replace(/\{(\w+)\}/g,':$1'))}, authenticate,
  observeRuntime(route),
  observeInteractionJson({ ...route, status: ${status}, responseFields: ${fields}${requestField?', requestFields: '+request:''} }),
  handler);`;
  return `# python -m pip install ./collector
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from api_impact_collector.collector import FastAPICollector

collector = FastAPICollector(
    impact_url=${quote(location.origin)}, service_id=${quote(serviceId)},
    ingest_token=os.environ["API_IMPACT_INGEST_TOKEN"],
    environment="production",
    rules={(${op}, ${status}): ${fields}},
    ${requestField?'request_rules={('+op+'): '+request+'},':''}
    runtime_routes=[(${op})],
)

@asynccontextmanager
async def lifespan(app):
    async with collector.run():
        yield

app = FastAPI(lifespan=lifespan)
app.add_middleware(collector.runtime_middleware)
app.router.route_class = collector.route_class()
# For APIRouter, set route_class=collector.route_class() on the router.
# Inside your authenticated handler, before returning the response
# request.state.api_impact_consumer_id = trusted_pseudonym
# For request-scoped hosts, also schedule background.add_task(collector.flush)`;
}

export function connector({call,esc,action,tag,card,heading,results,notify,load,table,completed}) {
  let saved,report,token='',routes=[],file,editing=false,posted,business;
  const preview=(r,test=false)=>summary(r,test,business?.technical_report.report_id===r.report_id?business.report_id:null);
  const appPath=()=>tenant+'/github';
  let app={}, lastStart=0, manual=false;
  async function githubStatus(){
    try{
      app=await call(appPath());
      return app.config?.repository?'linked':app.enabled?'available':'manual';
    }catch{
      // A GitHub outage should not take down the monitoring dashboard.
      return 'unavailable';
    }
  }
  function githubPanel() {
    if(!app.enabled) return '';
    if(app.config){
      const c=app.config;
      const rows=app.jobs.map(job=>[
        `<a href="https://github.com/${esc(c.repository)}/pull/${job.pull}" target="_blank" rel="noreferrer">#${job.pull} ↗</a>`,
        tag(job.state,job.state==='published'?'green':'amber'),
        job.comment_id?`<a target="_blank" rel="noreferrer" href="https://github.com/${esc(c.repository)}/pull/${job.pull}#issuecomment-${job.comment_id}">View comment ↗</a>`:'—',
        job.report_id?action('Open report','live:job',job.report_id):'',
        action('Rerun','live:retry',job.pull)]);
      return card('GitHub App',`<div class="pad stack connect">
        <p><b>${esc(c.repository)}</b> · ${esc(c.spec_path)} ${c.test?tag('Test traffic'):''}</p>
        <p>New and updated same-repository PRs get an aggregate comment. The app compares the PR head with ${c.api?'your deployed contract':'its base commit'}. Refresh here to check progress.</p>
        ${rows.length?table(['PR','Status','','',''],rows):''}
        <div class="actions">${action('Refresh status','live:status')}${action('Disable automatic comments','live:disable')}</div>
        <details><summary>Run on an existing PR</summary><div class="actions">
          <input id="runPull" type="number" min="1" placeholder="PR number" aria-label="PR number" value="${esc(c.pull||'')}">
          ${action('Post or update comment','live:retry')}</div></details>
        <div id="jobReport"></div></div>`,tag('Automatic comments on','green'));
    }
    return card('Connect GitHub for pull request reviews',`<div class="pad stack connect">
      <div class="row"><p>Select your repository and its OpenAPI file. SpecFerry compares each pull request with the baseline and posts a summary. Install an API collector separately to see customer impact.</p>
        ${primary('install','Connect GitHub ↗')}</div>
      <div class="actions">${action('Use existing installation','live:existing')}${action('Refresh repositories','live:repos')}</div>
      <div id="githubSetup">${selection()}</div>
      </div>`,tag('GitHub App'));
  }
  function selection(){
    if(!app.repositories?.length) return '<p class="small">Choose only repositories you administer. GitHub will ask for read access to code and write access to pull requests.</p>';
    return `<div class="stack"><div class="two">
      <label>Repository<select id="selectedRepo">${app.repositories.map(repo=>`<option ${saved?.repository===repo?'selected':''}>${esc(repo)}</option>`).join('')}</select></label>
      <label>OpenAPI JSON path<input id="appSpec" value="${esc(saved?.spec_path||$('specPath')?.value||'openapi.json')}"></label>
      <label>Deployed API or spec URL<input id="appUrl" placeholder="https://api.example.com" value="${esc(saved?.api?.url||$('apiUrl')?.value||'')}"></label>
      <label>Open PR number (optional with API URL)<input id="appPull" type="number" min="1" value="${esc(saved?.pull||'')}" placeholder="e.g. 42"></label>
      </div><p>Leave the URL blank to compare each PR against its base. Comments share aggregate counts with everyone who can read the PR. Your first analysis is private until you run a comment or a PR event arrives.</p>
      <label class="test-label"><input type="checkbox" id="appTest">Label comments as controlled test traffic</label>
      ${primary('enable','Enable automatic comments & get report →')}</div>`;
  }
  async function authorize(existing){
    const popup=window.open('about:blank','_blank','width=850,height=800');
    if(!popup) throw new Error('Allow pop-ups for this dashboard and try again.');
    popup.opener=null;
    const started=lastStart=Date.now();
    try{
      const {url}=await call(appPath()+'/start?existing='+existing,'admin',{});
      if(new URL(url).origin!=='https://github.com') throw new Error('Invalid GitHub URL.');
      popup.location.replace(url);
    }catch(e){popup.close();throw e;}
    $('githubSetup').innerHTML='<p>Finish on GitHub, then return here. If you already installed the app, choose Use existing installation.</p>';
    const poll=async()=>{
      if(started!==lastStart || !$('githubSetup')) return;
      try{
        const result=await call(appPath());
        if(started!==lastStart || !$('githubSetup')) return;
        if(result.repositories?.length){
          app=result;
          $('githubSetup').innerHTML=selection();
          $('githubSetup').scrollIntoView({block:'center'});
          return;
        }
      }catch{notify('Could not check GitHub access. Refresh repositories to retry.',true);return;}
      if(Date.now()-started<590000)setTimeout(poll,3000);
      else notify('Authorization expired. Choose Use existing installation to try again.',true);
    };
    setTimeout(poll,2000);
  }
  async function enable(data,rerun=false){
    const result=await call(appPath()+'/connect','admin',data);
    saved=result.connection;
    report=result.report;
    routes=[]; token=''; file=null; posted=null; manual=editing=false;
    if(!rerun)return completed(saved.repository,true);
    await load();
    notify('Report saved. GitHub will update comments on new and updated PRs.');
    window.scrollTo(0,0);
  }
  async function appCommand(cmd,id){
    if(cmd==='install'||cmd==='existing') return authorize(cmd==='existing');
    if(cmd==='repos'){
      lastStart=0;
      app=await call(appPath());
      $('githubSetup').innerHTML=selection();
      if(!app.repositories.length) notify('No authorized repositories yet. Try Use existing installation.',true);
      return;
    }
    if(cmd==='enable'){
      const repository=$('selectedRepo').value;
      const pr=$('appPull').value;
      const cfg=source(repository+(pr?'/pull/'+pr:''),$('appSpec').value.trim());
      const url=$('appUrl').value.trim();
      if(url && (!url.startsWith('https://') || /[?#@]/.test(url))) throw new Error('Use a public HTTPS URL without credentials or query parameters.');
      return enable({...cfg,api:url?{url}:null,test:$('appTest').checked});
    }
    if(cmd==='disable' && window.confirm('Disable automated comments in this workspace? Saved reports and existing GitHub comments remain.')){
      await call(appPath(),'admin',undefined,'DELETE');
      return load();
    }
    if(cmd==='job'){
      const r=await call(reportPath(id),'report');
      const job=app.jobs.find(j=>j.report_id===id);
      const b=job?.business_report_id?await call(tenant+'/business-impact/reports/'+job.business_report_id):null;
      $('jobReport').innerHTML=results(r,b);
      return;
    }
    if(cmd==='retry'){
      const pull=Number(id||$('runPull').value);
      if(!Number.isSafeInteger(pull)||pull<1) throw new Error('Enter an open PR number.');
      await call(appPath()+'/pulls/'+pull,'admin',{});
      await load();
      notify('Analysis requested. Refresh status to see the GitHub comment.');
    }
    if(cmd==='status') return load();
  }
  async function restore() {
    saved=await call(configPath());
    return saved;
  }
  function form() {
    return heading('Connect your API & GitHub','Compare what you serve today with a proposed change. You can add traffic evidence after your first report.')+
      `<div class="two connect">`+
      card('1   ·   Deployed API',`<div class="pad stack">
        <label>API or OpenAPI URL<input id="apiUrl" type="url" value="${esc(saved?.api?.url||'')}" placeholder="https://api.example.com/openapi.json"></label>
        <p>Use one workspace per API. Enter a public HTTPS address. A domain alone loads <code>/openapi.json</code>. Leave out credentials and query strings.</p>
        <label>Or upload the deployed contract<input type="file" id="apiFile" accept=".json,application/json"></label>
        <p class="small">For private APIs, export the spec as bundled OpenAPI 3.0 or 3.1 JSON (up to 1 MB). Remove sensitive examples from both files.</p>
      </div>`)+
      card('2   ·   GitHub change',`<div class="pad stack">
        <label>Repository or pull request URL<input id="repoUrl" value="${saved?esc(gitLink(saved)):''}" placeholder="https://github.com/team/api/pull/42"></label>
        <p>Paste an open PR for a pre-merge report, or a repository to compare its default branch.</p>
        <label>OpenAPI file in the repository<input id="specPath" value="${esc(saved?.spec_path||'openapi.json')}"></label>
        <details ${token?'open':''}><summary>Private repository or GitHub access</summary>
        <p class="small">Grant Contents read and Pull requests read for this repo. Only publishing needs Pull requests write. The token stays in this tab and goes directly to GitHub.</p>
        ${token?tag('Token in memory','green')+action('Forget token','live:forget'):''}
        ${tokenInput('gitToken')}<a target="_blank" rel="noreferrer" href="https://github.com/settings/personal-access-tokens/new">Create a limited token ↗</a></details>
      </div>`)+'</div>'+
      `<div class="card pad row connect"><div><b>3   ·   Review impact</b><p>Both contracts go to Impact for analysis. Saves a production report and connection settings. No changes to GitHub.</p></div>
      ${saved?action('Cancel','live:cancel'):''}${primary('analyze','Get impact report →')}</div>`;
  }
  function collectorPanel(counts) {
    const status=counts?tag(counts.interactions?count(counts.interactions,'interaction')+' · 14 days':'Waiting for collector',counts.interactions?'green':'amber'):tag('Coverage unavailable','amber');
    return card('Connect live traffic',`<div class="pad stack connect">
      <div class="row"><p>${counts?.interactions?'Observed '+count(counts.observed_consumers,'consumer')+' across this service. Rerun to include new evidence.':'A contract comparison alone cannot show who received a field. Install the collector and call an authenticated route.'}</p>
      </div>
      <details id="install"><summary>Set up FastAPI or Express</summary>
      <div class="stack"><div><a href="/console/collectors.zip" download>1. Download the collector kit ↓</a>
      <p>Unzip in your API project. Set <code>API_IMPACT_INGEST_TOKEN</code> in the server’s secret manager. Keep it out of Git.</p>
      ${action('Copy ingestion key','copy')}</div>
      <div class="two"><label>2. Framework<select id="framework"><option value="fastapi">FastAPI</option><option value="express">Express</option></select></label>
      <label>Response to monitor<select id="route">${routes.map(([m,p,s],i)=>`<option value="${i}">${esc(m+' '+p+' · '+s)}</option>`).join('')}</select></label></div>
      <label>Approved request field (optional JSON pointer)<input id="requestPointer" placeholder="/carrier" maxlength="512"></label>
      <label>Approved response field (optional JSON pointer)<input id="pointer" placeholder="/delivery/estimated_date" maxlength="512"></label>
      <p>Adapt the example to your existing app and authentication. Use a stable opaque account identifier from trusted server state. Only approve non-sensitive paths. The collector sends metadata and field presence.</p>
      <pre id="snippet"></pre>${action('Copy example','live:snippet')}
      <p>3. Deploy your API, make an authenticated request and check traffic at the top of this page. This pilot accepts up to 2,400 ingestion batches per day and 120 per minute per workspace.</p></div></details>
    </div>`,status);
  }
  function chooseRoute() {
    if(!$('route')) return;
    const route=routes[Number($('route').value)];
    const match=report.findings.map(f=>f.change).find(c=>route && c.method===route[0] && c.path_template===route[1] &&
      c.status_code===route[2] && c.schema_location==='response' && c.field_path && c.change_type!=='property_added');
    $('pointer').value=match?.field_path||'';
    const input=report.findings.map(f=>f.change).find(c=>route && c.method===route[0] && c.path_template===route[1] &&
      c.schema_location==='request' && c.media_type==='application/json' && c.field_path && c.breaking);
    $('requestPointer').value=input?.field_path||'';
    updateCode();
  }
  function updateCode(){
    const route=routes[Number($('route').value)];
    const field=$('pointer').value.trim(), input=$('requestPointer').value.trim();
    $('snippet').textContent=!route?'Rerun with a contract that declares an explicit 2xx status to select a route.':
      [field,input].some(p=>p && (!p.startsWith('/') || /~(?![01])/.test(p)))?'Use a JSON pointer beginning with /.':
      snippet($('framework').value,route,field,input);
  }
  async function render() {
    if (environment==='sandbox') return heading('Connect a live API','Keep production evidence separate from sample traffic.')+
      card('Production view',`<div class="pad row"><p>Switch back anytime from Workspace.</p>${primary('open','Open live setup')}</div>`);
    app=await call(appPath());
    if(!saved || editing) {
      if(!app.enabled) return form();
      return heading('Connect your API & GitHub','Choose a repository to automate impact reports. You can add traffic evidence after your first comparison.')+
        githubPanel()+(manual || editing?form():`<div class="row card pad connect"><p>Prefer a one-time comparison or a local JSON upload?</p>${action('Compare manually','live:manual')}</div>`);
    }
    if(report?.report_id!==saved.report_id) report=await call(reportPath(saved.report_id),'report');
    const counts=await call(service+'/coverage?environment=production','report').catch(()=>null);
    const r=report;
    if(!routes.length && r.operations) routes=r.operations.map(([m,p,s])=>[m,p,String(s)]);
    if(!routes.length) routes=r.findings.map(f=>f.change).filter(c=>/^2\d\d$/.test(c.status_code)).map(c=>[c.method,c.path_template,c.status_code]);
    const link=gitLink(saved);
    return heading('API impact report',`<a href="${esc(link)}" target="_blank" rel="noreferrer">${esc(saved.repository)} ${saved.pull?'#'+saved.pull:'· default branch'} ↗</a> · ${esc(saved.spec_path)} at <code>${esc(r.candidate_git_sha.slice(0,12))}</code>`)+
      githubPanel()+`<div class="card pad stack connect"><div class="row"><b>${esc(saved.api?.url||(app.config?'PR base':'Uploaded baseline'))} → GitHub</b>
      <div class="actions">${app.config?'':action('Edit connection','live:edit')}${primary('again','Rerun report')}</div></div>
      <div class="actions">${tag(count(r.finding_count,'change'))}${tag(r.findings.filter(f=>f.change.breaking).length+' to review','amber')}
      ${tag(count(r.observed_consumers_in_window,'observed consumer')+' · 14 days',r.observed_consumers_in_window?'green':'amber')}</div>
      ${!app.config&&!token?'<p class="small">Private repository? Use Edit connection to authorize GitHub again before rerunning.</p>':''}
      <p>${r.observed_consumers_in_window?'Exposure shows a field was sent. Only explicit confirmation establishes dependency.':'No observed consumers in this snapshot. Customer impact is unknown. Zero observations cannot establish safety.'}</p></div>`+
      collectorPanel(counts)+results(r,null)+
      (r.findings.length?card('Consumer evidence',`<div class="pad stack connect"><div class="actions"><select aria-label="Finding" id="finding">${r.findings.map((f,i)=>`<option value="${i}">${esc([f.change.method,f.change.path_template,f.change.field_path,f.change.change_type].join(' '))}</option>`).join('')}</select>
        ${action('Inspect consumers','live:consumers')}</div><div id="people"></div></div>`):'')+
      (!app.config&&saved.pull?card('Share on GitHub',`<div class="pad connect"><details><summary>Preview comment for PR #${saved.pull}</summary>
        <p>Posts aggregate counts under your GitHub identity. Anyone with access to the PR can read them.</p>
        <label class="test-label"><input id="testTraffic" type="checkbox">Label as a test with controlled traffic</label>
        <pre id="preview">${esc(preview(r))}</pre>${tokenInput('writeToken')}<p class="small">${token?'Leave empty to use this tab’s token. ':''}Requires Pull requests write access.</p>
        <div id="publish">${posted?`<a target="_blank" rel="noreferrer" href="${esc(link)}#issuecomment-${esc(posted)}">View comment ↗</a>`:primary('publish','Post comment to PR #'+saved.pull)}</div></details></div>`):'')+
      `<div class="row connect"><p>Disconnect removes these settings and disables automatic comments. Saved reports and ingestion keys remain active.</p>${action('Disconnect','live:remove')}${token?action('Forget token','live:forget'):''}</div>`;
  }
  async function analyze(config,upload,access,rerun=false) {
    $('busy').textContent='Reading deployed contract…';
    try {
      let baseline;
      if(upload){
        if(upload.size>1000000) throw new Error('Choose a JSON file up to 1 MB.');
        baseline=parseContract(await upload.text());
      } else if(config.api) baseline=await call(configPath()+'/import','admin',config.api);
      else throw new Error('Enter an API URL or upload a deployed OpenAPI JSON file.');
      $('busy').textContent='Reading GitHub revision…';
      const {sha,candidate}=await github(config,access).read();
      $('busy').textContent='Analyzing change and saving snapshot…';
      const result=await call(reportPath(),'report',{baseline,candidate,candidate_git_sha:sha,field_level:true,environment:'production'});
      business=await call(tenant+'/business-impact/reports','admin',{service_id:serviceId,technical_report_id:result.report_id});
      saved=await call(configPath(),'admin',{...config,report_id:result.report_id},'PUT');
      token=access;
      file=upload;
      routes=operations(baseline);
      const first=result.findings.find(f=>f.change.field_path && f.change.breaking)?.change;
      if(first) {
        const index=routes.findIndex(([m,p,s])=>m===first.method && p===first.path_template && (!first.status_code||s===first.status_code));
        if(index>0) routes.unshift(...routes.splice(index,1));
      }
      report=result;
      editing=manual=false;
      posted=null;
      if(!rerun)return await completed(saved.repository,false);
      await load();
      notify('Report saved in History. Rerun whenever your code or traffic changes.');
      window.scrollTo(0,0);
    } finally { $('busy').textContent='Working…'; }
  }
  async function command(cmd,id,activate) {
    if(cmd==='manual'){manual=true;await load();$('apiUrl').focus();return;}
    if(['install','existing','repos','enable','disable','job','retry','status'].includes(cmd))return appCommand(cmd,id);
    if(cmd==='open'){activate();return load('Connect');}
    if(cmd==='edit'||cmd==='cancel'){editing=cmd==='edit';return load();}
    if(cmd==='forget'){token='';return load();}
    if(cmd==='analyze'){
      const cfg=source($('repoUrl').value,$('specPath').value.trim());
      const upload=$('apiFile').files[0];
      const url=$('apiUrl').value.trim();
      if(!upload && url && (!url.startsWith('https://') || /[?#@]/.test(url)))
        throw new Error('Use a public HTTPS URL without credentials or query parameters.');
      const access=$('gitToken').value.trim() || (saved?.repository===cfg.repository?token:'');
      return analyze({...cfg,api:upload||!url?null:{url}},upload,access);
    }
    if(cmd==='again'){
      if(app.config)return enable(app.config,true);
      if(!saved.api && !file){editing=true;await load();return notify('Select the deployed JSON file again.');}
      try {return await analyze(saved,file,token,true);}
      catch(e){editing=true;await load();throw e;}
    }
    if(cmd==='snippet'){updateCode();await navigator.clipboard.writeText($('snippet').textContent);notify('Example copied.');return;}
    if(cmd==='consumers'){
      const finding=report.findings[Number($('finding').value)];
      const page=await call(reportPath(report.report_id)+'/findings/'+finding.change.change_id+'/consumers?limit=100'+(id?'&after='+encodeURIComponent(id):''),'report');
      $('people').innerHTML=table(['Consumer','Evidence'],page.consumers.map(c=>[esc(c.consumer_id),tag(c.classification)]),'No consumers recorded for this finding.')+
        (page.next_consumer_id?action('Next consumers','live:consumers',page.next_consumer_id):'');
      return;
    }
    if(cmd==='publish'){
      const access=$('writeToken').value.trim()||token;
      $('writeToken').value='';
      posted=await github(saved,access).publish(report.candidate_git_sha,preview(report,$('testTraffic').checked));
      const link=document.createElement('a');
      link.href=gitLink(saved)+'#issuecomment-'+posted;
      link.rel='noreferrer';
      link.target='_blank';
      link.textContent='View posted comment on PR #'+saved.pull+' ↗';
      $('publish').replaceChildren(link);
      link.focus();
      notify('Posted to PR #'+saved.pull+'.');
      return;
    }
    if(cmd==='remove' && window.confirm('Forget this connection? Reports remain in History. To stop ingestion, remove the collector from your API.')){
      await call(configPath(),'admin',undefined,'DELETE');
      token=''; saved=report=file=posted=null; routes=[];
      return load();
    }
  }
  function change(target) {
    if(target.id==='route') chooseRoute();
    if(['pointer','requestPointer','framework'].includes(target.id)) updateCode();
    if(target.id==='testTraffic') $('preview').textContent=preview(report,target.checked);
    if(target.id==='finding') $('people').innerHTML='';
    if(target.id==='apiFile' && target.files.length) $('apiUrl').value='';
    if(target.id==='apiUrl' && target.value) $('apiFile').value='';
  }
  const traffic=async()=> (await call(configPath()+'/status')).traffic;
  return {render,restore,command,change,chooseRoute,updateCode,githubStatus,traffic,connection:()=>saved};
}
