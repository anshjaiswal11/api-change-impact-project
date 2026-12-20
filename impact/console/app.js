import {connector} from './connect.js';
import {environment, selectEnvironment, tenant, service, serviceId, runtime, scope, simulate, spec, configure} from './sandbox.js';

const $ = id => document.getElementById(id);
const paths = {
  Connect:'M9 14L15 8 M10 6l2-2a5 5 0 0 1 7 7l-2 2 M14 18l-2 2a5 5 0 0 1-7-7l2-2',
  Workspace:'M12 3v4 M12 17v4 M3 12h4 M17 12h4 M6 6l2 2 M16 16l2 2 M6 18l2-2 M16 8l2-2 M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0',
  Overview:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  Customers:'M16 20v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2 M13 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0 M16 4a3 3 0 0 1 0 6 M18 14q4 0 4 6',
  Incidents:'M11 4q1-2 2 0l9 16H2z M12 10v4 M12 17v.3',
  Alerts:'M5 10a7 7 0 0 1 14 0v4l2 3H3l2-3z M10 21h4',
  Contracts:'M8 7l-5 5 5 5 M16 7l5 5-5 5 M14 3l-4 18',
  History:'M4 5v5h5 M4 10a8.5 8.5 0 1 1 1 7 M12 7v5l3 2',
  Refresh:'M20 5v6h-6 M4 19v-6h6 M20 11a8 8 0 0 0-15-3 M4 13a8 8 0 0 0 15 3',
  Upload:'M4 15v5h16v-5 M12 15V3 M6 9l6-6 6 6',
  Play:'M6 4l13 8-13 8z',
  Rate:'M4 12l5 5L20 6', Volume:'M2 12h4l3-8 5 16 3-8h5',
  Time:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l3 2'
};
const icon = name => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
document.querySelectorAll('.brand').forEach(el=>el.append($('logo').content.cloneNode(true)));
$('run').insertAdjacentHTML('afterbegin', icon('Play'));
$('refresh').innerHTML=icon('Refresh');
const nav = document.querySelector('nav');
const pages = ['Overview','Connect','Customers','Incidents','Alerts','Contracts','History','Workspace'];
nav.innerHTML=pages.map(name=>`<button data-page="${name}">${icon(name)}${name}</button>`).join('');
const esc = value => String(value ?? '—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pct = value => value == null ? '—' : (value*100).toFixed(1)+'%';
const ms = value => value == null ? '—' : Math.round(value)+' ms';
const num = value => value == null ? '—' : value.toLocaleString();
const time = value => value ? new Date(value).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}) : '—';
const tag = (value, tone='') => `<span class="tag ${tone}">${esc(String(value).replaceAll('_',' '))}</span>`;
const status = value => tag(value, ['healthy','resolved','closed','success','low'].includes(value)?'green':
  ['critical','high','degraded','breaking'].includes(value)?'red':'amber');
