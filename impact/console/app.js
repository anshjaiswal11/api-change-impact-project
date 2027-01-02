import {monitoring} from './monitor.js';
import {memberLogin,authenticate,restoreBackup,resume,logout,watchSession,rememberView,previousView} from './session.js';
import {facts,readable,healthBand,sampleState,reportOverview,nextStep} from './insights.js';
import {parseContract} from './github.js';
import {grouped,stats,flow,plot} from './visuals.js';
import {sampleNames,example,examples} from './preview.js';
import {reviews,tree} from './reviews.js';
import {connector,snippet} from './connect.js';

let setup=location.hash.match(/^#setup=(node|fastapi|github|openapi)$/)?.[1];
const setupOptions={
  node:['Investigate','Install the Node.js monitor for Express or Fastify.'],
  fastapi:['Connect','Configure the Python collector for your FastAPI routes.'],
  github:['Connect','Connect a repository to review OpenAPI changes in pull requests.'],
  openapi:['Contracts','Compare your deployed API with a proposed OpenAPI specification.']
};
import {environment, selectEnvironment, tenant, service, serviceId, runtime, scope, simulate, spec, configure} from './sandbox.js';

const $ = id => document.getElementById(id);
const paths = {
  Review:'M6 3h12v18H6z M9 8h6 M9 13l2 2 4-4',
  Issues:'M4 4h16v16H4z M8 9h8 M8 13h5 M8 17h3',
  Endpoints:'M8 5h13 M8 12h13 M8 19h13 M3 5h1 M3 12h1 M3 19h1',
  Investigate:'M10 3a7 7 0 1 0 0 14 7 7 0 1 0 0-14 M15 15l6 6 M5 10h3l1-3 2 6 1-3h3',
  Traffic:'M4 5h5v5H4z M15 14h5v5h-5z M9 7h6a3 3 0 0 1 3 3v4 M6 10v4a3 3 0 0 0 3 3h6',
  Layers:'M12 2 2 7l10 5 10-5z M2 12l10 5 10-5 M2 17l10 5 10-5',
  Package:'M3 7l9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10 M7 5l9 5',
  Chevrons:'m8 9 4-4 4 4m-8 6 4 4 4-4',
  Panel:'M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1 M9 3v18',
  Book:'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
  Search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0 M16 16l5 5',
  Plus:'M12 5v14 M5 12h14',
  Arrow:'m9 6 6 6-6 6',
  Expand:'M14 4h6v6 M20 4l-7 7 M10 20H4v-6 M4 20l7-7',
  Calendar:'M4 5h16q1 0 1 1v14q0 1-1 1H4q-1 0-1-1V6q0-1 1-1 M3 10h18M8 3v4m8-4v4',
  Pull:'M7 5a2 2 0 1 1-4 0 2 2 0 0 1 4 0 M5 7v10 M7 19a2 2 0 1 1-4 0 2 2 0 0 1 4 0 M21 19a2 2 0 1 1-4 0 2 2 0 0 1 4 0 M19 17V9q0-4-4-4h-4m3-3-3 3 3 3',
  Exit:'M10 4H4v16h6 M9 12h12m-5-5 5 5-5 5',
  Download:'M4 16v4h16v-4M12 3v12m-5-5 5 5 5-5',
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
  Rate:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M8 12l3 3 5-6', Volume:'M2 12h4l3-8 5 16 3-8h5',
  Time:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l3 2'
};
const icon = name => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
document.querySelectorAll('.brand').forEach(el=>el.append($('logo').content.cloneNode(true)));
$('run').insertAdjacentHTML('afterbegin', icon('Play'));
$('refresh').innerHTML=icon('Refresh');
const nav = document.querySelector('nav');
const labels={Traffic:'Traffic flow',History:'Release reviews',Workspace:'Settings',Connect:'Integrations',Contracts:'API contracts'};
const groups={Overview:'Workspace',Contracts:'Change impact',Investigate:'Monitoring',Connect:'Manage'};
const pages=['Overview','Review','Issues','Endpoints','Traffic','Customers','Contracts','History','Investigate','Incidents','Alerts','Connect','Workspace'];
nav.innerHTML=pages.map(name=>(groups[name]?`<h3>${groups[name]}</h3>`:'')+`<button data-page="${name}">${icon(name)}${labels[name]||name}</button>`).join('');
const esc = value => String(value ?? '—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pct = value => value == null ? '—' : (value*100).toFixed(1)+'%';
const ms = value => value == null ? '—' : Math.round(value)+' ms';
const num = value => value == null ? '—' : value.toLocaleString();
const time = value => value ? new Date(value).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}) : '—';
const tag = (value, tone='') => `<span class="tag ${tone}">${esc(String(value).startsWith("insufficient_")?readable(value):String(value).replaceAll('_',' '))}</span>`;
const status = value => tag(readable(value), ['healthy','resolved','closed','success','low'].includes(value)?'green':
  ['critical','high','degraded','breaking'].includes(value)?'red':'amber');
