const colors=['#3268f5','#8458ed','#03ac99','#f58c42'];
const marks=[
  '<path fill="#2863ed" d="M1 25 15 2l6 10-8 13zm16 0 6-10 6 10Z"/>',
  '<path fill="#8055ef" d="m15 0 3 10 10-3-7 8 7 8-10-3-3 10-3-10-10 3 7-8-7-8 10 3Z"/>',
  '<g stroke="#06a894" stroke-width="3" fill="none" transform="rotate(-36 15 15)"><ellipse cx="15" cy="15" rx="14" ry="8"/><circle cx="15" cy="15" r="5"/></g>'
];
export function grouped(links,key){
  const map=new Map();
  for(const link of links){
    const id=link[key], row=map.get(id)??{id,requests:0,failed:0};
    row.requests+=link.requests;
    row.failed+=link.failed;
    map.set(id,row);
  }
  return [...map.values()].sort((a,b)=>b.requests-a.requests);
}
function line(values,w,h,base=false){
  const valid=values.filter(v=>v!=null);
  const low=base?0:Math.min(...valid), span=Math.max(...valid)-low||1;
  const coords=values.map((v,i)=>v==null?null:[i*w/(values.length-1),h-(v-low)*h/span]);
  let paths=[],d='',area='';
  for(let i=0;i<coords.length;i++){
    const p=coords[i],last=coords[i-1];
    if(!p)continue;
    if(!last) {d='M'+p;area='M'+p[0]+','+h+' L'+p;}
    else {
      const mid=(last[0]+p[0])/2;
      const c=` C${mid},${last[1]} ${mid},${p[1]} ${p}`;
      d+=c;area+=c;
    }
    if(!coords[i+1])paths.push([d,area+' L'+p[0]+','+h+'Z']);
  }
  return {paths,coords};
}
function spark(values,color,i){
  if(!values.some(v=>v!=null))return '';
  const {paths,coords}=line(values,106,36);
  return `<svg class="spark" viewBox="-2 -4 110 46" fill="none" aria-hidden="true">
    <defs><linearGradient id="s${i}" x2="0" y2="1"><stop stop-color="${color}" stop-opacity=".21"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
    ${paths.map(([d,a])=>`<path d="${a}" fill="url(#s${i})"/><path d="${d}" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>`).join('')}
    ${coords.map((v,j)=>v&&!coords[j-1]&&!coords[j+1]?`<circle cx="${v[0]}" cy="${v[1]}" r="2" fill="${color}"/>`:'').join('')}</svg>`;
}
const percentage=x=>x==null?'—':(x*100).toFixed(2)+'%';
const compact=n=>n>9999?(n/1000).toFixed(1)+'k':n.toLocaleString();
export function stats(d,icon){
  const {observed,baseline}=d.service.items[0];
  const items=[
    ['Total requests','Volume',m=>m.requests,m=>m.toLocaleString(),false],
    ['Success rate','Rate',m=>m.requests?1-m.failed/m.requests:null,percentage,false],
    ['P95 latency','Time',m=>m.p95_ms,x=>Math.round(x)+' ms',true],
    ['Error rate','Incidents',m=>m.requests?m.failed/m.requests:null,percentage,true]
  ];
  return '<div class="stats">'+items.map(([label,ic,get,fmt,inverse],i)=>{
    const v=get(observed), b=get(baseline), rate=fmt===percentage;
    const delta=d.service.items[0].comparable===false||b==null||v==null||(!rate&&!b)?null:rate?(v-b)*100:(v/b-1)*100;
    const change=delta==null?(observed.requests?'Awaiting baseline':'Waiting for traffic'):Math.abs(delta)<0.005?'Unchanged':
      (delta>0?'↑ ':'↓ ')+Math.abs(delta).toFixed(rate?2:1)+(rate?' pp':'%');
    return `<article class="stat tone${i}"><div>${icon(ic)}${label}</div><b>${v==null?'—':fmt(v)}</b>
      <small title="Compared with the previous period. Rates use percentage points."><span class="${!delta?'':inverse===(delta<0)?'good':'bad'}">${change}</span>${delta==null?'':' vs prior'}</small>
      ${spark(d.timeline.map(m=>m.requests?get(m):null),colors[[0,2,1,3][i]],i)}</article>`;
  }).join('')+'</div>';
}

