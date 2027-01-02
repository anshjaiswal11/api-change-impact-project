import {authenticate,watchSession} from './session.js';
// Keep links in saved reports and the local workspace launcher working.
function openLegacyConsole(){
  const hash=location.hash;
  if(['#connect','#login','#signup'].includes(hash)||hash.startsWith('#review=')){
    location.replace('/app'+hash);
  }
}
openLegacyConsole();
window.addEventListener('hashchange',openLegacyConsole);

const toggle=document.getElementById('toggle');
const links=document.getElementById('links');
function menu(open){
  toggle.setAttribute('aria-expanded',String(open));
  links.classList.toggle('open',open);
  if(open)links.querySelector('a').focus();
}
toggle.addEventListener('click',()=>menu(!links.classList.contains('open')));
document.addEventListener('focusin',event=>{
  if(!links.contains(event.target)&&event.target!==toggle)menu(false);
});
document.addEventListener('click',event=>{
  if(!toggle.contains(event.target))menu(false);
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape'&&links.classList.contains('open')){
    menu(false);
    toggle.focus();
  }
});

const get=id=>document.getElementById(id);
const dialog=get('accountDialog'),form=get('homeAuth');
let creating=false, submitting=false;
const loginLinks=document.querySelectorAll('[data-login]');
const signupLinks=document.querySelectorAll('[data-signup]');

function setMode(signup){
  creating=signup;
  get('codeEntry').hidden=signup;
  get('otp').value='';
  get('accountTitle').textContent=signup?'Create your workspace':'Welcome back';
  get('accountIntro').textContent=signup?'Start free with a workspace name and password. Connect your API when you’re ready.':
    'Sign in with your workspace name to open your dashboard.';
  get('password').autocomplete=signup?'new-password':'current-password';
  get('password').value='';
  get('password').type='password';
  get('show').textContent='Show';
  get('accessError').textContent='';
  get('ask').textContent=signup?'Already have a workspace?':'New to SpecFerry?';
  get('switch').textContent=signup?'Sign in':'Sign up free';
  get('submitAccount').textContent=signup?'Create workspace →':'Sign in →';
  if(!dialog.open)dialog.showModal();
  get('handle').focus();
}

function openAccount(event){
  if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey||event.currentTarget.pathname!=='/app'||!event.currentTarget.hash)return;
  event.preventDefault();
  setMode(event.currentTarget.hasAttribute('data-signup'));
}
for(const link of [...loginLinks,...signupLinks])link.addEventListener('click',openAccount);
get('switch').onclick=()=>setMode(!creating);
get('dismiss').onclick=()=>dialog.close();
dialog.oncancel=event=>{if(submitting)event.preventDefault();};
dialog.onclose=()=>form.reset();
get('show').onclick=()=>{
  const visible=get('password').type==='text';
  get('password').type=visible?'password':'text';
  get('show').textContent=visible?'Show':'Hide';
};

form.onsubmit=async event=>{
  event.preventDefault();
  if(submitting)return;
  submitting=true;
  const submit=get('submitAccount'), label=submit.textContent;
  submit.textContent=creating?'Creating workspace…':'Signing in…';
  get('accessError').textContent='';
  dialog.querySelectorAll('button,input').forEach(el=>el.disabled=true);
  try{
    await authenticate(get('handle').value.trim().toLowerCase(),get('password').value,creating,false,get('remember').checked,get('otp').value.trim());
    get('otp').value='';
    form.reset();
    location.assign('/app#workspace');
  }catch(error){
    get('accessError').textContent=error.message;
    if(error.status===409&&creating){
      get('switch').disabled=false;
      get('switch').focus();
    }
  }finally{
    submitting=false;
    submit.textContent=label;
    dialog.querySelectorAll('button,input').forEach(el=>el.disabled=false);
  }
};

async function checkAccess(){
  try{
    const response=await fetch('/v3/console/config',{cache:'no-store'});
    if(!response.ok)return;
    const config=await response.json();
    if(!config.self_service){
      for(const link of [...loginLinks,...signupLinks]){
        link.removeEventListener('click',openAccount);
        link.textContent='Open workspace';
        link.href='/app#connect';
      }
      loginLinks[0].hidden=true;
    }else if(config.signed_in){
      get('resumeLink').hidden=false;
      loginLinks[0].hidden=signupLinks[0].hidden=true;
      for(const link of [...loginLinks,...signupLinks]){
        link.href='/app';
        link.textContent='Open dashboard →';
      }
    }
  }catch{/* Direct links and the form still work if this optional check fails. */}
}
watchSession(()=>location.reload());
checkAccess();