const details=(title,obj)=>facts(title,obj,esc);
let githubState;
const heading = (title,hint) => `<div><h1>${title}</h1><p>${hint}</p></div>`;
const action = (text,cmd,id='') => `<button type="button" data-cmd="${cmd}" data-id="${esc(id)}">${esc(text)}</button>`;
const card = (name,body,side='') => `<article class="card"><header><h2>${esc(name)}</h2>${side}</header>${body}</article>`;
const table = (columns,rows,empty='No records yet.') => rows.length ?
  `<div class="overflow"><table><thead><tr>${columns.map(c=>`<th>${c}</th>`).join('')}</tr></thead><tbody>${rows.map(row=>`<tr>${row.map((item,i)=>`<td class="${i===0?'wrap':''}">${item}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` :
  `<div class="empty">${empty}</div>`;
let keys, dashboard, current='Overview', loading=false, graph='requests', report, draft, submit, names={};
const view=$('view');
const live=connector({call,esc,action,tag,card,heading,results,notify,load,table,completed});
let trafficKnown, timer, receipt;
function repositoryConnectedLabel(){
  return receipt==='SpecFerry received production data from your API.'?'Runtime connected':'Integration complete';
}
function integrationNotice(){
  if(!receipt||preview||environment!=='production')return '';
  return `<section class="integration-done" role="status">${icon('Rate')}<div>
    <strong>${repositoryConnectedLabel()}</strong><p>${esc(receipt)}</p></div>
    ${live.connection()?action('View integration','page','Connect'):action('Review contracts','page','Contracts')}</section>`;
}
async function completed(repository,automatic){
  // A saved contract does not mean a collector has sent traffic.
  if(repository){
    receipt=repository+' is connected. '+(automatic?'Automatic pull request reviews are enabled.':'Your impact report is saved in Release reviews.');
  }else{
    trafficKnown=true;
    receipt='SpecFerry received production data from your API.';
    $('window').value='24h';
  }
  setup=undefined;
  await load('Overview');
  window.scrollTo(0,0);
}

function watchCollector(){
  clearTimeout(timer);
  if(preview||!keys?.tenant_id||environment!=='production'||!['Connect','Investigate'].includes(current))return;
  const panel=document.createElement('div');
  panel.className='collector-check';
  panel.innerHTML='<span role="status"></span>'+action('Check traffic','check-traffic');
  view.prepend(panel);
  const label=panel.firstElementChild;
  const started=Date.now();
  let pending=false;
  const check=async(manual=false)=>{
    if(pending||!panel.isConnected)return;
    clearTimeout(timer);
    if(!manual&&Date.now()-started>600000){
      label.textContent='Automatic checks paused. Call a monitored route and select Check traffic.';
      return;
    }
    if(!manual&&(document.hidden||loading)){
      timer=setTimeout(check,6000);
      return;
    }
    pending=true;
    try{
      const received=await live.traffic();
      if(!panel.isConnected)return;
      if(received){
        const first=trafficKnown===false;
        if(manual||(first&&!panel.dataset.editing&&!loading&&!document.hidden)){
          if(manual)return await completed();
          return await work(()=>completed());
        }
        label.textContent='Production data received in the last 24 hours.';
        panel.lastElementChild.textContent='Open overview';
        if(first&&!panel.dataset.editing)timer=setTimeout(check,6000);
        else trafficKnown=true;
        return;
      }
      if(panel.dataset.editing&&!manual)return;
      if(trafficKnown!==false||manual)rememberView(current,$('window').value,environment,true);
      trafficKnown=false;
      delete panel.dataset.editing;
      label.textContent='Waiting for your first production request. Call a monitored route to open Overview automatically.';
    }catch(error){
      if(!panel.isConnected)return;
      label.textContent='Could not verify traffic. Check your connection and retry.';
      if(manual)throw error;
    }finally{pending=false;}
    timer=setTimeout(check,8000);
  };
  // Do not interrupt repository authorization or discard an unfinished setup form.
  panel.lastElementChild.onclick=event=>{
    event.stopPropagation();
    work(()=>check(true));
  };
  label.textContent='Checking for production traffic…';
  timer=setTimeout(check,300);
}
function mode(value) {
  receipt=null;
  selectEnvironment(value);
  $('window').value=value==='production'||keys.demo===false?'24h':'5m';
  lastRange='';
  inbox=resources=null;
  Object.assign(filter,{offset:0,search:'',category:'all',sort:'events'});
  resourceFilter.offset=0;
  report=draft=dashboard=focus=null;
  recent=[];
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
    headers:{...(keys.session?{'X-Impact-Console':'1','X-Impact-Access':'reference'}:{Authorization:'Bearer '+keys[role]}),...(body?{'Content-Type':'application/json'}:{})},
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
    else if ($('shell').hidden) $('loginError').textContent=e.message;
    else {notify(e.message,true);$('message').scrollIntoView({block:'nearest'});}
  } finally {
    loading=false;
    $('busy').hidden=true;
    $('progress').hidden=true;
    document.querySelectorAll('button,select').forEach(b=>b.disabled=false);
  }
}
async function connect(data,creating=false,restoring=false) {
  if (!data || data.origin!==location.origin || typeof data.workspace!=='string' ||
      (data.session!==true && (typeof data.admin!=='string' || !/^biz_[A-Za-z0-9_-]{43}$/.test(data.admin) ||
      ![data.ingest,data.report].every(k=>typeof k==='string' && /^[A-Za-z0-9_-]{43}$/.test(k))))) {
    throw new Error('Choose a private workspace file created on this site.');
  }
  const legacy=configure(data);
  const viewState=restoring&&!setup&&!location.hash?previousView():{};
  $('download').hidden=!!data.session;
  keys={session:data.session,mfa:data.mfa,member:data.member,role:data.role,origin:location.origin,workspace:data.workspace,admin:data.admin,report:data.report,ingest:data.ingest,
    ...(!legacy?{tenant_id:data.tenant_id,service_id:data.service_id,demo:data.demo}:{})};
  let message='';
  try {
    names=Object.create(null);
    await accountPage();
    if (creating && keys.demo) {
      $('progress').textContent='Loading example traffic and checking customer impact…';
      try {
        await simulate(call,'errors');
        message='Your workspace is ready. Open Customers to see who experienced the slowdown, or try Contracts to test a change.';
      } catch {message='Workspace created. The sample run could not finish. Use Run test to retry.';}
    }
    $('workspaceName').textContent=legacy?'Orders API':keys.workspace;
    nav.querySelector('[data-page="Connect"]').hidden=legacy;
    preview=false;
    githubState=null;
    const saved=!legacy && keys.role!=='reader' && await live.restore();
    trafficKnown=creating||viewState.waiting===true?false:undefined;
    if(keys.role==='reader'){
      nav.querySelector('[data-page="Connect"]').hidden=true;
      if(viewState.page==='Connect')viewState.page='Overview';
    }
    if(keys.role!=='reader'&&!legacy&&!creating&&!setup&&!pending&&!viewState.page&&!saved&&!location.hash.startsWith('#review=')){
      try{trafficKnown=await live.traffic();}catch{ /* The setup panel retries the status check. */ }
    }
    mode(saved || trafficKnown || keys.demo===false || (setup&&!legacy)?'production':'sandbox');
    $('logout').innerHTML=icon('Exit')+(legacy?'Disconnect':'Sign out');
    if(pages.includes(viewState.page)){
      if(['production','sandbox'].includes(viewState.environment))mode(viewState.environment);
      if([...$('window').options].some(o=>o.value===viewState.period))$('window').value=viewState.period;
      await load(viewState.page);
    }else if(pending){
      draft=pending;
      pending=null;
      await load('Contracts');
      message='Review your drafts and select Analyze impact to save your report.';
    }else if(keys.role==='reader')await load('Overview');
    else if(setup&&!legacy&&environment==='production'){
      await load(setupOptions[setup][0]);
    }else if(environment==='production'&&trafficKnown)await completed();
    else await load(environment==='production'&&!saved?'Connect':'Overview');
  } catch(e) {keys=null; await startPreview(); auth(signingIn); throw e;}
  document.body.classList.remove('preview');
  $('auth').reset();
  $('shell').hidden=false;
  $('welcome').hidden=true;
  notify(message);
  if(!location.hash.startsWith('#review='))history.replaceState(null,'','/app');
  const match=location.hash.match(/^#review=([a-f0-9-]{36})$/);
  if(match) {
    try {
      const release=await call(tenant+'/release-reviews/'+match[1]);
      const b=release.business;
      mode(b.environment);
      await load('History');
      await review.open(match[1]);
    } catch {notify('This private report is unavailable in the current workspace.',true);}
  } else window.scrollTo(0,0);
}
const openFile=file=>work(async()=>{
  if (!file || file.size>4096) throw new Error('Select your private .impact.json file.');
  let data;
  try { data=JSON.parse(await file.text()); } catch {throw new Error('Invalid workspace file.');}
  if(data?.origin===location.origin&&data.tenant_id&&await access){
    configure(data);
    data=await restoreBackup(data,$('remember').checked);
  }
  await connect(data);
});
let signingIn=false;
function toggleLogin(login) {
  signingIn=login;
  $('codeEntry').hidden=$('teamEntry').hidden=!login;
  $('otp').value='';
  $('welcomeTitle').textContent=login?'Welcome back':'Create your workspace';
  $('intro').textContent=login?'Sign in to continue where you left off.':'See which customers an API change could affect. Connect your API and GitHub repository.';
  if(setup)$('intro').textContent=setupOptions[setup][1];
  $('password').autocomplete=login?'current-password':'new-password';
  $('demoChoice').hidden=login||!!setup;
  $('enter').textContent=login?'Sign in →':'Create workspace →';
  $('question').textContent=login?'New to SpecFerry?':'Already have a workspace?';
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
    const creating=!signingIn;
    $('progress').textContent=creating?'Creating your private workspace…':'Signing in…';
    const member=$('member').value.trim().toLowerCase();
    const code=$('otp').value.trim();
    const data=signingIn&&$('teamEntry').open&&member?await memberLogin(handle,password,member,$('invitation').value.trim(),$('remember').checked,code):await authenticate(handle,password,creating,!setup&&$('demo').checked,$('remember').checked,code);
    $('invitation').value=$('password').value='';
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
    const config=await response.json();
    if(config.self_service){
      $('auth').hidden=false;
      return config;
    }
  } catch {
    $('loginError').textContent='Could not check sign-up availability. Refresh to try again.';
  }
  $('welcomeTitle').textContent='Open your workspace';
  $('intro').textContent='Choose a private workspace file for this site.';
  $('privacy').textContent='Your keys stay in this tab’s memory until you disconnect or refresh.';
}
const access=initAccess();
$('pick').innerHTML=icon('Upload')+'Open a workspace file';
$('pick').disabled=$('credentials').disabled=false;
$('pick').onclick=()=>$('credentials').click();
$('credentials').onchange=e=>{openFile(e.target.files[0]);e.target.value='';};

$('drop').ondragover=e=>{e.preventDefault();$('drop').classList.add('over');};
$('drop').ondragleave=()=>$('drop').classList.remove('over');
$('drop').ondrop=e=>{e.preventDefault();$('drop').classList.remove('over');openFile(e.dataTransfer.files[0]);};
$('logout').onclick=()=>work(async()=>{
  if(keys?.tenant_id)await logout();
  keys=null;
  location.replace('/');
});
watchSession(()=>{if(keys)location.replace('/');});
if (window.opener && location.hash==='#connect') {
  const source=window.opener;
  window.addEventListener('message',event=>{
    if (!keys && window.opener===source && event.source===source && event.origin==='null' && event.data?.workspace==='orders-sandbox') {
      history.replaceState(null,'','/app');
      window.opener=null;
      work(()=>connect(event.data));
    }
  });
  source.postMessage('impact-ready','*');
}

let pending,accounts;
let preview=true,focus=null,recent=[],previewTime=Date.now();
const review=reviews({call,esc,action,tag,table,card,results,details,time,showDetail,promptForm,notify});
const title=()=>preview||environment==='sandbox'&&keys.demo!==false?'Orders API':keys.workspace;
function startPreview(){
  preview=true;
  githubState=null;
  keys=null;
  draft=report=pending=focus=null;
  names={...sampleNames};
  $('window').value='24h';
  $('workspaceName').textContent='Orders API';
  $('workspaceMode').textContent='Sample workspace';
  $('welcome').hidden=true;
  $('shell').hidden=false;
  document.body.classList.add('preview');
  return load('Overview');
}
function auth(login=false){
  $('shell').hidden=true;
  $('welcome').hidden=false;
  if(!$('auth').hidden) toggleLogin(login);
  window.scrollTo(0,0);
}
$('signin').onclick=()=>auth(true);
$('signup').onclick=()=>auth(false);
$('back').onclick=()=>{pending=null;setup=undefined; $('password').value=''; $('welcome').hidden=true; $('shell').hidden=false; };
$('switcher').onclick=()=>preview?auth(false):work(()=>load('Workspace'));
$('menu').onclick=()=>document.body.classList.toggle('toggled');
$('analyze').onclick=()=>work(()=>load('Contracts'));
$('analyze').insertAdjacentHTML('afterbegin',icon('Plus'));
$('spaceIcon').innerHTML=icon('Package');
$('chevrons').innerHTML=icon('Chevrons');
$('clock').innerHTML=icon('Calendar');
$('menu').innerHTML=icon('Panel');
$('docs').insertAdjacentHTML('afterbegin',icon('Book'));
$('download').insertAdjacentHTML('afterbegin',icon('Download'));
$('logout').insertAdjacentHTML('afterbegin',icon('Exit'));
$('search').innerHTML=icon('Search')+'<span>Search</span><kbd>Ctrl K</kbd>';
function find(){
  const query=$('query').value.trim().toLowerCase();
  const entries=pages.filter(p=>!nav.querySelector('[data-page="'+p+'"]').hidden).map(p=>[labels[p]||p,'page',p]);
  for(const [i,k] of ['customer','endpoint'].entries()){
    grouped(dashboard?.flow?.links||[],k).forEach(({id},j)=>entries.push([id==null?'Unmapped':i?id:names[id]||id,'focus',i+'-'+j]));
  }
  $('matches').innerHTML=entries.filter(([label])=>label.toLowerCase().includes(query)).slice(0,25)
    .map(([label,cmd,id])=>action(label,cmd,id)).join('')||'<p>No matching results.</p>';
}
$('search').onclick=()=>{$('query').value='';find();$('finder').showModal();$('query').focus();};
$('query').oninput=find;
$('hideSearch').onclick=()=>$('finder').close();
$('matches').onclick=e=>{
  const data=e.target.closest('button')?.dataset;
  if(!data)return;
  $('finder').close();
  work(()=>command(data.cmd,data.id));
};
document.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&!$('shell').hidden&&!document.querySelector('dialog[open]')){
    e.preventDefault();$('search').click();
  }
  if(e.key==='Enter'&&e.target===$('query')){$('matches').querySelector('button')?.click();}
});
function chart(){return plot(dashboard.timeline,graph);}
function renderFlow(expanded){
  return flow({dashboard,names,label:title(),esc,icon,expanded,focus,preview});
}
function trend(){
  return card('Traffic trends','<div class="pad" id="plot">'+chart()+'</div>',
    '<select id="metric" aria-label="Chart metric"><option value="requests">Requests</option><option value="p95_ms">P95 latency</option><option value="error_rate">Error rate</option><option value="rate_5xx">5xx rate</option></select>');
}
function changeList(){
  const list=preview?examples.map(([label,route,,,state],i)=>[label,route,state,'example',i]):
    recent.map(r=>[r.baseline_version+' → '+r.candidate_version,time(r.analyzed_at),r.finding_count+' findings','snapshot',r.report_id]);
  return card('Recent changes',list.length?list.slice(0,3).map(([label,route,state,cmd,id])=>
    `<button class="change" data-cmd="${cmd}" data-id="${esc(id)}"><span class="pull">${icon('Pull')}</span><span><b>${esc(label)}</b><small>${esc(route)}</small></span>${tag(state,state==='Breaking'?'red':state==='Compatible'?'green':'')}${icon('Arrow')}</button>`).join(''):
    `<div class="empty">No saved analyses yet.<p>${action('Compare specifications','page','Contracts')}</p></div>`,action('View all','page','History'));
}
function scopeHint(items,scope){
  const sparse=items.find(row=>row.observed.requests<row.observed.coverage.minimum_samples);
  if(!sparse)return '';
  const key=$('window').value;
  const wider=key==='7d'?'':action(key==='24h'?'Try 7 days':'Try 24 hours','widen',key==='24h'?'7d':'24h');
  return '<div class="pad"><p>Each '+scope+' needs '+num(sparse.observed.coverage.minimum_samples)+' requests of its own in the selected window. Service totals can be higher.</p>'+wider+'</div>';
}
let inbox,resources;
const filter={category:'all',sort:'events',search:'',offset:0};
const resourceFilter={sort:'requests',offset:0};
const monitor=monitoring({esc,num,pct,ms,time,card,action,tag,icon});
const options=(pairs,current)=>pairs.map(([key,label])=>`<option value="${key}" ${key===current?'selected':''}>${label}</option>`).join('');
function pagination(result,offset,cmd){
  if(!offset&&!result.next_offset)return '';
  return `<div class="row pad"><span>${num(offset+1)}–${num(offset+result.items.length)} of ${num(result.total)}</span><div class="controls">
    ${offset?action('Previous',cmd,Math.max(0,offset-20)):''}${result.next_offset?action('Next',cmd,result.next_offset):''}</div></div>`;
}
async function fetchIssues(summary=false){
  const windowKey=$('window').value;
  const criteria=summary?{limit:3,end:dashboard.as_of}:{...filter,limit:20};
  if(!preview)return rt('/issues',undefined,undefined,'&'+new URLSearchParams({window:windowKey,...criteria}));
  const sample=summary?dashboard:example(windowKey,previewTime);
  const items=sample.issues.filter(p=>{
    if(['new','client'].includes(criteria.category))return false;
    return (p.operation+' '+p.api_version+' '+p.category+' '+p.status_code).toLowerCase().includes((criteria.search||'').toLowerCase());
  });
  if(criteria.sort==='last_seen')items.sort((a,b)=>Date.parse(b.last_seen)-Date.parse(a.last_seen));
  if(criteria.sort==='customers')items.sort((a,b)=>b.affected_accounts-a.affected_accounts);
  return {items,total:items.length,start:sample.timeline[10].start,end:sample.as_of,requests:sample.service.items[0].observed.requests};
}
async function issues(){
  inbox=await fetchIssues();
  if(filter.offset&&!inbox.items.length){
    filter.offset=0;
    inbox=await fetchIssues();
  }
  const categories=[['all','All issues'],['new','New this period'],['server','Server & network'],['client','Client errors'],['unrecovered','No later success']];
  const sorting=[['events','Most failures'],['customers','Most accounts'],['last_seen','Last seen']];
  const controls=`<form class="issue-tools" id="issueSearch">
    <input type="search" aria-label="Search issues" placeholder="Search route, status, version or error" maxlength="120" value="${esc(filter.search)}">
    <select aria-label="Issue type" id="issueType">${options(categories,filter.category)}</select>
    <select aria-label="Issue order" id="issueOrder">${options(sorting,filter.sort)}</select>
    <button class="primary" type="submit">Search</button>${action('Reset','reset-issues')}</form>`;
  return heading('Issues','Repeated failures are grouped by endpoint, version, status and error fingerprint.')+
    card(num(inbox.total)+(inbox.total===1?' group':' groups'),controls+monitor.issueList(inbox)+pagination(inbox,filter.offset,'issue-page'),
      tag(num(inbox.requests)+' requests'))+
    '<p class="small">New groups were absent from the previous window with enough baseline traffic. Account counts include mapped customers only.</p>';
}
function endpointTable(result){
  const rows=result.items.map(({subject,observed:m,health},i)=>[
    `<button type="button" class="route-link" data-cmd="resource" data-id="${i}">${tag(subject.split(' ')[0],'green')}<code>${esc(subject.slice(subject.indexOf(' ')+1))}</code></button>`,num(m.requests),
    num(m.failed),pct(m.error_rate),ms(m.p95_ms),ms(m.p99_ms),healthLabel(m,health)]);
  return table(['Operation','Requests','Failed','Error rate','P95','P99','Health'],rows,'Waiting for requests in this window.')+scopeHint(result.items,'endpoint');
}
function endpoints(){
  resources=dashboard.endpoint;
  return '<div id="endpoints">'+card('Endpoints',endpointTable(resources),action('Explore endpoints','page','Endpoints'))+'</div>';
}
async function endpointPage(){
  const windowKey=$('window').value;
  if(preview){
    resources=example(windowKey,previewTime).endpoint;
    const key=resourceFilter.sort==='latency'?'p95_ms':resourceFilter.sort;
    resources.items.sort((a,b)=>key==='name'?a.subject.localeCompare(b.subject):b.observed[key]-a.observed[key]);
  }else resources=await rt('/metrics/endpoints',undefined,undefined,'&'+new URLSearchParams({window:windowKey,...resourceFilter,limit:20}));
  if(resourceFilter.offset&&!resources.items.length){resourceFilter.offset=0;return endpointPage();}
  const sorts=[['requests','Most requests'],['failed','Most failures'],['latency','Slowest P95'],['name','Route name']];
  return heading('Endpoints','Select a route to see response codes, latency and affected customers.')+
    card('Operations · '+num(resources.total??resources.items.length),endpointTable(resources)+pagination(resources,resourceFilter.offset,'resource-page'),
      `<select aria-label="Endpoint order" id="resourceOrder">${options(sorts,resourceFilter.sort)}</select>`);
}
function openPanel(title,body){
  $('panelTitle').textContent=title;
  $('panelBody').innerHTML=body;
  $('inspector').showModal();
  $('inspector').scrollTop=0;
}
function applyIssueFilters(){
  filter.category=$('issueType').value;
  filter.sort=$('issueOrder').value;
  filter.search=$('issueSearch').querySelector('input').value.trim();
  filter.offset=0;
  return load('Issues');
}

