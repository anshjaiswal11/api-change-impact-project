// Both entry points use the same credential flow. Only display preferences go into Web Storage.
const viewKey='specferry.view.v1';
const channel=typeof window!=='undefined'&&typeof BroadcastChannel==='function'?new BroadcastChannel('specferry-access'):null;

export function watchSession(reset){
  if(channel)channel.onmessage=reset;
  window.addEventListener('pageshow',event=>{if(event.persisted)location.reload();});
}

export function rememberView(page,period,environment,waiting=false){
  try{localStorage.setItem(viewKey,JSON.stringify({page,period,environment,...(waiting?{waiting:true}:{})}));}
  catch{/* Browsers can disable storage. Authentication still works. */}
}

export function previousView(){
  try{return JSON.parse(localStorage.getItem(viewKey))??{};}
  catch{return {};}
}

function resetTabs(){
  try{localStorage.removeItem(viewKey);}catch{/* Storage disabled. */}
  channel?.postMessage('changed');
}

async function post(route,body,remember){
  const response=await fetch('/v3/console/'+route,{
    method:'POST',credentials:'same-origin',cache:'no-store',redirect:'error',signal:AbortSignal.timeout(50000),
    headers:{'Content-Type':'application/json','X-Impact-Console':'1','X-Impact-Access':'reference',
      ...(body?{'X-Impact-Session':remember?'remember':'browser'}:{})},
    body:body?JSON.stringify(body):undefined
  });
  if(response.status===204)return;
  const data=await response.json().catch(()=>({}));
  if(!response.ok){
    const error=new Error(typeof data.detail==='string'?data.detail:'Check your workspace name and password, then retry.');
    error.status=response.status;
    throw error;
  }
  return {...data,origin:location.origin};
}

export async function authenticate(handle,password,creating,demo,remember,code){
  if(!password.trim())throw new Error('Choose a password with at least 12 characters.');
  const data=await post(creating?'workspaces':'login',{handle,password,...(creating?{demo}:code?{code}:{})},remember);
  resetTabs();
  return data;
}

export async function memberLogin(handle,password,member,invitation,remember,code){
  const data=await post('member-login',{handle,password,member,...(code?{code}:{}),...(invitation?{invitation}:{})},remember);
  resetTabs();
  return data;
}

export async function restoreBackup({workspace,admin,report,ingest},remember){
  const data=await post('session',{workspace,admin,report,ingest},remember);
  resetTabs();
  return data;
}

export function resume(){return post('session');}

export async function logout(){
  await post('logout');
  resetTabs();
}