const json = (title,obj) => `<details><summary>${esc(title)}</summary><pre>${esc(JSON.stringify(obj,null,2))}</pre></details>`;
const heading = (title,hint) => `<div><h1>${title}</h1><p>${hint}</p></div>`;
const action = (text,cmd,id='') => `<button data-cmd="${cmd}" data-id="${esc(id)}">${esc(text)}</button>`;
const card = (name,body,side='') => `<article class="card"><header><h2>${esc(name)}</h2>${side}</header>${body}</article>`;
const table = (columns,rows,empty='No records yet.') => rows.length ?
  `<div class="overflow"><table><thead><tr>${columns.map(c=>`<th>${c}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${row.map((item,i)=>`<td class="${i===0?'wrap':''}">${item}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` :
  `<div class="empty">${empty}</div>`;
const stat = (name,value,detail,ico) => `<div class="stat"><div class="row">${name}${icon(ico)}</div><b>${value}</b><span class="small">${detail}</span></div>`;
let keys, dashboard, current='Overview', loading=false, graph='p95_ms', report, draft, submit, names={};
const view=$('view');
const live=connector({call,esc,action,tag,card,heading,results,notify,load,table});
function mode(value) {
  selectEnvironment(value);
  report=draft=null;
  $('workspaceMode').textContent=value==='production'?'Live API · Production':keys.demo===false?'Sandbox · Test API':'Sandbox · Synthetic data';
  $('run').innerHTML=value==='production'?'API & GitHub':keys.demo===false?'Connect test API':icon('Play')+'Run test';
}
function notify(text='',error=false) {
  $('message').hidden=!text;
  $('message').className=error?'error':'';
  $('message').textContent=text;
}
async function call(path,role='admin',body,method=body?'POST':'GET') {
  if (new URL(path,location.origin).origin!==location.origin) throw new Error('Invalid workspace request.');
  const response=await fetch(path,{method,cache:'no-store',redirect:'error',
    headers:{Authorization:'Bearer '+keys[role],...(body?{'Content-Type':'application/json'}:{})},
    body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(50000)});
  const data=await response.json().catch(()=>({}));
  if (!response.ok) {
    const detail=Array.isArray(data.detail)? data.detail.map(x=>x.loc.join('.')+' '+x.type).join(', '):data.detail;
    throw new Error(`${response.status} · ${detail || 'Request unsuccessful. Try again.'}`);
  }
  return data;
}
const rt=(path,body,method,params='')=>call(runtime+path+'?'+scope+params,'admin',body,method);
async function work(fn) {
  if (loading) return;
  loading=true;
  notify();
  $('busy').hidden=false;
  if ($('shell').hidden) {
    $('progress').hidden=false;
    $('progress').textContent='Opening your workspace…';
  }
  $('formError').textContent=$('loginError').textContent='';
  document.querySelectorAll('button,select').forEach(b=>b.disabled=true);
  try { await fn(); }
  catch(e) {
    if ($('modal').open) $('formError').textContent=e.message;
    else if (!keys || $('shell').hidden) $('loginError').textContent=e.message;
    else {notify(e.message,true);$('message').scrollIntoView({block:'nearest'});}
  } finally {
    loading=false;
    $('busy').hidden=true;
    $('progress').hidden=true;
    document.querySelectorAll('button,select').forEach(b=>b.disabled=false);
  }
}
async function connect(data,creating=false) {
  if (!data || data.origin!==location.origin || typeof data.workspace!=='string' ||
      typeof data.admin!=='string' || !/^biz_[A-Za-z0-9_-]{43}$/.test(data.admin) ||
      ![data.ingest,data.report].every(k=>typeof k==='string' && /^[A-Za-z0-9_-]{43}$/.test(k))) {
    throw new Error('Choose a private workspace file created on this site.');
  }
  const legacy=configure(data);
  keys={origin:location.origin,workspace:data.workspace,admin:data.admin,report:data.report,ingest:data.ingest,
    ...(!legacy?{tenant_id:data.tenant_id,service_id:data.service_id,demo:data.demo}:{})};
  let message='';
  try {
    const customers=await call(tenant+'/customers');
    names=Object.fromEntries(customers.customers.map(row=>[row.customer_id,row.organization_name]));
    if (creating && keys.demo) {
      $('progress').textContent='Loading example traffic and checking customer impact…';
      try {
        await simulate(call,'errors');
        message='Your workspace is ready. Open Customers to see who experienced the slowdown, or try Contracts to test a change.';
      } catch {message='Workspace created. The sample run could not finish. Use Run test to retry.';}
    }
    $('workspaceName').textContent=legacy?'Orders API':keys.workspace;
    nav.querySelector('[data-page="Connect"]').hidden=legacy;
    const saved=!legacy && await live.restore();
    mode(saved || keys.demo===false?'production':'sandbox');
    $('logout').textContent=legacy?'Disconnect':'Sign out';
    await load(environment==='production'?'Connect':'Overview');
  } catch(e) {keys=null; throw e;}
  $('auth').reset();
  $('shell').hidden=false;
  $('welcome').hidden=true;
  notify(message);
  const match=location.hash.match(/^#review=([a-f0-9-]{36})$/);
  if(match) {
    try {
      const release=await call(tenant+'/release-reviews/'+match[1]);
      const b=release.business;
      const r=await call(service+'/impact-reports/'+b.technical_report.report_id,'report');
      mode(b.environment);
      await load('History');
      showDetail(results(r,b)+card('Release review',json('Validation, predictions and decisions',release)));
    } catch {notify('This private report is unavailable in the current workspace.',true);}
  } else window.scrollTo(0,0);
}
const openFile=file=>work(async()=>{
  if (!file || file.size>4096) throw new Error('Select your private .impact.json file.');
  let data;
  try { data=JSON.parse(await file.text()); } catch {throw new Error('Invalid workspace file.');}
  await connect(data);
});
let signingIn=false;
function toggleLogin(login) {
  signingIn=login;
  $('welcomeTitle').textContent=login?'Welcome back':'Create your workspace';
  $('intro').textContent=login?'Sign in to continue where you left off.':'See which customers an API change could affect. Connect your API and GitHub repository.';
  $('password').autocomplete=login?'current-password':'new-password';
  $('demoChoice').hidden=login;
  $('enter').textContent=login?'Sign in →':'Create workspace →';
  $('question').textContent=login?'New to Impact?':'Already have a workspace?';
  $('swap').textContent=login?'Create workspace':'Sign in';
  $('loginError').textContent='';
  $('handle').focus();
}
$('swap').onclick=()=>toggleLogin(!signingIn);
$('reveal').onclick=()=>{
  const show=$('password').type==='password';
  $('password').type=show?'text':'password';
  $('reveal').textContent=show?'Hide':'Show';
};
$('demo').onchange=()=>{
  $('demoHint').textContent=$('demo').checked?'Explore an example API with traffic and three customers.':
    'Leave unchecked to connect your API and GitHub.';
};
$('auth').onsubmit=e=>{
  e.preventDefault();
  work(async()=>{
    const handle=$('handle').value.trim().toLowerCase();
    const password=$('password').value;
    if (!password.trim()) throw new Error('Choose a password with at least 12 characters.');
    const creating=!signingIn;
    $('progress').textContent=creating?'Creating your private workspace…':'Signing in…';
    const res=await fetch('/v3/console/'+(creating?'workspaces':'login'),{
      method:'POST',headers:{'Content-Type':'application/json','X-Impact-Console':'1'},
      redirect:'error',cache:'no-store',signal:AbortSignal.timeout(50000),
      body:JSON.stringify({handle,password,...(creating?{demo:$('demo').checked}:{})})
    });
    const data=await res.json().catch(()=>({}));
    if (!res.ok) throw new Error(typeof data.detail==='string'?data.detail:'Check your workspace name and password, then retry.');
    $('password').value='';
    if (creating) toggleLogin(true);
    $('progress').textContent=creating?'Preparing your dashboard…':'Opening workspace…';
    await connect({...data,origin:location.origin},creating);
  });
};
function downloadWorkspace(){
  if (!keys) return;
  const url=URL.createObjectURL(new Blob([JSON.stringify(keys,null,2)],{type:'application/json'}));
  const link=document.createElement('a');
  link.href=url;
  link.download=keys.workspace+'.impact.json';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),5000);
  notify('Keep this backup private. Anyone with the file can access your workspace.');
}
$('download').onclick=downloadWorkspace;
async function initAccess(){
  try {
    const response=await fetch('/v3/console/config',{cache:'no-store'});
    if(!response.ok) throw new Error();
    if((await response.json()).self_service){
      $('auth').hidden=false;
      return;
    }
  } catch {
    $('loginError').textContent='Could not check sign-up availability. Refresh to try again.';
  }
  $('welcomeTitle').textContent='Open your workspace';
  $('intro').textContent='Choose a private workspace file for this site.';
  $('privacy').textContent='Your keys stay in this tab’s memory until you disconnect or refresh.';
}
initAccess();
$('pick').innerHTML=icon('Upload')+'Open a workspace file';
$('pick').disabled=$('credentials').disabled=false;
$('pick').onclick=()=>$('credentials').click();
$('credentials').onchange=e=>{openFile(e.target.files[0]);e.target.value='';};
if ($('credentials').files.length) openFile($('credentials').files[0]);
$('drop').ondragover=e=>{e.preventDefault();$('drop').classList.add('over');};
$('drop').ondragleave=()=>$('drop').classList.remove('over');
$('drop').ondrop=e=>{e.preventDefault();$('drop').classList.remove('over');openFile(e.dataTransfer.files[0]);};
$('logout').onclick=()=>{keys=null;location.reload();};
if (window.opener && location.hash==='#connect') {
  const source=window.opener;
  window.addEventListener('message',event=>{
    if (!keys && window.opener===source && event.source===source && event.origin==='null' && event.data?.workspace==='orders-sandbox') {
      history.replaceState(null,'','/');
      window.opener=null;
      work(()=>connect(event.data));
    }
  });
  source.postMessage('impact-ready','*');
}

function chart() {
  const data=dashboard.timeline, values=data.map(d=>d[graph]);
  const peak=Math.max(...values.map(v=>v||0));
  const max=graph==='rate_5xx'?Math.min(1,Math.max(.01,peak*1.15)):Math.max(4,peak*1.15);
  const format=graph==='p95_ms'?ms:graph==='rate_5xx'?pct:num;
  const x=i=>55+i*26, y=v=>174-v/max*155;
  let svg='<defs><linearGradient id="wash" x2="0" y2="1"><stop stop-color="#7864f7" stop-opacity=".26"/><stop offset="1" stop-color="#7864f7" stop-opacity=".01"/></linearGradient></defs>';
  for (let i=0;i<5;i++) {
    const val=max*i/4;
    svg+=`<path d="M50 ${y(val)}H560" stroke="#e6e9f1" stroke-dasharray="3 4"/><text x="44" y="${y(val)+4}" text-anchor="end">${esc(format(graph==='rate_5xx'?val:Math.round(val)))}</text>`;
  }
  svg+='<path d="M302 10V175" stroke="#bab4dd" stroke-dasharray="4 4"/>';
  const minutes={'1m':1,'5m':5,'15m':15,'1h':60,'24h':1440,'7d':10080}[$('window').value];
  const ago=m=>m===0?'Now':m>=1440?(m/1440)+'d ago':m>=60?(m/60)+'h ago':m+'m ago';
  for (const j of [0,5,10,15,20]) svg+=`<text x="${55+j*24.7}" y="198" text-anchor="middle">${ago((20-j)*minutes/10)}</text>`;
  values.forEach((v,i)=>{
    if (v==null || !data[i].requests) return;
    const color=i<10?'#aca6df':'#6551e5';
    if(i && values[i-1]!=null && data[i-1].requests) svg+=`<path d="M${x(i-1)} 174V${y(values[i-1])}L${x(i)} ${y(v)}V174Z" fill="url(#wash)"/><path d="M${x(i-1)} ${y(values[i-1])}L${x(i)} ${y(v)}" stroke="${color}" stroke-width="2.5"/>`;
    svg+=`<circle cx="${x(i)}" cy="${y(v)}" r="3" fill="${color}"><title>${time(data[i].start)} · ${format(v)} · ${data[i].requests} requests</title></circle>`;
  });
  return `<svg class="graph" viewBox="0 0 580 216" fill="#717b94" font-size="11" role="img" aria-label="Previous and current windows">${svg}</svg><div class="legend"><span><i></i>Previous window</span><span><i></i>Selected window</span></div>`;
}
function overview() {
  const d=dashboard, {observed:o,baseline:b,health:h}=d.service.items[0], budget=d.error_budget;
  const stats=stat('Requests',num(o.requests),num(b.requests)+' previously','Volume')+
    stat('Success rate',pct(o.success_rate),num(o.successful)+' successful','Rate')+
    stat('P95 latency',ms(o.p95_ms),ms(o.p99_ms)+' at P99','Time')+
    stat('Failures',num(o.failed),o.errors_5xx+' server errors','Incidents');
  const gauge=`<div class="pad">
    <svg class="gauge" viewBox="0 0 190 116"><path d="M15 96a80 80 0 0 1 160 0" stroke="#edeff6" stroke-width="15" fill="none" stroke-linecap="round"/>
    ${h.score>0?`<path d="M15 96a80 80 0 0 1 160 0" stroke="${h.status==='healthy'?'#16af8b':'#f2a737'}" stroke-width="15" fill="none" stroke-linecap="round" pathLength="100" stroke-dasharray="${h.score} 100"/>`:''}
    <text x="95" y="83" text-anchor="middle">${h.score??'—'}</text><text class="unit" x="95" y="105" text-anchor="middle">OUT OF 100</text></svg>
    <div class="row"><span>Open incidents</span><b>${h.active_incidents}</b></div>
    <div class="row"><span>Mapped requests</span><b>${o.coverage.mapped} / ${o.requests}</b></div>
    <div class="row"><span>Budget used · ${budget.objectives.window}</span><b>${pct(budget.consumed_fraction)}</b></div></div>`;
  const rows=d.endpoint.items.map(({subject,observed:m,health})=>[
    tag(subject.split(' ')[0],'green')+`<code>${esc(subject.slice(subject.indexOf(' ')+1))}</code>`,num(m.requests),pct(m.error_rate),ms(m.p95_ms),ms(m.p99_ms),status(health.status)]);
  return heading('Runtime overview',(environment==='production'?'Live API':keys.demo===false?'Test API':'Orders API')+' · Compare the selected window with the preceding period.')+
    (!o.requests?(environment==='production'?`<div class="row card pad"><p>No runtime requests in this window.</p>${action('Check collector','live:open')}</div>`:keys.demo===false?`<div class="row card pad"><p>Waiting for your first test request.</p>${action('Connect API','test')}</div>`:
      `<div class="row card pad"><p>No recent traffic. Add a synthetic baseline and a test release.</p>${action('Run a scenario','test')}</div>`):'')+
    `<div class="stats">${stats}</div><div class="charts">${card('Request trend','<div class="pad" id="plot">'+chart()+'</div>',
    '<select id="metric" aria-label="Chart metric"><option value="p95_ms">P95 latency</option><option value="requests">Requests</option><option value="rate_5xx">5xx rate</option></select>')}${card('Health score','<div class="health">'+gauge+'</div>',status(h.status))}</div>`+
    card('Endpoints',table(['Operation','Requests','Error rate','P95','P99','Health'],rows,'Waiting for requests in this window.'),action('View customers','customers'))+
    card('Measurement details',`<div class="pad"><p>${time(o.start)} – ${time(o.end)} · Minimum ${o.coverage.minimum_samples} samples. Health is a heuristic. Empty periods do not establish availability.</p>${json('Score contributions and objective', {health:h,budget})}</div>`);
}

function customers() {
  const rows=dashboard.customer.items.map(({subject,observed:m,health,open_incident_ids})=>[
    esc(names[subject]||subject),num(m.requests),pct(m.success_rate),m.errors_5xx,ms(m.p95_ms),
    status(health.status),open_incident_ids.length,action('Inspect','customer',subject)]);
  return heading('Customers','Runtime diagnostics for mapped accounts in the selected window.')+
    card('Customer health',table(['Account','Requests','Success','5xx','P95','Health','Incidents',''],rows,'No mapped requests in this period. Run a test or extend the time window.'))+
    '<div id="detail"></div>';
}
async function incidents(){
  const list=await rt('/incidents');
  const rows=list.items.map(i=>[esc(i.summary),status(i.severity),status(i.status),time(i.detected_at),
    action('Review','inspect',i.incident_id),['resolved','closed'].includes(i.status)?esc(i.resolution_notes):action('Resolve','resolve',i.incident_id)]);
  const findings=dashboard.active_anomalies.map(a=>{
    const format=a.metric.endsWith('_ms')?ms:a.metric==='requests'?num:pct;
    return [esc(a.group+': '+a.subject),esc(a.metric),format(a.baseline),format(a.observed),status(a.severity),action('Investigate','create',a.anomaly_id)];
  });
  return heading('Incidents','Open a case from a detection or record an issue manually.')+
    card('Recent incidents',table(['Summary','Severity','State','Opened','','Resolution'],rows),action('New incident','create'))+
    '<div id="detail"></div>'+card('Active anomalies',table(['Scope','Metric','Baseline','Observed','Severity',''],findings,'No active detections.'),action('Evaluate now','evaluate'));
}
async function alerts(){
  const list=await rt('/alerts',undefined,undefined,'&limit=100');
  const rows=list.items.map(a=>[esc(a.condition.replaceAll('_',' ')),esc(a.subject),status(a.severity),status(a.status),time(a.updated_at),
    a.status==='active'?action('Acknowledge','ack',a.alert_id):'',
    a.status!=='resolved'&&a.condition!=='incident'?action('Resolve','clear',a.alert_id):'']);
  return heading('Alerts','Recent detections and status changes. Resolve incident alerts from Incidents.')+
    card('Latest alerts',table(['Condition','Scope','Severity','Status','Updated','',''],rows,'No alerts recorded.'),action('Evaluate now','evaluate'));
}
function results(r,b) {
  const changes=r.findings.map(f=>[esc(f.change.method+' '+f.change.path_template),esc((f.change.metadata?.in||f.change.schema_location)+' '+(f.change.field_path||'Operation')),
    esc(f.change.change_type.replaceAll('_',' ')),status(f.change.severity),f.field_evidence?.observed_in_request??0,f.coverage.consumers_with_field_exposure,
    f.coverage.consumers_with_confirmed_dependencies]);
  let content=card('Contract findings',table(['Operation','Field','Change','Severity','Senders','Recipients','Confirmed'],changes,'No supported changes detected. This does not establish safety.'),
    tag(time(r.analyzed_at)));
  if(r.analysis_status!=='complete') content=card('Partial analysis',json('Coverage warnings',r.analysis_gaps||['Older report. Reanalyze for coverage.']))+content;
  if (b) {
    const rows=b.customers.map(c=>[esc(c.account.organization_name),tag(c.exposure),status(c.priority),
      c.counted_mrr==null?'—':esc(c.account.billing_currency)+' '+num(Number(c.counted_mrr))]);
    content+=card('Customer exposure',table(['Customer','Evidence','Priority','Account MRR'],rows)+
      '<div class="pad"><p>Exposure is not a forecast of lost revenue. Response fields can be present without being used.</p>'+
      json('Saved technical and business reports',{technical:r,business:b})+'</div>');
  } else content+=card('Technical report','<div class="pad">'+json('View JSON',r)+'</div>');
  return content;
}
function contracts() {
  const prod=environment==='production';
  const editor=(id,label,candidate)=>`<label>${label}<textarea id="${id}" spellcheck="false">${esc(draft?.[id]??(prod?'':JSON.stringify(spec(candidate),null,2)))}</textarea></label>`;
  return heading('Contract analysis',prod?'Paste two bundled OpenAPI JSON documents or open Connect to compare with GitHub.':'Edit the bundled OpenAPI JSON below. The example removes tracking_code from GET /orders/{id}.')+
    card('Compare specifications',`<div class="pad"><div class="two">${editor('baseline','Baseline',false)}${editor('candidate','Candidate',true)}</div></div>
    <div class="pad row"><p class="small">Saves technical and business reports. ${prod?'Uses production evidence.':'Use synthetic data only.'}</p><button class="primary" data-cmd="compare">Analyze impact</button></div>`,action(prod?'Clear':'Reset example','reset'))+
    (report?results(...report):'');
}
async function historyPage(){
  const [list,technical,life]=await Promise.all([call(tenant+'/business-impact/reports?'+scope),
    call(service+'/impact-reports','report'),call(tenant+'/lifecycle/deprecations?'+scope)]);
  const saved=technical.reports.filter(r=>r.environment===environment).map(r=>[time(r.analyzed_at),esc(r.baseline_version),esc(r.candidate_version),
    r.finding_count,r.total_known_consumers,action('Open report','report',r.report_id)]);
  const lifecycle=life.items.map(r=>[esc(r.component.api_version),esc(r.component.path_template),esc(r.component.kind),status(r.status),esc(r.sunset_on)]);
  draftReports=new Map(list.reports.map(b=>[b.technical_report.report_id,b.report_id]));
  return heading('History','The most recent 25 saved contract reports and lifecycle records.')+
    card('Saved analyses',table(['Analyzed','Baseline','Candidate','Findings','Consumers',''],saved))+
    '<div id="detail"></div>'+card('Deprecations',table(['Version','Route','Component','State','Sunset'],lifecycle));
}
function workspace(){
  const backup=card('Workspace access',`<div class="pad">
    <p>${keys.tenant_id?'Sign in with your workspace name and password whenever you return. A file is optional.':'Use the original launcher or your private file to return to this workspace.'}</p>
    ${action('Download workspace file','backup')}
    <p class="small">This backup grants access to ${esc(keys.workspace)}. Keep it private and out of Git. It contains access keys, not a copy of your data.</p>
    <p class="small">Tenant <code>${esc(keys.tenant_id||'sandbox')}</code> · Service <code>${esc(serviceId)}</code> · Environment <code>${environment}</code></p>
    </div>`);
  const switcher=keys.tenant_id?card('Data environment',`<div class="pad row">
    <p>Live API and sandbox reports use separate evidence.</p>
    ${action(environment==='production'?'View sandbox':'View live API','switch')}</div>`):'';
  if (environment==='production') return heading(esc(keys.workspace),'Workspace settings')+
    card('API & GitHub',`<div class="pad">${action('Manage connection','live:open')}</div>`)+switcher+backup;
  const endpoint=location.origin+'/v1/services/'+serviceId+'/telemetry';
  const code=`import os
from impact.collector import FastAPICollector

collector = FastAPICollector(
    impact_url="${location.origin}", service_id="${serviceId}",
    ingest_token=os.environ["API_IMPACT_INGEST_TOKEN"],
    environment="sandbox", rules={},
    runtime_routes=[("GET", "/orders/{id}")],
)`;
  const connectCard=card('Connect a test API',`<div class="pad">
    <p>This workspace starts empty. Use test data only. Keep production traffic and personal details out of the sandbox.</p>
    <ol><li>Save your ingestion key as <code>API_IMPACT_INGEST_TOKEN</code> in your server’s environment. Only the ingestion key belongs on the test server.<br>${action('Copy ingestion key','copy')}</li>
    <li>POST request metadata to <code>${esc(endpoint)}</code> with a Bearer token. Use <code>sandbox</code> for the environment.
    <details><summary>FastAPI collector settings</summary><pre>${esc(code)}</pre>
    <p>Replace the sample operation with your route template. Add the middleware and start the collector in your application lifespan.</p>
    <a href="https://github.com/anshjaiswal11/api-change-impact-project/blob/self-service-workspaces/docs/phase-5.md#fastapi" target="_blank" rel="noopener">Collector setup guide ↗</a></details></li>
    <li>Call your test route and check <b>Overview</b>. To check the connection now, send one synthetic request observation from this browser.</li></ol>
    <div class="row">${action('Send one test event','ping')}<a href="/docs" target="_blank" rel="noopener">API reference ↗</a></div>
    <p class="small">Each click adds one test event. The health score requires at least 20 samples by default.</p></div>`);
  return heading(esc(keys.workspace),'Workspace settings')+
    `<section id="setup">${keys.demo===false?connectCard:card('Explore the demo',`<div class="pad"><p>Use Run test for more traffic. Try Contracts to see how a field removal affects the three example accounts.</p>
    <p>To connect a test API without sample data, sign out and create another workspace with sample data unchecked.</p></div>`)}</section>`+switcher+backup;
}
let draftReports=new Map();
async function load(page=current) {
  if (['Overview','Customers','Incidents'].includes(page)) {
    dashboard=await rt('/dashboard',undefined,undefined,'&window='+$('window').value);
  }
  const render={Connect:live.render,Overview:overview,Customers:customers,Incidents:incidents,Alerts:alerts,Contracts:contracts,History:historyPage,Workspace:workspace};
  const content=await render[page]();
  current=page;
  view.innerHTML=content;
  if(page==='Connect') live.chooseRoute();
  if ($('metric')) $('metric').value=graph;
  $('window').hidden=!['Overview','Customers'].includes(page);
  $('stamp').textContent='Updated '+new Date().toLocaleTimeString();
  nav.querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset.page===current));
}
function promptForm(title,fields,label,handler){
  $('title').textContent=title;
  $('fields').innerHTML=fields;
  $('submit').textContent=label;
  submit=handler;
  $('modal').showModal();
}
$('close').onclick=()=>$('modal').close();
$('form').onsubmit=e=>{
  e.preventDefault();
  const data=Object.fromEntries(new FormData(e.target));
  work(async()=>{
    const [page,text]=await submit(data);
    $('modal').close();
    await load(page);
    notify(text);
    window.scrollTo(0,0);
  });
};
function test(){
  if(environment==='production') return work(()=>load('Connect'));
  if (keys.demo===false) return work(()=>load('Workspace'));
  promptForm('Run a traffic test',`<label>Scenario<select name="mode"><option value="errors">503 errors & latency spike</option><option value="slow">Latency spike only</option><option value="healthy">Healthy traffic</option></select></label>
    <p>Add 480 synthetic requests across two five-minute windows, then evaluate the Orders API. Repeated runs accumulate in the same sandbox.</p>`,
    'Send test traffic',async data=>{
      const message=await simulate(call,data.mode);
      $('window').value='5m';
      return ['Overview',message];
    });
}
function showDetail(content) {
  $('detail').innerHTML=content;
  $('detail').scrollIntoView({block:'nearest'});
}
async function command(cmd,id){
  if(cmd==='switch'){
    mode(environment==='production'?'sandbox':'production');
    return load(environment==='production'?'Connect':'Overview');
  }
  if(cmd.startsWith('live:') && keys.tenant_id) return live.command(cmd.slice(5),id,()=>mode('production'));
  if(cmd==='ping' && environment!=='sandbox') return;
  if(cmd==='backup') return downloadWorkspace();
  if(cmd==='copy'){
    await navigator.clipboard.writeText(keys.ingest);
    notify('Ingestion key copied. Store it in your server’s private environment.');
    return;
  }
  if(cmd==='ping'){
    await call('/v1/services/'+serviceId+'/telemetry','ingest',{events:[{
      event_id:crypto.randomUUID(),environment:'sandbox',method:'GET',path_template:'/example',
      status_code:200,duration_ms:80,observed_at:new Date().toISOString()
    }]});
    $('window').value='5m';
    await load('Overview');
    notify('Your test event was received. Look for GET /example in Endpoints.');
    window.scrollTo(0,0);
    return;
  }
  if(cmd==='test') return keys.demo===false?load('Workspace'):test();
  if(cmd==='customers') { await load('Customers');window.scrollTo(0,0);return; }
  if(cmd==='customer') {
    const c=dashboard.customer.items.find(i=>i.subject===id), o=c.observed;
    showDetail(card(names[id]||id,`<div class="pad"><p>Last success: ${time(o.last_success_at)} · Last failure: ${time(o.last_failure_at)}</p>
      <p>Failed endpoints: ${esc(o.failed_endpoints.join(', ')||'None in window')}</p>
      <p>Slow endpoints: ${esc(c.slow_endpoints.join(', ')||'None in window')}</p>${json('Metrics, linked incidents and detections',c)}</div>`));
    return;
  }
  if(cmd==='inspect') {
    const item=await rt('/incidents/'+id);
    showDetail(card(item.summary,`<div class="pad"><p>${esc(item.evidence.hypothesis)}</p>${json('Evidence snapshot',item.evidence)}</div>`));
    return;
  }
  if(cmd==='create') {
    const a=dashboard.active_anomalies.find(a=>a.anomaly_id===id);
    promptForm('New incident',`<label>Summary<textarea required name="summary" maxlength="800">${a?esc(a.metric+' · '+a.group+' '+a.subject):''}</textarea></label>
      <label>Severity<select name="severity">${['low','medium','high','critical'].map(s=>`<option ${(a?.severity||'medium')===s?'selected':''}>${s}</option>`).join('')}</select></label><p>Keep credentials and personal information out of notes.</p>`,
      'Create incident',async data=>{
        await rt('/incidents',{...data,anomaly_ids:id?[id]:[]});
        return ['Incidents','Incident saved with its evidence snapshot.'];
      });
    return;
  }
  if(cmd==='resolve') {
    promptForm('Resolve incident','<label>Resolution notes<textarea name="resolution_notes" maxlength="800" required></textarea></label>','Confirm resolution',async data=>{
      await rt('/incidents/'+id+'/resolve',data);
      return ['Incidents','Incident resolved.'];
    });
    return;
  }
  if(cmd==='ack'||cmd==='clear'){
    await rt('/alerts/'+id,{status:cmd==='ack'?'acknowledged':'resolved'},'PATCH');
    return load();
  }
  if(cmd==='evaluate'){
    const result=await rt('/evaluate',{});
    await load();
    notify(`Evaluated the configured policy window. ${result.anomalies.length} detections.`);
    return;
  }
  if(cmd==='reset'){draft=report=null;return load();}
  if(cmd==='compare'){
    const parse=id=>{try{return JSON.parse($(id).value);}catch{throw new Error('Check the '+id+' JSON syntax.');}};
    const r=await call(service+'/impact-reports','report',{baseline:parse('baseline'),candidate:parse('candidate'),field_level:true,environment});
    report=[r];
    const b=await call(tenant+'/business-impact/reports','admin',{service_id:serviceId,technical_report_id:r.report_id});
    report.push(b);
    await load();
    view.querySelectorAll('article')[1].scrollIntoView();
    return;
  }
  if(cmd==='report'){
    const r=await call(service+'/impact-reports/'+id,'report');
    const b=draftReports.has(id)?await call(tenant+'/business-impact/reports/'+draftReports.get(id)):null;
    showDetail(results(r,b));
  }
}
$('run').onclick=test;
$('window').onchange=$('refresh').onclick=()=>work(()=>load());
nav.onclick=e=>{
  const page=e.target.closest('[data-page]')?.dataset.page;
  if(page) work(async()=>{await load(page);window.scrollTo(0,0);});
};
view.onclick=e=>{
  const button=e.target.closest('[data-cmd]');
  if(button) work(()=>command(button.dataset.cmd,button.dataset.id));
};
view.onchange=e=>{if(current==='Connect')live.change(e.target);if(e.target.id==='metric'){graph=e.target.value;$('plot').innerHTML=chart();}};
view.oninput=e=>{if(['pointer','requestPointer'].includes(e.target.id))live.updateCode();if($('baseline'))draft={baseline:$('baseline').value,candidate:$('candidate').value};};