function healthLabel(observed,health){
  if(health.score!=null)return status(health.status);
  const state=sampleState({observed,health});
  return tag(state.label,'amber');
}
function githubGuide(){
  if(!preview&&!keys.tenant_id)return '';
  const linked=githubState==='linked', manual=githubState==='manual', unknown=githubState==='unavailable';
  const saved=!preview&&live.connection()?.repository;
  if(saved&&!linked&&!unknown)return `<section class="repo-guide">${icon('Pull')}<div><strong>Repository connected</strong>
    <p>${esc(saved)} · Manual reviews. ${manual?'Open Integrations to rerun your report.':'Enable the GitHub App for automatic PR comments.'}</p></div>
    ${action('View integration','page','Connect')}</section>`;
  const label=linked?'GitHub connected':manual?'Review a pull request':unknown?'Check GitHub status':'Connect GitHub';
  const text=linked?'Your repository is ready for PR reviews. Check the latest comments and rerun after new evidence arrives.':
    manual?'Compare a pull request manually with a deployed contract. Automatic comments require the GitHub App.':
    unknown?'We couldn’t check this workspace’s repository. Open Integrations to retry.':
    'Catch breaking changes before merge. Choose a repository and an OpenAPI file to review pull requests.';
  return `<section class="repo-guide">${icon('Pull')}<div><strong>${label}</strong><p>${text}</p></div>
    ${preview?'<button class="primary" data-cmd="start-github">Connect GitHub</button>':action(linked?'View integration':manual||unknown?'Open integrations':'Set up GitHub','page','Connect')}</section>`;
}
function coveragePanel(pair){
  const {observed:o,baseline:b,health:h}=pair;
  const c=o.coverage, budget=dashboard.error_budget;
  const items=[['Received',o.requests],['Identified',c.identified],['Mapped to customers',c.mapped]];
  let guide='';
  if(o.requests&&c.mapped<o.requests)guide=`<div class="hint">${c.identified<o.requests?
    'Send a stable pseudonymous consumer ID after authentication. Never send a token or email address. ':''}
    ${c.identified>c.mapped?'Link each known consumer ID to an account in Customers.':''} ${action('Manage customers','customers')}</div>`;
  return card('Monitoring coverage',`<div class="pad">
    <div class="coverage-grid">${items.map(([label,value])=>`<div><small>${label}</small><strong>${num(value)}</strong>
      <progress aria-label="${label}" value="${value??0}" max="${o.requests||1}"></progress></div>`).join('')}</div>
    <p>${num(c.minimum_samples)} requests needed per service, endpoint or customer for a health score. Previous period · ${num(b.requests)} requests.</p>
    ${guide}${h.contributions?details('Health score contributions in points',h.contributions):''}
    ${budget?details('Service objectives and error budget',budget):''}
    </div>`,healthLabel(o,h));
}
function monitorGuide(){
  return healthBand(dashboard.service.items[0],{esc,action,icon,windowLabel:$('window').selectedOptions[0].text,
    windowKey:$('window').value,production:environment==='production',demo:keys?.demo!==false});
}
// The same five synthetic successful calls feed both alternatives.
function shipping(limit=5){
  const sample=[['Atlas Supply',[9,8,3]],['Nova Retail',[4,7]],['Orbit Labs',[]]];
  const failures=(values,bound)=>values.filter(n=>n>bound).length;
  const total=sample.reduce((n,[,v])=>n+failures(v,limit),0);
  const rows=sample.map(([name,values])=>[name,values.length,
    ...[5,10].map(n=>values.length?failures(values,n)+' would fail':'No checks'),
    !values.length?'Check collector and identity':failures(values,limit)?'Request partner test':'Insufficient sample']);
  return heading('Review a shipping change','Synthetic example · POST /orders · 5 successful requests')+
    card('Shorten carrier from 30 characters',`<div class="pad">
      <div class="controls">${[5,10].map(n=>`<button data-cmd="bound" data-id="${n}" aria-pressed="${n===limit}" class="${n===limit?'primary':''}">Limit ${n}</button>`).join('')}</div>
      <h2 class="decision" role="status">${total} of 5 requests would fail at ${limit} characters</h2>
      <p>${limit===5?'Both measured partners need a test.':'No observed violations. Both samples are too small to clear a partner.'}
      Orbit Labs has no measurements. Keep the wider limit while gathering evidence.</p></div>`+
      table(['Partner','Evaluated','Limit 5','Limit 10','Action at '+limit],rows)+
      '<p class="pad">The same five checks cover both options. Two partners fail only at 5. None fail at both limits. One partner has unknown impact.</p>')+
    card('What if we remove tracking_code?', '<div class="pad"><p>Atlas confirmed its client reads the field. Nova received it but has not confirmed use. Ask for a client test before removal.</p><p>Example owner · Integration lead · Due before the next release</p></div>'+
      '<div class="pad controls"><a href="/app#setup=openapi">Review my last API change →</a>'+action('Investigate a failure','page','Issues')+'</div>');
}
let lastRange='';
function rangeError(){
  const key=$('window').value;
  const ranges=['1m','5m','15m','1h','24h','7d'];
  const shorter=ranges[Math.max(0,ranges.indexOf(key)-1)];
  return '<section class="card pad" role="alert"><h2>Metrics unavailable</h2><p>Could not load '+esc($('window').selectedOptions[0].text)+
    '. '+(lastRange?'Last successful dashboard · '+esc(lastRange)+'. ':'')+'Check collector access or retry with a shorter window.</p><div class="controls">'+
    action(key==='1m'?'Retry':'Try '+shorter,'widen',shorter)+action('Customers','customers')+action('Incidents','page','Incidents')+'</div></section>';
}