export function plot(data,key){
  const rate=key==='rate_5xx'||key==='error_rate';
  const format=v=>key==='p95_ms'?Math.round(v)+'ms':rate?percentage(v):compact(Math.round(v));
  const values=data.map(m=>m.requests?m[key]:null);
  if(!values.some(v=>v!=null))return '<div class="empty">No requests recorded in either period.</div>';
  const peak=Math.max(...values.filter(v=>v!=null),rate?0.01:4);
  const step=10**(Math.floor(Math.log10(peak))-1);
  const top=Math.ceil(peak/(4*step))*4*step;
  const {paths,coords}=line(values,530,160*peak/top,true);
  const offset=160*(1-peak/top);
  const label=i=>new Date(data[i].start).toLocaleString([],new Date(data.at(-1).end)-new Date(data[0].start)>172800000?
    {month:'short',day:'numeric'}:{hour:'2-digit',minute:'2-digit',hour12:false,...(new Date(data[1].start)-new Date(data[0].start)<60000?{second:'2-digit'}:{})});
  // Reserve enough space for the widest tick, including longer latency values.
  const ticks=[0,1,2,3,4].map(i=>format(top*(4-i)/4));
  const left=Math.max(...ticks.map(t=>t.length))*16+16;
  return `<svg class="graph" viewBox="0 0 ${left+536} 232" role="img" aria-label="Previous and current monitoring windows">
  <defs><linearGradient id="wash" x2="0" y2="1"><stop stop-color="#356eff" stop-opacity=".22"/><stop offset="1" stop-color="#356eff" stop-opacity=".01"/></linearGradient></defs>
  <g transform="translate(${left},24)">
  ${[0,1,2,3,4].map(i=>`<path d="M0 ${i*40}h530" stroke="#e6eaf2" stroke-dasharray="4 4"/><text x="-9" y="${i*40+4}" text-anchor="end">${ticks[i]}</text>`).join('')}
  <g transform="translate(0,${offset})">${paths.map(([d,a])=>`<path d="${a}" fill="url(#wash)"/><path d="${d}" fill="none" stroke="#3267f7" stroke-width="2.6"/>`).join('')}</g>
  <path d="M265 0V160" stroke="#9baacd" stroke-dasharray="4 4"/>
  ${[0,4,8,12,16,19].map(i=>`<text class="${[4,12,16].includes(i)?'minor-tick':'major-tick'}" x="${i*530/19}" y="194" text-anchor="${i===0?'start':i===19?'end':'middle'}">${label(i)}</text>`).join('')}
  ${coords.map((p,i)=>p?`<g class="datum"><circle cx="${p[0]}" cy="${offset+p[1]}" r="${!coords[i-1]||!coords[i+1]?3:2}" fill="#3267f7"/><rect x="${p[0]-13}" width="26" height="160" fill="transparent"><title>${label(i)} · ${format(values[i])} · ${data[i].requests} requests</title></rect></g>`:'').join('')}</g></svg>
  <div class="legend">Previous period &nbsp; / &nbsp; Selected period</div>`;
}

export function flow({dashboard,names,label,esc,icon,expanded,focus,preview}){
  const {links,omitted_requests}=dashboard.flow;
  const keys=['customer','endpoint'];
  const all=keys.map(k=>grouped(links,k));
  const visible=all.map((list,side)=>list.slice(0,3).map((v,i)=>i===2&&focus?.side===side&&
    !list.slice(0,3).some(r=>r.id===focus.id)?list.find(r=>r.id===focus.id)??v:v));
  const filtered=focus?links.filter(v=>v[keys[focus.side]]===focus.id):links;
  const total=filtered.reduce((n,l)=>n+l.requests,0);
  const head=`<header><h2>API traffic flow</h2><div class="controls">${focus?'<button data-cmd="unfocus">Clear selection</button>':''}
    <button class="subtle" data-cmd="${expanded?'home':'flow'}">${expanded?'Overview':'Explore flow'} ${icon(expanded?'Overview':'Expand')}</button></div></header>`;
  if(!links.length)return `<article class="card flow">${head}<div class="empty flow-start">${icon('Traffic')}<b>Map your first request</b>
    <p>The collector sends route, status and timing. Link a trusted consumer ID in Customers to see who called each endpoint.</p>
    <button data-cmd="page" data-id="Connect">Integration guide</button></div></article>`;
  const group=side=>{
    const peers=grouped(filtered,keys[side]);
    const row=visible[side].map(({id,requests},i)=>{
      const matched=peers.find(x=>x.id===id);
      const count=matched?.requests||0;
      const active=focus?.side===side&&focus.id===id;
      const name=side?id.slice(id.indexOf(' ')+1):id==null?'Unmapped':names[id]||id;
      const badge=side?`<b class="method ${id.split(' ')[0]}">${esc(id.split(' ')[0])}</b>`:
        preview?`<svg width="26" height="26" viewBox="0 0 30 30">${marks[['atlas','nova','orbit'].indexOf(id)]}</svg>`:
        `<span class="initial hue${i}">${esc(name.slice(0,1).toUpperCase())}</span>`;
      return `<button class="node hue${i} ${!count?'dim':''}" data-cmd="focus" data-id="${side}-${all[side].findIndex(x=>x.id===id)}" aria-pressed="${active}" title="${esc(name)} · ${count.toLocaleString()} of ${requests.toLocaleString()} requests">${badge}<strong>${esc(name)}</strong><small>${compact(count)}</small></button>`;
    }).join('');
    return `<div class="nodes side${side}">${row}</div>`;
  };
  const wires=side=>visible[side].map(({id},i)=>{
    const y=50+(i-(visible[side].length-1)/2)*36;
    const path=side?`M50 50C68 50 64 ${y} 82 ${y}`:`M18 ${y}C36 ${y} 32 50 50 50`;
    const count=filtered.filter(l=>l[keys[side]]===id).reduce((n,l)=>n+l.requests,0);
    const color=side?'#5283ff':colors[i];
    return `<g opacity="${count?1:.12}"><path d="${path}" fill="none" stroke="${color}" stroke-opacity=".54" stroke-width="${1.5+count/total*2}" vector-effect="non-scaling-stroke"/><path class="packets packet${i}" d="${path}" stroke="${color}" stroke-width="6" stroke-linecap="round" stroke-dasharray=".01 340" vector-effect="non-scaling-stroke" fill="none"/></g>`;
  }).join('');
  return `<article class="card flow">${head}<div class="canvas"><div class="caps"><span>Customers</span><span>Service</span><span>Endpoints</span></div>
    <div class="network"><svg class="wires" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${wires(0)+wires(1)}</svg>
    ${group(0)}<button class="hub" data-cmd="${focus?'unfocus':expanded?'endpoints':'flow'}"><span>${icon('Layers')}</span><strong>${esc(label)}</strong><small>${total.toLocaleString()} requests</small></button>${group(1)}</div>
    ${omitted_requests||all.some(a=>a.length>3)?`<small class="note">Top nodes shown · ${omitted_requests.toLocaleString()} requests outside the top 100 pairs</small>`:''}</div></article>`;
}
