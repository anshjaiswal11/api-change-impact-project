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