function overview(){
  const pair=dashboard.service.items[0], empty=!pair.observed.requests;
  const detail='<div id="detail"></div>';
  const intro=integrationNotice()+monitorGuide()+'<div class="controls">'+action('Review a change','page',preview?'Review':'Contracts')+action('Investigate a failure','page','Issues')+'</div>';
  if(empty)return intro+githubGuide()+changeList()+detail+coveragePanel(pair);
  return intro+stats(dashboard,icon)+
    '<div class="charts service-charts">'+trend()+monitor.queue(inbox)+'</div>'+
    endpoints()+'<div class="charts">'+card('Latency distribution','<div class="pad">'+monitor.distribution(pair.observed)+'</div>')+changeList()+'</div>'+
    detail+coveragePanel(pair)+githubGuide();
}
function traffic(){
  const links=dashboard.flow.links.filter(l=>!focus||l[['customer','endpoint'][focus.side]]===focus.id);
  const rows=links.map(l=>[esc(l.customer==null?'Unmapped':names[l.customer]||l.customer),`<code>${esc(l.endpoint)}</code>`,num(l.requests),num(l.failed),pct(l.failed/l.requests)]);
  return (dashboard.service.items[0].health.score==null?monitorGuide():'')+renderFlow(true)+card('Observed customer routes',table(['Customer','Endpoint','Requests','Failures','Error rate'],rows,'No matching observations.')+
    '<p class="pad small">Select a customer or endpoint above to filter the observed pairs. Traffic shows route use. Field dependencies require separate evidence.</p>')+endpoints();
}
function sampleReport(index){
  const [label,route,field,kind,state,count]=examples[index];
  const ids=[...new Set(dashboard.flow.links.filter(l=>l.endpoint===route).map(l=>l.customer))];
  const advice=nextStep({change_type:kind,breaking:count>0,schema_location:index===1?'request':'response'});
  return card(label,`<div class="pad"><code>${route}</code> · ${field} · ${kind}</div>`+
    table(['Sample account','Evidence','Next step'],ids.map((id,i)=>[esc(names[id]),tag(count?(index?'Request observed':i?'Field received':'Confirmed dependency'):'No breaking change'),count?'Review client':'Review contract']))+
    '<div class="pad"><h3>Suggested next step</h3><p>'+esc(advice)+'</p>This illustrative snapshot uses sample data. Receiving a field alone does not establish dependency.</div>',tag(state,count?'red':'green'));
}
const npmInstall=()=>`npm install ${location.origin}/console/specferry-node.tgz`;
function setupNode(open=false){
  const env=`API_IMPACT_URL=${location.origin}
API_IMPACT_SERVICE_ID=${serviceId}
API_IMPACT_ENVIRONMENT=${environment}
API_IMPACT_INGEST_TOKEN=<paste ingestion key in your server secrets>`;
  return card('Connect a Node.js API',`<div class="pad connect">
    <p>Detect served Express and Fastify routes without listing endpoints or uploading a contract.</p>
    <div class="row"><pre>${esc(npmInstall())}</pre>${action('Copy command','node:install')}</div>
    ${preview? action('Create workspace','join'):`<details ${open?'open':''}><summary>Configure your server · ${esc(environment)}</summary>
    <p>Set the following environment variables in your deployment. Only the scoped ingestion key belongs on the API server.</p>
    <pre>${esc(env)}</pre>${action('Copy ingestion key','copy')}
    <p>Initialize immediately after creating your app, before registering routes or plugins.</p>
    <pre>const { monitor } = require('@specferry/node');
const sf = monitor(app, {flushIntervalMs: 60000});</pre>
    <p>For persistent servers, allow a minute for the first batch. Flush on shutdown. For serverless functions, omit the interval and check your daily budget.</p>
    <p>Restart your server and call an endpoint. Production setup opens Overview when traffic arrives. Add <code>app.use(sf.errors)</code> after Express routes and before your error handler for grouped exceptions. Fastify captures them automatically.</p>
    <details><summary>Identify customers and upstream APIs</summary>
    <p>Replace the monitor call above. Choose an authenticated opaque ID, then link it in Customers. Only approved destination aliases leave your server.</p>
    <pre>const sf = monitor(app, {
  flushIntervalMs: 60000,
  consumerId: req =&gt; req.auth?.opaqueConsumerId,
  apiVersion: process.env.API_IMPACT_VERSION,
  dependencies: { carrier: 'https://carrier.example.com' }
});</pre></details></details>`}
    </div>`,tag('Node 20+','green'));
}

let investigationOffset=0, investigationVersion='';
function investigationQuery(){
  return '&window='+$('window').value+(investigationVersion?'&api_version='+encodeURIComponent(investigationVersion):'');
}
async function investigate(){
  const r=await rt('/investigations',undefined,undefined,investigationQuery()+'&offset='+investigationOffset);
  const {coverage:c,activation:a}=r;
  const customers=item=>item.accounts.map(k=>esc(names[k]||k)).join(', ')+(item.affected_accounts>20?' …':'')||'—';
  const problems=r.problems.map(p=>[
    esc(p.operation)+'<br>'+tag(p.api_version||'Unversioned'),
    tag(p.exception||p.category,'red')+(p.fingerprint?`<br><code title="${esc(p.fingerprint)}">${esc(p.fingerprint.slice(0,10))}</code>`:''),
    num(p.failures)+' / '+num(p.requests), num(p.previous_failures)+' / '+num(p.previous_requests),customers(p),
    p.consumers_with_later_success,p.consumers_without_later_success,p.unattributed_failures,time(p.last_seen)]);
  const deps=r.dependencies.map(d=>[esc(d.operation)+'<br>'+tag(d.api_version||'Unversioned'),esc(d.dependency),
    d.failed_calls+' / '+d.calls,d.co_failures+' / '+d.with_errors,
    d.failed_without_errors+' / '+d.without_errors,d.incomplete_requests,customers(d),
    tag(d.sufficient_samples?'Enough samples':'Small sample',d.sufficient_samples?'green':'amber')]);
  const ops=r.operations.map(o=>[esc(o.operation),tag(o.state),num(o.requests),num(o.previous_requests),
    o.customers,o.failed,ms(o.p95_ms),o.error_rate_change==null?'—':(o.error_rate_change*100).toFixed(2)+' pp',
    esc(Object.entries(o.status_codes).map(([k,v])=>k+' × '+v).join(' · ')||'—')]);
  const tools=`<div class="row card pad connect">
    <label>API version<input id="investigationVersion" maxlength="80" value="${esc(investigationVersion)}" placeholder="All versions"></label>
    <div class="actions">${action('Apply','node:filter')}${action('Clear','node:clear')}${action('Download OpenAPI draft','node:draft')}</div></div>`;
  return heading('Investigate','Trace API failures to customer accounts and compare the preceding period.')+
    (c.requests&&setup!=='node'?'':setupNode(true))+tools+
    card('Integration health',`<div class="pad stack"><div class="row">
      <span>${num(c.requests)} requests · ${num(c.mapped)} mapped · ${num(c.templates)} with a route template</span>
      ${tag(c.requests?'Traffic observed':'No observations',c.requests?'green':'amber')}</div>
      <p>${a.with_success} of ${a.identified} identified consumers received a 2xx. Median delay from first observation to first success in this window was ${a.median_seconds_to_success==null?'unavailable':a.median_seconds_to_success.toFixed(1)+' s'}.</p>
      <p>${a.auth_failures} responses with 401 or 403 · ${a.validation_responses} with 400 or 422 · ${c.sampled} sampled requests · ${c.omitted_calls} incomplete upstream calls.</p></div>`)+
    card('Failure groups',table(['Operation','Issue','Failures','Previous','Customers','Later 2xx','No later 2xx','Anonymous','Last seen'],problems,'No failure groups on this page.')+
      '<p class="pad small">A later 2xx must come from the same consumer, route and version. It does not prove a fix. Anonymous failures cannot be matched.</p>',tag(r.total_problems+' groups'))+
    card('Upstream dependencies',table(['Operation','Upstream','Failed calls','API failures with upstream error','Without upstream error','Incomplete','Customers','Coverage'],deps,
      c.dependencies_enabled?'No matching calls on this page.':'Configure approved aliases to correlate outbound calls.')+
      '<p class="pad small">Multiple attempts count once per request and dependency. Shared timing is not proof of cause.</p>')+
    card('Endpoint inventory',table(['Operation','Activity','Requests','Previous','Customers','Failures','P95','Error change','HTTP statuses'],ops,'No operations on this page.')+
      '<p class="pad small">The draft includes observed templates and statuses only. Review parameters and complete the schemas before use.</p>',tag(r.total_operations+' operations'))+
    `<div class="row"><span>${time(r.start)} – ${time(r.end)} · Page ${1+investigationOffset/25}</span><div class="controls">
      ${investigationOffset?action('Previous','node:page',investigationOffset-25):''}
      ${r.next_offset!=null?action('Next','node:page',r.next_offset):''}</div></div>`+(c.requests&&setup!=='node'?setupNode():'');
}
async function nodeCommand(cmd,id){
  if(cmd==='install'){await navigator.clipboard.writeText(npmInstall());notify('Install command copied.');return;}
  if(preview)return;
  if(cmd==='draft'){
    const doc=await rt('/observed-openapi',undefined,undefined,investigationQuery());
    if(!Object.keys(doc.paths).length)throw new Error('No supported routes observed in this window.');
    const url=URL.createObjectURL(new Blob([JSON.stringify(doc,null,2)],{type:'application/json'}));
    const a=document.createElement('a');a.href=url;a.download='observed-openapi.json';a.click();
    setTimeout(()=>URL.revokeObjectURL(url),5000);
    notify('Draft downloaded. '+doc['x-specferry-skipped-observations']+' observations were skipped.');return;
  }
  if(cmd!=='page'){
    const version=cmd==='filter'?$('investigationVersion').value.trim():'';
    if(version&&!/^[A-Za-z0-9_.+-]{1,80}$/.test(version))throw new Error('Enter a valid release version.');
    investigationVersion=version;
  }
  investigationOffset=cmd==='page'?Number(id):0;
  await load('Investigate');
  window.scrollTo(0,0);
}
function samplePage(page){
  if(page==='Investigate')return heading('Investigate','Create a workspace to investigate failure groups, recovery and external dependencies.')+setupNode();
  if(page==='History')return heading('Release reviews','Explore example changes or sign in to view private reports.')+changeList()+githubGuide()+'<div id="detail"></div>';
  if(['Incidents','Alerts'].includes(page))return heading(page,'Sample workspace')+
    card('Recent '+page.toLowerCase(),table(['Operation','Signal','Status',''],[['GET /orders/{id}','Elevated response time',tag('Resolved','green'),action('View traffic','flow')]]));
  return heading(page==='Connect'?'Connect your API & GitHub':'Sample workspace','You are exploring a read-only example. Create a workspace to save your own reports.')+
    card('Get started',`<div class="pad stack"><p>Use your OpenAPI document or a GitHub repository. Add a collector to see traffic by customer.</p><div class="controls">${action('Create workspace','join')}${action('Sign in','login')}</div></div>`);
}
function showTree(){
  try {
    const read=id=>tree(readSpec(id),esc);
    $('trees').innerHTML='<div class="two"><div><b>Baseline</b>'+read('baseline')+'</div><div><b>Candidate</b>'+read('candidate')+'</div></div>';
  } catch {throw new Error('Check both OpenAPI JSON documents before inspecting their trees.');}
}

async function accountPage(cursor=''){
  const data=await call(tenant+'/customers?limit=25'+(cursor?'&after='+encodeURIComponent(cursor):''));
  for(const row of data.customers) names[row.customer_id]=row.organization_name;
  accounts={...data,cursor};
}
function directory(){
  const rows=accounts.customers.map(c=>[esc(c.organization_name),esc(c.customer_id),
    action('View IDs','ids',c.customer_id),action('Link consumer','map',c.customer_id)]);
  const more=accounts.next_after?action('Next','directory',accounts.next_after):'';
  return card('Customer directory',table(['Account','ID','',''],rows,'Add an account, then link the same opaque ID your collector sends.')+
    (accounts.cursor||more?'<div class="pad controls">'+(accounts.cursor?action('First page','directory'):'')+more+'</div>':'')+
    '<div id="ids"></div>',action('Add customer','account'));
}
function customerHealth() {
  const rows=dashboard.customer.items.map(({subject,observed:m,health,open_incident_ids})=>[
    esc(names[subject]||subject),num(m.requests),pct(m.success_rate),m.errors_5xx,ms(m.p95_ms),
    healthLabel(m,health),open_incident_ids.length,action('Inspect','customer',subject)]);
  return (!dashboard.customer.items.length?coveragePanel(dashboard.service.items[0]):'')+
    card('Customer health',table(['Account','Requests','Success','5xx','P95','Health','Incidents',''],rows,'No mapped requests in this period. Collect authenticated requests and link their consumer IDs below.')+scopeHint(dashboard.customer.items,'customer'));
}
function customers(){
  return heading('Customers','Runtime diagnostics for mapped accounts in the selected window.')+
    (preview?customerHealth():'<div id="directory">'+directory()+'</div><div id="customerHealth"><p class="pad">Loading customer health…</p></div>')+
    '<div id="detail"></div>';
}
async function incidents(){
  const list=await rt('/incidents');
  const rows=list.items.map(i=>[esc(i.summary),status(i.severity),status(i.status),time(i.detected_at),
    action('Review','inspect',i.incident_id),['resolved','closed'].includes(i.status)?esc(i.resolution_notes):action('Resolve','resolve',i.incident_id)]);
  const anomalies=await rt('/anomalies',undefined,undefined,'&status=active').catch(()=>null);
  dashboard={active_anomalies:anomalies?.items||[]};
  const findings=dashboard.active_anomalies.map(a=>{
    const format=a.metric.endsWith('_ms')?ms:a.metric==='requests'?num:pct;
    return [esc(a.group+': '+a.subject),esc(readable(a.metric)),format(a.baseline),format(a.observed),status(a.severity),action('Investigate','create',a.anomaly_id)];
  });
  return heading('Incidents','Open a case from a detection or record an issue manually.')+
    card('Recent incidents',table(['Summary','Severity','State','Opened','','Resolution'],rows),action('New incident','create'))+
    '<div id="detail"></div>'+card('Active anomalies',table(['Scope','Metric','Baseline','Observed','Severity',''],findings,anomalies?'No active detections.':'Anomalies unavailable. Your incident list is up to date.'),action('Evaluate now','evaluate'));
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
    esc(readable(f.change.change_type)),status(f.change.severity),f.field_evidence?.observed_in_request??'—',f.coverage.consumers_with_field_exposure,
    f.coverage.consumers_with_confirmed_dependencies,tag(readable(f.confidence?.assessment||'unknown'))]);
  let content=reportOverview(r,{esc,tag,time})+
    card('Contract findings',table(['Operation','Field','Change','Severity','Senders','Recipients','Confirmed','Evidence'],changes,'No supported changes detected. This does not establish safety.')+
      (r.findings.length?'<div class="pad">'+r.findings.map(f=>details(
        [f.change.method,f.change.path_template,f.change.field_path,readable(f.change.change_type)].filter(Boolean).join(' · '),
        {coverage:f.coverage,confidence:f.confidence,field_evidence:f.field_evidence})).join('')+'</div>':''),tag(time(r.analyzed_at)));
  if (b) {
    const rows=b.customers.map(c=>[esc(c.account.organization_name),tag(readable(c.exposure)),status(c.priority),
      c.counted_mrr==null?'—':esc(c.account.billing_currency)+' '+num(Number(c.counted_mrr))]);
    content+=card('Customer exposure',table(['Customer','Evidence','Priority','Account MRR'],rows,'Link customer accounts and rerun to see their exposure.')+
      '<div class="pad"><p>Exposure is not a forecast of lost revenue. Receiving a field alone does not establish use.</p>'+
      action('View customers','customers')+'</div>');
  }
  return content;
}
function contractSource(id){
  return draft?.[id]??(!preview&&environment==='production'?'':JSON.stringify(spec(id==='candidate')));
}
function readSpec(id){
  const label=id==='baseline'?'baseline':'candidate';
  const raw=contractSource(id);
  if(!raw.trim())throw new Error('Upload or paste the '+label+' specification.');
  if(new TextEncoder().encode(raw).length>1000000)throw new Error('Choose a bundled OpenAPI file up to 1 MB.');
  try{return parseContract(raw);}catch{throw new Error('Check the '+label+' file. Use bundled OpenAPI 3.0 or 3.1 JSON with paths.');}
}
function specSummary(id){
  if(!contractSource(id).trim())return 'Upload a file or paste a specification';
  try{
    const doc=readSpec(id);
    const n=Object.keys(doc.paths).length;
    return esc(doc.info?.title||'OpenAPI')+' · '+esc(doc.info?.version||'Unversioned')+' · '+n+(n===1?' path':' paths');
  }catch{return 'Check the document format';}
}
function contracts() {
  const prod=!preview&&environment==='production';
  const editor=(id,label)=>`<div class="spec-input">${icon('Contracts')}<b>${label}</b>
    <p id="${id}Summary" role="status">${specSummary(id)}</p>
    <label>OpenAPI file<input data-spec="${id}" type="file" accept=".json,application/json" aria-label="Upload ${label}"></label>
    <details><summary>Paste a specification</summary><textarea id="${id}" aria-label="Paste ${label}" placeholder="Paste your OpenAPI document here" spellcheck="false"></textarea></details>
  </div>`;
  return heading('API contracts','Compare two bundled OpenAPI specifications or review a change through GitHub.')+
    card('Compare specifications',`<div class="pad two">${editor('baseline','Baseline') }${editor('candidate','Candidate')}</div>
    <div class="pad"><p>OpenAPI 3.0 or 3.1 · JSON files up to 1 MB each. Remove secrets before uploading. ${prod?'This comparison uses production evidence.':'Example documents are loaded by default. Use test data only.'}</p></div>
    <div class="pad row"><button data-cmd="tree">Explore schema trees</button><p class="small">${preview?'Sign in to save your report.':'Saves both technical and business reports.'}</p><button class="primary" data-cmd="compare">${preview?'Create workspace to analyze':'Analyze impact'}</button></div><div id="trees"></div>`,action(prod?'Clear':'Reset example','reset'))+
    (report?results(...report)+card('Release review','<div class="pad">'+action('Open release review','review:jump',report[1].report_id)+'</div>'):'')+githubGuide();
}
function updateSpec(id,text){
  draft={...draft,[id]:text};
  $(id+'Summary').innerHTML=specSummary(id);
  $('trees').replaceChildren();
  if(report){
    report=null;
    const card=$('trees').closest('article');
    while(card.nextElementSibling?.matches('article'))card.nextElementSibling.remove();
  }
}
async function historyPage(){
  const [list,technical,life]=await Promise.all([call(tenant+'/business-impact/reports?'+scope),
    call(service+'/impact-reports','report'),call(tenant+'/lifecycle/deprecations?'+scope)]);
  const saved=technical.reports.filter(r=>r.environment===environment).map(r=>[time(r.analyzed_at),esc(r.baseline_version),esc(r.candidate_version),
    r.finding_count,r.total_known_consumers,action('Open report','report',r.report_id)]);
  const lifecycle=life.items.map(r=>[esc(r.component.api_version),esc(r.component.path_template),esc(r.component.kind),status(r.status),esc(r.sunset_on)]);
  draftReports=new Map(list.reports.map(b=>[b.technical_report.report_id,b.report_id]));
  return heading('Release reviews','The most recent 25 saved contract reports and lifecycle records.')+
    card('Saved analyses',table(['Analyzed','Baseline','Candidate','Findings','Consumers',''],saved))+
    (!saved.length?githubGuide():'')+'<div id="detail"></div>'+card('Deprecations',table(['Version','Route','Component','State','Sunset'],lifecycle));
}
function workspace(){
  const backup=keys.session?card('Workspace access',`<div class="pad">
    <p>Signed in as ${esc(keys.member||keys.workspace)} · ${esc(keys.role)}. Sessions expire automatically.</p>
    ${keys.mfa?tag('Authenticator enabled','green'):action('Enable authenticator','mfa')}
    ${keys.role==='owner'?action('Invite a member','invite')+action('Revoke access','revoke')+action('Rotate ingestion key','copy'):''}
    <p class="small">Service · ${esc(serviceId)}</p></div>`):card('Workspace access',`<div class="pad">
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
    <a href="https://github.com/anshjaiswal11/api-change-impact-project/blob/main/docs/phase-5.md#fastapi" target="_blank" rel="noopener">Collector setup guide ↗</a></details></li>
    <li>Call your test route and check <b>Overview</b>. To check the connection now, send one synthetic request observation from this browser.</li></ol>
    <div class="row">${action('Send one test event','ping')}<a href="/docs" target="_blank" rel="noopener">API reference ↗</a></div>
    <p class="small">Each click adds one test event. The health score requires at least 20 samples by default.</p></div>`);
  return heading(esc(keys.workspace),'Workspace settings')+
    `<section id="setup">${keys.demo===false?connectCard:card('Explore the demo',`<div class="pad"><p>Use Run test for more traffic. Try API contracts to see how a field removal affects the three example accounts.</p>
    <p>To connect a test API without sample data, sign out and create another workspace with sample data unchecked.</p></div>`)}</section>`+switcher+backup;
}
let draftReports=new Map(),keepDetail=false;
async function load(page=current) {
  if(page==='Review'&&!preview)page='Contracts';
  nav.querySelector('[data-page="Review"]').hidden=!preview;
  const github=!preview&&keys.tenant_id&&['Overview','Contracts','History'].includes(page)?live.githubStatus():null;
  const runtimePage=['Overview','Traffic','Customers','Incidents'].includes(page);
  if(page==='Customers'&&!preview&&current!=='Customers')await accountPage();
  let unavailable=false;
  if(runtimePage){
    if(preview)dashboard=example($('window').value,previewTime);
    else{
      if(page==='Incidents'||page==='Customers'){
        dashboard=null;
      }else{
        const [metrics,history]=await Promise.allSettled([rt('/dashboard',undefined,undefined,'&window='+$('window').value),
          page==='Overview'?call(service+'/impact-reports','report'):null]);
        dashboard=metrics.value;
        unavailable=metrics.status==='rejected';
        if(!unavailable){
          lastRange=$('window').selectedOptions[0].text+' · '+time(dashboard.as_of);
          if(environment==='production'&&dashboard.service.items[0].observed.requests)trafficKnown=true;
        }
        if(page==='Overview')recent=(history.value?.reports||[]).filter(r=>r.environment===environment);
        if(history.status==='rejected')notify('Release history is unavailable. Retry in Release reviews.',true);
      }
    }
  }
  if(github)githubState=await github;

  if(page==='Overview'&&!unavailable){
    const m=dashboard.service.items[0].observed;
    inbox={requests:m.requests,total:0,items:[]};
    if(m.failed){
      try{inbox=await fetchIssues(true);}catch{inbox=null;} // Keep the remaining metrics visible on failure.
    }
  }
  if(focus&&(!['Overview','Traffic'].includes(page)||!dashboard?.flow.links.some(l=>l[['customer','endpoint'][focus.side]]===focus.id)))focus=null;
  if(current!==page){investigationOffset=0;investigationVersion='';}
  const render={Review:shipping,Issues:issues,Endpoints:endpointPage,Investigate:investigate,Traffic:traffic,Connect:live.render,Overview:overview,Customers:customers,Incidents:incidents,Alerts:alerts,Contracts:contracts,History:historyPage,Workspace:workspace};
  let content;
  if(unavailable){
    content=rangeError();
  }else if(['Issues','Endpoints','Investigate'].includes(page)&&!preview){
    try{content=await render[page]();}
    catch{content=heading(page,'')+rangeError();}
  }else content=preview&&!['Overview','Review','Traffic','Customers','Contracts','Issues','Endpoints'].includes(page)?samplePage(page):await render[page]();
  if(page==='Overview'&&dashboard?.rollup){
    const watermark=dashboard.rollup.through;
    content+='<p class="small">Latency percentiles use the upper value of each band. '+(watermark?'Aggregated through '+time(watermark)+'. Later requests are included from raw events.':'Summarized from raw events.')+'</p>';
  }
  current=page;
  const toolbar=$('toolbar');
  if(toolbar.firstElementChild!==$('pageTitle'))toolbar.firstElementChild.remove();
  view.before(toolbar);
  $('pageTitle').hidden=$('analyze').hidden=false;
  view.innerHTML=content;
  if(page==='Customers'&&!preview){
    const health=$('customerHealth');
    const period=$('window').value;
    rt('/dashboard',undefined,undefined,'&window='+period).then(result=>{
      if(!health.isConnected||period!==$('window').value)return;
      dashboard=result;
      lastRange=$('window').selectedOptions[0].text+' · '+time(result.as_of);
      health.innerHTML=customerHealth();
    }).catch(()=>{if(health.isConnected)health.innerHTML=rangeError();});
  }
  if(page==='Connect'&&!preview){
    live.chooseRoute();
    const head=view.querySelector('h1')?.parentElement;
    if(head){
      const python=environment==='production'?`<details ${setup==='fastapi'?'open':''}>
        <summary>Set up FastAPI without GitHub</summary>
        <p><a href="/console/collectors.zip">Download the collector kit</a>, unzip it and run the pip command below from the extracted folder.</p>
        <p>Save the ingestion key as <code>API_IMPACT_INGEST_TOKEN</code> in your server secrets.</p>
        ${action('Copy ingestion key','copy')}
        <p>Replace the example route and JSON pointer with your own. Merge this setup with your app before registering routes, then call the endpoint and check Overview.</p>
        <pre>${esc(snippet('fastapi',['GET','/orders/{id}','200'],'/tracking_code',''))}</pre>
      </details>`:'';
      head.insertAdjacentHTML('afterend',`<section class="card pad connect">
        <div class="row"><p>Monitor Express or Fastify without an OpenAPI file or GitHub repository.</p>${action('Set up Node.js','page','Investigate')}</div>${python}</section>`);
    }
  }
  if(keys?.session&&!preview)for(const button of view.querySelectorAll('[data-cmd="copy"]')){
    button.hidden=keys.role!=='owner';
    button.textContent='Issue or rotate ingestion key';
  }
  if(!preview&&['Overview','Connect','Investigate'].includes(page)){
    const panel=document.createElement('p');
    panel.className='small pad';
    view.append(panel);
    rt('/capture-budget').then(budget=>{
      if(!budget.limited)return panel.remove();
      panel.textContent='Capture batches remaining · '+budget.daily.remaining+' today · '+budget.minute.remaining+' this minute. '+
        (budget.coverage==='unknown'?'Coverage unknown. '+budget.rejected_batches+' batches rejected. '+(budget.last_rejected_at?'Last rejection '+time(budget.last_rejected_at)+'. ':'')+'Check the collector and repeat measurements across the gap.':'Verify collection for each route and partner.');
    }).catch(()=>{panel.textContent='Capture budget unavailable. Coverage unknown.';});
  }
  if($('metric'))$('metric').value=graph;
  $('period').hidden=!runtimePage&&!['Issues','Endpoints'].includes(page)&&!(page==='Investigate'&&!preview);
  $('toolbar').hidden=!['Overview','Traffic'].includes(page);
  $('pageTitle').textContent=page==='Overview'?'API overview':'Traffic flow';
  $('pageName').textContent=labels[page]||page;
  $('stamp').textContent=preview?'Sample data':environment==='sandbox'?'Sandbox':'Production';
  $('stamp').title=preview?'Illustrative data only':'Updated '+new Date().toLocaleTimeString();
  $('parent').textContent=groups[pages.slice(0,pages.indexOf(page)+1).reverse().find(p=>groups[p])];
  nav.querySelectorAll('button').forEach(b=>{b.classList.toggle('on',b.dataset.page===current);b.setAttribute('aria-current',b.dataset.page===current?'page':'false');});
  if(page!=='Overview')receipt=null;
  if(!preview&&keys?.tenant_id)rememberView(page,$('window').value,environment,
    environment==='production'&&trafficKnown===false&&['Connect','Investigate'].includes(page));
  if(!['Overview','Traffic'].includes(page)){
    const head=view.querySelector('h1')?.parentElement;
    if(head){head.parentElement.insertBefore($('toolbar'),head);$('toolbar').prepend(head);$('toolbar').hidden=false;$('pageTitle').hidden=true;$('analyze').hidden=true;}
  }
  watchCollector();
}
function promptForm(title,fields,label,handler,preserve=false){
  keepDetail=preserve;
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
    if(keepDetail)return;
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
  if(cmd==='issue')return openPanel('Issue details',monitor.issueDetail(inbox,Number(id),names,preview));
  if(cmd==='resource')return openPanel('Endpoint performance',monitor.resource(resources.items[Number(id)]));
  if(cmd==='related'||cmd==='reset-issues'){
    Object.assign(filter,{offset:0,search:cmd==='related'?id.slice(0,120):'',category:'all',sort:'events'});
    await load('Issues');
    window.scrollTo(0,0);
    return;
  }
  if(cmd==='issue-page'||cmd==='resource-page'){
    (cmd==='issue-page'?filter:resourceFilter).offset=Number(id);
    await load();
    window.scrollTo(0,0);
    return;
  }
  if(cmd==='start-github'&&preview){
    setup='github';
    await access;
    return auth(false);
  }
  if(cmd==='bound'){view.innerHTML=shipping(Number(id));return;}
  if(cmd==='widen'){
    const prior=$('window').value;
    $('window').value=id;
    try{await load();}catch(error){$('window').value=prior;throw error;}
    return;
  }
  if(cmd.startsWith('node:'))return nodeCommand(cmd.slice(5),id);
  if(cmd==='join'||cmd==='login')return auth(cmd==='login');
  if(cmd==='example')return showDetail('<div id="example">'+sampleReport(Number(id))+'</div>');
  if(cmd==='page'||cmd==='flow'||cmd==='home'){
    await load(cmd==='page'?id:cmd==='home'?'Overview':'Traffic');window.scrollTo(0,0);return;
  }
  if(cmd==='endpoints')return $('endpoints').scrollIntoView({block:'nearest'});
  if(cmd==='focus'||cmd==='unfocus'){
    if(cmd==='focus'){
      const [side,i]=id.split('-').map(Number);
      const target=grouped(dashboard.flow.links,['customer','endpoint'][side])[i].id;
      focus=focus?.side===side&&focus.id===target?null:{side,id:target};
    }else focus=null;
    if(current!=='Traffic')return load('Traffic');
    view.innerHTML=traffic();
    return;
  }
  if(cmd==='tree')return showTree();
  if(cmd==='snapshot'||cmd==='review:jump'){
    await load('History');
    return cmd==='snapshot'?command('report',id):review.open(id);
  }
  if(cmd.startsWith('review:'))return review.command(cmd.slice(7),id);
  if(preview&&cmd==='compare'){
    readSpec('baseline');readSpec('candidate');
    pending={baseline:contractSource('baseline'),candidate:contractSource('candidate')};
    auth();
    $('demo').checked=true;
    $('demo').onchange();
    return;
  }

  if(cmd==='switch'){
    mode(environment==='production'?'sandbox':'production');
    return load(environment==='production'?'Connect':'Overview');
  }
  if(['live:install','live:existing','live:repos'].includes(cmd))pauseRedirect();
  if(cmd.startsWith('live:') && keys.tenant_id) return live.command(cmd.slice(5),id,()=>mode('production'));
  if(cmd==='ping' && environment!=='sandbox') return;
  if(cmd==='backup') return downloadWorkspace();
  if(keys.session&&cmd==='mfa'){
    const {secret,challenge}=await call('/v3/console/mfa/start','admin',undefined,'POST');
    return promptForm('Set up an authenticator',
      '<p>Enter this private setup key in your authenticator app. Choose time-based codes. Setup expires in 10 minutes.</p><pre>'+esc(secret)+'</pre>'+
      '<label>Password<input name="password" type="password" autocomplete="current-password" required></label>'+
      '<label>Six-digit code<input name="code" pattern="[0-9]{6}" autocomplete="one-time-code" required></label>',
      'Enable authenticator',async data=>{
        const result=await call('/v3/console/mfa/confirm','admin',{...data,challenge});
        keys.mfa=true;
        setTimeout(()=>openPanel('Save your single-use recovery code',
          '<p>Store this separately from your password. Use it with your password if you lose your authenticator.</p><pre>'+esc(result.recovery)+'</pre>'),0);
        return ['Workspace','Authenticator enabled.'];
      });
  }
  if(keys.session&&['invite','revoke','copy'].includes(cmd)){
    if(keys.role!=='owner')throw new Error('Ask the workspace owner to manage access.');
    const rotate=cmd==='copy',revoke=cmd==='revoke';
    const fields=rotate?'<p>This replaces the current key immediately. Update every collector. Other sessions and old backup files will expire.</p><label>Workspace password<input name="password" type="password" autocomplete="current-password" required></label>':
      '<label>Member name<input name="member" pattern="[a-z][a-z0-9_\\-]{2,39}" required></label>'+
      (revoke?'<p>Remove the membership, pending invitation and all sessions for this name.</p>':'<label>Access<select name="role"><option value="reader">Read only</option><option value="admin">Administrator</option></select></label>');
    return promptForm(rotate?'Rotate ingestion key':revoke?'Revoke access':'Invite a team member',fields,
      rotate?'Replace key':revoke?'Revoke member':'Create invitation',async data=>{
        const base='/v3/console/';
        const result=revoke?await call(base+'members/'+encodeURIComponent(data.member),'admin',undefined,'DELETE'):
          await call(base+(rotate?'rotate-ingestion':'invitations'),'admin',rotate?{...data,handle:keys.workspace}:data);
        $('fields').replaceChildren();
        if(!revoke){
          const secret=result.ingest||result.invitation;
          setTimeout(()=>openPanel(rotate?'New ingestion key':'One-time invitation',
            '<p>'+(rotate?'Copy this key now and save it in your server’s secret manager.':'Share privately with '+esc(data.member)+' for '+esc(keys.workspace)+'. Expires in 24 hours. Open /app#login and choose team sign-in.')+'</p><pre>'+esc(secret)+'</pre>'),0);
        }else notify('Access revoked.');
        return [];
      },true);
  }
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
  if(!preview&&cmd==='directory'){
    await accountPage(id);
    $('directory').innerHTML=directory();return;
  }
  if(!preview&&cmd==='account')return promptForm('Add a customer',
    '<label>Organization<input required name="organization_name"></label><label>Customer ID<input required name="customer_id" placeholder="atlas"></label><p>Use an opaque customer ID, never an API key or email address.</p>',
    'Save customer',async data=>{
      const account=await call(tenant+'/customers','admin',data);
      names[account.customer_id]=account.organization_name;
      await accountPage();
      return ['Customers','Customer saved. Choose Link consumer to connect their traffic.'];
    });
  if(!preview&&cmd==='map')return promptForm('Link a consumer',
    `<p>${esc(names[id])} · ${esc(environment)}</p><label>Consumer ID<input required name="consumer_id" placeholder="consumer_42"></label><p>Use the pseudonym from your collector. Do not paste keys or sensitive data.</p>`,
    'Link consumer',async data=>{
      await call(tenant+'/customers/'+encodeURIComponent(id)+'/consumers','admin',{...data,service_id:serviceId,environment});
      return ['Customers','Consumer linked. Refresh the overview to check traffic.'];
    });
  if(!preview&&cmd==='ids'){
    const data=await call(tenant+'/customers/'+encodeURIComponent(id)+'/consumers');
    $('ids').innerHTML='<div class="pad"><b>'+esc(names[id])+'</b>'+table(['Consumer ID','Environment','Service'],data.mappings.map(m=>[esc(m.consumer_id),esc(m.environment),esc(m.service_id)]),'No consumers linked yet.')+(data.next_after?'Showing the first 25 IDs.':'')+'</div>';
    $('ids').scrollIntoView({block:'nearest'});return;
  }
  if(cmd==='customer') {
    const c=dashboard.customer.items.find(i=>i.subject===id), o=c.observed;
    showDetail(card(names[id]||id,`<div class="pad"><p>Last success: ${time(o.last_success_at)} · Last failure: ${time(o.last_failure_at)}</p>
      <p>Failed endpoints: ${esc(o.failed_endpoints.join(', ')||'None in window')}</p>
      <p>Slow endpoints: ${esc(c.slow_endpoints.join(', ')||'None in window')}</p>${details('Metrics, incidents and detections',c)}</div>`));
    return;
  }
  if(cmd==='inspect') {
    const item=await rt('/incidents/'+id);
    showDetail(card(item.summary,`<div class="pad"><p>${esc(item.evidence.hypothesis)}</p>${details('Incident evidence',item.evidence)}</div>`));
    return;
  }
  if(cmd==='create'||(cmd==='issue-create'&&!preview)) {
    const issue=cmd==='issue-create'?inbox.items[Number(id)]:null;
    const a=!issue&&dashboard?.active_anomalies.find(a=>a.anomaly_id===id);
    promptForm('New incident',`<label>Summary<textarea required name="summary" maxlength="800">${issue?esc((monitor.issueTitle(issue)+' · '+issue.operation).slice(0,800)):a?esc(a.metric+' · '+a.group+' '+a.subject):''}</textarea></label>
      <label>Severity<select name="severity">${['low','medium','high','critical'].map(s=>`<option ${(a?.severity||'medium')===s?'selected':''}>${s}</option>`).join('')}</select></label><p>Keep credentials and personal information out of notes.</p>`,
      'Create incident',async data=>{
        await rt('/incidents',{...data,affected_endpoints:issue?[issue.operation.slice(issue.operation.indexOf(' ')+1)]:[],anomaly_ids:a?[id]:[]});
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
    const r=await call(service+'/impact-reports','report',{baseline:readSpec('baseline'),candidate:readSpec('candidate'),field_level:true,environment});
    const b=await call(tenant+'/business-impact/reports','admin',{service_id:serviceId,technical_report_id:r.report_id});
    report=[r,b];
    await load();
    view.querySelectorAll('article')[1].scrollIntoView();
    return;
  }
  if(cmd==='report'){
    if(draftReports.has(id))return review.open(draftReports.get(id));
    showDetail(results(await call(service+'/impact-reports/'+id,'report')));
  }
}
$('run').onclick=test;
$('window').onchange=$('refresh').onclick=()=>work(()=>{filter.offset=resourceFilter.offset=investigationOffset=0;return load();});
nav.onclick=e=>{
  const page=e.target.closest('[data-page]')?.dataset.page;
  if(page) work(async()=>{if(matchMedia('(max-width:850px)').matches)document.body.classList.remove('toggled');await load(page);window.scrollTo(0,0);});
};
$('inspector').addEventListener('close',()=>$('panelBody').replaceChildren());
$('modal').addEventListener('close',()=>$('fields').replaceChildren());
$('panelClose').onclick=()=>$('inspector').close();
$('panelBody').onclick=e=>{
  const b=e.target.closest('[data-cmd]');
  if(!b)return;
  $('inspector').close();
  work(()=>command(b.dataset.cmd,b.dataset.id));
};
view.onsubmit=e=>{
  if(e.target.id==='issueSearch'){e.preventDefault();work(applyIssueFilters);}
};
view.onclick=e=>{
  const button=e.target.closest('[data-cmd]');
  if(button) work(()=>command(button.dataset.cmd,button.dataset.id));
};
view.onchange=e=>{
  pauseRedirect();
  const input=e.target;
  if(['issueType','issueOrder'].includes(input.id))return work(applyIssueFilters);
  if(input.id==='resourceOrder')return work(()=>{resourceFilter.sort=input.value;resourceFilter.offset=0;return load();});
  if(current==='Connect')live.change(input);
  if(input.id==='metric'){graph=input.value;$('plot').innerHTML=chart();}
  const id=input.dataset.spec;
  if(id&&input.files.length)work(async()=>{
    const file=input.files[0];
    updateSpec(id,'');
    $(id).value='';
    if(file.size>1000000)throw new Error('Choose a bundled OpenAPI file up to 1 MB.');
    const raw=await file.text();
    if(!input.isConnected)return;
    updateSpec(id,raw);
    readSpec(id);
    notify('Specification loaded. Explore its schema or analyze the change.');
  });
};
function pauseRedirect(){
  const panel=view.querySelector('.collector-check');
  if(panel){
    if(panel.dataset.editing)return;
    panel.dataset.editing='true';
    rememberView(current,$('window').value,environment);
    panel.firstElementChild.textContent='Finish setup or check traffic when you’re ready to leave this page.';
    clearTimeout(timer);
  }
}
view.oninput=e=>{
  pauseRedirect();
  const input=e.target;
  if(['pointer','requestPointer'].includes(input.id))live.updateCode();
  if(['baseline','candidate'].includes(input.id)){
    view.querySelector('[data-spec="'+input.id+'"]').value='';
    updateSpec(input.id,input.value);
  }
};

async function boot(){
  const hash=location.hash;
  if(hash==='#shipping'){await startPreview();return load('Review');}
  if(hash==='#demo')return startPreview();
  const config=await access;
  if(config?.signed_in&&hash!=='#connect'){
    await work(async()=>{
      try{
        const data=await resume();
        await connect(data,false,true);
      }catch(error){
        if(error.status===401||error.status===409)await logout();
        await startPreview();
        auth(true);
        throw error;
      }
    });
    return;
  }
  await startPreview();
  if(setup||['#signup','#login','#connect','#workspace'].includes(hash)||hash.startsWith('#review=')){
    $('back').textContent='← Back to home';
    $('back').onclick=()=>location.assign('/');
    auth(!setup&&hash!=='#signup');
    if(hash==='#workspace')$('loginError').textContent='Allow cookies for this site, then sign in with your workspace name.';
  }
}
if ($('credentials').files.length)openFile($('credentials').files[0]);
else boot();
window.addEventListener('hashchange',()=>{
  if(location.hash==='#demo'||location.hash.startsWith('#setup=')||location.hash.startsWith('#review='))location.reload();
});
